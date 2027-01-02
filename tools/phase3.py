"""フェーズ3（公式 IR ページから作って二重チェックした銘柄を coverage "full" で stocks.json に入れる）の補助。

使い方:
  python -I tools/phase3.py next <件数> <出力.json>   # 次に読む銘柄（優待ありで個人株主の多い順。full・phase 3・読み直し待ちは除く）と有報の手がかりを書き出す
  python -I tools/phase3.py merge <final.json>        # {code: 銘柄} を stocks.json に入れ（coverage "full"）、progress.csv の phase を 3 にする
  python -I tools/phase3.py skip <code> <理由>         # 読めなかった銘柄を「1月4日以降に読み直す」にする（progress.csv の memo に印を付ける）
  python -I tools/phase3.py status                    # 済んだ数・読み直し待ちの一覧

読み直し待ちの印は progress.csv の memo の先頭の「【フェーズ3読み直し待ち：理由】」。
"""
import csv
import io
import json
import re
import sys

PROGRESS = "work/progress.csv"
PHASE2 = "work/phase2.jsonl"
STOCKS = "stocks.json"
FIELDS = ["code", "phase", "result", "memo", "updatedAt"]
MARK_RE = re.compile(r"^【フェーズ3読み直し待ち：[^】]*】")
TODAY = __import__("datetime").date.today().isoformat()


def load_progress():
    raw = open(PROGRESS, encoding="utf-8", newline="").read()
    nl = "\r\n" if "\r\n" in raw else "\n"
    return list(csv.DictReader(io.StringIO(raw))), nl


def save_progress(rows, nl):
    out = io.StringIO()
    w = csv.DictWriter(out, fieldnames=FIELDS, lineterminator=nl)
    w.writeheader()
    w.writerows(rows)
    open(PROGRESS, "w", encoding="utf-8", newline="").write(out.getvalue())


def full_codes():
    return {s["code"] for s in json.load(open(STOCKS, encoding="utf-8"))["stocks"]}


def cmd_next(n, out_path):
    rows, _ = load_progress()
    prog = {r["code"]: r for r in rows}
    full = full_codes()
    recs = [json.loads(l) for l in open(PHASE2, encoding="utf-8")]
    cand = [r for r in recs if r["benefit"] == "あり" and r["code"] not in full
            and int(prog.get(r["code"], {}).get("phase") or 0) < 3
            and not MARK_RE.match(prog.get(r["code"], {}).get("memo") or "")]
    cand.sort(key=lambda r: -(r.get("individuals") or 0))
    names = {}
    for i in range(1, 10):
        for s in json.load(open(f"stocks/{i}.json", encoding="utf-8"))["stocks"]:
            names[s["code"]] = s["name"]
    out = []
    for r in cand[:n]:
        out.append({"code": r["code"], "name": names.get(r["code"]), "website": r.get("website"),
                    "individuals": r.get("individuals"),
                    "recordMonths_annualReport": r["recordMonths"], "recordDay_annualReport": r.get("recordDay"),
                    "splits_annualReport": [{k: x.get(k) for k in ("effectiveDate", "recordDate", "ratio")} for x in r["splits"] or []],
                    "dividend_lastFY_annualReport": {"fiscalYear": r["fiscalYear"], "annualPerShare": r["dividend"]["annualPerShare"],
                                                     "paymentMonths": r["dividend"]["paymentMonths"]}})
    json.dump(out, open(out_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    for o in out:
        print(o["code"], o["name"], o["individuals"])


def inl(v):
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{json.dumps(k, ensure_ascii=False)}: {inl(x)}" for k, x in v.items()) + " }" if v else "{}"
    if isinstance(v, list):
        return "[" + ", ".join(inl(x) for x in v) + "]"
    return json.dumps(v, ensure_ascii=False)


ORDER = ["code", "name", "recordMonths", "recordDay", "dividend", "benefits", "holdingRule", "splits", "caveats",
         "sourceUrl", "lastChecked", "verified", "coverage"]


def fmt(s):
    keys = [k for k in ORDER if k in s] + [k for k in s if k not in ORDER]
    lines = []
    for k in keys:
        v = s[k]
        if k == "benefits" and v:
            bl = []
            for b in v:
                inner = []
                for bk, bv in b.items():
                    if bk == "tiers":
                        inner.append('          "tiers": [\n' + ",\n".join("            " + inl(t) for t in bv) + "\n          ]")
                    else:
                        inner.append(f"          {json.dumps(bk)}: {inl(bv)}")
                bl.append("        {\n" + ",\n".join(inner) + "\n        }")
            lines.append('      "benefits": [\n' + ",\n".join(bl) + "\n      ]")
        else:
            lines.append(f"      {json.dumps(k)}: {inl(v)}")
    return "    {\n" + ",\n".join(lines) + "\n    }"


def check_stock(c, s):
    assert s["code"] == c and s.get("name"), c
    assert s["recordMonths"] and all(1 <= m <= 12 for m in s["recordMonths"]), c
    assert s.get("holdingRule", {}).get("type") in ("recordCount", "period", "none"), c
    for b in s.get("benefits", []):
        assert b["recordMonth"] in s["recordMonths"], (c, b["recordMonth"])
        assert b["tiers"], c
        for t in b["tiers"]:
            assert isinstance(t["minShares"], int) and t["minShares"] > 0 and t.get("content"), (c, t)
    for x in s.get("splits", []):
        __import__("datetime").date.fromisoformat(x["date"])
        assert x["ratio"] > 0, c
    assert str(s.get("sourceUrl", "")).startswith("http"), c


def cmd_merge(path):
    new = json.load(open(path, encoding="utf-8"))
    raw = open(STOCKS, encoding="utf-8", newline="").read()
    d = json.loads(raw)
    head, rest = raw.split('"stocks": [\n', 1)
    body, tail = rest.rsplit("\n  ]", 1)
    blocks = [b if b.endswith("}") else b + "\n    }" for b in body.split("\n    },\n")]
    m = {json.loads(b)["code"]: b for b in blocks}
    assert len(m) == len(d["stocks"])
    for c, s in new.items():
        s = dict(s, code=c, lastChecked=s.get("lastChecked") or TODAY, verified=False, coverage="full")
        check_stock(c, s)
        assert c not in m, f"{c} はもう stocks.json にある（上書きしない）"
        new[c] = s
        m[c] = fmt(s)
    out = head + '"stocks": [\n' + ",\n".join(m[c] for c in sorted(m)) + "\n  ]" + tail
    d2 = json.loads(out)
    old = {x["code"]: x for x in d["stocks"]}
    for x in d2["stocks"]:
        assert x == (old.get(x["code"]) or new[x["code"]])
    open(STOCKS, "w", encoding="utf-8", newline="").write(out)
    rows, nl = load_progress()
    for r in rows:
        if r["code"] in new:
            r["phase"], r["updatedAt"] = "3", TODAY
            r["memo"] = MARK_RE.sub("", r["memo"] or "")
    save_progress(rows, nl)
    print("入れた", sorted(new), "stocks.json", len(d2["stocks"]))


def cmd_skip(code, reason):
    rows, nl = load_progress()
    for r in rows:
        if r["code"] == code:
            r["memo"] = f"【フェーズ3読み直し待ち：{reason}】" + MARK_RE.sub("", r["memo"] or "")
            r["updatedAt"] = TODAY
            break
    else:
        sys.exit(f"{code} が progress.csv に無い")
    save_progress(rows, nl)


def cmd_status():
    rows, _ = load_progress()
    print("phase 3", sum(1 for r in rows if r["phase"] == "3"))
    for r in rows:
        m = MARK_RE.match(r["memo"] or "")
        if m:
            print(r["code"], m.group(0))


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["next"]:
        cmd_next(int(a[1]), a[2])
    elif a[:1] == ["merge"]:
        cmd_merge(a[1])
    elif a[:1] == ["skip"]:
        cmd_skip(a[1], a[2])
    elif a[:1] == ["status"]:
        cmd_status()
    else:
        sys.exit(__doc__)
