# esync for eLabFTW — VS Code extension

[日本語](README.md) | [English CLI guide](../README.en.md)

Work with eLabFTW experiments and resources directly from a local Markdown workspace. The extension wraps the esync CLI rather than implementing a separate synchronization engine.

## Install

1. Install the CLI following the [English guide](../README.en.md), and verify `esync --version`. Extension v0.5.0 requires esync v1.5.0 or later.
2. Download the matching VSIX from [GitHub Releases](https://github.com/Kosaku-Noba/elab-doc-sync/releases). In VS Code 1.85 or later, open the Command Palette and choose **Extensions: Install from VSIX...**.
3. Open a trusted workspace folder containing `.elab-sync.yaml`. The extension uses the CLI's connection profiles and API keys. If the CLI is not on PATH, set `esync.executable` to its absolute executable path. Environment variables must be accessible to the extension host.

## Typical workflow

1. Select the esync icon in the Activity Bar to inspect the active Markdown document and the project-wide synchronization list.
2. Review the destination server, target, article type and ID (or whether a new entry will be created). Search existing eLabFTW entries to open them or retrieve them as Markdown.
3. For a changed local document, open the diff. Review its body and the images/attachments that will be added or replaced before submitting the push.
4. For a changed remote document, choose pull. If both sides changed, review the merge result; resolve any conflict markers and save before pushing.
5. Select several documents from the project synchronization list for batch push/pull. Conflicts are handled individually; if the batch stops, inspect the esync output channel for completed operations.

The active-file status is also shown in the status bar, and the Explorer can display status decorations.

## Current Japanese UI labels

The Japanese labels below will help English-speaking users identify the main commands and views in the existing extension.

| Japanese label | Meaning |
|---|---|
| 開いている文書 | Active document |
| プロジェクト全体の同期一覧 | Project synchronization list |
| 記事を検索 | Search entries |
| 差分を確認 | Review diff |
| 送信する変更を確認 | Review outgoing changes |
| eLabFTW に送信 | Push to eLabFTW |
| eLabFTW から取り込む | Pull from eLabFTW |
| 両方の変更をマージする | Merge both sides' changes |
| 文書を選んで送信・取得 | Select documents to push/pull |
| まとめて実行 | Execute selected operations |
| 同期ログを表示 | Show synchronization log |
| テンプレートから新規文書を作成 | Create a document from a template |

See the [illustrated Japanese guide](docs/guide.md) for screenshots of the extension.

## Safety and troubleshooting

- The extension refreshes the diff immediately before pushing. If the file, references or configuration change, review a fresh diff.
- A conflict or pending remote change must be resolved before a regular push. Force operations overwrite the selected side; review the destination and recovery data first.
- Wait for status refreshes to complete. Previously displayed status can be stale if the latest request fails.
- A CLI timeout is configurable via `esync.timeoutSeconds` (default 120 seconds, 0 disables the timeout). A push cannot be cancelled once writes have started.
- CLI warnings and errors appear in the esync output channel.
- When changing API servers or entry types, check tracked entry associations before writing.
- Preview restores using `esync restore BACKUP_ID --dry-run`; a restore can affect an entire directory.
- Use a test instance or test entry for initial trials.

## Build from source

Node.js 22.12.0 or later is required to package the extension. In this directory:

```sh
npm ci
npm run check
npm test
npm run package
```

The VSIX is generated under `dist/`. On headless Linux, tests can be run using `xvfb-run -a npm test`. See the [Japanese extension README](README.md) for details on development, distribution, timeouts, metadata and recovery.
