"""EDINET コードリスト（sources/ の Edinetcode*.zip か EdinetcodeDlInfo.csv）から銘柄の一覧を作り、
work/progress.csv を作り直す。JPX の情報は使わない。

対象：提出者種別が「内国法人・組合」、上場区分が「上場」で、証券コードがある提出者（外国法人は除く）。証券コード5桁の末尾が 0 なら4桁にする。
progress.csv の済んだ進み具合（phase・result・memo）は残す。一覧から消えた銘柄は表示する。
API で取った書類一覧（work/phase2_docs.json）と照らし、片方にしかない銘柄を表示する。

使い方: python -I tools/make_universe.py [古い progress.csv]
"""
import csv
import datetime as dt
import glob
import io
import json
import os
import sys
import zipfile

PROGRESS = "work/progress.csv"
DOCS = "work/phase2_docs.json"
FIELDS = ["code", "phase", "result", "memo", "updatedAt"]


def read_codelist():
    zips = sorted(glob.glob("sources/Edinetcode*.zip"))
    csvs = sorted(glob.glob("sources/EdinetcodeDlInfo*.csv"))
    if zips:
        z = zipfile.ZipFile(zips[-1])
        name = next(n for n in z.namelist() if n.lower().endswith(".csv"))
        raw, src = z.read(name), f"{zips[-1]}:{name}"
    elif csvs:
        raw, src = open(csvs[-1], "rb").read(), csvs[-1]
    else:
        sys.exit("sources/ に EDINET コードリストがありません")
    text = raw.decode("cp932")
    lines = text.splitlines()
    as_of = lines[0].split(",")[1].strip('"') if lines else ""
    rows = list(csv.DictReader(io.StringIO("\n".join(lines[1:]))))
    return rows, src, as_of


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    rows, src, as_of = read_codelist()
    key = {k: next((h for h in rows[0] if k in h), None) for k in ("上場区分", "証券コード", "ＥＤＩＮＥＴコード", "提出者名", "提出者種別")}
    listed = {}
    odd = []
    for r in rows:
        sec = (r.get(key["証券コード"]) or "").strip()
        if (r.get(key["上場区分"]) or "").strip() != "上場" or not sec or (r.get(key["提出者種別"]) or "").strip() != "内国法人・組合":
            continue
        code = sec[:4] if len(sec) == 5 and sec.endswith("0") else sec
        if len(code) != 4:
            odd.append((sec, r.get(key["提出者名"])))
        listed.setdefault(code, r.get(key["ＥＤＩＮＥＴコード"]))
    codes = sorted(listed)
    print("コードリスト", src, as_of, "上場で証券コードあり", len(codes), "4桁にならないもの", odd[:10])

    old_path = sys.argv[1] if len(sys.argv) > 1 else PROGRESS
    old = {}
    if os.path.exists(old_path):
        with open(old_path, encoding="utf-8", newline="") as f:
            old = {r["code"]: {k: r.get(k, "") for k in FIELDS} for r in csv.DictReader(f)}
    today = dt.date.today().isoformat()
    with open(PROGRESS, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for c in codes:
            w.writerow(old.get(c) or {"code": c, "phase": 0, "result": "", "memo": "", "updatedAt": today})
    gone = sorted(set(old) - set(codes))
    added = sorted(set(codes) - set(old))
    print("前の一覧との比較：前", len(old), "今", len(codes), "前にだけある", len(gone), "今にだけある", len(added))
    print("前にだけある（進み具合あり）", [c for c in gone if int(old[c]["phase"] or 0) > 0])
    json.dump({"source": os.path.basename(src), "asOf": as_of, "builtAt": today, "count": len(codes),
               "onlyInOld": gone, "onlyInNew": added},
              open("work/universe_diff.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    if os.path.exists(DOCS):
        docs = json.load(open(DOCS, encoding="utf-8"))
        only_api = sorted(set(docs) - set(codes))
        only_list = sorted(set(codes) - set(docs))
        print("API の書類一覧との比較：API", len(docs), "コードリストにだけある", len(only_list), "API にだけある", len(only_api))
        json.dump({"onlyInCodeList": only_list, "onlyInApi": only_api},
                  open("work/universe_vs_api.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
