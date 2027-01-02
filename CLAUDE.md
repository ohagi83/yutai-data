# yutai-data

yutai-app が GitHub Pages から取得する配信データ（stocks.json・holidays.json）のリポジトリ。

## データ形式

- stocks.json・holidays.json の形式は C:\projects\yutai-app\CLAUDE.md の「データ形式」に従う。
- 読み取りに自信がない項目は review.md に「銘柄・項目・理由」で一覧にする。

### 分けた配信ファイル（全上場企業へ広げるとき）

stocks.json が大きくなるため、次のように分ける。アプリ側が対応するまでは stocks.json もそのまま残す。

- `stocks/index.json`：一覧の目次。
  ```json
  {
    "schemaVersion": 1,
    "updatedAt": "2027-01-10",
    "attribution": [
      {
        "source": "EDINET閲覧（提出）サイト",
        "url": "https://disclosure2dl.edinet-fsa.go.jp/",
        "license": "PDL1.0",
        "licenseUrl": "https://www.digital.go.jp/resources/open_data/public_data_license_v1.0",
        "note": "EDINET閲覧（提出）サイトの有価証券報告書・半期報告書をもとに yutai-data が編集・加工して作成"
      }
    ],
    "shards": [
      { "prefix": "1", "file": "1.json", "updatedAt": "2027-01-10", "count": 182 }
    ]
  }
  ```
  - `prefix`：銘柄コードの先頭の1文字（"1"〜"9"）。`file`：index.json と同じフォルダのファイル名。
  - `updatedAt`：そのファイルの更新日。アプリは、保存済みより新しいファイルだけを取り直す。
  - `count`：そのファイルの銘柄数。
  - `attribution`：出典と加工の表示（EDINET の利用規約・PDL1.0 が求めるもの）。アプリは設定画面と銘柄の詳細画面に `source`・`url`・`license`・`licenseUrl`・`note` を出す。公式 IR ページの情報は各銘柄の sourceUrl で示す。
- `stocks/1.json`〜`stocks/9.json`：中身の形は stocks.json と同じ（schemaVersion・updatedAt・stocks[]）。コードの先頭の文字が prefix と同じ銘柄だけを入れる。
- 1つの銘柄は、どれか1つのファイルにだけ入れる。
- `python -I tools/build_shards.py` で stocks.json と work/phase2.jsonl から作る（中身が変わったファイルだけ updatedAt を今日にする）。stocks.json は、アプリが分けたファイルに対応するまで残す（stocks.json には "full" の銘柄だけを入れる）。

### coverage（確認の範囲）

各銘柄に `coverage` を持たせる。

| 値 | 意味 |
| --- | --- |
| `"full"` | 公式 IR ページまで確認した銘柄（優待の内容・保有条件・配当など）。今の確認済みの10社（1812・1928・2802・3003・3091・4519・5803・6501・7203・8058） |
| `"edinet"` | EDINET の有価証券報告書・半期報告書だけで作った銘柄（フェーズ2の値）。公式 IR ページでは未確認 |

- `verified: true` は `"full"` の銘柄だけに使う。`"edinet"` の銘柄は必ず `verified: false`。
- 同じ銘柄が両方にあるときは `"full"` を使う。フェーズ3・4で公式 IR ページまで確かめた銘柄は `"full"` に上げる。
- `"edinet"` の銘柄の書き方（`tools/edinet_stocks.py` が work/phase2.jsonl から作る）：
  - `name`：EDINET の提出者名から「株式会社」を除いたもの（半期報告書があればその名前）。
  - `recordMonths`・`recordDay`：株式事務の概要の剰余金の配当の基準日。月末なら recordDay は書かない。基準日が読めない銘柄は入れない。
  - `dividend`：`annualPerShare` は有報の最新期の1株当たり年間配当（実績）を、今の株数の単位に直したもの（期中や事業年度の後に分割・併合があれば直し、直したことを caveats に書く）。`basis: "previousActual"`、`asOf` は事業年度の末日。`paymentMonths` は効力発生日から決められたときだけ書く（推定はしない）。無配は 0。
  - `benefits` は書かない（優待の内容は未確認）。代わりに `benefitStatus` を書く：`"あり"`（有報の株主に対する特典の欄に優待の記載がある）／`"なし"`（「該当事項なし」など）／`"不明"`（廃止予定・休止・開始前など有報から決められない）。
  - アプリは `coverage: "edinet"` の銘柄で、benefits が無いことを「株主優待なし」と出さない。benefitStatus に従い「優待あり（内容は未確認）」「優待なし（有報の記載）」「優待は未確認」と出す。
  - `holdingRule`：`{ "type": "unknown", "summary": "優待の内容・条件は未確認（有報だけで作った銘柄）" }`（アプリは「未対応」と出す）。
  - `splits`：直近5年の分割・併合が書類で確かめられたときに書く（無ければ `[]`）。書類に基準日が無く効力発生日だけのものは、下の「効力発生日から出す権利落ち日」で date を出し `dateEstimated: true` を付け、caveats に推定と書く。日付が1つも無いなど決められない分割・併合が1つでもあれば splits は書かず、caveats に書く。
  - `caveats`：有報だけで作ったことと、直した配当・入れなかった splits の説明。
  - `sourceUrl`：有報の EDINET のページ（`https://disclosure2.edinet-fsa.go.jp/WZEK0040.aspx?<書類管理番号>`）。`lastChecked`：読み直した日。
- 「書類なし」（有報がまだない）の銘柄は入れない。

## 全上場企業の作業ファイル

- 銘柄の一覧は EDINET コードリスト（ユーザーがブラウザでダウンロードして `sources/` に置く。commit しない）の、内国法人で上場・証券コードがあるものから作る（`python -I tools/make_universe.py`。progress.csv の進み具合は引き継ぐ）。市場区分は持たない。
- 再開するときは、まず `work/progress.csv` を読む（commit する）。列は code・phase（済んだフェーズ）・result・memo・updatedAt。
- 今の10社（1812・1928・2802・3003・3091・4519・5803・6501・7203・8058）の確認済みデータは上書きしない。
- EDINET の ZIP は保存せずメモリ上で読む（読んだら消す）。再読用に必要な部分だけ `work/phase2_raw/<code>.json.gz` に残す（commit しない）。
- フェーズ2：`python -I tools/edinet.py index <開始日> <終了日> work/edinet_days`（1年分の書類の目次、日ごとに保存・再開可）→ `python -I tools/phase2.py docs` → `python -I tools/phase2.py run 50`（1バッチ）。
  - 結果は `work/phase2.jsonl`（commit する）。読み方 A（XBRL のタグと表）と B（本文の平文）の食い違いは `work/check-list.md` に足す。
  - 配当の年額は「主要な経営指標等の推移」の1株当たり配当額（XBRL）を使い、「配当政策」の当事業年度の配当（中間＋期末）の合計と合わなければ check-list に出す。
  - 優待の有無・配当の実績・支払月・分割は、まだ公式 IR ページでの確認前の値。stocks/ には `coverage: "edinet"` として入れ、フェーズ3・4で公式 IR ページまで確かめたら `"full"` にする。

## データ集めのルール

- 情報源は各社の公式 IR ページ・PDF のみ。TDnet・eir-parts.net・優待まとめサイトは使わない。
- JPX のサイトの情報は使わない（許諾なしの二次利用・再配信ができないため）。銘柄の一覧は EDINET コードリストから作る。
- 例外として、分割・併合の履歴の確認には EDINET API（金融庁）で取った有価証券報告書・半期報告書を使ってよい。`tools/edinet.py` を使い、API キーは環境変数 `EDINET_API_KEY` から読む。キーはコード・リポジトリ・会話に書かない。
- robots.txt を守る。アクセスとアクセスの間は 6 秒以上空ける。
- HTTP 403 が返ったら、別の方法（curl、User-Agent の変更など）で取り直さない。review.md の「手動確認」に書いて、その銘柄はそこで止める。
- 各社の文章は写さない。株数・内容・時期などの事実だけを短くまとめる。
- verified は確認が済むまで false にする。`coverage: "edinet"` の銘柄は true にしない。true にしてよいのは次のどちらかのとき。
  - 優待と配当の両方を人が公式ページで確認した。
  - 独立した二重チェック（別のエージェントが既存データを見ずに公式ページから作り直したもの）と一致し、食い違った項目は人が確認した。
- 支払月が推定（`paymentMonthsEstimated: true`）の銘柄や、配当額が読めず null の銘柄でも、それ以外が確認済みなら true にしてよい。
- sourceUrl と lastChecked は必ず入れる。
- arrivalMonth（届く月）は、公式に書かれた届く時期の始まりの月にする（例：「2月下旬〜3月上旬」なら 2、「5月下旬以降」なら 5）。
- splits は、確認する日から5年前までの分割・併合だけを確かめる（例：2026-12-29 に確認するなら 2021-12-29 以降）。5年より前の分割・併合は探さなくてよい。ただし公式で確認済みのものは残す。
- 上場日より前に効力が発生した分割・併合は入れない。上場日は有価証券報告書の「沿革」などで、最初に株式を上場した年月（日）を使う。沿革が年月だけのときは、その月より前を除き、同じ月なら残して review.md に書く。上場廃止（非公開化など）の後に再上場した会社は、再上場の年月（日）を上場日にする（非上場の間の分割・併合は入れない）。
- splits：その5年に分割・併合がないことを公式で確かめた銘柄は `splits: []`。確かめていない銘柄は splits を書かない。
- splits の date（権利落ち日）は、公式に日付があればそれを使う。無ければ公式の基準日から計算する：2019年7月16日以降の基準日なら1営業日前、それより前は2営業日前。
- 効力発生日から出す権利落ち日（`coverage: "edinet"` の銘柄で、書類に基準日が無く効力発生日だけがあるとき。2027-01-02 ユーザー確認）：効力発生日の前日を基準日とみなし、上と同じ計算で出す（基準日が休みなら前の営業日を基準日とみなす）。その splits の要素に `"dateEstimated": true` を付ける（アプリは知らない項目として無視してよい）。公式で基準日か権利落ち日を確かめたら dateEstimated を外す。

## 全上場企業の作業の進め方

- フェーズ2は 50社ずつのバッチで進め、バッチごとにブランチで commit する。
- 食い違い（check-list に出るもの）が0件のバッチは、自分で main にマージ・push してよい。
- 読み取りスクリプトの誤りを直し、読み直して食い違いが0件になったバッチも、自分でマージ・push してよい。直した内容と根拠は check-list に残す。
- 本文と照らしても値を決められない項目は、その銘柄のその項目だけ入れずに review.md に回し、バッチはマージしてよい。
- 読み方を直したときは、それまでのバッチも読み直し、変わった値を check-list に書く。
- 上のどれにも当たらない食い違いが残るバッチは、直した内容と根拠を check-list にまとめてブランチに残す（ユーザーがあとでまとめて見る）。
- 有報がまだない銘柄は「書類なし」のままにし、毎月の見直しのときに有報が出ていないか確かめる。
- 利用上限が近づいたら、きりのよいバッチの終わりで止まり、進み具合を報告する。

## Git

- ユーザーが確認した変更は、ブランチを切って commit し、main へのマージ・push・ブランチ削除まで続けて行ってよい。
