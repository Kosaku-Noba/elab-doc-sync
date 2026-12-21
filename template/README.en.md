# Sync Markdown with eLabFTW

This workspace uses [esync](https://github.com/Kosaku-Noba/elab-doc-sync) to synchronize local Markdown files with eLabFTW experiments and resources. Each file corresponds to one entry.

## Getting started

If you just ran `esync init`, the configuration is ready. For a fresh installation, install Python 3.10 or later and [uv](https://docs.astral.sh/uv/), then run the following in your workspace.

```sh
uv tool install --force git+https://github.com/Kosaku-Noba/elab-doc-sync.git
esync --lang en init
```

Set an API key for the intended team in your shell, then check your identity. Use a key with write access for pushes.

```sh
export ELABFTW_API_KEY="your_api_key"
esync whoami
```

In PowerShell, use `$env:ELABFTW_API_KEY = "your_api_key"`. Keep TLS certificate verification enabled.

Check the destination and file pattern in `.elab-sync.yaml`. The defaults use `docs/` and `*.md`. Create a Markdown file there, then preview and push that file.

```sh
esync push --dry-run docs/example.md
esync push docs/example.md
esync status
```

To edit an existing entry, first pull it by ID or link it to a local file. Pushing an untracked file may create a new entry.

## Common commands

| Task | Command |
|---|---|
| Preview all outgoing changes | `esync --dry-run` |
| Push all changes | `esync` |
| Retrieve resources 42 and 43 | `esync pull --id 42 --id 43 --entity items` |
| Retrieve experiment 42 | `esync pull --id 42 --entity experiments` |
| Retrieve changes for a tracked document | `esync pull docs/example.md` |
| Link a local file to an existing entry | `esync link 42 --file example.md` |
| Inspect local and remote changes | `esync diff` |
| Move a document and keep its association | `esync mv docs/old.md docs/new.md` |
| Stop tracking a file but keep both copies | `esync rm docs/example.md` |
| List resources | `esync list` |
| Preview adding a tag | `esync tag --dry-run add reviewed --id 42 --entity items` |
| Create a local file from a template | `esync new --template-id 1` |
| Check tracked entries | `esync verify` |
| List local backups | `esync backup list` |
| Preview a restore | `esync restore BACKUP_ID --dry-run` |
| View English help | `esync --lang en --help` |

Use `--lang en`, `--lang ja` or `--lang auto` before a command. Set `ESYNC_LANG` to select a default language.

## Conflicts and recovery

Use `esync diff` before deciding which version to keep. A normal pull can merge changes on both sides. Resolve any remaining conflict markers in your editor, save and review the file, then push. If an operation fails, inspect the error before continuing. Exit code 1 indicates an operational failure or unresolved conflict. Exit code 2 indicates invalid arguments or configuration.

A forced push or pull overwrites one side. Preview a restore before running `esync restore BACKUP_ID`. Restoring a directory can remove files added after the backup. Restoring a saved remote body extracts JSON for manual review and recovery.

If a new entry's creation is unconfirmed, check eLabFTW first. Use `esync link` for an existing entry. Only use `esync link --new --file example.md` if you confirmed that no matching entry exists.

Keep `.elab-sync.yaml`, `.elab-sync-ids/`, `.elab-sync-backups/`, `.elab-displaced-*/`, `.elab-sync-operations/` and `.elab-sync-recovery.json` out of Git. They can contain credentials and research data. Keep the local tracking and recovery files so esync can use them.
