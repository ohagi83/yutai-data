"""フェーズ2：EDINET の有価証券報告書（と、その後の半期報告書）から基本情報を読む。

使い方（作業フォルダは C:\\projects\\yutai-data）:
  python -I tools/phase2.py docs              # 目次（work/edinet_days）から銘柄ごとの書類を選ぶ → work/phase2_docs.json
  python -I tools/phase2.py run <件数>         # phase が 2 未満の銘柄を先頭から <件数> 社処理する（1バッチ = 50）
  python -I tools/phase2.py reparse <code>... # 保存済みの抜き出し（work/phase2_raw）から読み直す（取り直さない）

読み方は2通りで、食い違いを check-list に出す。
  A: XBRL インスタンス（.xbrl）のタグの値と、テキストブロック内の表を行・列で読む
  B: 本文 HTML（honbun*.htm）を平文にして、見出しと文の並びから読む
採用する値は A。A と B が食い違った項目は mismatches に入れる。
ZIP は保存せず、メモリ上で読んだあと捨てる。再読用に必要な部分だけ work/phase2_raw/<code>.json.gz に残す。
"""
import csv
import datetime as dt
import gzip
import html
import io
import json
import os
import re
import sys
import unicodedata
import zipfile
from html.parser import HTMLParser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import edinet  # noqa: E402

DAYS_DIR = "work/edinet_days"
DOCS = "work/phase2_docs.json"
RAW_DIR = "work/phase2_raw"
RESULTS = "work/phase2.jsonl"
PROGRESS = "work/progress.csv"
CHECKLIST = "work/check-list.md"
HOLIDAYS = "holidays.json"
TODAY = dt.date.today()
WINDOW_START = TODAY.replace(year=TODAY.year - 5)
VIEW_URL = "https://disclosure2.edinet-fsa.go.jp/WZEK0040.aspx?{}"

A_TEXTBLOCKS = [
    "OverviewOfOperationalProceduresForSharesTextBlock",
    "CompanyHistoryTextBlock",
    "DividendPolicyTextBlock",
    "NotesRegardingDividendTextBlock",
    "ChangesInNumberOfIssuedSharesStatedCapitalEtcTextBlock",
    "NotesSignificantEventsAfterReportingPeriodConsolidatedFinancialStatementsTextBlock",
    "NotesSignificantEventsAfterReportingPeriodFinancialStatementsTextBlock",
    "NotesSignificantEventsAfterReportingPeriodSemiAnnualConsolidatedFinancialStatementsTextBlock",
    "NotesSignificantEventsAfterReportingPeriodSemiAnnualFinancialStatementsTextBlock",
]
A_FACTS = ["DividendPerShareDividendsOfSurplus", "DateOfResolutionDividendsOfSurplus",
           "NumberOfShareholdersIndividualsAndOthers", "NumberOfShareholdersTotal"]


# ---------- 共通 ----------

def norm(s):
    s = unicodedata.normalize("NFKC", s or "")
    return re.sub(r"\s+", " ", s).strip()


ERA_START = {"明治": 1867, "大正": 1911, "昭和": 1925, "平成": 1988, "令和": 2018}
DATE_RE = re.compile(r"(\d{4}|(?:明治|大正|昭和|平成|令和)\s*(?:\d{1,2}|元))\s*年\s*(\d{1,2})月\s*(\d{1,2})日")


def year_of(y):
    m = re.match(r"(明治|大正|昭和|平成|令和)\s*(\d{1,2}|元)", y)
    if m:
        return ERA_START[m.group(1)] + (1 if m.group(2) == "元" else int(m.group(2)))
    return int(y)


def first_date(s):
    ds = dates_in(s)
    return ds[0] if ds else None


def dates_in(s):
    out = []
    for y, m, d in DATE_RE.findall(norm(s)):
        try:
            out.append(dt.date(year_of(y), int(m), int(d)))
        except ValueError:
            pass
    return out


def to_num(s):
    s = norm(s).replace(",", "").replace("△", "-").replace("▲", "-")
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return float(m.group()) if m else None


class Rows(HTMLParser):
    """HTML の表を行×セル（文字列）にする。"""

    def __init__(self):
        super().__init__()
        self.rows, self.row, self.cell, self.in_cell, self.depth = [], None, [], False, 0
        self.table_no, self.table_ids = 0, []

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.depth += 1
            if self.depth == 1:
                self.table_no += 1
            if self.depth > 1 and self.in_cell:
                self.cell.append(" ")
        elif self.depth > 1:  # 入れ子の表は外側のセルの文字として読む
            if tag in ("td", "th", "tr", "br") and self.in_cell:
                self.cell.append(" | " if tag in ("td", "th") else " ")
        elif tag == "tr":
            self.row = []
        elif tag in ("td", "th"):
            self.in_cell, self.cell = True, []
        elif tag == "br" and self.in_cell:
            self.cell.append(" ")

    def handle_endtag(self, tag):
        if tag == "table":
            self.depth = max(0, self.depth - 1)
        elif self.depth > 1:
            return
        elif tag in ("td", "th") and self.row is not None:
            self.row.append(norm("".join(self.cell)))
            self.in_cell = False
        elif tag == "tr" and self.row is not None:
            if any(self.row):
                self.rows.append(self.row)
                self.table_ids.append(self.table_no)
            self.row = None

    def handle_data(self, data):
        if self.in_cell:
            self.cell.append(data)


def table_rows(h, with_ids=False):
    p = Rows()
    p.feed(h or "")
    return (p.rows, p.table_ids) if with_ids else p.rows


def html_text(h):
    t = re.sub(r"(?is)<(script|style).*?</\1>", "", h or "")
    t = re.sub(r"(?i)</(p|tr|div|h\d|li)>|<br\s*/?>", "\n", t)
    t = re.sub(r"(?i)</t[dh]>", " | ", t)
    t = re.sub(r"<[^>]+>", "", t)
    t = unicodedata.normalize("NFKC", html.unescape(t))
    t = re.sub(r"[ \t]+", " ", t)
    return re.sub(r"\n\s*\n+", "\n", t)


def load_holidays():
    try:
        data = json.load(open(HOLIDAYS, encoding="utf-8"))
    except FileNotFoundError:
        return set()
    items = data.get("holidays", data) if isinstance(data, dict) else data
    out = set()
    for h in items:
        d = h.get("date") if isinstance(h, dict) else h
        if isinstance(d, str):
            out.add(d)
    return out


HOLIDAY_SET = None


def is_business_day(d):
    global HOLIDAY_SET
    if HOLIDAY_SET is None:
        HOLIDAY_SET = load_holidays()
    if d.weekday() >= 5 or d.isoformat() in HOLIDAY_SET:
        return False
    if (d.month, d.day) in ((12, 31), (1, 1), (1, 2), (1, 3)):
        return False
    return True


def ex_date(record_date):
    """CLAUDE.md のルール：基準日が休みなら前の営業日を基準日とみなし、そこから
    2019-07-16 以降は1営業日前、それより前は2営業日前。"""
    d = record_date
    while not is_business_day(d):
        d -= dt.timedelta(days=1)
    n = 1 if record_date >= dt.date(2019, 7, 16) else 2
    while n:
        d -= dt.timedelta(days=1)
        if is_business_day(d):
            n -= 1
    return d


NEG_RE = re.compile(r"^(該当(?:する)?事項は?(あり|有り|ござい)ません|該当(?:する)?事項は?ない|該当(?:は)?(あり|有り|ござい)ません|当該事項は?(あり|有り)ません|[-―－—─━]{2,}|該当事項なし|該当なし|なし|無し|ありません|特になし|特にありません|-|―|－|—)[。.]?$")
BENEFIT_WORDS = re.compile(r"^あり$|^有り$|優待|取扱商品|図書カード|特産品|自社製品|製品[^|]{0,10}セット|ギフト券|見学会|招待|傷害保険|カレンダー|自社商品|円相当|銘柄米|キャッシュバック|乗車証|乗車券|株主様?限定|ベネフィット・ステーション|\d+株以上\s*[^|]{1,20}?\d+\s*(?:点|個|枚|冊|袋|箱|kg)|利用可能|お食事券|食事券|商品[^|]{0,20}(?:お送り|送付)|株主(?:様|さま)?(?:に対し|を対象に)[^|]{0,200}(?:付与|お送り|送付|提供)|無料|贈呈|進呈|割引|優遇|ポイント|クオカード|QUOカード|商品券|カタログ|食事券|株主様ご優待|お米")


def benefit_from_note(cell, full):
    """特典の欄が「(注)2」だけのとき、株式事務の概要の注記 2 の文を返す。"""
    m = re.fullmatch(r"\s*(?:\(注\)\s*(\d+)|\(注\s*(\d+)\s*\)|注\s*(\d+))\s*", norm(cell or ""))
    if not m:
        return cell
    n = int(m.group(1) or m.group(2) or m.group(3))
    lab = max(full.find("株主に対する特典"), full.find("株式に対する特典"))
    if lab < 0:
        lab = full.find("株主優待制度")  # 欄の名前が「株主優待制度」のとき
    k = full.find("(注)", lab + 8)
    if k < 0:
        return cell
    s = full[k:]
    a = re.search(r"(?:\(注\)\s*|\s)%d\s*[.．]|\(注\s*%d\s*\)|\s%d\s+(?=株主|当社|優待|\d{1,2}月)" % (n, n, n), s)
    if not a:
        return cell
    b = re.search(r"\s%d\s*[.．]|\(注\s*%d\s*\)|\s%d\s+(?=当会社|当社|株主|単元|特別口座)" % (n + 1, n + 1, n + 1), s[a.end():])
    return s[a.end():a.end() + (b.start() if b else 800)]


# 「当事業年度末日後に到来した基準日に基づく当事業年度の期末配当」（期末の配当の基準日を事業年度末の後に移した会社）
AFTER_FY_RE = re.compile(r"当事業年度末日?後に到来した基準日に基づく当事業年度の期末配当")


# 「株主優待 今期は行いません。」「当面の間、休止いたします」
SUSPEND_RE = re.compile(r"(?:今期|当期|本年度?|今年度|当面(?:の間)?)[はもの、,]?[^。|]{0,15}(?:行いません|行わない|実施しません|実施しない|見送|休止|停止)|(?:休止|見送り?|停止)(?:します|いたします|しております|いたしております|とさせて|となります)")


def classify_benefit(text):
    t = re.sub(r"^[\s|]+", "", norm(text))
    if not t:
        return "判断できない", "特典の欄が読めない"
    first = re.split(r"\(注\)|（注）", t.split("|")[0])[0].strip()
    if NEG_RE.match(t) or NEG_RE.match(first):
        return "なし", ""
    if re.search(r"廃止", t):
        # 注記の1つ（「(注)2.2026年4月1日以降、廃止します。」）が一部の制度の廃止で、その後ろに別の制度が書かれているもの
        ab = list(re.finditer(r"\(注\)\s*\d+\s*[.．][^(|。]{0,40}廃止(?:します|いたします|しました|いたしました)?。?", t))
        if len(ab) == 1 and len(re.findall(r"廃止", t)) == 1:
            rest = re.split(r"\(注\)\s*\d+\s*[.．]", t[ab[0].end():])[0]
            if BENEFIT_WORDS.search(rest) and re.search(r"株主に対して", rest):
                return "あり", ""
        # 廃止の文がどれも「…」で名前を挙げた一部の品だけの廃止で、制度は「実施しております」と書かれているもの
        sents = [x for x in re.split(r"[。]", t) if "廃止" in x]
        if sents and all(re.search(r"「[^」]{2,40}」\s*(?:は|を|に)", x) and not re.search(r"(?:株主)?優待制度(?:そのもの|全体)?(?:は|を)[^「]{0,10}廃止", x) for x in sents) \
                and re.search(r"株主優待(?:制度)?を(?:実施|発行|贈呈|導入)して(?:おり|い)", t) and BENEFIT_WORDS.search(t):
            return "あり", ""
        return "判断できない", "廃止の記載がある"
    if SUSPEND_RE.search(t):
        return "判断できない", "休止・見送りの記載がある"
    if BENEFIT_WORDS.search(t):
        return "あり", ""
    return "判断できない", "特典の欄の書き方から判断できない"


# 「剰余金の配当基準日」「剰余金配当の基準日」「配当の基準日」
RD_LABEL_RE = re.compile(r"(?:剰余金の?)?配当(?:金)?の?基準日")


def record_dates(text, fy_end=None):
    t = norm(text)
    out = []
    if fy_end and re.search(r"(?:毎|各)?事業年度(?:の)?末日|(?<!中間)期末日", t):  # 「毎事業年度末日、毎年2月末日」
        m = int(fy_end[5:7])
        out.append((m, 28 if m == 2 else (30 if m in (4, 6, 9, 11) else 31)))
    for m, d in re.findall(r"(\d{1,2})\s*月\s*(\d{1,2})\s*日", t):
        out.append((int(m), int(d)))
    for m in re.findall(r"(\d{1,2})月末日?(?![\d])", t):  # 「2月末日」「9月末」
        mm = int(m)
        out.append((mm, 28 if mm == 2 else (30 if mm in (4, 6, 9, 11) else 31)))
    return sorted(set(out))


def months_and_day(pairs):
    months = sorted({m for m, _ in pairs})
    last = {m: (dt.date(2024 if m != 2 else 2023, m % 12 + 1, 1) - dt.timedelta(days=1)).day if m != 12 else 31 for m in months}
    days = {d for m, d in pairs if d != last[m]}
    if not days:
        return months, None
    if len(days) == 1:
        return months, days.pop()
    return months, "複数"


def rat(x):
    """比率の丸め：ふつうは小数6桁。大きな併合（3,204,500株を1株）は有効数字6桁。"""
    return round(x, 6) if x >= 0.001 else float(f"{x:.6g}")


SPLIT_TEXT_RE = [
    re.compile(r"((?<![\d,])\d{1,3}(?:,\d{3})+|(?<![\d,])\d+)株につき[、,]?\s*(?:当社)?(?:普通株式)?\s*((?<![\d,])\d{1,3}(?:,\d{3})+|(?<![\d,])\d+)株"),
    re.compile(r"((?<![\d,])\d{1,3}(?:,\d{3})+|(?<![\d,])\d+)株を[、,]?\s*((?<![\d,])\d{1,3}(?:,\d{3})+|(?<![\d,])\d+)株に(?:株式)?(?:分割|併合)"),
    re.compile(r"((?<![\d,])\d{1,3}(?:,\d{3})+|(?<![\d,])\d+)株を[、,]?\s*((?<![\d,])\d{1,3}(?:,\d{3})+|(?<![\d,])\d+)株と?する(?:株式の?)?(?:分割|併合)"),
    re.compile(r"((?<![\d,])\d{1,3}(?:,\d{3})+|(?<![\d,])\d+)株を[、,]?\s*((?<![\d,])\d{1,3}(?:,\d{3})+|(?<![\d,])\d+)株にする(?:株式)?(?:分割|併合)"),
    re.compile(r"((?<![\d,])\d{1,3}(?:,\d{3})+|(?<![\d,])\d+)株を[、,]?\s*((?<![\d,])\d{1,3}(?:,\d{3})+|(?<![\d,])\d+)株の割合(?:をもって|で|にて)?[^。]{0,10}(?:分割|併合)"),
    re.compile(r"(?:分割|併合)\s*\(\s*((?<![\d,])\d{1,3}(?:,\d{3})+|(?<![\d,])\d+)株を\s*((?<![\d,])\d{1,3}(?:,\d{3})+|(?<![\d,])\d+)株\s*\)"),
    re.compile(r"(?:分割|併合)\s*\(\s*([\d,]+)\s*[:：対]\s*([\d,]+)\s*\)"),
    re.compile(r"\(\s*([\d,]+)\s*[:：対]\s*([\d,]+)\s*\)\s*の?(?:株式)?(?:分割|併合)"),
]
D = r"((?:\d{4}|(?:明治|大正|昭和|平成|令和)\s*(?:\d{1,2}|元))\s*年\s*\d{1,2}月\s*\d{1,2}日)(?:\s*\([^)]*\))?"


def fill_same_year(t):
    """「同年10月1日」の「同年」を、その前に出てきた年に置き換える。"""
    out, last = [], None
    pos = 0
    for m in re.finditer(r"(\d{4})年|同年(?=\s*\d{1,2}月)", t):
        if m.group(1):
            last = m.group(1)
        elif last:
            out.append(t[pos:m.start()] + last + "年")
            pos = m.end()
    out.append(t[pos:])
    return "".join(out)


def split_events_from_text(t):
    """文から分割・併合（効力発生日・比率・基準日）を拾う。分割・併合の語の前後の範囲から探す。"""
    t = fill_same_year(norm(t))
    out = []
    for m in re.finditer(r"株\s?式\s?(?:の\s?)?分\s?割|株\s?式\s?(?:の\s?)?併\s?合", t):
        lo = max(t.rfind("。", 0, m.start()) + 1, m.start() - 200, 0)
        prefix = t[lo:m.start()]
        # 他社（取引先・保有株式・提携先など）の分割の説明は除く
        if re.search(r"([^\s、。|()0-9]{2,30})(?:の普通)?株式(?:にかかる|に係る|に関する)\s*$", prefix) and not re.search(r"当社(?:の普通)?株式(?:にかかる|に係る|に関する)\s*$", prefix):
            continue
        # 「豊田自動織機株式について、74,100,604株を1株に併合する」：他社の株式の併合
        oth = re.search(r"([^\s、。|()0-9]{2,30}?)(?:の普通)?株式(?:について|にかかる|に係る)[、,]?[^。]{0,60}$", prefix)
        if oth and not re.search(r"当社|当行|普通|自己|発行済|優先|種類|[A-Z]種", oth.group(1)):
            continue
        if "当社" not in prefix:
            subj = re.search(r"([^\s、。|()]{2,30})は[、,]", prefix)
            if re.search(r"株式会社|\(以下|同社|当該会社", prefix) or (subj and subj.group(1) not in ("当社", "当社グループ")):
                continue
        # 子会社など他社の分割の説明（「同社普通株式の投資単位を…」）：分割の語の前後に「同社」があり「当社」が無い
        near = t[max(0, m.start() - 300):m.end() + 200]
        if re.search(r"同社(?:普通)?株式|同社は", near) and not re.search(r"当社(?:普通)?株式|当社は", near):
            continue
        ctx = re.sub(r"(?<=[^\x00-\x7f]) (?=[^\x00-\x7f])|(?<=\d) (?=株に?つき)", "", t[lo:m.end() + 1500])
        # 推移の表の注記の中なら、次の注記（「 12.」「(注)12」）の手前まで
        nx = re.search(r"\s1?\d\s*[.．](?:(?![\d])\S|(?=\d{4}年))|\(注\s*\d+\s*\)", ctx[m.end() - lo:])
        if nx and re.search(r"株式分割\s*\(|株式併合\s*\(|によるもの", ctx[m.end() - lo:m.end() - lo + nx.start()]):
            ctx = ctx[:m.end() - lo + nx.start()]
        k = ctx.find("(注)", m.end() - lo)  # 後ろの「(注)」は別の話（過去の分割の説明など）
        if k >= 0:
            ctx = ctx[:k]
        ratio = None
        for rx in SPLIT_TEXT_RE:
            r = rx.search(ctx)
            if r:
                a, b = int(r.group(1).replace(",", "")), int(r.group(2).replace(",", ""))
                if a and b and a != b:
                    ratio = rat(b / a)
                    break
        if ratio is None:
            continue
        eff = None
        # 分割の文の前に「(注)」があれば、その手前（配当の表など別の表）の「効力発生日」は見ない
        k0 = ctx.rfind("(注)", 0, m.start() - lo)
        k0 = k0 if k0 >= 0 else 0
        e = re.compile(r"(?<!支払請求権の)効力発生日\s*[:：|]?\s*" + D + r"(?!\s*\|?\s*(?:定時|臨時)?(?:株主総会|取締役会))").search(ctx, k0) or re.compile(D + r"\s*を効力発生日").search(ctx, k0)
        end = ctx.find("。", m.end() - lo)
        if e and end >= 0 and e.start() > end:  # 分割の文より後ろ（別の注記の「…を効力発生日として資本金…」など）
            e0 = e
            # まず分割の文の中の効力発生日
            e = re.compile(r"(?<!支払請求権の)効力発生日\s*[:：|]?\s*" + D + r"(?!\s*\|?\s*(?:定時|臨時)?(?:株主総会|取締役会))").search(ctx, k0, end) \
                or re.compile(D + r"\s*を効力発生日").search(ctx, k0, end)
        else:
            e0 = None
        if not e:
            for c in re.finditer(D + r"\s*(?:付(?:け)?(?:で|にて|をもって)|をもって)", ctx[:end if end >= 0 else len(ctx)]):
                if not re.match(r"\s*(?:の|開催の)?\s*(?:取締役会|株主総会|決議)|\s*(?:当社株式は)?\s*(?:\S{0,30}市場(?:において|で)?)?\s*上場廃止|\s*整理銘柄", ctx[c.end():c.end() + 40]):
                    e = c
                    break
        if not e:
            e = e0  # 文の中に「…付で」が無ければ、前のとおり後ろの効力発生日を使う
        extra = None
        if e:
            eff = dates_in(e.group(1))[0]
            # 「2025年8月2日及び2025年9月1日付で…それぞれ1株につき10株（合計1株につき100株）」：2回の分割
            p1 = re.search(D + r"\s*(?:及び|および|・)\s*$", ctx[:e.start(1)])
            if p1 and re.search(r"それぞれ|合計", ctx):
                extra = dates_in(p1.group(1))[0]
        rec = None
        r2 = re.search(D + r"\s*(?:\(?最終\)?)?を基準日", ctx) or re.search(r"(?<!公告日)(?<!\()基準日\s*[:：|]?\s*" + D, ctx) or \
            re.search(r"\)基準日\s*[:：|]?\s*" + D, ctx) or re.search(D + r"\s*(?:の)?最終の株主名簿", ctx)
        if r2:
            rec = dates_in(r2.group(1))[0]
        if eff is None and rec is None:
            continue
        if extra and extra < eff:
            out.append({"effectiveDate": extra.isoformat(), "recordDate": None, "ratio": ratio})
            rec = None  # 基準日がどちらの分割のものか分からない
        out.append({"effectiveDate": eff.isoformat() if eff else None,
                    "recordDate": rec.isoformat() if rec else None, "ratio": ratio})
    return out


ROW_RE = re.compile(D + r"\s*(?:株式(?:分割|併合)\s*)?(?:\(注|※|注(?=\s*\d))\s*([\d,、・]*)\s*\)?\s*([\d,、・]*)")  # 「(注)2」「(注2)」「※2」
NOTE_NUM_RE = re.compile(r"(?:^|\s|\(注\)\s*)(\d{1,2})(?:\s*[.．]?\s*(?=[^\d\s,.年月日株円%])|\s*[.．]\s*(?=\d{4}年))")  # 「8.2025年12月1日を…」も


RANGE_RE = re.compile(D + r"\s*[~〜～]\s*" + D)


def resolve_range(start, end, ratio, texts):
    """推移の表の期間の行（「4月1日〜3月31日」）の分割・併合：書類の文から、同じ比率で期間内の日付を探す。"""
    found = set()
    for tx in texts:
        for e in split_events_from_text(tx or ""):
            d = e["effectiveDate"]
            if d and abs(e["ratio"] - ratio) < 1e-6 and start.isoformat() <= d <= end.isoformat():
                found.add((d, e["recordDate"]))
    days = {d for d, _ in found}
    if len(days) == 1:
        d = days.pop()
        rec = next((r for dd, r in found if dd == d and r), None)
        return {"effectiveDate": d, "recordDate": rec, "ratio": ratio}
    return {"effectiveDate": None, "recordDate": None, "ratio": ratio,
            "unresolved": f"{start.isoformat()}〜{end.isoformat()}"}


def unpack_rows(rows):
    """推移の表で、1つのセルに何行分も詰めたもの（「2021年3月31日 2022年2月7日 … (注)」「△2,406,332 … 36,000,000」）を行に分ける。"""
    out = []
    for r in rows:
        if r and len(r) >= 4 and dates_in(r[0]) and not norm(r[1]).strip() and to_num(r[2]) is not None:
            r = [r[0]] + list(r[2:])  # 日付の後ろに空のセルがある表（数が1つ右にずれている）
        ds = list(re.finditer(D, norm(r[0]))) if r else []
        if len(ds) >= 2 and len(r) >= 3:
            inc = re.findall(r"[△-]?[\d,]+", norm(r[1]))
            bal = re.findall(r"[\d,]+", norm(r[2]))
            if len(inc) == len(ds) == len(bal):
                tail = norm(r[0])[ds[-1].end():]
                for i, d in enumerate(ds):
                    out.append([d.group(0) + (tail if i == len(ds) - 1 else ""), inc[i], bal[i]] + list(r[3:]))
                continue
        out.append(r)
    # 日付の行に数が無く、次の行（日付なし）に数だけがある表：2つの行を1つにする
    merged = []
    i = 0
    while i < len(out):
        r = out[i]
        nx = out[i + 1] if i + 1 < len(out) else None
        if r and nx and dates_in(r[0]) and all(to_num(c) is None for c in r[1:]) \
                and not dates_in(nx[0]) and to_num(nx[0]) is not None:
            merged.append([r[0]] + list(nx))
            i += 2
            continue
        merged.append(r)
        i += 1
    return merged


def split_events_from_rows(sec, texts=()):
    """推移の表の文：行の「(注)n」と注記 n の文を結び、注記に分割・併合と比率があれば行の日付を効力発生日にする。"""
    rows = list(ROW_RE.finditer(sec))
    if not rows:
        dated = [m for m in re.finditer(r"(?<![~〜～]\s)" + D + r"\s*\|", sec) if not re.search(r"[~〜～]\s*$", sec[max(0, m.start() - 3):m.start()])]
        k = sec.find("(注)")
        if len(dated) == 1 and k >= 0 and re.search(r"分割|併合", sec[k:]):
            note = sec[k:]
            own = [e for e in split_events_from_text(note) if e["effectiveDate"]]
            if own:  # 注記に日付があればそれを使う（期末の行の日付ではない）
                return own
            for rx in SPLIT_TEXT_RE:
                mm = rx.search(note)
                if mm:
                    a, b = int(mm.group(1).replace(",", "")), int(mm.group(2).replace(",", ""))
                    if a and b and a != b:
                        # 注記の「2026年10月1日付で…1株を5株に分割」の日付（「株式分割」の語が無く文からは拾えないもの）
                        fu = {dates_in(q.group(1))[0] for q in re.finditer(D + r"\s*付(?:け)?(?:で|にて|をもって)", note[:mm.end()])}
                        day = fu.pop() if len(fu) == 1 else dates_in(dated[0].group(1))[0]
                        return [{"effectiveDate": day.isoformat(), "recordDate": None, "ratio": rat(b / a)}]
        return []
    tail = sec[rows[-1].end():]
    k = tail.find("(注)")
    notes_text = tail[k:] if k >= 0 else tail
    refs = sorted({int(n) for r in rows for n in re.findall(r"\d+", (r.group(2) or "") + (r.group(3) or "") or "0")})
    notes = {}
    starts = []
    for n in refs:
        mm = re.search(r"(?:\(注\)\s*|\s|^)%d\s*[.．)）]\s*" % n, notes_text) or \
            re.search(r"\(注\s*%d\s*\)\s*(?!\|)" % n, notes_text) or \
            re.search(r"(?:\(注\)\s*|\s|^)%d\s+(?=\d{4}年|普通株式|当社|株式|有償|自己|新株|ストック|発行済|譲渡|資本|第三者|無償|合併|会社)" % n, notes_text) or \
            re.search(r"\(注\)\s*%d\s+" % n, notes_text) or \
            re.search(r"※\s*%d(?!\d)\s*" % n, notes_text)
        if mm:
            starts.append((mm.start(), mm.end(), n))
    starts.sort()
    for i, (s, e, n) in enumerate(starts):
        body = notes_text[e:starts[i + 1][0] if i + 1 < len(starts) else len(notes_text)]
        nx = re.search(r"\s%d\s*[.．](?:(?!\d)|(?=\d{4}年))|\(注\)\s*%d\s|\(注\s*%d\s*\)|。\s*%d\s+(?=当社|\d{4}年|普通株式|株式)" % (n + 1, n + 1, n + 1, n + 1), body)  # 行から参照されていない次の注記の手前まで
        notes[n] = body[:nx.start()] if nx else body
    if len(refs) == 1 and refs[0] not in notes:
        notes[refs[0]] = notes_text
    out = []
    for r in rows:
        day = dates_in(r.group(1))[0]
        rg = RANGE_RE.search(sec[max(0, r.start() - 40):r.end()])
        start = dates_in(rg.group(1))[0] if rg and dates_in(rg.group(2))[0] == day else None
        for n in re.findall(r"\d+", (r.group(2) or "") + (r.group(3) or "") or "0"):
            note = notes.get(int(n), "")
            if not re.search(r"分割|併合", note):
                continue
            own = [e for e in split_events_from_text(note) if e["effectiveDate"]]
            if own:
                out += own
                continue
            if not any(rx.search(note) for rx in SPLIT_TEXT_RE) and not start:
                # 注記に比率が無い（「株式分割により…増加」）：行の増減数と残高から比率を出す
                c = re.match(r"\s*\|\s*(?:普通株式\s*)?([\d,]+)\s*\|\s*(?:普通株式\s*)?([\d,]+)\s*\|", sec[r.end():])
                if c:
                    inc, bal = to_num(c.group(1)), to_num(c.group(2))
                    if inc and bal and bal - inc > 0 and bal / (bal - inc) >= 1.5 and abs(bal / (bal - inc) - round(bal / (bal - inc))) < 0.01:
                        out.append({"effectiveDate": day.isoformat(), "recordDate": None, "ratio": float(round(bal / (bal - inc)))})
                continue
            for rx in SPLIT_TEXT_RE:
                mm = rx.search(note)
                if mm:
                    a, b = int(mm.group(1).replace(",", "")), int(mm.group(2).replace(",", ""))
                    if a and b and a != b:
                        if start:
                            out.append(resolve_range(start, day, rat(b / a), texts))
                        else:
                            out.append({"effectiveDate": day.isoformat(), "recordDate": None, "ratio": rat(b / a)})
                    break
    return out


ERA = {"明治": 1867, "大正": 1911, "昭和": 1925, "平成": 1988, "令和": 2018}
YM_RE = re.compile(r"(?:(\d{4})|(明治|大正|昭和|平成|令和)\s*(\d{1,2}|元))\s*年\s*(\d{1,2})\s*月(?:\s*(\d{1,2})\s*日)?")
EXCHANGE_RE = re.compile(r"証券取引所|取引所|東証|名証|札証|福証|JASDAQ|ジャスダック|マザーズ|グロース|スタンダード|プライム|市場第|店頭")


def parse_ym(s):
    m = YM_RE.search(norm(s))
    if not m:
        return None
    if m.group(1):
        y = int(m.group(1))
    else:
        y = ERA[m.group(2)] + (1 if m.group(3) == "元" else int(m.group(3)))
    mo, d = int(m.group(4)), m.group(5)
    try:
        return (dt.date(y, mo, int(d)) if d else dt.date(y, mo, 1)), bool(d)
    except ValueError:
        return None


def listing_date(ann):
    """沿革の表から、最初に株式を上場した年月（日）を取る。上場廃止・子会社の上場は除く。"""
    best = None
    lists, delists = [], []
    for b in ann["blocks"].get("CompanyHistoryTextBlock", []):
        lines = [" ".join(r) for r in table_rows(b["html"])] or html_text(b["html"]).split("\n")
        for line in lines:
            line = norm(line)
            # 上場廃止（非公開化など。取引所の統合・市場の変更・持株会社への移行は除く）
            # 他社（「(株)東横百貨店は…上場廃止」）の行は除く。名前を挙げていても「当社」があれば当社のこと
            other = re.search(r"\(株\)|株式会社|Co\.|Ltd|Inc\.", line) and "当社" not in line
            if re.search(r"上場廃止|上場を廃止", line) and not other and not re.search(r"統合|合併|市場(?:区分)?(?:の)?(?:変更|見直し)|移行|指定|株式移転|株式交換|子会社|持株会社|名古屋|大阪|福岡|札幌|GTSM|KOSDAQ|NASDAQ|NYSE|ニューヨーク", line):
                pd = parse_ym(line)
                if pd:
                    delists.append(pd[0])
            if "上場" not in line or re.search(r"上場廃止|廃止|上場準備", line) or not EXCHANGE_RE.search(line):
                continue
            # 子会社の上場の行は除く（「子会社」が上場より前に出てくる行）
            if re.search(r"子会社[^。]*上場", line):
                continue
            pd = parse_ym(line)
            if pd:
                lists.append((pd[0], pd[1], line[:120]))
            if pd and (best is None or pd[0] < best[0]):
                best = (pd[0], pd[1], line[:120])
    if not best:
        return None, None
    # 上場廃止の後に再上場した会社は、再上場の日を上場日にする（非上場の間の分割・併合は入れない）。
    # 分割を確かめる5年に関わる、6年以内の再上場だけを見る（古い沿革の上場廃止は書き方がまちまちで読み違えやすい）
    if delists and max(delists) > best[0]:
        later = [x for x in lists if (x[0] - max(delists)).days > 180 and (TODAY - x[0]).days <= 6 * 366
                 and not re.search(r"移行|指定替|市場区分|見直し|変更", x[2])
                 and not (re.search(r"\(株\)|株式会社|Co\.|Ltd|Inc\.", x[2]) and "当社" not in x[2])]
        if later:
            best = min(later)
    d, has_day, ev = best
    return (d.isoformat() if has_day else d.strftime("%Y-%m")), ev


def drop_before_listing(splits, listing):
    """上場日より前に効力が発生した分割・併合を除く。上場が年月だけなら、その月より前を除き、同じ月は残して印を付ける。"""
    if not listing:
        return splits, []
    kept, dropped = [], []
    for s in splits:
        eff = s.get("effectiveDate") or s.get("recordDate")
        if len(listing) == 10:
            before = eff < listing
            same = False
        else:
            before = eff[:7] < listing
            same = eff[:7] == listing
        if before:
            dropped.append(s)
        else:
            if same:
                s["note"] = "上場と同じ月（上場の日が沿革に無く、前か後か決められない）"
            kept.append(s)
    return kept, dropped


def same_event(e, m):
    if abs(e["ratio"] - m["ratio"]) > 1e-6:
        return False
    if e["effectiveDate"] and e["effectiveDate"] == m["effectiveDate"]:
        return True
    if e["recordDate"] and e["recordDate"] == m["recordDate"]:
        return True
    # 片方の効力発生日と、もう片方の基準日が2週間以内なら同じ分割
    for a, b in ((e, m), (m, e)):
        if a["effectiveDate"] and b["recordDate"] and not (a["recordDate"] and b["effectiveDate"]):
            d = (dt.date.fromisoformat(a["effectiveDate"]) - dt.date.fromisoformat(b["recordDate"])).days
            if 0 < d <= 14:
                return True
    return False


def unresolved_splits(events):
    return sorted({f"{e['unresolved']} 1→{e['ratio']:g}" for e in events if e.get("unresolved") and e["unresolved"][-10:] >= WINDOW_START.isoformat()})


def merge_splits(events):
    """同じ分割の重複をまとめる。効力発生日か基準日が同じ、または基準日の2週間以内に効力発生日がある同じ比率。"""
    merged = []
    for e in events:
        for m in merged:
            if same_event(e, m):
                m["effectiveDate"] = m["effectiveDate"] or e["effectiveDate"]
                m["recordDate"] = m["recordDate"] or e["recordDate"]
                break
        else:
            merged.append(dict(e))
    return merged


def in_window(e):
    d = e.get("effectiveDate") or e.get("recordDate")
    return d is not None and d >= WINDOW_START.isoformat()


def finish_splits(events):
    out = []
    for e in merge_splits([e for e in events if not e.get("unresolved")]):
        if not in_window(e):
            continue
        rec = e["recordDate"]
        if rec and e["effectiveDate"] and not 0 < (dt.date.fromisoformat(e["effectiveDate"]) - dt.date.fromisoformat(rec)).days <= 31:
            rec = e["recordDate"] = None  # 基準日は効力発生日の前の1か月以内のはず（3137：表の「2026年3月31日現在」を拾っていた）
        e["exDate"] = ex_date(dt.date.fromisoformat(rec)).isoformat() if rec else None
        out.append(e)
    return sorted(out, key=lambda e: e["effectiveDate"] or e["recordDate"])


# ---------- 書類選び ----------

def select_docs():
    docs = []
    for f in sorted(os.listdir(DAYS_DIR)):
        if f.endswith(".json"):
            docs += json.load(open(os.path.join(DAYS_DIR, f), encoding="utf-8"))
    by = {}
    for d in docs:
        if str(d.get("withdrawalStatus") or "0") != "0":
            continue
        by.setdefault(d["secCode"][:4], []).append(d)
    out = {}
    for code, ds in by.items():
        # 会社が委託者・発行者として出す信託・投資証券の有報（「有価証券報告書（内国信託受益証券等）」など）は除く
        annual = sorted([d for d in ds if d["docTypeCode"] == "120" and d.get("xbrlFlag") == "1"
                         and not re.search(r"信託|受益証券|投資証券", d.get("docDescription") or "")],
                        key=lambda d: d["submitDateTime"])
        if not annual:
            continue
        a = annual[-1]
        halves = sorted([d for d in ds if d["docTypeCode"] == "160" and d.get("xbrlFlag") == "1"
                         and not re.search(r"信託|受益証券|投資証券", d.get("docDescription") or "")
                         and (d.get("periodStart") or "") > (a.get("periodEnd") or "")],
                        key=lambda d: d["submitDateTime"])
        corrections = [d["docID"] for d in ds if d["docTypeCode"] == "130" and d.get("parentDocID") == a["docID"]]
        out[code] = {"annual": a, "half": halves[-1] if halves else None, "corrections": corrections}
    json.dump(out, open(DOCS, "w", encoding="utf-8"), ensure_ascii=False, indent=0)
    print("書類を選んだ銘柄", len(out))


# ---------- 取得と抜き出し ----------

def fetch_parts(doc_id):
    body, ctype = edinet.get(f"documents/{doc_id}", {"type": 1})
    if not body.startswith(b"PK"):
        raise RuntimeError(f"ZIP ではない応答（{ctype}）")
    return parse_zip(body)


def parse_zip(body):
    z = zipfile.ZipFile(io.BytesIO(body))
    names = z.namelist()
    xbrl_name = next((n for n in names if n.startswith("XBRL/PublicDoc/") and n.endswith(".xbrl")), None)
    htm_names = sorted(n for n in names if n.startswith("XBRL/PublicDoc/") and "honbun" in n and n.endswith(".htm"))
    xbrl = z.read(xbrl_name).decode("utf-8") if xbrl_name else ""
    htm = "\n".join(z.read(n).decode("utf-8") for n in htm_names)
    del body, z
    blocks = {}
    for tag in A_TEXTBLOCKS:
        for m in re.finditer(r'<jpcrp_cor:%s contextRef="([^"]+)"[^>]*>(.*?)</jpcrp_cor:%s>' % (tag, tag), xbrl, re.S):
            blocks.setdefault(tag, []).append({"context": m.group(1), "html": html.unescape(m.group(2))})
    # IFRS など jpcrp 以外の配当の注記（例：jpigp_cor の配当金の注記）
    # （資本の注記の中に配当の表があるものも：配当と効力発生日の両方が出てくるテキストブロック）
    for m in re.finditer(r'<([\w.-]+:\w*TextBlock) contextRef="([^"]+)"[^>]*>(.*?)</\1>', xbrl, re.S):
        body_ = html.unescape(m.group(3))
        if m.group(1).startswith("jpcrp_cor:"):
            continue
        if "Dividend" in m.group(1) or ("配当" in body_ and "効力発生日" in body_ and "基準日" in body_):
            blocks.setdefault("OtherDividendNotesTextBlock", []).append(
                {"context": m.group(2), "tag": m.group(1), "html": body_})
    facts = {}  # テキストブロック以外の短い値は全部残す（あとで別の項目を読むときに取り直さないため）
    for m in re.finditer(r'<jpcrp_cor:(\w+) contextRef="([^"]+)"[^>]*>([^<]{0,300})</jpcrp_cor:\1>', xbrl):
        if not m.group(1).endswith("TextBlock"):
            facts.setdefault(m.group(1), []).append({"context": m.group(2), "value": m.group(3).strip()})
    inline = {}
    for tag in ("NumberOfShareholdersIndividualsAndOthers",):
        for m in re.finditer(r'<ix:nonFraction[^>]*name="jpcrp_cor:%s"[^>]*contextRef="([^"]+)"[^>]*>(.*?)</ix:nonFraction>' % tag, htm, re.S):
            inline.setdefault(tag, []).append({"context": m.group(1), "value": re.sub(r"<[^>]+>", "", m.group(2))})
        for m in re.finditer(r'<ix:nonFraction[^>]*contextRef="([^"]+)"[^>]*name="jpcrp_cor:%s"[^>]*>(.*?)</ix:nonFraction>' % tag, htm, re.S):
            inline.setdefault(tag, []).append({"context": m.group(1), "value": re.sub(r"<[^>]+>", "", m.group(2))})
    return {"v": 2, "blocks": blocks, "facts": facts, "inline": inline, "text": html_text(htm)}


# ---------- 読み方 A（XBRL） ----------

def read_a(code, meta, ann, half):
    res, notes = {}, []
    ops = (ann["blocks"].get("OverviewOfOperationalProceduresForSharesTextBlock") or [{}])[0].get("html", "")
    rows, tids = table_rows(ops, with_ids=True)

    def row_value(label):
        for r in rows:
            if r and (label in re.sub(r"\s", "", r[0]) or (label == "剰余金の配当の基準日" and RD_LABEL_RE.fullmatch(re.sub(r"\s|\(注\)?\d*\)?", "", r[0])))):  # 「剰余金の配当の 基準日」のように空白が入った項目名も
                vals = [c for c in r[1:] if c]
                return " ".join(vals)
        for r in rows:  # 1行に「項目 | 値 | 項目 | 値」と2組並んだ表
            for j in range(2, len(r) - 1, 2):
                if label in r[j] and not any(label in c for c in r[:j]):
                    return r[j + 1]
        return None

    rd = row_value("剰余金の配当の基準日")
    for i, r in enumerate(rows):  # 基準日が次の行に続いている表（「9月30日」の次の行が「3月31日」だけ）
        if r and ("剰余金の配当の基準日" in re.sub(r"\s", "", r[0]) or RD_LABEL_RE.fullmatch(re.sub(r"\s|\(注\)?\d*\)?", "", r[0]))):
            for r2 in rows[i + 1:]:
                if len([c for c in r2 if c.strip()]) == 1 and re.fullmatch(r"\s*(?:(?:中間|期末)配当金?\s*)?(?:毎年\s*)?\d{1,2}\s*月\s*\d{1,2}\s*日\s*(?:\([^)]{1,10}\))?\s*", norm(" ".join(r2))):
                    rd = (rd or "") + " " + norm(" ".join(r2))
                else:
                    break
            break
    res["recordDatesText"] = rd
    pairs = record_dates(rd or "", meta["annual"]["periodEnd"])
    res["recordMonths"], res["recordDay"] = months_and_day(pairs) if pairs else ([], None)
    benefit = None
    for i, r in enumerate(rows):
        if r and re.search(r"株[主式]に対する特典|^\s*株主優待制度\s*$", r[0]):
            parts = [c for c in r[1:] if c]
            for r2, tid in zip(rows[i + 1:], tids[i + 1:]):  # 特典の欄が複数行になっているとき（同じ表の中だけ）
                if tid != tids[i] or (r2 and re.match(r"\(注\)|（注）", r2[0])):
                    break
                parts += [c for c in r2 if c]
            benefit = " | ".join(parts)
            break
    benefit = benefit_from_note(benefit, norm(html_text(ops)))
    res["benefitText"] = benefit
    res["benefit"], why = classify_benefit(benefit or "")
    if why:
        notes.append(why)
    koukoku = row_value("公告掲載方法") or ""
    urls = re.findall(r"https?://[A-Za-z0-9.\-]+(?::\d+)?(?:/[A-Za-z0-9._~%!$&'*+,;=:@/\-?#]*)?", re.sub(r"(https?://[A-Za-z0-9.\-/]*[./])\s+(?=[A-Za-z0-9])", r"\1", norm(koukoku)))  # URL の文字だけ（後ろの「ただし」などを含めない）
    urls = [u.rstrip(".,;:") for u in urls]
    res["website"] = urls[0] if urls else None

    # 当事業年度の配当（配当の状況の表のタグ）
    amounts = {}
    for f in ann["facts"].get("DividendPerShareDividendsOfSurplus", []):
        if f["context"].startswith("FilingDateInstant"):
            amounts[f["context"]] = to_num(f["value"])
    pol_html = "".join(b["html"] for b in ann["blocks"].get("DividendPolicyTextBlock", [])[:1])
    # 配当政策の表に株式の種類の列があるとき、普通株式以外（種類株式・優先株式）の行は除く
    data_rows = [r for r in table_rows(pol_html) if r and any(dates_in(c) for c in r[:2])]
    if amounts and any(re.search(r"優先\s*株|種類\s*株式|普通株式\s+[-－―‐]", norm(" ".join(r))) for r in data_rows) and len(data_rows) == len(amounts):
        keys = sorted(amounts)
        for k, r in zip(keys, data_rows):
            j = norm(" ".join(r))
            if re.search(r"普通株式\s+[-－―‐]", j) or (re.search(r"優先\s*株|種類\s*株式", j) and "普通株式" not in j):
                del amounts[k]  # 普通株式の欄が「-」の行も普通株式の配当ではない
        if not amounts:
            amounts = {"_": None}  # 代わりの読み方（表の列）も使わない
            notes.append("配当政策の表は普通株式以外の株式の配当だけ")
    # 配当政策に表が無く、文で「種類株式（優先株式）1株につき N円」と書かれた額のタグは除く（普通株式の配当ではない）
    if amounts and "_" not in amounts and not data_rows:
        pt0 = norm(html_text(pol_html))
        for k in list(amounts):
            v = amounts[k]
            if v is None:
                continue
            vs = ("%g" % v)
            if re.search(r"(?:種類株式|優先株式)[^。]{0,30}1株(?:当たり|につき)\s*" + re.escape(vs) + r"(?:\.0+)?円", pt0) \
                    and not re.search(r"普通株式[^。]{0,30}1株(?:当たり|につき)\s*" + re.escape(vs) + r"(?:\.0+)?円", pt0):
                del amounts[k]
                notes.append("配当政策の文で種類株式の配当と書かれた額を除いた")
    # 現物配当（配当財産の種類が「有価証券」など）の行は除く：金銭の配当ではない
    if amounts and "_" not in amounts and len(data_rows) == len(amounts) and any(any(re.fullmatch(r"\s*有価証券\s*", c) for c in r) for r in data_rows):
        keys = sorted(amounts)
        for k, r in zip(keys, data_rows):
            if any(re.fullmatch(r"\s*有価証券\s*", c) for c in r):
                del amounts[k]
        notes.append("配当政策の現物配当の行は除いた")
    # 表の前に「(A種種類株式)」「(優先株式)」の見出しだけがあり、表に普通株式の行が無い：普通株式の配当ではない
    pt0 = norm(html_text(pol_html))
    if amounts and "_" not in amounts and data_rows and re.search(r"\(\s*[A-Z第一二三\d]*種?\s*(?:種類株式|優先株式)\s*\)", pt0) \
            and "普通株式" not in pt0 and not any("普通株式" in norm(" ".join(r)) for r in data_rows):
        amounts = {"_": None}
        notes.append("配当政策の表は普通株式以外の株式の配当だけ")
    # 配当政策の表に前期末の配当（期首から100日以内の決議）の行があるときは除く（当期の配当の行が別にあるとき）
    if amounts and len(data_rows) == len(amounts) > 1:
        fy_s = dt.date.fromisoformat(meta["annual"]["periodStart"])
        keys = sorted(amounts)
        old_keys = [k for k, r in zip(keys, data_rows)
                    if (dates_in(r[0]) or dates_in(r[1]))[0] < fy_s + dt.timedelta(days=100)]
        if old_keys and len(old_keys) < len(keys):  # 除いた合計が年額と合うときだけ使う（process で判断）
            res["rowsWithoutOld"] = [amounts[k] for k in keys if k not in old_keys and amounts[k] is not None]
    if not table_rows(pol_html):  # 「中間配当と合わせて当期の1株当たりの配当は年140円」：年の合計の文（process で使うか決める）
        yr = set(re.findall(r"(?:今期|当期|当事業年度|当連結会計年度)の1株当たり(?:の)?(?:年間)?配当(?:金|額)?(?:は|につきましては)[、,]?\s*(?:年間?)?\s*(\d+(?:\.\d+)?)円", norm(html_text(pol_html))))
        if len(yr) == 1:
            res["yearFromText"] = float(yr.pop())
    if not amounts and "優先株" in html_text(pol_html):
        notes.append("配当政策の表に優先株式の配当があり、表から普通株式の配当を決められない")
    def table_amounts():  # 配当政策の表（決議年月日｜総額｜1株当たり配当額）の列を読む
        out, col = {}, None
        for b in ann["blocks"].get("DividendPolicyTextBlock", [])[:1]:
            for i, r in enumerate(table_rows(b["html"])):
                hit = [j for j, c in enumerate(r) if re.search(r"1株(?:当たり|あたり)", norm(c))]
                if hit:  # 右から数えた列の位置（決議の欄が2つに分かれた行があるため）
                    col = len(r) - 1 - hit[0]
                elif col is not None and r and dates_in(r[0]) and len(r) > col \
                        and not re.search(r"優先\s*株|種類\s*株式", " ".join(r)):
                    cell = norm(r[len(r) - 1 - col])
                    v = to_num(cell)
                    sen = re.search(r"円\s*(\d{1,2})\s*銭", cell)
                    if v is not None:
                        out[f"row{i:03d}"] = v + (int(sen.group(1)) / 100 if sen and "." not in cell else 0)
        return out
    if amounts and "_" not in amounts and 0 < len(amounts) <= len(data_rows) \
            and not any(re.search(r"優先\s*株|種類\s*株式", " ".join(r)) for r in data_rows):
        tb = table_amounts()  # タグが表の行より少ない（一部の行にしかタグが無い）
        if len(tb) == len(data_rows):  # 表の合計が年額と合うときだけ使う（process で判断）
            res["rowsFromTable"] = [tb[k] for k in sorted(tb)]
    if not amounts and "優先株" in html_text(pol_html):
        # 表の行ごとに株式の種類（普通株式・A種優先株式）が書かれていれば、普通株式の行だけ読む
        if data_rows and all(re.search(r"普通株式|優先\s*株|種類\s*株式", norm(" ".join(r))) for r in data_rows) \
                and any("普通株式" in norm(" ".join(r)) for r in data_rows):
            amounts = table_amounts()
            if amounts:
                notes.append("配当政策の表に優先株式の行があり、普通株式の行だけ読んだ")
    elif not amounts:  # タグが無いときは、配当政策の表を読む
        amounts = table_amounts()
    if not amounts and not table_rows(pol_html):  # 表が無いとき：今期の配当を述べた文が1つだけなら、その額
        hits = []
        pt = norm(html_text(pol_html))
        k = pt.find("当事業年度に係る剰余金の配当")
        if k >= 0:  # 箇条書き「(1)決議年月日 … (3)1株当たり配当額 10円」
            hits = re.findall(r"1株当たり(?:の)?配当(?:額|金)\s*[:：]?\s*(\d+(?:\.\d+)?)円(?:\s*(\d{2})銭)?", pt[k:])
            if len(hits) == 1 and re.search(r"優先株|種類株式", pt[k:]):
                hits = []
        for sent in ([] if hits else re.split(r"。", html_text(pol_html))):
            sent = norm(sent)
            if re.search(r"今期|当期|当事業年度|当連結会計年度", sent) and not re.search(r"次期|来期|中間|優先株|種類株式|記念|特別", sent):
                hits += re.findall(r"1株(?:当たり|につき)\s*(\d+(?:\.\d+)?)円(?:\s*(\d{2})銭)?", sent) or \
                    re.findall(r"配当(?:金|額)\s*(?:は|を)?\s*(\d+(?:\.\d+)?)円(?:\s*(\d{2})銭)?", sent)  # 「当期の配当金につきましては、…配当金12円」
        if len({(a, b) for a, b in hits}) == 1:  # 同じ額が何度か書かれているのは1つとみる
            hits = hits[:1]
        if len(hits) == 1:
            amounts["text"] = float(hits[0][0]) + (int(hits[0][1]) / 100 if hits[0][1] else 0)
            notes.append("配当政策に表が無く、文・箇条書きの当期の配当の額を使った")
    def notes_rows():  # 注記の配当の表で、基準日が当期の行の1株当たり配当額
        fy_s = dt.date.fromisoformat(meta["annual"]["periodStart"])
        fy_e = dt.date.fromisoformat(meta["annual"]["periodEnd"])
        got = {}
        for tag in ("NotesRegardingDividendTextBlock", "OtherDividendNotesTextBlock"):
            for b in ann["blocks"].get(tag, []):
                x = norm(html_text(b["html"]).replace("\n", " "))
                x = re.sub(r"\s*\|\s*", "|", re.sub(r"(?:\s*\|\s*)+", "|", x))
                for r in re.finditer(r"\|[\d,]+\|([\d,]+(?:\.\d+)?)\s*(?:円)?\|" + D + r"\|" + D, x):
                    rec, eff = first_date(r.group(2)), first_date(r.group(3))
                    if rec and eff and fy_s <= rec <= fy_e and 0 < (eff - rec).days <= 200:
                        seg = x[max(0, r.start() - 60):r.start()]
                        if not re.search(r"優先\s*株|種類\s*株式", seg):
                            got[rec.isoformat()] = to_num(r.group(1))
        return got
    got = notes_rows()
    if got and not re.search(r"優先株|種類株式", html_text(pol_html)):
        res["rowsFromNotes"] = [got[k] for k in sorted(got) if got[k] is not None]  # process で年額と合うときだけ使う
    if not amounts and not table_rows(pol_html) and re.search(r"参照", html_text(pol_html)) and not re.search(r"優先株|種類株式", html_text(pol_html)):
        # 配当政策が連結財務諸表の注記を参照しているとき
        if got:
            amounts = {f"note{k}": v for k, v in got.items()}
            notes.append("配当政策が注記を参照していて、注記の配当の表の当期の基準日の行を使った")
    res["dividendRows"] = [amounts[k] for k in sorted(amounts) if amounts[k] is not None]
    res["rowsSum"] = round(sum(res["dividendRows"]), 2) if res["dividendRows"] else None
    # 年額は「主要な経営指標等の推移」の1株当たり配当額（当事業年度）
    def current(tag):
        fs = [f for f in ann["facts"].get(tag, []) if f["context"].startswith("CurrentYearDuration")]
        fs.sort(key=lambda f: 0 if f["context"].endswith("NonConsolidatedMember") else 1)
        return to_num(fs[0]["value"]) if fs and to_num(fs[0]["value"]) is not None else None
    res["annualPerShare"] = current("DividendPaidPerShareSummaryOfBusinessResults")
    if res["annualPerShare"] is None and not ann["facts"].get("DividendPaidPerShareSummaryOfBusinessResults"):
        # タグが無い（種類株式がある会社など）：主要な経営指標等の推移の表の「普通株式」の行の最後の年
        s = norm(section(ann["text"], r"主要な経営指標等の推移\s*】", r"【", 15000).replace("\n", " "))
        m = re.search(r"1株当たり配当額[^|]*(?:\|\s*)+(?:普通株式\s*(?:\(注\s*\d*\)\s*\d*)?\s*\|\s*)?\(円\)\s*\|", s)
        if m:
            vals = []
            for c in s[m.end():m.end() + 400].split("|"):
                c = c.strip()
                if not re.fullmatch(r"[\d,.\-―－△]+", c):
                    break
                vals.append(c)
            v = to_num(vals[-1]) if vals else None
            res["annualPerShare"] = v
            notes.append("主要な経営指標の1株当たり配当額のタグが無く、本文の表（普通株式）から読んだ")
    res["interimPerShare"] = current("InterimDividendPaidPerShareSummaryOfBusinessResults")
    res["listingDate"], res["listingText"] = listing_date(ann)

    # 支払月（注記「配当に関する事項」の表：基準日・効力発生日）
    fy_start = dt.date.fromisoformat(meta["annual"]["periodStart"])
    fy_end = dt.date.fromisoformat(meta["annual"]["periodEnd"])
    pay = {}
    blocks = ann["blocks"].get("NotesRegardingDividendTextBlock", []) or ann["blocks"].get("OtherDividendNotesTextBlock", [])
    if any(AFTER_FY_RE.search(norm(html_text(b["html"]))) for b in blocks):  # 基準日を期末の後に移した会社
        fy_end = fy_end + dt.timedelta(days=92)
    cur = [b for b in blocks if b["context"].startswith("CurrentYear")] or blocks
    for b in (cur[:1] if ann["blocks"].get("NotesRegardingDividendTextBlock") else cur):
        pending = None  # 縦に並んだ表（「基準日 | 日付」の次の行が「効力発生日 | 日付」）
        head = None  # 見出しの行の「基準日」「効力発生日」の列（右から数えた位置）
        trs = table_rows(b["html"])
        has_head = any(any(norm(c).strip().startswith("基準日") for c in r[1:]) and any("効力発生日" in c for c in r) for r in trs)
        for r in trs:
            if any("基準日" == norm(c).strip() or norm(c).strip().startswith("基準日") for c in r[1:]) and any("効力発生日" in c for c in r):
                ri = [j for j, c in enumerate(r) if norm(c).strip().startswith("基準日")]
                ei = [j for j, c in enumerate(r) if "効力発生日" in c]
                head = (len(r) - 1 - ri[0], len(r) - 1 - ei[-1]) if ri and ei else None
                continue
            ds = dates_in(" ".join(r))
            if has_head and head is None:  # 配当の表の見出しより前の表（自己株式の取得など）は読まない
                ds = []
            if re.search(r"自\s*\S*\d{1,2}日\s*至", norm(" ".join(r))) or re.search(r"[~〜～]", " ".join(r)) \
                    or any(re.search(r"優先\s*株|種類\s*株式|子会社株式|現物|^\s*有価証券\s*$", c) for c in r):  # 「有価証券」の列：金銭以外（現物）の配当  # 期間の行・自己株式の取得期間・優先株式の配当は除く
                ds = []
            if len(ds) >= 2:
                rec, eff = ds[-2], ds[-1]
                if head and len(r) > max(head):
                    rd, ed = dates_in(r[len(r) - 1 - head[0]]), dates_in(r[len(r) - 1 - head[1]])
                    if rd and ed:
                        rec, eff = rd[0], ed[0]
                if fy_start <= rec <= fy_end and 0 <= (eff - rec).days <= 200:
                    pay[rec.month] = eff.month
                pending = None
            elif len(ds) == 1 and r and "基準日" in r[0] and not re.search(r"合併|株主総会基準日", r[0]):
                pending = ds[0]
                continue
            elif len(ds) == 1 and r and "効力発生日" in r[0] and pending:
                if fy_start <= pending <= fy_end and 0 <= (ds[0] - pending).days <= 200:
                    pay[pending.month] = ds[0].month
            pending = None  # 縦の表は「基準日」の行のすぐ次の行だけ
        if True:  # 表でなく文で「基準日 日付 … 効力発生日 日付」と書かれたもの（表と文が混ざった注記もある）
            btx = norm(html_text(b["html"]).replace("\n", " "))
            for r in re.finditer(r"基準日\s*[・･.…]*\s*\|?\s*" + D + r"\s*\|?\s*(?:\(?[\dイロハニホヘト]\)?\s*|[・･]\s*)?効力発生日\s*[・･.…]*\s*\|?\s*" + D, btx):
                if re.search(r"分割|併合", btx[max(0, r.start() - 60):r.start()]):  # 株式分割の日程（「分割の日程 基準日公告日… 基準日… 効力発生日…」）
                    continue
                rec, eff = first_date(r.group(1)), first_date(r.group(2))
                if rec is None or eff is None:  # ありえない日付（2月30日など）
                    continue
                if fy_start <= rec <= fy_end and 0 <= (eff - rec).days <= 200:
                    pay[rec.month] = eff.month
    res["paymentByRecordMonth"] = {str(k): v for k, v in sorted(pay.items())}
    res["paymentMonths"] = sorted(set(pay.values()))

    # 分割・併合：推移の表の数（残高 ÷ 変動前）と、後発事象の文
    events = []
    for doc in (ann, half):
        if not doc:
            continue
        for b in doc["blocks"].get("ChangesInNumberOfIssuedSharesStatedCapitalEtcTextBlock", []):
            for r in unpack_rows(table_rows(b["html"])):
                ds = dates_in(r[0]) if r else []
                if not ds or len(r) < 3:
                    continue
                inc, bal = to_num(r[1]), to_num(r[2])
                if inc is None and bal is None:  # 単位の行の後で、数字が後ろの列にずれている表
                    nums = [c for c in r[1:] if to_num(c) is not None]
                    if len(nums) >= 2:
                        inc, bal = to_num(nums[0]), to_num(nums[1])
                if inc is None or bal is None or bal - inc <= 0:
                    continue
                ratio = bal / (bal - inc)
                raw_ratio = ratio
                if ratio >= 1.5 and abs(ratio - round(ratio)) < 0.01:
                    ratio = float(round(ratio))
                elif 0 < ratio < 0.75 and abs(1 / ratio - round(1 / ratio)) < 0.01:
                    ratio = round(1 / round(1 / ratio), 6)
                elif ratio >= 1.5:
                    ratio = None  # 同じ行に新株予約権の行使などが混ざっている：注記の比率と2%以内なら注記の比率
                else:
                    continue
                btxt = norm(html_text(b["html"]))
                refs = re.findall(r"\d+", "".join(re.findall(r"\(注\s*([\d,、・]*)\s*\)\s*([\d,、・]*)", norm(r[0]))[0]) if re.search(r"\(注", norm(r[0])) else "")
                if refs:
                    k = btxt.find("(注)", btxt.find(r[-1]) if r[-1] else 0)
                    ntxt = btxt[k:] if k >= 0 else btxt
                    segs = []
                    for n in refs:
                        mm = re.search(r"(?:\(注\)\s*|\s|^)%s\s*[.．)）]|\(注\s*%s\s*\)(?!\s*\|)" % (n, n), ntxt) or \
                            re.search(r"(?:\(注\)\s*|\s|^)%s\s+(?=\d{4}年|普通株式|当社|株式|有償|自己|新株|発行済|第三者|無償|合併)" % n, ntxt)  # 番号の後に「.」が無い注記
                        if mm:
                            nx = re.search(r"\s%d\s*[.．)）]|\(注\s*%d\s*\)|。\s*%d\s+(?=当社|\d{4}年|普通株式|株式)" % (int(n) + 1, int(n) + 1, int(n) + 1), ntxt[mm.end():])
                            segs.append(ntxt[mm.end():mm.end() + nx.start() if nx else len(ntxt)])
                    if segs and not any(re.search(r"分\s?割|併\s?合", s_) for s_ in segs):
                        continue  # 注記が分割・併合でない（第三者割当・新株予約権の行使など）
                    if ratio is None:
                        for s_ in segs:
                            for rx in SPLIT_TEXT_RE:
                                q = rx.search(s_)
                                if q:
                                    nr = int(q.group(2).replace(",", "")) / int(q.group(1).replace(",", ""))
                                    if nr > 1 and abs(raw_ratio - nr) / nr < 0.02:
                                        ratio = float(round(nr, 6))
                                    break
                            if ratio:
                                break
                        if ratio is None and segs and any(re.search(r"分\s?割|併\s?合", s_) and any(rx.search(s_) for rx in SPLIT_TEXT_RE) for s_ in segs):
                            # 行の注記が分割・併合なのに、行の数と注記の比率が合わない（複数回の分割と新株予約権の行使が1行に混ざっているなど）
                            # 期間の行で、書類の文にその期間の分割・併合の日付が2つ以上ある（1行に2回の分割）ときは「決められない」
                            rg0 = RANGE_RE.search(norm(r[0]))
                            if rg0:
                                lo_, hi_ = dates_in(rg0.group(1))[0].isoformat(), dates_in(rg0.group(2))[0].isoformat()
                                days_ = {e["effectiveDate"] for tx in (ann["text"], (half or {}).get("text") or "")
                                         for e in split_events_from_text(tx) if e["effectiveDate"] and lo_ <= e["effectiveDate"] <= hi_}
                                if len(days_) >= 2:
                                    events.append({"effectiveDate": None, "recordDate": None, "ratio": raw_ratio, "unresolved": f"{lo_}〜{hi_}"})
                if ratio is None:
                    continue
                elif not re.search(r"分\s?割|併\s?合", btxt):
                    continue
                if not refs:  # 行に注記の印が無い：注記にその日付の文があり、それが増資（有償・第三者割当）で分割・併合でなければ除く
                    d0 = ds[0]
                    dm = re.search(r"%d年\s*%d月\s*%d日[^。]{0,120}" % (d0.year, d0.month, d0.day), btxt[max(btxt.find("(注)"), 0):])
                    if dm and re.search(r"有償|第三者割当|増資", dm.group(0)) and not re.search(r"分\s?割|併\s?合", dm.group(0)):
                        continue
                rg = RANGE_RE.search(norm(r[0]))
                if rg:  # 期間の行：日付は文から探す
                    events.append(resolve_range(dates_in(rg.group(1))[0], dates_in(rg.group(2))[0], ratio,
                                                (ann["text"], (half or {}).get("text"))))
                else:
                    # 注記に同じ比率の分割の日付があれば、行の日付（期末など）ではなくそれを使う
                    ntx = " ".join(segs) if refs and segs else btxt
                    own = {e["effectiveDate"] for e in split_events_from_text(ntx) if e["effectiveDate"] and abs(e["ratio"] - ratio) < 1e-6}
                    day = own.pop() if len(own) == 1 else ds[0].isoformat()
                    events.append({"effectiveDate": day, "recordDate": None, "ratio": ratio})
            # 推移の表の注記の文に、日付つきで書かれた分割・併合（表の行に出ないもの）
            bt_ = norm(html_text(b["html"]))
            nm_ = re.search(r"\(注\)|\(注\s*1\s*\)|(?<![^\s|])注\s*1\s*[.．]", bt_)  # 「(注)」「(注1)」「注1.」
            events += split_events_from_text(bt_[nm_.end():]) if nm_ else []
        for tag in A_TEXTBLOCKS[5:]:
            for b in doc["blocks"].get(tag, []):
                events += split_events_from_text(html_text(b["html"]))
    # 推移の表の行に基準日は無いので、後発事象・注記の文で見つかった基準日を足す
    for b in ann["blocks"].get("ChangesInNumberOfIssuedSharesStatedCapitalEtcTextBlock", []) + \
            ((half or {}).get("blocks", {}).get("ChangesInNumberOfIssuedSharesStatedCapitalEtcTextBlock", [])):
        events += [e for e in split_events_from_text(html_text(b["html"])) if e["recordDate"]]
    res["splits"] = finish_splits(events)
    res["unresolvedSplits"] = unresolved_splits(events)

    ind = [f for f in ann["facts"].get("NumberOfShareholdersIndividualsAndOthers", []) if f["context"].startswith("CurrentYearInstant")]
    res["individuals"] = int(to_num(ind[0]["value"])) if ind else None
    return res, notes


# ---------- 読み方 B（本文の平文） ----------

def section(t, start_pat, end_pat, maxlen=20000):
    m = re.search(start_pat, t)
    if not m:
        return ""
    rest = t[m.end():m.end() + maxlen]
    e = re.search(end_pat, rest)
    return rest[:e.start()] if e else rest


def read_b(code, meta, ann, half):
    t = ann["text"]
    res = {}
    ops = section(t, r"株式事務の概要\s*】", r"第\s*7\s*【|提出会社の参考情報")
    flat = norm(ops.replace("\n", " "))
    m = re.search(r"(?<![^\s|])(?:剰余金の?\s*)?配当(?:金)?の?\s*基準日\s*(?:\(注\s*\d*\)\s*\d*\s*)?\|\s*(.*?)\s*\|\s*(?:1単元|１単元|単元|株券|$)", flat)
    rd = m.group(1) if m else None
    pairs = record_dates(rd or "", meta["annual"]["periodEnd"])
    res["recordMonths"], res["recordDay"] = months_and_day(pairs) if pairs else ([], None)
    m = re.search(r"(?:株[主式]に対する特典|株主優待制度)\s*(?:\(注\s*[\d、,・]*\)\s*[\d、,・]*)?\s*(?:\([^)|]{1,20}\)\s*)?(?:※[^|]{0,150})?\|\s*(.*?)\s*(?:\|\s*)?(?:(?<!\()\(注\)(?!\s*\d+\s*[.．]?\s*(?:の|に)(?:とおり|通り|記載))|（注）|$)", flat)
    benefit = m.group(1).strip(" |") if m else ""
    m2 = re.search(r"(?:株[主式]に対する特典|株主優待制度)[^|]{0,12}\|\s*(\(注\)\s*\d+|\(注\s*\d+\s*\)|注\s*\d+)\s*(?:\||$)", flat)
    if m2:
        benefit = benefit_from_note(m2.group(1), flat)
    res["benefit"], _ = classify_benefit(benefit)

    pol = norm(section(t, r"配当政策\s*】", r"【", 8000).replace("\n", " "))
    amts = []
    k = pol.find("決議年月日")
    kx = pol.find("現物配当は以下")  # 現物配当の表は金銭の配当ではない
    if kx > 0:
        pol = pol[:kx]
    for mm in re.finditer(r"(\d{4}年\s*\d{1,2}月\s*\d{1,2}日)[^|\d]{0,20}\|(?:\s*[^|\d]+\|){0,2}\s*([\d,]+)\s*(?:千円|百万円|円)?\s*\|\s*([\d,]+(?:\.\d+)?)\s*円?\s*\|", pol[k:] if k >= 0 else ""):
        amts.append(to_num(mm.group(3)))
    res["annualPerShare"] = round(sum(amts), 2) if amts else None

    fy_start = dt.date.fromisoformat(meta["annual"]["periodStart"])
    fy_end = dt.date.fromisoformat(meta["annual"]["periodEnd"])
    def pay_from(t):
        pay = {}
        fy_end_ = fy_end + dt.timedelta(days=92) if AFTER_FY_RE.search(norm(t)) else fy_end  # 基準日を期末の後に移した会社
        for mm in re.finditer(r"配当に関する事項|配当金の?支払額|株主への配当実績|\d+\s*[.．]\s*配当金?\s|注\s*\d+\s*[.．]\s*剰余金の配当\s|配当の総額(?:及び|および)1株当たり配当額|\|\s*配当(?=(?:\s*\|)+\s*決議)", t):
            chunk = re.sub(r"\|\s*(?:百万円|千円|円)\s*(?=\|)", "|", norm(t[mm.end():mm.end() + 4000].replace("\n", " ")))
            chunk = re.sub(r"\|(?:\s*\|)+", "|", chunk)
            if "効力発生日" not in chunk[:2000]:  # キャッシュ・フロー計算書の「配当金の支払額」など
                continue
            # 表の行：… | 1株当たり配当額 | 基準日 | 効力発生日 |
            mid = re.search(r"基準日\s*\|\s*(?:決議日|決議年月日)\s*\|\s*効力発生日", chunk)
            if mid:  # 「基準日 | 決議日 | 効力発生日」の順の表
                for r in re.finditer(r"\|\s*" + D + r"\s*\|\s*" + D + r"\s*\|\s*" + D, chunk):
                    rec, eff = first_date(r.group(1)), first_date(r.group(3))
                    if rec is None or eff is None:  # ありえない日付（2月30日など）
                        continue
                    if fy_start <= rec <= fy_end_ and 0 < (eff - rec).days <= 200:
                        pay.setdefault(rec.month, eff.month)
                continue
            for r in re.finditer(r"\|\s*[^|\d]{0,12}[\d,]+(?:\.\d+)?\s*(?:円(?:\d+銭)?)?(?:\s*\(内訳\)[^|]{0,60})?\s*\|(?:\s*(?:円|利益剰余金|資本剰余金|その他資本剰余金)\s*\|){0,2}\s*" + D + r"\s*\|\s*" + D, chunk):
                seg = re.split(r"取締役会|株主総会|決議", chunk[max(0, r.start() - 80):r.start()])[-1]  # この行の中だけ
                if re.search(r"優先\s*株|種類\s*株式", seg):
                    continue
                rec, eff = first_date(r.group(1)), first_date(r.group(2))
                # 直前の見出しが「効力発生日 | 基準日」の順なら入れ替える
                hd = [(h.start(), h.group(1)) for h in re.finditer(r"(基準日\s*\|\s*効力発生日|効力発生日\s*\|\s*基準日)", chunk[:r.start()])]
                if hd and hd[-1][1].startswith("効力発生日"):
                    rec, eff = eff, rec
                if rec is None or eff is None:  # ありえない日付（2月30日など）
                    continue
                if fy_start <= rec <= fy_end_ and 0 < (eff - rec).days <= 200:
                    pay.setdefault(rec.month, eff.month)
            for r in re.finditer(r"基準日\s*[・･.…]*\s*\|?\s*" + D + r"\s*\|?\s*\d?\s*(?:\([^)]{1,2}\)\s*|[・･]\s*)?効力発生日\s*[・･.…]*\s*\|?\s*" + D, chunk):
                rec, eff = first_date(r.group(1)), first_date(r.group(2))
                if rec is None or eff is None:  # ありえない日付（2月30日など）
                    continue
                if fy_start <= rec <= fy_end_ and 0 < (eff - rec).days <= 200:
                    pay.setdefault(rec.month, eff.month)
        return pay
    pay = pay_from(t)
    if not pay and half and half.get("text"):  # 有報に無いとき：半期報告書の配当の注記の、基準日が当期の行
        pay = pay_from(half["text"])
        res["payFromHalf"] = bool(pay)
    res["paymentMonths"] = sorted(set(pay.values()))
    res["paymentByRecordMonth"] = {str(k): v for k, v in sorted(pay.items())}

    events = []
    for doc in (ann, half):
        if not doc:
            continue
        tt = doc["text"]
        sec = norm(section(tt, r"発行済株式総数、資本金等の推移\s*】", r"【", 8000).replace("\n", " "))
        events += split_events_from_text(sec)
        events += split_events_from_rows(sec, (ann["text"], (half or {}).get("text")))
        # 摘要の欄に「株式分割」「株式併合」とだけある行は、増減数と残高から比率を出す
        for r in re.finditer(D + r"\s*\|\s*([\d,△-]+)\s*\|\s*([\d,]+)\s*\|[^|]*\|[^|]*\|[^|]*\|[^|]*\|\s*株式(分割|併合)による(?:増加|減少)", sec):
            inc, bal = to_num(r.group(2)), to_num(r.group(3))
            if inc is not None and bal and bal - inc > 0:
                ratio = bal / (bal - inc)
                ratio = float(round(ratio)) if ratio >= 1.5 else round(1 / round(1 / ratio), 6)
                events.append({"effectiveDate": dates_in(r.group(1))[0].isoformat(), "recordDate": None, "ratio": ratio})
        # 行に(注)の印が無く、注記が行の日付を挙げて「2024年4月1日の…増加は、株式分割(1:2)による」と書くもの
        k = sec.find("(注)")
        if k >= 0 and not ROW_RE.search(sec[:k]):
            notes_part = sec[k:]
            for r in re.finditer(D + r"\s*\|\s*([\d,△-]+)\s*\|\s*([\d,]+)\s*\|", sec[:k]):
                d0 = dates_in(r.group(1))[0]
                inc, bal = to_num(r.group(2)), to_num(r.group(3))
                if inc is None or not bal or bal - inc <= 0:
                    continue
                cr = bal / (bal - inc)  # 行の増減数と残高から出した比率
                for q in re.finditer(D, notes_part):
                    if dates_in(q.group(1))[0] != d0 or re.match(r"\s*(?:開催|の取締役会|の株主総会|取締役会|決議)", notes_part[q.end():q.end() + 10]):
                        continue
                    seg = re.split(r"。|\s\d{1,2}\s*[.．]?\s*(?=\d{4}年)|\(注\)", notes_part[q.start():q.start() + 200])[0]
                    if not re.search(r"分割|併合", seg):
                        continue
                    for rx in SPLIT_TEXT_RE:
                        mm2 = rx.search(seg)
                        if mm2:
                            a_, b_ = int(mm2.group(1).replace(",", "")), int(mm2.group(2).replace(",", ""))
                            if a_ and b_ and a_ != b_ and abs(cr - b_ / a_) <= 0.02 * (b_ / a_):
                                events.append({"effectiveDate": d0.isoformat(), "recordDate": None, "ratio": rat(b_ / a_)})
                            break
        # 注記が番号なしの「(注) 1株を5株にする株式分割によるもの」1つだけ：増減数と残高の比率が同じ行の日付を使う
        nm = re.search(r"\(注\)\s*(?!\d)([^|]*?(?:分割|併合)[^|]*)", sec)
        if nm and not re.search(r"\(注\)\s*\d|\(注\s*\d", sec):
            tr = None
            for rx in SPLIT_TEXT_RE:
                q = rx.search(nm.group(1))
                if q:
                    tr = rat(int(q.group(2).replace(",", "")) / int(q.group(1).replace(",", "")))
                    break
            for r in re.finditer(r"(?<![~〜～])(?<![~〜～]\s)" + D + r"\s*\|\s*([\d,△-]+)\s*\|\s*([\d,]+)\s*\|", sec[:nm.start()]):
                inc, bal = to_num(r.group(2)), to_num(r.group(3))
                if tr and inc is not None and bal and bal - inc > 0 and abs(bal / (bal - inc) - tr) < 0.01 * tr:
                    events.append({"effectiveDate": dates_in(r.group(1))[0].isoformat(), "recordDate": None, "ratio": tr})
        for mm in re.finditer(r"重要な後発事象", tt):
            events += split_events_from_text(tt[mm.end():mm.end() + 3000])
    res["splits"] = finish_splits(events)
    res["unresolvedSplits"] = unresolved_splits(events)

    ind = ann["inline"].get("NumberOfShareholdersIndividualsAndOthers", [])
    ind = [f for f in ind if f["context"].startswith("CurrentYearInstant")]
    ind = [f for f in ind if not re.match(r"\s*[-－―‐]", norm(f["value"]))] or ind  # 普通出資の表が「-」で、上場している優先出資の表に数があるもの
    res["individuals"] = int(to_num(ind[0]["value"])) if ind and to_num(ind[0]["value"]) is not None \
        and not re.match(r"\s*[-－―‐]", norm(ind[0]["value"])) else None  # 「－」（記載なし）
    return res


# ---------- まとめ ----------

COMPARE = [("recordMonths", "剰余金の配当の基準日（月）", "株式事務の概要"),
           ("recordDay", "剰余金の配当の基準日（日）", "株式事務の概要"),
           ("benefit", "優待の有無", "株式事務の概要「株主に対する特典」"),
           ("paymentMonths", "支払月（効力発生日）", "連結（または個別）財務諸表の注記「配当に関する事項」"),
           ("splits", "直近5年の分割・併合", "発行済株式総数、資本金等の推移・重要な後発事象（半期報告書を含む）"),
           ("individuals", "個人株主の数", "所有者別状況「個人その他」の株主数")]


def split_key(s):
    return [(e["effectiveDate"], e["ratio"]) for e in s]


def compare(a, b):
    out = []
    for key, label, place in COMPARE:
        va, vb = a.get(key), b.get(key)
        if key == "splits":
            # 効力発生日を決められない分割・併合があれば「決められない」として比べる（「なし」と同じにしない）
            va = None if a.get("unresolvedSplits") else va
            vb = None if b.get("unresolvedSplits") else vb
            same = (va is None and vb is None) or (va is not None and vb is not None and split_key(va) == split_key(vb))
        else:
            same = va == vb
        if not same:
            out.append({"field": key, "label": label, "place": place, "a": va, "b": vb})
    return out


def process(code, meta, raw=None):
    if raw is None:
        ann = fetch_parts(meta["annual"]["docID"])
        half = fetch_parts(meta["half"]["docID"]) if meta.get("half") else None
        raw = {"annual": ann, "half": half}
        os.makedirs(RAW_DIR, exist_ok=True)
        with gzip.open(os.path.join(RAW_DIR, f"{code}.json.gz"), "wt", encoding="utf-8") as f:
            json.dump(raw, f, ensure_ascii=False)
    ann, half = raw["annual"], raw["half"]
    a, notes = read_a(code, meta, ann, half)
    b = read_b(code, meta, ann, half)
    for k in ("splits",):
        a[k], dropped_a = drop_before_listing(a[k], a["listingDate"])
        b[k], _ = drop_before_listing(b[k], a["listingDate"])
    if b.get("payFromHalf") and not a["paymentMonths"]:
        a["paymentMonths"], a["paymentByRecordMonth"] = b["paymentMonths"], b["paymentByRecordMonth"]
        notes.append("有報に配当の効力発生日が無く、半期報告書の配当の注記（基準日が当期の行）から支払月を出した")
    mism = compare(a, b)
    adjusted = None
    if a["annualPerShare"] is not None and a["rowsSum"] is not None and a["annualPerShare"] != a["rowsSum"] and len(a["dividendRows"]) >= 2:
        fy_s, fy_e = meta["annual"]["periodStart"], meta["annual"]["periodEnd"]
        for s in a["splits"]:
            eff = s.get("effectiveDate") or s.get("recordDate")
            if eff and fy_s <= eff <= fy_e:
                rows_ = a["dividendRows"]
                cand = round(sum(rows_[:-1]) / s["ratio"] + rows_[-1], 2)
                if abs(cand - a["annualPerShare"]) < 0.01:
                    adjusted = (s, cand)
    tb = a.get("rowsFromTable")
    if tb and a["annualPerShare"] is not None and a["annualPerShare"] != a["rowsSum"] and abs(sum(tb) - a["annualPerShare"]) < 0.01:
        a["dividendRows"], a["rowsSum"] = tb, round(sum(tb), 2)
        notes.append("配当政策の表のタグが表と合わず（一部の行にしか無い、または銭が落ちている）、表の列を読むと主要な経営指標の年額と一致")
    yt = a.get("yearFromText")
    if a["annualPerShare"] is not None and a["interimPerShare"] and len(a["dividendRows"]) == 1 \
            and a["dividendRows"][0] != a["interimPerShare"] and a["annualPerShare"] != a["rowsSum"] \
            and abs(a["interimPerShare"] + a["rowsSum"] - a["annualPerShare"]) < 0.01 \
            and (yt is None or abs(yt - a["annualPerShare"]) < 0.01):
        a["dividendRows"], a["rowsSum"] = [a["interimPerShare"], a["dividendRows"][0]], a["annualPerShare"]
        notes.append("配当政策の当事業年度の配当が期末の1行だけで、主要な経営指標の中間配当と足すと年額と一致" + ("（文にも年の合計がある）" if yt is not None else ""))
    alt = a.get("rowsWithoutOld")
    if alt and a["annualPerShare"] is not None and a["annualPerShare"] != a["rowsSum"] and abs(sum(alt) - a["annualPerShare"]) < 0.01:
        a["dividendRows"], a["rowsSum"] = alt, round(sum(alt), 2)
        notes.append("配当政策の表に前期末の配当（期首から100日以内の決議）の行があり、除くと主要な経営指標の年額と一致")
    nr = a.get("rowsFromNotes")
    if nr and a["annualPerShare"] is not None and a["annualPerShare"] != a["rowsSum"] \
            and abs(sum(nr) - a["annualPerShare"]) < 0.01:
        a["dividendRows"], a["rowsSum"] = nr, round(sum(nr), 2)
        notes.append("配当政策の表が当期の配当と合わず（前期の配当の行があり、当期の期末の行が無いなど）、注記の配当の表で基準日が当期の行を足すと主要な経営指標の年額と一致")
    if not adjusted and a["annualPerShare"] is not None and a["rowsSum"] is not None and a["annualPerShare"] != a["rowsSum"] and len(a["dividendRows"]) >= 2:
        fy_s, fy_e = meta["annual"]["periodStart"], meta["annual"]["periodEnd"]
        for s in a["splits"] or []:
            eff = s.get("effectiveDate") or s.get("recordDate")
            rows_ = a["dividendRows"]
            if eff and fy_s <= eff <= fy_e and s["ratio"] > 1 and abs(sum(rows_[:-1]) * s["ratio"] + rows_[-1] - a["annualPerShare"]) < 0.02 * s["ratio"] * len(rows_):
                notes.append(f"配当政策の表は期中の分割（{eff} 1→{s['ratio']:g}）の後の基準で、分割前の配当を分割前の額に戻すと主要な経営指標の年額と一致")
                adjusted = "pre"
                break
    if not adjusted and a["annualPerShare"] is not None and a["rowsSum"] is not None and a["annualPerShare"] != a["rowsSum"]:
        fy_s, fy_e = meta["annual"]["periodStart"], meta["annual"]["periodEnd"]
        for s in a["splits"] or []:
            eff = s.get("effectiveDate") or s.get("recordDate")
            if eff and fy_s <= eff <= fy_e and abs(a["rowsSum"] * s["ratio"] - a["annualPerShare"]) < 0.01 \
                    and re.search(r"1株当たり配当額は[^。]{0,30}分割前", norm(ann["text"])):
                notes.append(f"主要な経営指標の年額は期中の分割（{eff} 1→{s['ratio']:g}）の前の基準と書類にある（分割後の額は {a['rowsSum']:g}）")
                adjusted = "pre"
    if adjusted == "pre":
        pass
    elif adjusted:
        notes.append(f"期中の分割（{adjusted[0]['effectiveDate']} 1→{adjusted[0]['ratio']:g}）の前の配当を分割後に直すと、主要な経営指標の年額と一致")
    elif a["annualPerShare"] is None and a["rowsSum"] is not None and any(
            meta["annual"]["periodStart"] <= (s.get("effectiveDate") or s.get("recordDate") or "") <= meta["annual"]["periodEnd"] for s in a["splits"] or []):
        notes.append("主要な経営指標の当期の1株当たり配当額が無い（期中の分割で、分割前と分割後の配当を足せない）。年額は入れない")
    elif a["annualPerShare"] != a["rowsSum"] and not (not a["annualPerShare"] and not a["rowsSum"]):  # 0.00 と配当なしは同じ
        mism.append({"field": "annualPerShare", "label": "配当の年額",
                     "place": "A：主要な経営指標等の推移「1株当たり配当額」／B：配当政策「当事業年度に係る剰余金の配当」の合計",
                     "a": a["annualPerShare"], "b": a["rowsSum"]})
    if dropped_a:
        notes.append("上場前の分割・併合を除いた：" + ",".join(f"{s['effectiveDate'] or s['recordDate']}×{s['ratio']:g}" for s in dropped_a))
    if a["splits"] and not a["listingDate"]:
        notes.append("沿革から上場日を取れない")
    for s in a["splits"]:
        if not s["recordDate"]:
            notes.append(f"分割・併合（{s['effectiveDate']}）の基準日が書類に無く、権利落ち日を出せない")
    if a.get("unresolvedSplits"):
        notes.append("分割・併合の効力発生日を書類から決められない（splits は入れない）：" + ",".join(a["unresolvedSplits"]))
    # 期中に分割があり、年額が配当政策の表の合計と同じとき：表の中間配当が分割前の額か分割後に直した額か
    basis = None
    fy_s, fy_e = meta["annual"]["periodStart"], meta["annual"]["periodEnd"]
    if a["annualPerShare"] is not None and a["rowsSum"] is not None and abs(a["annualPerShare"] - a["rowsSum"]) < 0.01 \
            and len(a["dividendRows"]) == 2 and any(fy_s < (x.get("effectiveDate") or x.get("recordDate") or "") <= fy_e for x in a["splits"] or []):
        # 配当の総額 ÷ 1株当たり配当額 で、それぞれの配当がどの株数の額かを見る（中間の株数が期末の株数の 1/比率 なら分割前の額）
        facts = ann["facts"]
        def by_row(tag):
            return {f["context"]: to_num(f["value"]) for f in facts.get(tag, []) if "Row" in f["context"]}
        tot, ps = by_row("TotalAmountOfDividendsDividendsOfSurplus"), by_row("DividendPerShareDividendsOfSurplus")
        keys = sorted(set(tot) & set(ps), key=lambda k: int(re.search(r"Row(\d+)", k).group(1)))
        q = 1.0
        for x in a["splits"] or []:
            if fy_s < (x.get("effectiveDate") or x.get("recordDate") or "") <= fy_e:
                q *= x["ratio"]
        r0, r1 = a["dividendRows"]
        cur = None
        if len(keys) == 2 and all(tot[k] and ps[k] for k in keys):
            sh0, sh1 = tot[keys[0]] / ps[keys[0]], tot[keys[1]] / ps[keys[1]]
            est = ps[keys[0]] * sh0 / sh1 + ps[keys[1]]
            cands = [round(r0 / q + r1, 2), round(r0 + r1, 2), round(ps[keys[0]] + ps[keys[1]], 2)]
            best_ = min(cands, key=lambda c: abs(c - est))
            if abs(best_ - est) <= 0.03 * est:
                cur = best_
        if cur is None:
            # 総額が無い・合わないときは、配当政策の文に「中間配当は分割前の額」とはっきり書かれているものだけ
            pol = re.sub(r"\s", "", " ".join(norm(html_text(b_["html"])) for b_ in ann["blocks"].get("DividendPolicyTextBlock", [])))
            if re.search(r"(?:中間|第2四半期末)[^。]{0,40}(?:分割前の(?:実際の)?(?:配当)?(?:金額|額)|分割(?:考慮)?前\))", pol):
                cur = round(r0 / q + r1, 2)
        if cur is not None:
            basis = "raw" if abs(cur - (r0 + r1)) >= 0.01 else "adjusted"
            a["currentPerShare"] = cur
            notes.append(f"期中の分割の後の株数に直した年額は {cur:g}（配当の総額と1株当たり配当額から、中間配当がどちらの株数の額かを見た）")
        else:
            basis = "unknown"
            notes.append("期中の分割の前後で、配当政策の表の中間配当がどちらの株数の額か書類から決められない")
    if not a["paymentMonths"]:
        notes.append("支払月を効力発生日から出せない")
    if meta.get("corrections"):
        notes.append("訂正報告書あり：" + ",".join(meta["corrections"]))
    fy_end = dt.date.fromisoformat(meta["annual"]["periodEnd"])
    if not meta.get("half") and (TODAY - fy_end).days > 280:
        notes.append("有報の後の半期報告書が目次に無い")
    rec = {
        "code": code,
        "annualDocID": meta["annual"]["docID"],
        "fiscalYear": [meta["annual"]["periodStart"], meta["annual"]["periodEnd"]],
        "annualSubmitted": meta["annual"]["submitDateTime"][:10],
        "halfDocID": meta["half"]["docID"] if meta.get("half") else None,
        "halfSubmitted": meta["half"]["submitDateTime"][:10] if meta.get("half") else None,
        "recordMonths": a["recordMonths"], "recordDay": a["recordDay"],
        "benefit": a["benefit"],
        "listingDate": a["listingDate"],
        "dividend": {"annualPerShare": a["annualPerShare"], "interimPerShare": a["interimPerShare"],
                     "rowsSum": a["rowsSum"], "rows": a["dividendRows"],
                     "paymentMonths": a["paymentMonths"], "paymentByRecordMonth": a["paymentByRecordMonth"],
                     **({"midSplitBasis": basis, "currentPerShare": a.get("currentPerShare")} if basis else {})},
        "splits": None if a.get("unresolvedSplits") else a["splits"],
        "individuals": a["individuals"],
        "website": a["website"],
        "mismatches": mism,
        "notes": notes,
    }
    return rec


def load_progress():
    with open(PROGRESS, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def save_progress(rows):
    tmp = PROGRESS + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, PROGRESS)


def load_results():
    out = {}
    if os.path.exists(RESULTS):
        for line in open(RESULTS, encoding="utf-8"):
            if line.strip():
                r = json.loads(line)
                out[r["code"]] = r
    return out


def save_results(res):
    tmp = RESULTS + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        for code in sorted(res):
            f.write(json.dumps(res[code], ensure_ascii=False, sort_keys=False) + "\n")
    os.replace(tmp, RESULTS)


def fmt(v):
    if isinstance(v, list) and v and isinstance(v[0], dict):
        return "; ".join(f"{e['effectiveDate']} ×{e['ratio']:g}" for e in v)
    return json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v


def write_checklist(batch_name, recs):
    lines = [f"\n## {batch_name}（{TODAY.isoformat()}）\n",
             "読み方A（XBRL のタグと表）と読み方B（本文の平文）の食い違いだけを載せる。採用は A。\n",
             "| 銘柄 | 項目 | 値A | 値B | 根拠URL | ページ内の場所 |", "| --- | --- | --- | --- | --- | --- |"]
    n = 0
    for r in recs:
        for m in r["mismatches"]:
            n += 1
            lines.append(f"| {r['code']} | {m['label']} | {fmt(m['a'])} | {fmt(m['b'])} | {VIEW_URL.format(r['annualDocID'])} | {m['place']} |")
    if n == 0:
        lines.append("| （食い違いなし） | | | | | |")
    with open(CHECKLIST, "a", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    return n


def run(count):
    docs = json.load(open(DOCS, encoding="utf-8"))
    prog = load_progress()
    results = load_results()
    todo = [r for r in prog if int(r["phase"] or 0) < 2][:count]
    done = []
    batch_no = sum(1 for r in prog if int(r["phase"] or 0) >= 2) // 50 + 1
    for row in todo:
        code = row["code"]
        meta = docs.get(code)
        row["updatedAt"] = TODAY.isoformat()
        if not meta:
            row["phase"], row["result"] = 2, "書類なし"
            row["memo"] = join_memo(row["memo"], "直近1年の目次に有価証券報告書（XBRL）が無い")
            save_progress(prog)
            continue
        try:
            rec = process(code, meta)
        except SystemExit as e:  # HTTP エラー（403・429 など）は止める
            save_progress(prog)
            save_results(results)
            print(f"{code}: 止めました：{e}")
            break
        except Exception as e:  # 読めない書類は記録して次へ
            row["phase"], row["result"] = 2, "読めない"
            row["memo"] = join_memo(row["memo"], f"読み取りエラー：{type(e).__name__}: {e}"[:200])
            save_progress(prog)
            continue
        results[code] = rec
        done.append(rec)
        row["phase"], row["result"] = 2, rec["benefit"]
        extra = []
        if rec["mismatches"]:
            extra.append("A/B 食い違い：" + ",".join(m["field"] for m in rec["mismatches"]))
        extra += rec["notes"]
        row["memo"] = join_memo(base_memo(row["memo"]), "；".join(extra))
        save_results(results)
        save_progress(prog)
        print(code, rec["benefit"], rec["dividend"]["annualPerShare"], rec["dividend"]["paymentMonths"],
              len(rec["mismatches"]), flush=True)
    if done:
        n = write_checklist(f"フェーズ2 バッチ{batch_no}（{done[0]['code']}〜{done[-1]['code']}、{len(done)}社）", done)
        print("食い違い", n)


def base_memo(memo):
    keep = "既存の確認済みデータ（stocks.json を上書きしない）"
    return keep if keep in (memo or "") else ""


def join_memo(a, b):
    return "；".join(x for x in (a, b) if x)


def reparse(codes):
    docs = json.load(open(DOCS, encoding="utf-8"))
    results = load_results()
    for code in codes:
        with gzip.open(os.path.join(RAW_DIR, f"{code}.json.gz"), "rt", encoding="utf-8") as f:
            raw = json.load(f)
        rec = process(code, docs[code], raw)
        results[code] = rec
        print(json.dumps(rec, ensure_ascii=False)[:1500])
    save_results(results)


def refetch_annual():
    """フェーズ2が済んだ銘柄の有報だけを取り直して、保存済みの抜き出しを入れ替える（半期報告書はそのまま）。"""
    docs = json.load(open(DOCS, encoding="utf-8"))
    prog = load_progress()
    for row in prog:
        code = row["code"]
        path = os.path.join(RAW_DIR, f"{code}.json.gz")
        if int(row["phase"] or 0) < 2 or not os.path.exists(path):
            continue
        with gzip.open(path, "rt", encoding="utf-8") as f:
            raw = json.load(f)
        if "CompanyHistoryTextBlock" in raw["annual"]["blocks"] or raw["annual"].get("v") == 2:
            continue
        raw["annual"] = fetch_parts(docs[code]["annual"]["docID"])
        raw["annual"]["v"] = 2
        with gzip.open(path, "wt", encoding="utf-8") as f:
            json.dump(raw, f, ensure_ascii=False)
        print("取り直し", code, flush=True)


def refetch_codes(codes):
    """指定した銘柄の有報だけを取り直す（読み方を足したときに使う）。"""
    docs = json.load(open(DOCS, encoding="utf-8"))
    for code in codes:
        path = os.path.join(RAW_DIR, f"{code}.json.gz")
        with gzip.open(path, "rt", encoding="utf-8") as f:
            raw = json.load(f)
        raw["annual"] = fetch_parts(docs[code]["annual"]["docID"])
        with gzip.open(path, "wt", encoding="utf-8") as f:
            json.dump(raw, f, ensure_ascii=False)
        print("取り直し", code, flush=True)


def reparse_all():
    """フェーズ2が済んだ全銘柄を保存済みの抜き出しから読み直し、phase2.jsonl と progress のメモを作り直す。"""
    docs = json.load(open(DOCS, encoding="utf-8"))
    prog = load_progress()
    results = load_results()
    done = [r for r in prog if int(r["phase"] or 0) >= 2]
    recs = []
    for row in done:
        code = row["code"]
        path = os.path.join(RAW_DIR, f"{code}.json.gz")
        if code not in results or not os.path.exists(path):
            continue
        with gzip.open(path, "rt", encoding="utf-8") as f:
            raw = json.load(f)
        rec = process(code, docs[code], raw)
        results[code] = rec
        recs.append((row, rec))
        extra = (["A/B 食い違い：" + ",".join(m["field"] for m in rec["mismatches"])] if rec["mismatches"] else []) + rec["notes"]
        row["result"] = rec["benefit"]
        row["memo"] = join_memo(base_memo(row["memo"]), "；".join(extra))
    save_results(results)
    save_progress(prog)
    # check-list は人がまとめ直すことがあるので書き換えない。食い違いは画面に出す
    total = 0
    for row, rec in recs:
        for m in rec["mismatches"]:
            total += 1
            print("食い違い", row["code"], m["label"], fmt(m["a"]), fmt(m["b"]))
    print("読み直し", len(recs), "食い違い", total)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) == 2 and sys.argv[1] == "docs":
        select_docs()
    elif len(sys.argv) == 3 and sys.argv[1] == "run":
        run(int(sys.argv[2]))
    elif len(sys.argv) == 2 and sys.argv[1] == "refetch-annual":
        refetch_annual()
    elif len(sys.argv) >= 3 and sys.argv[1] == "refetch":
        refetch_codes(sys.argv[2:])
    elif len(sys.argv) == 2 and sys.argv[1] == "reparse-all":
        reparse_all()
    elif len(sys.argv) >= 3 and sys.argv[1] == "reparse":
        reparse(sys.argv[2:])
    else:
        sys.exit(__doc__)
