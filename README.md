# CDS 日次レポート（GitHub で毎朝自動実行）

AI関連企業の 5年物 CDS スプレッドを DTCC の公開データから毎日集計し、
スマホで見られる Web ページ（グラフ＋前日比・前週比の表）を毎朝自動で更新します。
パソコンの電源が切れていても、GitHub 側で動きます。

---

## 初回の設定（パソコンのブラウザで、15分ほど）

### 1. GitHub のアカウントを作る
https://github.com/signup で、メールアドレス・パスワード・ユーザー名を登録します（無料）。

### 2. 置き場所（リポジトリ）を作る
1. 右上の「＋」→「New repository」
2. Repository name に `cds-report` と入力
3. **Public（公開）** を選ぶ
   - 無料プランで Web ページ（GitHub Pages）を使うには公開が必要です。
   - 中身は公開データとグラフだけで、個人情報は入りません。
4. 「Create repository」を押す

### 3. ファイルをアップロードする
1. 作った置き場所の画面で「uploading an existing file」をクリック
2. この zip を解凍してできた **中身をすべて** ドラッグ＆ドロップ
   （`cds_daily.py`、`README.md`、`.github` フォルダ）
   - `.github` は名前が「.」で始まるため、Mac では隠れて見えないことがあります。
     Finder で `Command + Shift + .`（ピリオド）を押すと表示されます。
3. 下の「Commit changes」を押す
4. ファイル一覧に `.github/workflows/cds-daily.yml` があるか確認します。
   無い場合は「Add file」→「Create new file」で、名前に `.github/workflows/cds-daily.yml` と入力し、
   同じ名前のファイルの中身を貼り付けて保存してください。

### 4. 自動実行に書き込みを許可する
1. 上のメニュー「Settings」→ 左の「Actions」→「General」
2. いちばん下の「Workflow permissions」で **Read and write permissions** を選び「Save」

### 5. 初回を手動で動かす
1. 上のメニュー「Actions」→ 左の「CDS daily report」→ 右の「Run workflow」→ 緑の「Run workflow」
2. 初回は過去3か月分を取るので 5〜15 分ほどかかります。緑のチェックが付けば成功です。
3. 成功すると `docs` フォルダができます。

### 6. Web ページを公開する
1. 「Settings」→ 左の「Pages」
2. 「Branch」で `main`、フォルダで `/docs` を選び「Save」
3. 1〜2分後、同じ画面にページのアドレスが表示されます。
   形式は `https://（ユーザー名）.github.io/cds-report/` です。
4. このアドレスをスマホで開いて、ブックマーク（またはホーム画面に追加）すれば完了です。

---

## 毎日の動き
- 日本時間の火〜土の朝7時17分ごろに自動で実行され、ページが更新されます（米国の前営業日分）。
- GitHub の混み具合で数十分遅れることがあります。
- 失敗したときは、GitHub に登録したメールアドレスに通知が届きます。

## 銘柄を変えたいとき
`cds_daily.py` を GitHub 上で開き、鉛筆マークで編集します。
先頭近くの `ENTITIES` が銘柄の一覧です（「表示名: (検索パターン, 想定クーポン, データ源)」）。

## 銘柄が出ないとき
「Actions」の実行結果のログに「期間中に取引が見つからなかった銘柄」が表示されます。
DTCC の表記と合っていない可能性があるので、そのログを Claude に見せて相談してください。

## 注意点
- データは実際の約定の記録です。取引の無い日は点が無く、前後を直線で結びます（Microsoft、SpaceX、日本の銘柄などは点がまばらになります）。
- アップフロント（前払い金）で記録された取引は、回収率40%・金利4%の簡易モデルでスプレッドに換算しています。有料データの値とは数bpずれることがあります。
- 1日に複数の取引がある場合は中央値を使います。
- GitHub の無料枠（非公開でも月2,000分、公開なら無制限）に十分収まります。
- 60日間リポジトリに変更が無いと自動実行が止まりますが、このプログラムは毎日結果を保存するので通常は止まりません。

## パソコンで動かす場合
```
pip install pandas matplotlib japanize-matplotlib
python cds_daily.py
```
`docs/index.html` をブラウザで開くと同じページが見られます。
