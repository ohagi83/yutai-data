"""EDINET API v2 で有価証券報告書を探して PDF を保存する。

API キーは環境変数 EDINET_API_KEY から読む（コードやリポジトリには書かない）。

使い方:
  python -I tools/edinet.py list  <証券コード4桁> <開始日 YYYY-MM-DD> <終了日 YYYY-MM-DD>
  python -I tools/edinet.py fetch <docID> <保存先フォルダ>
  python -I tools/edinet.py fetchzip <docID> <保存先フォルダ>   # 本文 HTML 入りの ZIP
  python -I tools/edinet.py index <開始日> <終了日> <保存先フォルダ>   # 全上場会社の有報・半期の目次（日ごと・再開可）

list は期間内の毎日の書類一覧を取り、その銘柄の有価証券報告書（docTypeCode 120）と
半期報告書（160）を表示する。アクセスの間は 6 秒以上空ける。
"""
import datetime as dt
import json
import os
import sys
import time
import urllib.parse
import urllib.request

BASE = "https://api.edinet-fsa.go.jp/api/v2"
WAIT_SECONDS = 6
DOC_TYPES = {"120": "有価証券報告書", "130": "訂正有価証券報告書", "160": "半期報告書"}
_last_access = 0.0


def api_key():
    key = os.environ.get("EDINET_API_KEY", "").strip()
    if not key:
        sys.exit("環境変数 EDINET_API_KEY が設定されていません")
    return key


def get(path, params):
    global _last_access
    wait = WAIT_SECONDS - (time.time() - _last_access)
    if wait > 0:
        time.sleep(wait)
    query = urllib.parse.urlencode({**params, "Subscription-Key": api_key()})
    req = urllib.request.Request(f"{BASE}/{path}?{query}", headers={"User-Agent": "yutai-data-research"})
    try:
        with urllib.request.urlopen(req, timeout=60) as res:
            return res.read(), res.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        # キーを含む URL は表示しない
        sys.exit(f"HTTP {e.code}: {path}（403・429 なら取り直さずに止める）")
    finally:
        _last_access = time.time()


def list_docs(code4, start, end):
    sec = code4 + "0"
    day = dt.date.fromisoformat(start)
    last = dt.date.fromisoformat(end)
    while day <= last:
        body, _ = get("documents.json", {"date": day.isoformat(), "type": 2})
        data = json.loads(body)
        for r in data.get("results") or []:
            if r.get("secCode") == sec and r.get("docTypeCode") in DOC_TYPES:
                print(day, r["docID"], DOC_TYPES[r["docTypeCode"]], r.get("periodStart"), r.get("periodEnd"), r.get("docDescription"))
        day += dt.timedelta(days=1)


def fetch(doc_id, outdir):
    os.makedirs(outdir, exist_ok=True)
    body, ctype = get(f"documents/{doc_id}", {"type": 2})
    if not body.startswith(b"%PDF"):
        sys.exit(f"PDF ではない応答でした（{ctype}）")
    path = os.path.join(outdir, f"{doc_id}.pdf")
    with open(path, "wb") as f:
        f.write(body)
    print("saved", path)


def fetch_zip(doc_id, outdir):
    """XBRL の ZIP（本文の HTML を含む）を保存する。PDF の文字が読めないとき用。"""
    os.makedirs(outdir, exist_ok=True)
    body, ctype = get(f"documents/{doc_id}", {"type": 1})
    if not body.startswith(b"PK"):
        sys.exit(f"ZIP ではない応答でした（{ctype}）")
    path = os.path.join(outdir, f"{doc_id}.zip")
    with open(path, "wb") as f:
        f.write(body)
    print("saved", path)


INDEX_FIELDS = ("docID", "secCode", "edinetCode", "filerName", "docTypeCode", "periodStart", "periodEnd",
                "submitDateTime", "docDescription", "parentDocID", "withdrawalStatus", "xbrlFlag")


def build_index(start, end, outdir):
    """期間内の毎日の書類一覧から、上場会社（secCode あり）の有報・訂正有報・半期報告書だけを
    outdir/YYYY-MM-DD.json に保存する。保存済みの日は取り直さない（途中から再開できる）。"""
    os.makedirs(outdir, exist_ok=True)
    day = dt.date.fromisoformat(start)
    last = dt.date.fromisoformat(end)
    while day <= last:
        path = os.path.join(outdir, f"{day.isoformat()}.json")
        if not os.path.exists(path):
            body, _ = get("documents.json", {"date": day.isoformat(), "type": 2})
            data = json.loads(body)
            status = str((data.get("metadata") or {}).get("status", data.get("statusCode", "")))
            if status != "200":
                sys.exit(f"{day}: API の応答が 200 ではありません（{status}）。止めます")
            docs = [{k: r.get(k) for k in INDEX_FIELDS} for r in data.get("results") or []
                    if r.get("secCode") and r.get("docTypeCode") in DOC_TYPES]
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(docs, f, ensure_ascii=False)
            os.replace(tmp, path)
            print(day, len(docs), flush=True)
        day += dt.timedelta(days=1)


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "index":
        build_index(sys.argv[2], sys.argv[3], sys.argv[4])
    elif len(sys.argv) == 5 and sys.argv[1] == "list":
        list_docs(sys.argv[2], sys.argv[3], sys.argv[4])
    elif len(sys.argv) == 4 and sys.argv[1] == "fetch":
        fetch(sys.argv[2], sys.argv[3])
    elif len(sys.argv) == 4 and sys.argv[1] == "fetchzip":
        fetch_zip(sys.argv[2], sys.argv[3])
    else:
        sys.exit(__doc__)
