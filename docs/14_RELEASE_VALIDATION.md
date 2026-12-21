# リリース検証

[English](en/14_RELEASE_VALIDATION.md) | 日本語

→ [テスト仕様](11_TEST_SPEC.md) | [要求仕様](10_REQUIREMENTS.md)

v1.0.0 以降の各リリースの検証記録。最新は末尾の v1.4.0。

## v1.0.0（2026-09-15）

### 自動テスト

| 環境 | 結果 |
|---|---|
| Linux / Python 3.10.20 | 385 passed、9 skipped（実機テストは別途実行） |
| Linux / Python 3.12.3 | 385 passed、9 skipped（実機テストは別途実行） |
| Linux / Python 3.14.3 | 385 passed、9 skipped（実機テストは別途実行） |
| Windows / Python 3.12 | CIマトリクスに追加。ローカルでは未実行 |

実機テストは既存6ケースに加え、`tests/test_integration_v1.py` の3ケース（md/html、タグなし記事）を用意しました。wheel/sdistのビルドと、独立環境にwheelをインストールした `esync --help` の起動を確認済みです。

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run pytest -q
```

### eLabFTWとの接続

設定済みサーバーの `/api/v2/info` を読み取り、eLabFTW **5.5.14** を確認しました。ユーザーが許可した設定先で本文（md/html）、画像、添付、競合検出、強制pullとバックアップ復元の実機テスト8件に加え、タグなし記事のCLI経由pull/push・最初のタグ追加1件が通過しました。作成した一時記事はすべてDELETE後の削除済み状態まで確認しています。

```bash
ELABFTW_TEST_CONFIG=/path/to/test-config.yaml UV_CACHE_DIR=/tmp/uv-cache uv run pytest tests/test_integration.py tests/test_integration_v1.py -v
```

このテストは指定先に一時記事を作成・更新し、終了時に削除します。`ELABFTW_TEST_CONFIG` は全9ケースの接続先に適用されます。既存6ケースのみ、設定ファイルを指定せず `ELABFTW_DEMO_API_KEY` でデモサーバーを使用することもできます。`ELABFTW_TEST_JOURNAL` にファイルパスを指定すると作成・削除IDを記録します。

### 正式リリース条件

- 対応Pythonでの単体・CLI・復旧テスト通過。
- wheel/sdistのビルドと、wheelからのCLI起動確認。
- 指定した実機での本文・画像・添付の往復同期確認。
- コミット後レビューの指摘解決。

バージョンを **1.0.0** に更新。wheel/sdistは1.0.0でビルドし、独立環境でwheelからCLIを起動して確認しました。公開・タグ作成はこの検証に含みません。

### 実機で確認した削除仕様

eLabFTW 5.5.14ではDELETE後もGETが成功し、`state=3`（削除済み）を返します。同期クライアントはこれをHTTP 404と同じ「リモート削除」として扱い、通常push・強制pushとも更新を停止します。[eLabFTWの状態定義](https://github.com/elabftw/elabftw/blob/master/src/Enums/State.php)。

### タグなし記事の追加確認

旧0.5.3のpullは `tags: null` を列挙して失敗する経路がありました。1.0.0では空タグを扱い、タグAPIのnull応答も空配列へ正規化します。タグ未指定・null・空文字・空配列を含む回帰テストを追加し、実機ではタグなしの記事をCLI経由で取得・編集・送信した後、最初のタグを追加できることを確認しました。通常の `esync --version` と作業環境のバージョンが一致していることも確認してください。


## v1.0.1 の追加検証（2026-09-18）

今回の変更は `rm` のローカル対象選択（ディレクトリ・glob・ファイル名への正規表現）です。

| 環境 | 結果 |
|---|---|
| Linux / Python 3.10.20 | 411 passed、9 skipped |
| Linux / Python 3.12.3 | 411 passed、9 skipped |
| Linux / Python 3.14.3 | 411 passed、9 skipped |

wheel/sdist のビルドと、独立した Python 3.12 環境への wheel インストール後の `esync --version`（1.0.1）・`esync rm --help` を確認しました。9件のスキップは実機接続テストです。今回はリモートAPI処理に変更がないため実機往復同期は再実行せず、上記 v1.0.0 の実機検証結果を参照します。Windows は GitHub Actions の結果で確認します。


## v1.0.2 の追加検証（2026-10-04）

今回の変更は、eLabFTW 5.5.14 の実運用で報告された次の不具合の修正です。

- 読み取り権限のないカテゴリの名前を解決できない
- eLabFTW による本文の書き換えのため、止まった同期を再開できない
- diff と status で、変わった項目が分からない
- 差し替えた画像の古い版が残る

実機検証の途中で、同じ名前の画像を差し替えても、本文が古い版を指したままになる既存の不具合も見つかり、修正しました。

| 環境 | 結果 |
|---|---|
| Linux / Python 3.10.20 | 429 passed、11 skipped |
| Linux / Python 3.12.3 | 429 passed、11 skipped |
| Linux / Python 3.14.3 | 429 passed、11 skipped |
| 実機（eLabFTW 5.5.14、ユーザーが許可した設定先） | 11 passed |

11件のスキップは実機接続テストです。実機テストには、v1.0.2 で追加した次の2件を含みます。作成した一時記事はすべて、削除後に GET で削除済みであることを確認しました。

- `test_real_resume_after_server_rewrites_body`: 行頭が `>` の本文を送ると、eLabFTW が保存時に本文を書き換えることを確認した。そのうえで、本文の更新後に止めた同期を、通常の push で再開できることを確認した
- `test_real_replaced_image_old_version_is_deleted`: 同じ名前の画像を差し替えると、本文が新しい版を指し、古い版の添付が削除されることを確認した

wheel/sdist のビルドと、独立した Python 3.12 環境への wheel インストール後の `esync --version`（1.0.2）・`esync diff --help`・`esync category --help` を確認しました。

読み取り権限のないカテゴリ（一覧に出ず、個別 GET が 403 になる）は、一時記事では再現できません。利用者の報告にある API 応答を、状態付きのモックで再現してテストしました。Windows は GitHub Actions の結果で確認します。


## v1.0.3 の追加検証（2026-10-05）

今回の変更は、別の PC で `esync pull --id` した文書の文書間リンクが、ローカルのリンクに戻らない不具合の修正です。

| 環境 | 結果 |
|---|---|
| Linux / Python 3.10.20 | 437 passed、11 skipped |
| Linux / Python 3.12.3 | 437 passed、11 skipped |
| Linux / Python 3.14.3 | 437 passed、11 skipped |

wheel/sdist のビルドと、独立した Python 3.12 環境への wheel インストール後の `esync --version`（1.0.3）・`esync pull --help` を確認しました。11件のスキップは実機接続テストです。

実機の記事（読み取りのみ）で、別ターゲットへのリンクが `../elab_docs/%E6...md` のような相対パスのまま保存されていること、HTML 本文の記事 URL（`&amp;id=`）が Markdown 変換後に `&id=` となりローカルのパスへ戻せることを確認しました。変更は本文中のリンクの変換とローカルの状態ファイルに限られ、リモート API の呼び出し方は変えていないため、実機での往復同期はこのリリース作業では実行していません。Windows は GitHub Actions の結果で確認します。


## v1.0.4 の追加検証（2026-10-08）

今回の変更は、利用者から報告された不満点への対応です（カテゴリの事前解決〔#4〕、push の文書指定、pull での 3-way マージと競合マーカー、前回の同期からの変更を表示する diff、状態ごとの次の操作の案内）。

| 環境 | 結果 |
|---|---|
| Linux / Python 3.10.20 | 500 passed、16 skipped |
| Linux / Python 3.12.3 | 500 passed、16 skipped |
| Linux / Python 3.14.3 | 500 passed、16 skipped |
| GitHub Actions（windows-latest / Python 3.12、ubuntu-latest / Python 3.10・3.12・3.14） | 成功 |

16件のスキップは、実機接続テスト 11 件と、PowerShell がない環境で実行しない引用のテスト 5 件です。PowerShell の引用のテストは、GitHub Actions の Windows で実行され、通過しました（`$(...)` や曲がった引用符を含むファイル名が、そのまま 1 つの引数として渡ることを確認）。

wheel/sdist のビルド（新しいモジュール `merge.py` を含む）と、独立した Python 3.12 環境への wheel インストール後の `esync --version`（1.0.4）・`esync push --help`・`esync diff --help` を確認しました。

マージ、diff、案内、カテゴリの事前解決は、状態付きのモック（本文の書き換え、リネーム、削除、複数ターゲットを再現）でテストしました。push で本文を更新する前にカテゴリを解決する順序の変更を含め、実機での往復同期はこのリリース作業では実行していません。

ロケールが ASCII（`LC_ALL=C`、`PYTHONUTF8=0`）の環境では、日本語のファイル名を使う既存のテストが 8 件失敗します。v1.0.3 でも同じ 8 件が失敗するため、このリリースの変更によるものではありません。


## v1.0.5 の追加検証（2026-10-12）

今回の変更は、eLabFTW から pull した Markdown 本文に `&gt;`・`&amp;` が残る問題の修正と、eLabFTW が本文の `<…>`（`array<string>` の `<string>` など）を削除したときの警告です。同期の基準（`.base`）の保存形式も、旧版と互換のまま変えています。

| 環境 | 結果 |
|---|---|
| Linux / Python 3.10 | 507 passed、16 skipped |
| Linux / Python 3.12 | 507 passed、16 skipped |
| Linux / Python 3.14 | 507 passed、16 skipped |

16件のスキップは、実機接続テスト 11 件と、PowerShell がない環境で実行しない引用のテスト 5 件です。Windows は GitHub Actions の結果で確認します。

wheel/sdist のビルドと、独立した Python 3.12 環境への wheel インストール後の `esync --version`（1.0.5）・`esync pull --help` を確認しました。

eLabFTW の保存時の書き換え（`>`・`&` のエスケープ、`<…>` の削除）は、状態付きのモックで再現してテストしました。旧版で保存した基準からのマージ、`body_format` の変更後のマージ、原稿に `&gt;` を文字どおり書いた場合も含みます。実機の eLabFTW との往復同期は、このリリース作業では実行していません。


## v1.1.0 の追加検証（2026-10-20）

今回の変更は、実験ノート・リソースどうしのリンクを操作する `esync relate` と、push 時にリンクを追加するターゲット設定 `links` の追加、`esync tag` がターゲットの接続プロファイルを無視していた問題の修正です。同期状態（`state.json`）にリンクの記録（`links`）を追加しましたが、`links` を設定していないターゲットの状態は変わりません。

| 環境 | 結果 |
|---|---|
| Linux / Python 3.10 | 538 passed、16 skipped |
| Linux / Python 3.12 | 538 passed、16 skipped |
| Linux / Python 3.14 | 538 passed、16 skipped |

16件のスキップは、実機接続テスト 11 件と、PowerShell がない環境で実行しない引用のテスト 5 件です。Windows は GitHub Actions の結果で確認します。

wheel/sdist のビルドと、独立した Python 3.12 環境への wheel インストール後の `esync --version`（1.1.0）・`esync relate --help` を確認しました。

リンクの追加・削除、push 時のリンク追加と再試行、ターゲットごとのプロファイルでの送信は、モックでテストしました。実機の eLabFTW との往復同期は、このリリース作業では実行していません。


## v1.1.1 の追加検証（2026-10-20）

今回の変更は、`esync relate` でリンク元（`--from`）・リンク先を同期済みの文書のパスで指定できるようにしたことです。同期状態の保存形式は変えていません。

| 環境 | 結果 |
|---|---|
| Linux / Python 3.10 | 557 passed、16 skipped |
| Linux / Python 3.12 | 557 passed、16 skipped |
| Linux / Python 3.14 | 557 passed、16 skipped |

16件のスキップは、実機接続テスト 11 件と、PowerShell がない環境で実行しない引用のテスト 5 件です。Windows は GitHub Actions の結果で確認します。

wheel/sdist のビルドと、独立した Python 3.12 環境への wheel インストール後の `esync --version`（1.1.1）・`esync relate add --help` を確認しました。

パスの解決（ファイル・ディレクトリ・glob、空白や階層を含む名前）、ID との混在、送信前の検証（push 前の文書、種別の不一致、別サーバー・同一ホストの別インスタンス、同期後に接続先・種別を変えた文書）で何も送信しないことは、モックでテストしました。実機の eLabFTW との往復同期は、このリリース作業では実行していません。


## v1.1.2 の追加検証（2026-10-20）

今回の変更は、`esync relate --from` がシェルの展開した複数のパスを受け取れるようにした修正です。

| 環境 | 結果 |
|---|---|
| Linux / Python 3.10 | 558 passed、16 skipped |
| Linux / Python 3.12 | 558 passed、16 skipped |
| Linux / Python 3.14 | 558 passed、16 skipped |

16件のスキップは、実機接続テスト 11 件と、PowerShell がない環境で実行しない引用のテスト 5 件です。Windows は GitHub Actions の結果で確認します。

wheel/sdist のビルドと、独立した Python 3.12 環境への wheel インストール後の `esync --version`（1.1.2）・`esync relate add --help` を確認しました。

`--from` に空白を含む複数のパスを続けて書く指定と、`--from` の繰り返しは、CLI の引数解析からモックの送信までテストしました。実機の eLabFTW との往復同期は、このリリース作業では実行していません。


## v1.2.0 の追加検証（2026-10-26）

今回の変更は、GitHub でマージしたプルリクエスト（#5 添付の重複アップロード抑制、#6 更新通知・自動更新）の取り込みです。新機能として、新しいバージョンの公開を知らせる更新通知と、`ELAB_SYNC_AUTO_UPDATE=1` による任意の自動更新を追加しました。修正として、共通オプションをサブコマンドの前に書いても効くようにしたこと、`esync metadata`・`entity-status`・`verify`・`category`・`list`・`new` がターゲットのプロファイルで送信するようにしたこと、`ELABFTW_API_KEY` 設定時に `default` プロファイルの `team` が失われていた問題、`esync init` が作る `.gitignore` の項目追加を含みます。同期状態の保存形式は変えていません。

| 環境 | 結果 |
|---|---|
| Linux / Python 3.12 | 589 passed、16 skipped |

16件のスキップは、実機接続テスト 11 件と、PowerShell がない環境で実行しない引用のテスト 5 件です。Windows は GitHub Actions の結果で確認します。

wheel/sdist のビルドと、独立した Python 3.12 環境への wheel インストール後の `esync --version`（1.2.0）・`esync --help` を確認しました。

更新通知・自動更新の判定（キャッシュ、端末出力時のみ、メジャー更新は通知のみ、同一バージョンへの試行は 1 度だけ、タグ未公開時の再確認間隔）、共通オプションの前置き解釈、各サブコマンドのプロファイル選択、添付の重複アップロード抑制は、モックでテストしました。実機の eLabFTW との往復同期は、このリリース作業では実行していません。


## v1.3.0 の追加検証（2026-11-09）

今回の変更は、`esync search` の追加（PR #8）です。キーワード・作成者・記事の日付・最終更新日・タグ・カテゴリ・ステータス・範囲で eLabFTW のリソース・実験ノートを検索し、人向けの一覧または `--json`（`--body` で本文の Markdown も）で出力します。読み取りだけのコマンドで、同期状態の保存形式は変えていません。

| 環境 | 結果 |
|---|---|
| Linux / Python 3.12 | 612 passed、16 skipped |
| 実機（eLabFTW 5.5 系、ユーザーが許可した設定先、読み取りのみ） | 下記の条件・出力を確認 |

16件のスキップは、実機接続テスト 11 件と、PowerShell がない環境で実行しない引用のテスト 5 件です。Windows は GitHub Actions の結果で確認します。

実機では、キーワード、`--author me`・作成者名、`--since/--until`、`--updated-since/--updated-until`（リソースと実験ノートを更新順に統合）、タグ 2 つとカテゴリ名、`--entity experiments`、`--scope team` の絞り込みと、`--json --body` の本文変換・URL・追跡中の文書の `local_path`・未追跡の記事の `pull_command`、`-t` を付けた取得案内を確認しました。一覧 API が本文を返さないこと、`team`・`is_pinned`・`modified_at` などを返すことも確認しています。ステータスは検証先で使われていないため、名前による絞り込みは実データでは確認していません。

wheel/sdist のビルドと、独立した Python 3.12 環境への wheel インストール後の `esync --version`（1.3.0）・`esync search --help` を確認しました。

## v1.4.0 の追加検証（2026-11-24）

| 対象 | 結果 |
|---|---|
| Linux / Python 3.12、MCP SDK 込み | 849件成功。実機11件、PowerShell 関連5件、Windows の共有アクセス検証1件をスキップ |
| Windows / Python 3.12 | `33de02f` で復元中のディレクトリの改名拒否テストを含め [Windows ジョブが成功](https://github.com/Kosaku-Noba/elab-doc-sync/actions/runs/45310877878/job/138166001439) |
| eLabFTW 実機 | 11件成功。各一時記事の削除後に状態を確認 |
| wheel / sdist | sdist から wheel をビルドし、独立した Python 3.12 環境で wheel と MCP 依存をインストール |

インストールした `esync --version` は 1.4.0 を返しました。`elab-doc-sync-mcp` に stdio クライアントで接続し、30ツールの列挙、`profile_list` の呼び出し、応答に API キーが含まれないことを確認しました。

実機では本文・画像・添付の往復、競合と復元、タグの追加、本文保存後の中断からの再開、画像差し替え後のリンク先と旧版の削除を確認しました。HTML 往復試験で同期直後の状態取得が一度「確認失敗」となりました。単独の再実行と、その後の全11件の実行で通過しました。今回の接続先は引用行の `>` をそのまま保存しました。保存時に本文をエスケープする場合の再開は回帰テストで確認しています。

Issue #18 の統合後に Linux / Python 3.12 で再実行し、MCP SDK 込みで 861 件成功、17 件スキップ。共有ディレクトリを使う 2 ターゲットでの文書指定 push、強制 push での既存添付 ID の再利用、pull 後に編集した CSV の再送、マージ時の添付の両側変更、ダウンロード中に保存した編集の保護を模擬リモートで検証しました。上記の実機 11 件は統合前の結果です。
