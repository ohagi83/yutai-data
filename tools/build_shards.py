"""stocks.json の銘柄（coverage "full"）と work/phase2.jsonl の銘柄（coverage "edinet"）を、コードの先頭の文字ごとの stocks/1.json〜9.json と stocks/index.json に分ける。

使い方:
  python -I tools/build_shards.py            # stocks.json から作る
  python -I tools/build_shards.py --check    # stocks.json を同じ書式で書き直したとき中身が変わらないかだけ確かめる

形式は CLAUDE.md の「分けた配信ファイル」。書式は stocks.json と同じ（銘柄の項目は1行ずつ、優待の段階も1行ずつ）。
各ファイルの updatedAt は、中身が変わったときだけ今日の日付にする。
"""
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import edinet_stocks  # noqa: E402

SRC = "stocks.json"
OUT = "stocks"
PREFIXES = [str(i) for i in range(1, 10)]
ATTRIBUTION = [{
    "source": "EDINET閲覧（提出）サイト",
    "url": "https://disclosure2dl.edinet-fsa.go.jp/",
    "license": "PDL1.0",
    "licenseUrl": "https://www.digital.go.jp/resources/open_data/public_data_license_v1.0",
    "note": "EDINET閲覧（提出）サイトの有価証券報告書・半期報告書をもとに yutai-data が編集・加工して作成",
}]


def inline(v):
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{json.dumps(k, ensure_ascii=False)}: {inline(x)}" for k, x in v.items()) + " }" if v else "{}"
    if isinstance(v, list):
        return "[" + ", ".join(inline(x) for x in v) + "]"
    return json.dumps(v, ensure_ascii=False)


def fmt_benefit(b, ind):
    lines = [" " * ind + "{"]
    items = list(b.items())
    for i, (k, v) in enumerate(items):
        comma = "," if i < len(items) - 1 else ""
        if k == "tiers" and v:
            lines.append(" " * (ind + 2) + f'"tiers": [')
            for j, t in enumerate(v):
                lines.append(" " * (ind + 4) + inline(t) + ("," if j < len(v) - 1 else ""))
            lines.append(" " * (ind + 2) + "]" + comma)
        else:
            lines.append(" " * (ind + 2) + f"{json.dumps(k, ensure_ascii=False)}: {inline(v)}{comma}")
    lines.append(" " * ind + "}")
    return lines


def fmt_stock(s, ind=4):
    lines = [" " * ind + "{"]
    items = list(s.items())
    for i, (k, v) in enumerate(items):
        comma = "," if i < len(items) - 1 else ""
        if k == "benefits" and v:
            lines.append(" " * (ind + 2) + '"benefits": [')
            for j, b in enumerate(v):
                bl = fmt_benefit(b, ind + 4)
                if j < len(v) - 1:
                    bl[-1] += ","
                lines += bl
            lines.append(" " * (ind + 2) + "]" + comma)
        else:
            lines.append(" " * (ind + 2) + f"{json.dumps(k, ensure_ascii=False)}: {inline(v)}{comma}")
    lines.append(" " * ind + "}")
    return lines


def fmt_doc(head, stocks):
    lines = ["{"]
    for k, v in head.items():
        lines.append(f"  {json.dumps(k, ensure_ascii=False)}: {inline(v)},")
    if stocks:
        lines.append('  "stocks": [')
        for i, s in enumerate(stocks):
            sl = fmt_stock(s)
            if i < len(stocks) - 1:
                sl[-1] += ","
            lines += sl
        lines.append("  ]")
    else:
        lines.append('  "stocks": []')
    lines.append("}")
    return "\n".join(lines) + "\n"


def fmt_index(index):
    lines = ["{", f'  "schemaVersion": {index["schemaVersion"]},', f'  "updatedAt": {inline(index["updatedAt"])},', '  "attribution": [']
    for i, a in enumerate(index["attribution"]):
        lines.append("    {")
        items = list(a.items())
        for j, (k, v) in enumerate(items):
            lines.append(f"      {json.dumps(k, ensure_ascii=False)}: {inline(v)}" + ("," if j < len(items) - 1 else ""))
        lines.append("    }" + ("," if i < len(index["attribution"]) - 1 else ""))
    lines.append("  ],")
    lines.append('  "shards": [')
    for i, s in enumerate(index["shards"]):
        lines.append("    " + inline(s) + ("," if i < len(index["shards"]) - 1 else ""))
    lines.append("  ]")
    lines.append("}")
    return "\n".join(lines) + "\n"


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    text = open(SRC, encoding="utf-8").read()
    data = json.loads(text)
    if "--check" in sys.argv:
        again = fmt_doc({"schemaVersion": data["schemaVersion"], "updatedAt": data["updatedAt"]}, data["stocks"])
        print("同じ" if again == text else "違う")
        return
    today = dt.date.today().isoformat()
    # 確認済み（stocks.json、coverage "full"）と、有報だけの銘柄（work/phase2.jsonl、coverage "edinet"）を合わせる
    full = [dict(s, coverage=s.get("coverage", "full")) for s in data["stocks"]]
    bad = [s["code"] for s in full if s["coverage"] != "full"]
    if bad:
        sys.exit(f"stocks.json に full でない銘柄があります: {bad}")
    if os.path.exists(edinet_stocks.PHASE2):
        extra, left = edinet_stocks.edinet_stocks(skip={s["code"] for s in full})
        print("有報だけの銘柄", len(extra), "入れなかった", left)
    else:
        extra = []
    data = {"stocks": sorted(full + extra, key=lambda s: s["code"])}
    os.makedirs(OUT, exist_ok=True)
    old_index = {}
    if os.path.exists(f"{OUT}/index.json"):
        old_index = {s["prefix"]: s for s in json.load(open(f"{OUT}/index.json", encoding="utf-8"))["shards"]}
    shards = []
    seen = set()
    for p in PREFIXES:
        stocks = [s for s in data["stocks"] if s["code"][:1] == p]
        seen.update(s["code"] for s in stocks)
        path = f"{OUT}/{p}.json"
        old_stocks = json.load(open(path, encoding="utf-8"))["stocks"] if os.path.exists(path) else None
        updated = old_index[p]["updatedAt"] if p in old_index and old_stocks == stocks else today
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(fmt_doc({"schemaVersion": 1, "updatedAt": updated}, stocks))
        shards.append({"prefix": p, "file": f"{p}.json", "updatedAt": updated, "count": len(stocks)})
    missing = [s["code"] for s in data["stocks"] if s["code"] not in seen]
    if missing:
        sys.exit(f"どのファイルにも入らない銘柄があります: {missing}")
    index = {"schemaVersion": 1, "updatedAt": max(s["updatedAt"] for s in shards),
             "attribution": ATTRIBUTION, "shards": shards}
    with open(f"{OUT}/index.json", "w", encoding="utf-8", newline="\n") as f:
        f.write(fmt_index(index))
    print("作った", [(s["prefix"], s["count"]) for s in shards])


if __name__ == "__main__":
    main()
