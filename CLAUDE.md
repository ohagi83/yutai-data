# yutai-data

yutai-app が GitHub Pages から取得する配信データ（stocks.json・holidays.json）のリポジトリ。

## データ形式

- stocks.json・holidays.json の形式は C:\projects\yutai-app\CLAUDE.md の「データ形式」に従う。
- 読み取りに自信がない項目は review.md に「銘柄・項目・理由」で一覧にする。

## データ集めのルール

- 情報源は各社の公式 IR ページ・PDF のみ。TDnet・eir-parts.net・優待まとめサイトは使わない。
- robots.txt を守る。アクセスとアクセスの間は 6 秒以上空ける。
- HTTP 403 が返ったら、別の方法（curl、User-Agent の変更など）で取り直さない。review.md の「手動確認」に書いて、その銘柄はそこで止める。
- 各社の文章は写さない。株数・内容・時期などの事実だけを短くまとめる。
- verified は確認が済むまで false にする。true にしてよいのは次のどちらかのとき。
  - 優待と配当の両方を人が公式ページで確認した。
  - 独立した二重チェック（別のエージェントが既存データを見ずに公式ページから作り直したもの）と一致し、食い違った項目は人が確認した。
- 支払月が推定（`paymentMonthsEstimated: true`）の銘柄や、配当額が読めず null の銘柄でも、それ以外が確認済みなら true にしてよい。
- sourceUrl と lastChecked は必ず入れる。
- arrivalMonth（届く月）は、公式に書かれた届く時期の始まりの月にする（例：「2月下旬〜3月上旬」なら 2、「5月下旬以降」なら 5）。
- splits：分割・併合がないことを公式で確かめた銘柄は `splits: []`。確かめていない銘柄は splits を書かない。
- splits の date（権利落ち日）は、公式に日付があればそれを使う。無ければ公式の基準日から計算する：2019年7月16日以降の基準日なら1営業日前、それより前は2営業日前。

## Git

- ユーザーが確認した変更は、ブランチを切って commit し、main へのマージ・push・ブランチ削除まで続けて行ってよい。
