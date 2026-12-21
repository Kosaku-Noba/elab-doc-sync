# 要求仕様・ロードマップ

[English](en/10_REQUIREMENTS.md) | 日本語

→ [トラブルシューティング](09_TROUBLESHOOTING.md) | [テスト仕様](11_TEST_SPEC.md)

## 実装済み機能

| ID | 機能 | 状態 |
|---|---|---|
| FR-01 | Push 同期（差分検知、`--force`、`--dry-run`、`-t`） | ✅ |
| FR-02 | 同期モード（eachのみ、mergeは移行案内） | ✅ |
| FR-03 | エンティティ種別（items(resources) / experiments） | ✅ |
| FR-04 | 画像の自動アップロード・URL 書き換え | ✅ |
| FR-05 | Pull（eLabFTW → ローカル、`--id`、`--force`） | ✅ |
| FR-06 | Diff（前回の同期からのローカル・eLabFTW 側の変更を文書ごとに unified diff で表示） | ✅ |
| FR-07 | Status（同期状態確認） | ✅ |
| FR-08 | Init（対話的セットアップ） | ✅ |
| FR-09 | Update（自動更新） | ✅ |
| FR-10 | エイリアス（`esync` / `elab-doc-sync`） | ✅ |
| FR-11 | 競合検出（リモートハッシュ・リモート署名の比較） | ✅ |
| FR-12 | Clone（リモートからプロジェクト構築） | ✅ |
| FR-13 | 同期ログ（JSONL 記録・表示） | ✅ |
| FR-15 | タグ・メタデータ管理（CLI から操作） | ✅ |
| FR-16 | ステータス管理（entity-status show/set） | ✅ |
| FR-17 | マルチユーザー対応（whoami） | ✅ |
| FR-18 | テンプレート機能（new） | ✅ |
| FR-19 | リモート一覧表示（list） | ✅ |
| FR-20 | 手動紐付け（link） | ✅ |
| FR-21 | 整合性チェック（verify） | ✅ |
| FR-22 | 接続プロファイル（複数サーバー/チーム対応） | ✅ |
| FR-23 | Pull 自動振り分け（タグ/カテゴリ/タイトルスコアリング、`--auto`） | ✅ |
| FR-24 | 添付ファイル（attachments_dir, `--prune-attachments`） | ✅ |
| FR-25 | body_format（md/html 選択、MathJax 対応） | ✅ |
| FR-26 | カテゴリ管理（category list/show/set + push 時自動設定、名前の事前解決） | ✅ |
| FR-29 | 追跡解除（rm。ファイル・ディレクトリ・glob・`--regex`・ID、`--local`） | ✅ v1.0.1 |
| FR-30 | 差し替えた画像・添付の古い版の自動削除 | ✅ v1.0.2 |
| FR-31 | 別ターゲットの文書へのリンク変換 | ✅ v1.0.3 |
| FR-32 | 文書を指定した push・diff | ✅ v1.0.4 |
| FR-33 | pull の 3-way マージと競合マーカー | ✅ v1.0.4 |
| FR-34 | 状態ごとの次の操作の案内（PowerShell 対応の引用） | ✅ v1.0.4 |
| FR-35 | Markdown 本文の HTML エスケープの復元と、削除された `<…>` の警告 | ✅ v1.0.5 |
| FR-36 | 実験ノート・リソース間のリンク（`relate`、ターゲット設定 `links`） | ✅ v1.1.0 |
| FR-37 | `relate` のリンク元・リンク先をパスで指定 | ✅ v1.1.1 |

## v1.0の追加・変更

v1.0.1 以降の追加は上表の FR-29〜FR-37 と [CHANGELOG](../CHANGELOG.md) を参照。

| 機能 | 内容 |
|---|---|
| 安全なpull | ローカル未編集は自動更新。両側変更は 3-way マージし、同じ箇所の変更はマーカーで残す |
| 状態確認 | 本文・タイトル・添付の両側比較と部分失敗の表示 |
| バックアップ・restore | ローカル復元と強制push前のリモート本文退避 |
| 通信障害からの復旧 | 取得エラーからの自動再作成を廃止。作成結果不明と既知IDを記録 |
| mv・追跡再開 | 明示的な移動、linkによる除外解除、link --newによる新規追跡再開 |
| ローカル保存 | 原子的なファイル置換、プロセスロック、未完了操作の復旧案内 |
| 終了コード | 成功0、処理失敗1、設定・引数不正2 |

リリース可否は [検証記録](14_RELEASE_VALIDATION.md) を参照してください。

## 非機能要求

| ID | 要求 | 状態 |
|---|---|---|
| NFR-01 | セキュリティ（環境変数優先、`.gitignore` 推奨） | ✅ |
| NFR-02 | エラーハンドリング（英語・日本語メッセージ、フォールバック） | ✅ |
| NFR-03 | 冪等性（ハッシュ比較による不要更新防止） | ✅ |
| NFR-04 | 表示言語を日本語・英語から選択。CLI と MCP は `--lang` または `ESYNC_LANG`、VS Code 拡張はエディターの表示言語を使用 | ✅ |
| NFR-05 | 文字コード（UTF-8 優先、cp932 フォールバック） | ✅ |

## ロードマップ

| 優先度 | ID | 機能 | 概要 | 状態 |
|---|---|---|---|---|
| 中 | FR-14 | Watch | ファイル監視・自動同期（watchdog） | 未実装 |
| 低 | FR-27 | 並列アップロード | 画像・添付ファイルの並列化 | 未実装 |
| 低 | FR-28 | レート制限対応 | 429 レスポンス時の自動待機 | 未実装 |

## セキュリティ考慮事項

- API キーは環境変数 `ELABFTW_API_KEY` を優先（設定ファイルにも記載可能）。ただし `api_key_env` を指定したプロファイルは、その名前の環境変数だけを参照し、未設定・空ならエラー（`ELABFTW_API_KEY`・`api_key` には切り替えない）
- `verify_ssl: false` 設定時、urllib3 の InsecureRequestWarning を抑制
- `.elab-sync-ids/` を `.gitignore` に追加することを推奨
- プロファイルごとに個別の API キーを管理可能

## 依存ライブラリ

`pyproject.toml` の `dependencies` と同じ。テストには `pytest>=7.0`（extra `test`）を使う。

| ライブラリ | バージョン | 用途 |
|---|---|---|
| requests | >=2.28 | HTTP 通信 |
| markdown | >=3.4 | Markdown → HTML 変換 |
| markdownify | >=0.11 | HTML → Markdown 変換（pull 用） |
| pyyaml | >=6.0 | YAML 設定読み込み |
| urllib3 | >=2.0 | SSL 警告制御 |
