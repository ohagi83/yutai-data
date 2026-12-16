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
- verified は人が公式ページで確認するまで false にする。true にするのは、優待と配当の両方を人が確認したときだけ。
- sourceUrl と lastChecked は必ず入れる。

## Git

- ユーザーが確認した変更は、ブランチを切って commit し、main へのマージ・push・ブランチ削除まで続けて行ってよい。
