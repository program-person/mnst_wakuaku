# monst-fruit-manager

モンスターストライクの「わくわくの実」を、同キャラを複数体持っているときに**被らないように**管理するWebアプリ。

個人用ツールとして運用している。新規登録は受け付けず、検索エンジンにも載せない。

## 何ができるか

- 所持個体（同キャラ◯体目）ごとに、英雄の証の枠数・装着している実（種類＋等級）を記録する
- 実の装着はグリッドから2タップ（種類 → 等級）。同キャラの他個体が既に持っている実は赤く表示される
- 「被りチェック」で、同キャラ複数体が同じ実を持っている組み合わせを一覧できる
- 実の種類ごとに「被りNG / 被りOK / 被り推奨」の方針を持ち、設定画面でユーザーごとに上書きできる
- 図鑑に載っていないコラボキャラは、`/characters/bulk` に名前を並べて貼り付ければまとめて登録できる（形態・属性・レア度・通称は任意）
- 形態の表記は入力時にそろえる。「改」「獣神化改」→ 獣神化・改、「真」→ 真獣神化。CSV取り込みと個体追加でも同じ扱いなので、書き方の違いで別キャラにならない
- キャラ検索はひらがな・カタカナ・全角半角・記号の違いを吸収する。通称（別名）でも引け、空白区切りで絞り込める
- 所持キャラ一覧を属性・レア度・役割・空きスロット・被り、実の有無で絞り込める。「同キャラの誰も持っていない」＋「空きスロットあり」で、被らずに付けられる個体だけが残る
- 付け替え・取り外しは `fruit_events` に履歴が残る

## 技術スタック

- Next.js 16 (App Router, Server Actions, Proxy) + TypeScript + Tailwind CSS v4
- Supabase (Postgres + Auth + RLS)。クライアントは `@supabase/ssr`
- デプロイ: Vercel（関数は東京リージョン `hnd1`）

## セットアップ

```powershell
npm install
Copy-Item .env.example .env.local
# .env.local に Supabase の URL と publishable key を記入
npm run dev
```

DBスキーマは `supabase/migrations/` にある。Supabase ダッシュボードの SQL Editor で順に実行するか、Supabase CLI でリンクして `supabase db push` する。

アプリに新規登録画面は無い。自分で動かす場合は、Supabase ダッシュボードの Authentication → Users からユーザーを作成してログインする。

## デプロイ

`main` に push すると Vercel が本番に自動デプロイする。環境変数は Vercel 側に登録済み（Production / Development）。

```powershell
npx vercel env ls
```

Supabase の Authentication → URL Configuration の Site URL は本番 URL にしておく（確認メールのリンク先になる）。

## キャラアイコンの取り込み

個人利用の範囲で、MONST DICTIONARY から獣神化以上の形態のアイコンと、図鑑No・名前・形態・属性・同キャラキーを取り込むスクリプトがある。画像は Supabase の非公開バケットに置き、ログイン中の本人にだけ配信する。

- 自分の PC で実行する。サーバー負荷を避けるため、リクエストは既定で20秒以上の間隔を空ける（下限10秒）
- 403 / 429 / 503 が返ったら即停止する。Ctrl+C で止めても `.crawl-state/` から続きを再開できる
- 同じ系統のページは1回しか取らない。アイコンは ETag で変更の有無を確認し、変わったものだけ取り直す
- 図鑑サイトのページ番号はゲーム内の図鑑No とは別物なので `dictionary_id` に入れる。ゲーム内の図鑑No は、キャラCSVをエクスポートして図鑑No列を埋め、取り込み直すと図鑑サイト番号で同じキャラに当てて書き込める
- キャラマスタに既にあるキャラ（図鑑サイト番号で照合）は名前などを上書きせず、属性とレア度が空欄のときだけ埋める
- 図鑑にレア度は載っていないため、獣神化系の形態は★6として登録する（前提。要検証）
- 開始時に予想時間と終了予定時刻、各ページで残り時間、終了時にまとめと全体の残りの目安を表示する

```powershell
# .env.local に SUPABASE_SECRET_KEY を追加してから、リポジトリ直下で実行する
node --env-file=.env.local scripts/dictionary/crawl.mts --dry-run --limit=2
node --env-file=.env.local scripts/dictionary/crawl.mts --limit=50
# 読み取る項目を増やしたあと、処理済みページを取り直して補完する
node --env-file=.env.local scripts/dictionary/crawl.mts --revisit-done
```

Windows PowerShell では `npm run crawl:dictionary -- --limit=50` の `--` が消えてオプションが渡らないので、node で直接実行する。

取得した画像や状態ファイルはリポジトリに入れない（`.crawl-state/` は gitignore 済み）。

## Android の図鑑から名前をまとめて読む

USB 接続した Android 端末（1440×3200）の図鑑一覧を、PC の ADB から1画面ずつ操作する。詳細画面の図鑑No・名前と右上の形態表示をローカル Ollama の `qwen3.5:9b` で候補として読み、確認用HTMLを作る。ゲーム画面全体は保存せず、一覧画像のアカウント表示は黒くマスクする。外部OCRサービスは使わない。

### 人が準備すること

1. スマホ側でモンストにログインし、モンスター図鑑の目的の範囲を **No.降順** で表示する。先頭の行が画面上部にそろい、最大7行×5列が見える状態にする
2. USB デバッグを許可し、PC の PowerShell で `.\.venv\Scripts\adb.exe get-state` が `device` を返すことを確かめる
3. PC の Ollama で画像対応モデル `qwen3.5:9b` を使えるようにする。別の大型モデルは同時にロードしない

初回だけ、Python の仮想環境と画像処理ライブラリを用意する。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r scripts\phone\requirements.txt
```

一覧画面を開いたまま、リポジトリ直下から実行する。既定は降順。1画面全部なら `--count` を省略する。まず少数で位置と認識結果を確認できる。

```powershell
.\.venv\Scripts\python.exe scripts\phone\capture.py --count 5
```

昇順の一覧で読む場合だけ `--order asc` を付ける。

`adb.exe` を `.venv\Scripts` に置くと、スクリプトが自動で見つける。別の場所にインストールしている場合は、その実際のパスを `--adb` で指定できる。

```powershell
.\.venv\Scripts\python.exe scripts\phone\capture.py --adb "C:\実際の配置場所\platform-tools\adb.exe"
```

実行中はスマホを触らない。画面が想定と違う、No が指定した順序から外れた、ADB が切れた場合は処理が止まり、取得済みの候補を残す。先頭以外から始める場合は `--start-cell 6 --count 5` のように指定する（左上が1、右下が35）。1画面を超える自動スクロールはまだしない。

出力先は `.crawl-state/phone-import/` の新しいフォルダ。`review.html` をブラウザで開き、次の順に進める。

二つ名と名前の境目は、元の読み取り文字を変えずに判定できた場合だけ半角スペースを補う。連番の別形態名と末尾が一致する場合も候補にし、`review.html` に「変更前」を表示する。元の読み取りは `candidates.jsonl`、確認画面の候補は `candidates-suggested.jsonl` に残す。以前のスキャン結果にも候補を作る場合は、出力フォルダを指定して次を実行する。元のファイルは残り、別名の確認画面ができる。

```powershell
.\.venv\Scripts\python.exe scripts\phone\refine_names.py .crawl-state\phone-import\出力フォルダ名
```

1. 各行の図鑑No・名前・形態を画像と照合し、誤読を直す
2. 同じキャラの形態違いがあれば、その行の「まとめる」を2件以上選ぶ。選択内に「獣神化前」などが1件だけあれば「前形態の名前でまとめる」を押す。前形態が見えないキャラは、1件から選べる「スペース後の名前をキーに設定」で、名前の最後の半角スペースより後ろを行ごとのキーにする。スペースがない行は変更されず選択が残る。必要なら共通キー（例: `三日月宗近`）を入力し「入力キーで設定」を押す。別キャラは別のキーで繰り返す。「まとめる」の選択が残ったままではCSVを書き出せない
3. 正しい行だけ「確認済み」にチェックしてCSVを保存する

同キャラキーは必要なときだけ記入し、空欄なら既存値を残す（新規登録では名前を使う）。未チェック行はCSVに入らない。同じNoを2行確認した場合はCSVを書き出さず、誤読の修正か片方のチェック解除を促す。**既存の同じ図鑑No の名前もCSV取り込みで更新される**ため、確認前に取り込まないこと。

1. 確認済み CSV を `/characters/import` から取り込む
2. 同じ出力フォルダの `list.png` を `/icons/import` から取り込む。No がキャラマスタに入ったので、アイコンと名前が自動で結び付く

複数の一覧画像が重なって同じ図鑑Noのアイコンが出た場合、取り込み画面は明るい1枚を選び、重複分のチェックを外す。手で再チェックしても、保存時に同じNoを二重保存しない。別の回で同じアイコンを再送しても、保存済み画像と内容が完全一致すれば画像ファイルを増やさない。CSVを別々に取り込む場合も、キャラは図鑑Noで更新され、同じNoの行は増えない。

画面右下の件数表示に隠れたマスは、名前候補を取れてもアイコン取り込みでは除外される。スクロール後の次の一覧画像でアイコンを登録する。

形態もOCRの候補なので、右上表示の画像と必ず照合する。読めなければ空欄にする。同キャラキーは自動判定しないため、名前の違う別形態をまとめたい場合は共通のキーを `review.html` で設定する。画面全体やアカウント表示を含む画像は出力しない。

## データモデル

| テーブル | 役割 |
|---|---|
| `fruit_types` | 実の種類マスタ。効果範囲（自身 / パーティ）、重複可否、被り方針の既定値 |
| `fruit_ranks` | 等級マスタ（2級 〜 特級EL） |
| `characters` | キャラマスタ（全ユーザー共有）。`family_key` で形態違いを同キャラ扱い。検索用の正規化列を自動生成。`monster_no` はゲーム内の図鑑No、`dictionary_id` は MONST DICTIONARY のページ番号（両者は一致しない） |
| `character_aliases` | キャラの通称。検索でのみ使う |
| `owned_monsters` | 所持個体。`copy_label` で◯体目を区別。枠数・ラック・役割タグ・メモ |
| `equipped_fruits` | 個体 × スロット × 実 × 等級 |
| `fruit_events` | 装着・取り外し・置換などの履歴 |
| `user_settings` | 同キャラ判定モード（family / character） |
| `user_fruit_policies` | ユーザーごとの被り方針の上書き |
| `v_fruit_duplicates`（view） | 被り検出。方針を反映済み |
| `search_characters()`（関数） | 表記ゆれを吸収したキャラ検索。正規化は `normalize_search_text()` に集約 |

## 設計メモ

- 「被り」は実の種類ごとに意味が違う。パーティ内で最高等級1つしか効かない実（学び・荒稼ぎ・将命削りなど）や絆系は既定で「被りNG」、自身にしか効かない実（友撃・速必殺・ケガ減りなど）は「被りOK」にしている。要検証の解釈なので、マスタの値を直せば挙動が変わる
- キャラマスタは手入力で育てる。wikiや公式サイトからの一括取得は利用規約の確認が要るため未実装。CSVインポート口を用意する予定
- Supabase の型は `src/lib/supabase/database.types.ts`。スキーマ変更後は再生成する

## 今後

- [x] 個体の複製（「＋ もう1体」で◯体目を自動採番。実はコピーしない）
- [x] キャラマスタの CSV インポート / エクスポート（`/characters`。UTF-8 / Shift_JIS 自動判別、日本語ヘッダ可、図鑑Noで upsert）
- [x] 所持データ（個体・実・等級）の CSV インポート / エクスポート（`/monsters/import`、`/monsters/export`。エクスポートした形式をそのまま再取り込み可）
- [x] 被り方針のユーザー上書きUI、同キャラ判定モードの切り替えUI（`/settings`）
- [x] PWA 対応（ホーム画面に追加して単独アプリとして起動。オフライン対応は無し）
- [x] Vercel デプロイ
- [x] キャラアイコン（MONST DICTIONARY から個人利用の範囲で取り込み、アイコンが無いキャラは属性色で代替表示）
- [ ] スクショからの OCR 入力
