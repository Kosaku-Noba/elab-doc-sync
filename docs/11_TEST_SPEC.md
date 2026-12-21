# テスト仕様書

[English](en/11_TEST_SPEC.md) | 日本語

→ [要求仕様](10_REQUIREMENTS.md) | [プロジェクト概要](01_README.md)

## 1. 概要

単体・CLIテストはAPI通信をモックし、`tmp_path` の独立したファイルシステムを使用します。`test_v1.py` では更新内容を保持する擬似サーバーで、操作をまたぐ状態遷移と復旧を検証します。

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run pytest -q
```

実機テストは `test_integration.py`・`test_integration_v1.py` に分離し、`ELABFTW_TEST_CONFIG`（`test_integration.py` は `ELABFTW_DEMO_API_KEY` でも可）が未設定ならスキップします。`ELABFTW_TEST_JOURNAL` にファイルパスを指定すると、作成・削除した ID を記録します。実行すると一時的な記事・添付を作成し、終了時に削除します。

## 2. v1.0の受け入れシナリオ

- ローカルのみ・リモートのみ・両側変更と、タイトルだけの変更。
- 本文・画像・添付・文書間リンク・フラグメント・数式の往復同期。
- 401/403/404/429/500/タイムアウトでの重複作成防止。
- POST結果不明、PATCH前後の通信切断、部分成功と再開。
- 上書き前バックアップ、復元、復元の取消、破損バックアップ、シンボリックリンク拒否。
- 原子的保存の失敗、同時実行、ローカル操作途中の中断と復旧。
- 読み取りコマンドとdry-runの無変更保証。
- mv、rm→link→新規文書追加、復元後に過去の作成IDを忘れないこと。
- 旧ハッシュ・mappingの移行、複数接続先の同一ID、merge拒否、終了コード。

環境別の最新結果は [リリース検証](14_RELEASE_VALIDATION.md) に記録します。以下のカテゴリは既存テストの分類です。

## 3. テストカテゴリ

件数は v1.1.2 時点の pytest の収集数（パラメータ化を展開した数）。合計 574 件で、実機接続 11 件と PowerShell の引用 5 件は環境によりスキップされる。

| ファイル | 件数 | 対象 |
|---|---|---|
| test_cli.py | 136 | CLI の各サブコマンド |
| test_v1.py | 137 | 擬似サーバーでの状態遷移・復旧・v1.0 以降の仕様 |
| test_sync.py | 108 | 同期ロジック・変換関数 |
| test_client.py | 57 | API クライアント |
| test_rm.py | 48 | `esync rm` の対象選択 |
| test_config.py | 36 | 設定の読み込み・検証 |
| test_push_select.py | 18 | 文書を指定した push |
| test_sync_log.py | 13 | 同期ログ |
| test_merge.py | 10 | 3-way マージ |
| test_search.py | 23 | `esync search`（v1.3.0 で追加。表の合計には含まない） |
| test_dry_run_writes.py | 19 | eLabFTW を書き換えるコマンドと `new` の `--dry-run`（v1.3.0 より後に追加。表の合計には含まない） |
| test_command_result.py | 15 | 参照系コマンドの `run_*` が返す `CommandResult`（v1.3.0 より後に追加。表の合計には含まない） |
| test_command_result_remote.py | 15 | eLabFTW を書き換えるコマンドと `new` の `run_*`（v1.3.0 より後に追加。表の合計には含まない） |
| test_integration.py | 6 | 実機（既存） |
| test_integration_v1.py | 5 | 実機（v1.0 以降） |

### 3.1 test_config.py

- 正常な設定ファイルの読み込み（url, api_key, targets）
- 環境変数 `ELABFTW_API_KEY` の優先
- `api_key_env`（優先の順、未設定・空のときは `ELABFTW_API_KEY` に戻らずエラー、名前付きプロファイル、不正な名前で値を出さない）。`esync profile add --api-key-env`・`profile list` は test_cli.py
- バリデーションエラー（URL/API キー/targets 未設定、merge、entity、body_format）
- mode/entity のデフォルト値、`resources` → `items`
- tags/category/links フィールドの読み込みと `links` の検証
- body_format（デフォルト html, 明示 md）
- cp932 フォールバック読み込み・UTF-8 優先・再保存時 UTF-8 化
- profiles セクションのパース、`team` によるプロファイル選択

### 3.2 test_client.py

- リソース・実験ノートの CRUD、削除済み（`state=3`）の 404 扱い
- ファイルアップロード（正常・POST 応答不明時の一覧照合と再送停止・Location による特定・同名添付の選択・URL 取得失敗）
- タグ操作（add/remove/get/untag_by_name、null 応答）
- メタデータ操作（正常/null/不正JSON/list型）
- カテゴリ解決（数値/名前/不存在/一覧にないカテゴリ）
- カテゴリ一覧の取得先（リソースは `resources_categories`、ない場合は `items_types`。実験ノートはチームの `experiments_categories`。テンプレートと ID が重なる場合の解決）
- リンク操作（list_links/add_link/remove_link）
- 汎用エンティティ操作、HTTP エラーハンドリング、verify_ssl=False

### 3.3 test_sync.py

- ユーティリティ関数（_compute_hash, _count_local_images, _md_to_html）
- 同期状態・ハッシュ管理（新規/更新/スキップ/force）
- EachDocsSyncer（複数ファイル同期、一部スキップ、mapping.json）
- 画像・動画・ファイルリンクのアップロードと差し替え（古い版の削除）
- 文書間リンクの変換（別ターゲット、URL エンコード、サブディレクトリ）
- 競合検出、タグ・カテゴリ・`links` の同期と失敗時の扱い
- 添付ファイル、body_format 対応（md/html）、HTML エスケープの復元

### 3.4 test_sync_log.py

- record（正常/複数回/ディレクトリ自動作成/書き込み失敗）
- read_log（正常/limit/壊れた行スキップ/ファイルなし/壊れた UTF-8）
- format_log（正常/空リスト）
- user フィールドの記録

### 3.5 test_cli.py

- push・pull・clone・log・init・update・diff・status
- tag・category・metadata・entity-status・whoami・new・list・link・verify・profile
- relate（ID・パス指定、`--from`、`-t` とプロファイル、送信前の検証）
- 添付ファイル、pull 自動振り分け、次の操作の案内と引用（PowerShell は Windows のみ実行）

### 3.6 test_v1.py

更新内容を保持する擬似サーバーで、操作をまたぐ状態遷移を検証する。

- pull の 3-way マージと競合マーカー、`.base` / `.synced` の保存と旧形式の読み込み
- diff の「ローカルの変更」「eLabFTW 側の変更」
- 未完了の同期の再開（eLabFTW による本文の書き換えを含む）
- 作成結果不明・リモート削除・確認失敗、バックアップと restore
- カテゴリの事前解決、`<…>` の削除検出、`links` の記録と再試行

### 3.7 test_rm.py / test_push_select.py

- ファイル・ディレクトリ・glob・`--regex`・ID の選択、重複の除去、無一致・不正な正規表現の検出（何も変更しない）
- `--local`・`--dry-run`、除外した文書の扱い、指定しなかった文書を取得・送信しないこと

### 3.8 test_merge.py

- 片側だけの変更の取り込み、同じ箇所の変更のマーカー、基準なしのマージ、マーカーに似た行の扱い

### 3.8.1 test_search.py

- 条件から検索パラメータへの変換（`q`・`extended`・`owner`・`cat`・`tags[]`）、値の引用とワイルドカードの無効化、種別をまたぐ ID 指定・逆転した日付の拒否
- `limit`/`offset` と続きの有無、サーバーの offset の利用、走査上限の通知、最終更新日のクライアント側絞り込みと打ち切り（ピン留めを除く）、`all` の統合順（ピン留めが取得枠を使わない）、`--scope team`（チーム不明の記事・ユーザー）
- 取得コマンドへの `-t` の引き継ぎ、ホストとパスの両方が一致する接続先だけの追跡情報
- 人向け出力・`--json`（ローカルパス・取得コマンド・本文）、argparse からの呼び出し

### 3.8.2 test_dry_run_writes.py

- `tag add/remove`・`relate add/remove`・`metadata set`・`category set`・`entity-status set` の `--dry-run` が送信せず予定を表示すること（既存タグ・既存リンクの判定、マージ後のメタデータ）
- `entity-status set --dry-run` が現在のステータスを読み、複数件でも確認の入力を求めないこと、数値でないステータス ID の拒否、`new --dry-run` がファイルを作らないこと
- dry-run で旧形式の共有 `mapping.json` を移行せず、プロジェクトのファイルを変更しないこと
- argparse からの `--dry-run` の受け付けとロックを取らないこと、`init`・`profile add/remove` は従来どおり拒否すること

### 3.8.3 test_command_result.py

- `run_status`・`run_log`・`run_list`・`run_search`・`run_whoami`・`run_verify`・`run_backup`・`run_profile_list` が表示せずに `data` を返すこと
- `whoami`・`profile list` の結果に API キーを含めないこと（接続エラーの例外メッセージを含む）、`redact` の各表記
- `verify` が旧形式の共有 `mapping.json` を移行せず、ファイルを変更しないこと
- CLI が 1 行ずつ表示し、途中で例外になってもそれまでの表示が残ること

### 3.8.4 test_command_result_remote.py

- `run_tag`・`run_relate`・`run_metadata`・`run_category`・`run_entity_status`・`run_new` の `data`（各件の `result`、同期済みでないターゲット）
- 引数の誤りが `warnings` と終了コード 1 になり、`echo` なしでは表示しないこと。CLI では警告が標準エラー出力に出ること
- `metadata set` が `key=value` 以外の指定を読み取り前に拒否すること
- `entity-status set` が `confirm` なしでは複数件を変更せずエラーにすること、確認で中止できること
- 別サーバーの同じ ID を `server` で区別できること、2 台目で失敗したときに例外の `partial_result` から済んだ変更と完了未確認の件（`result` なし）を確認できること（`relate add`・`entity-status set`）

### 3.9 実機テスト（test_integration.py / test_integration_v1.py）

- 画像・添付のアップロードとダウンロードの往復、push→pull→push の冪等性
- md/html の往復・競合・restore、タグなし記事の pull と最初のタグ追加
- 本文保存後にタグ追加が中断した同期の再開、差し替えた画像の古い版の削除。保存時に本文をエスケープする場合の再開は回帰テストで確認する

## 4. テスト環境・方針

### 4.1 依存パッケージ

```toml
[project.optional-dependencies]
test = ["pytest>=7.0"]
```

### 4.2 共通フィクスチャ（`tests/conftest.py`）

| フィクスチャ | 概要 |
|---|---|
| `mock_client` | `ELabFTWClient` の MagicMock。API 呼び出しを全てモック |
| `merge_target` / `each_target` | `TargetConfig` インスタンス（`merge_target` は旧形式の互換テスト用） |
| `docs_dir` | テスト用 Markdown ファイルを配置した `tmp_path/docs/` |
| `sample_config_path` | テスト用 `.elab-sync.yaml` を `tmp_path` に生成 |

実機テストの接続先は `tests/integration_support.py` で決める。

### 4.3 方針

- 単体・CLI テストは eLabFTW API への実通信を行わない（mock または擬似サーバー）
- ファイルシステム操作は `tmp_path`（pytest 組み込み）を使用
- 各テストは独立して実行可能（状態を共有しない）
- 統合テスト（`@pytest.mark.integration`）は実サーバー接続が必要なため通常はスキップ

## 5. テスト実行

```bash
# 全テスト（統合テスト除外）
UV_CACHE_DIR=/tmp/uv-cache uv run pytest -q -m "not integration"

# 特定モジュール
uv run pytest tests/test_cli.py -v

# 実機テスト（接続先の指定が必要。一時記事を作成し、終了時に削除する）
ELABFTW_TEST_CONFIG=/path/to/test-config.yaml UV_CACHE_DIR=/tmp/uv-cache uv run pytest tests/test_integration.py tests/test_integration_v1.py -v
```
