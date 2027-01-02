"""work/phase2.jsonl（フェーズ2：有報・半期報告書だけで読んだ値）から、配信用の銘柄（coverage "edinet"）を作る。

形式は CLAUDE.md の「coverage（確認の範囲）」。build_shards.py から使う。

使い方（確かめるだけ）:
  python -I tools/edinet_stocks.py            # 件数と、配当を今の株数に直した銘柄・入れなかった銘柄を出す
"""
import calendar
import datetime as dt
import json
import os
import re
import sys
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from phase2 import ex_date  # noqa: E402

PHASE2 = "work/phase2.jsonl"
DOCS = "work/phase2_docs.json"
EDINET_DOC_URL = "https://disclosure2.edinet-fsa.go.jp/WZEK0040.aspx?{}"
BENEFIT_STATUS = {"あり": "あり", "なし": "なし", "判断できない": "不明"}
# 書類から値を決められず review.md に回した項目（その銘柄のその項目だけ入れない）
OMIT = {
    "8303": {"splits": "上場廃止（2023年）と再上場（2025年12月）の間の併合・分割で、再上場の前の取引には使えない（review.md）"},
    "6574": {"splits": "直近5年に分割2回と併合1回があるが、推移の表で新株予約権の行使と混ざっていて書類だけでは確かめきれないため入れていない（review.md）"},
    "417A": {"annualPerShare": "2025年10月の設立で最初の事業年度が半年。年間配当・支払月は前身の会社の配当と合わせて見る必要がある（review.md）",
             "paymentMonths": None},
}


def short_name(filer):
    n = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", filer or "")).strip()  # 全角の英数字（「ＳＢＩ」）は半角に
    n = re.sub(r"(?<=[^\x00-\x7f]) | (?=[^\x00-\x7f])", "", n)  # 日本語の前後の空白は除く（英語の語の間は残す）
    n = re.sub(r"^(?:株式会社|\(株\)|（株）)|(?:株式会社|\(株\)|（株）)$", "", n)
    return n or None


def month_end(y, m, day=None):
    last = calendar.monthrange(y, m)[1]
    return dt.date(y, m, min(day, last) if isinstance(day, int) else last)


def first_record_date(r):
    """事業年度の中で最初に来る配当の基準日（中間）。期末（事業年度の末日の月）は除く。"""
    fy_s, fy_e = (dt.date.fromisoformat(x) for x in r["fiscalYear"])
    cands = []
    for m in r["recordMonths"] or []:
        for y in (fy_s.year, fy_e.year):
            d = month_end(y, m, r.get("recordDay"))
            if fy_s <= d < fy_e and (d.year, d.month) != (fy_e.year, fy_e.month):
                cands.append(d)
    return min(cands) if cands else None


def current_annual(r, today):
    """有報の最新期の年間配当を、今の株数の単位に直す。戻り値は (額, 直した理由の文 or None)。"""
    d = r["dividend"]
    a = d["annualPerShare"]
    if a is None:
        return None, None
    fy_e = dt.date.fromisoformat(r["fiscalYear"][1])
    notes = " ".join(r["notes"])
    why = []
    splits = [s for s in (r["splits"] or []) if s.get("effectiveDate") or s.get("recordDate")]
    eff = lambda s: dt.date.fromisoformat(s.get("effectiveDate") or s.get("recordDate"))
    if re.search(r"配当政策の表は期中の分割|主要な経営指標の年額は期中の分割", notes) and d["rowsSum"] is not None:
        # 主要な経営指標の年額が分割前の株数の額：配当政策の表（分割後の株数の額）を使う
        a = d["rowsSum"]
        why.append("期中の分割の後の株数の額（配当政策の表）")
    elif d.get("midSplitBasis") == "unknown":
        return None, "期中の分割の前後で中間配当がどちらの株数の額か書類から決められないため、年間配当は入れていない"
    elif d.get("midSplitBasis") == "raw" and d.get("currentPerShare") is not None:
        # 中間（分割前の額）と期末（分割後の額）をそのまま足した年額：中間を分割後の株数に直した額
        a = d["currentPerShare"]
        why.append("中間配当を期中の分割の後の株数に直した")
    after = [s for s in splits if fy_e < eff(s) <= today]
    for s in after:
        a = round(a / s["ratio"], 2)
    if after:
        why.append("事業年度の後の分割・併合の後の株数に直した")
    return (int(a) if float(a).is_integer() else a), ("・".join(why) or None)


def to_stock(r, docs, today):
    """1銘柄。配信に入れられないとき（基準月が無いなど）は (None, 理由)。"""
    if not r["recordMonths"]:
        return None, "剰余金の配当の基準日が読めない"
    meta = docs.get(r["code"], {})
    filer = (meta.get("half") or meta.get("annual") or {}).get("filerName")
    name = short_name(filer)
    if not name:
        return None, "社名が無い"
    s = {"code": r["code"], "name": name, "recordMonths": r["recordMonths"]}
    if isinstance(r.get("recordDay"), int):
        s["recordDay"] = r["recordDay"]
    caveats = []
    omit = OMIT.get(r["code"], {})
    a, why = current_annual(r, today)
    if "annualPerShare" in omit:
        a, why = None, omit["annualPerShare"]
    div = {"annualPerShare": a}
    if a is None and why:
        caveats.append(why)
        why = None
    if r["dividend"]["paymentMonths"] and "paymentMonths" not in omit:
        div["paymentMonths"] = r["dividend"]["paymentMonths"]
    div["asOf"] = r["fiscalYear"][1]
    div["basis"] = "previousActual"
    s["dividend"] = div
    if why:
        caveats.append(f"配当は有報の最新期（{r['fiscalYear'][1]} まで）の実績を、{why}")
    s["benefitStatus"] = BENEFIT_STATUS[r["benefit"]]
    s["holdingRule"] = {"type": "unknown", "summary": "優待の内容・条件は未確認（有報だけで作った銘柄）"}
    sp = r["splits"]
    if "splits" in omit:
        caveats.append(omit["splits"])
    elif sp is not None and all(x.get("exDate") or x.get("effectiveDate") for x in sp):
        out, est = [], []
        for x in sp:
            if x.get("exDate"):
                out.append({"date": x["exDate"], "ratio": x["ratio"]})
            else:  # 基準日が書類に無い：効力発生日の前日を基準日とみなす（CLAUDE.md）
                rec = dt.date.fromisoformat(x["effectiveDate"]) - dt.timedelta(days=1)
                d = ex_date(rec).isoformat()
                out.append({"date": d, "ratio": x["ratio"], "dateEstimated": True})
                est.append(f"{x['effectiveDate']}（1→{x['ratio']:g}）")
        s["splits"] = sorted(out, key=lambda x: x["date"])
        if est:
            caveats.append("株式分割・併合の権利落ち日は、書類に基準日が無いため効力発生日の前日を基準日とみなして計算した推定：" + "、".join(est))
    elif sp:
        caveats.append("直近5年に株式分割・併合があるが、権利落ち日を書類から決められないため入れていない")
    caveats.append("有価証券報告書・半期報告書だけで作ったデータ。公式 IR ページでは未確認")
    s["caveats"] = caveats
    s["sourceUrl"] = EDINET_DOC_URL.format(r["annualDocID"])
    s["lastChecked"] = today.isoformat()
    s["verified"] = False
    s["coverage"] = "edinet"
    return s, None


def edinet_stocks(today=None, skip=()):
    today = today or dt.date.today()
    docs = json.load(open(DOCS, encoding="utf-8"))
    out, left = [], []
    for line in open(PHASE2, encoding="utf-8"):
        r = json.loads(line)
        if r["code"] in skip:
            continue
        s, why = to_stock(r, docs, today)
        if s:
            out.append(s)
        else:
            left.append((r["code"], why))
    return out, left


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    stocks, left = edinet_stocks()
    print("入れる", len(stocks), "入れない", len(left), left)
    for s in stocks:
        for c in s["caveats"]:
            if c.startswith("配当は"):
                print(s["code"], s["dividend"]["annualPerShare"], c)
