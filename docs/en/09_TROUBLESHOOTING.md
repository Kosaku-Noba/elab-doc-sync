# Troubleshooting

[日本語](../09_TROUBLESHOOTING.md) · [Performance](08_PERFORMANCE.md) · [Requirements](10_REQUIREMENTS.md)

## Start with the current state

Run these commands in the project folder. Review the output before sharing it. A diff may include research records, file paths or links containing credentials.

```sh
esync whoami           # Check the API identity and team
esync status           # Check both sides
esync diff             # Review changes since the last sync
esync push --dry-run   # Preview outgoing changes
esync log              # Check previous sync operations
esync verify           # Check tracked entries
```

Use `esync --lang en status` for English messages or `esync --lang ja status` for Japanese. Set `ESYNC_LANG` to `en`, `ja` or `auto` to select a language across commands. Keep entry IDs, paths, configuration keys and API server names unchanged when switching languages.

## Setup and configuration

| Symptom | What to check |
|---|---|
| Missing configuration | Open the folder containing `.elab-sync.yaml`, use `--config` or run `esync init` for a new project. See [Setup](03_SETUP_GUIDE.md). |
| No API key | Set `ELABFTW_API_KEY` in the shell that runs esync or supply the appropriate profile's `api_key` securely. |
| A variable named by `api_key_env` is missing or empty | Set that exact variable in the process environment. There is no fallback to `ELABFTW_API_KEY` or `api_key`. Removing `api_key_env` can select a different credential. Check `whoami` before writing. |
| No URL or targets | Check the base URL in `elabftw.url` or the selected profile, and define at least one target under `targets`. |
| Missing connection profile | Compare the target's `profile` with `esync profile list`. |
| No target matches `-t` | Use a configured `title` or `docs_dir`. This also selects the connection when using an explicit ID with `tag` or `relate`. |
| Unsupported sync mode | v1 supports `each` only. See [Moving from merge](13_MIGRATION_V1.md#moving-from-merge). |
| Invalid body format | Use `body_format: md` or `body_format: html`. |
| Invalid relationship configuration | Use keys `experiments`, `items` or `resources` under `links`, with lists of positive integer IDs. |
| No matching documents | Check `docs_dir`, the target's `pattern` and the actual paths of your Markdown files. |
| Pull chooses the wrong folder | Check `title_pattern`, `category` and `tags`. Omit `--auto` to choose interactively when ambiguous, or specify a path with `esync pull --id 42 --entity items --dir output/`. If several connections match, specify `--target`. |

### An update appears to have no effect

A project virtual environment may contain an older executable that takes precedence over the one installed by `uv tool`. Check which program the shell uses.

```powershell
Get-Command esync | Select-Object -ExpandProperty Source
```

```sh
command -v esync
```

If this points into the project's `.venv` and esync is an unintended extra installation, run `uv sync` in that project to remove extraneous packages. Keep a user-level CLI installation separate from the project's dependency list. Open a new terminal and run `esync --version`.

## Synchronization and recovery

| Symptom | Action |
|---|---|
| Both copies changed | Check `esync diff`. Run `esync pull` to merge, resolve any overlapping edits locally and review before pushing. |
| Unresolved markers | Keep the intended text and remove all marker lines, including `<<<<<<< ローカル`, `=======` and `>>>>>>> eLabFTW #42`. Save and review the diff. Even a forced push blocks unresolved esync markers. |
| Entry deleted remotely | A deleted entry can return `state=3` on eLabFTW 5.5. Push will not recreate it. Untrack the document with `rm`. To create a replacement, deliberately resume with `link --new --file FILE` and push. |
| Unknown result after creation | Look in `esync list` and the eLabFTW web UI. Use `link ID --file FILE` if it exists. Use `link --new` only after ruling out an existing entry. |
| Ambiguous rename | Specify both paths with `esync mv OLD NEW`, especially if you edited the body too. Use `rm` only for tracking you intend to drop. |
| Category name unavailable | The list API may omit categories belonging to other teams or inaccessible categories. Find an existing entry in that category and use `esync category show --id 42 --entity items`, replacing the ID and type. Configure the numeric category ID. Other documents that do not need this category can still sync. |
| Adding a relationship fails | Confirm the destination ID and permissions. The body, tags and category may already be on the server. Check the result before retrying. |
| Another process holds the project lock | Wait for the active process to exit, then retry. |
| An interrupted local change requires recovery | Preview the listed backup with `esync restore BACKUP_ID --dry-run`. Check the scope and preserve any later edits before restoring. |

**Force operations overwrite one side.** Use `pull --force` only to keep the remote version or `push --force` to keep the local version after reviewing both. See [Migration and recovery](13_MIGRATION_V1.md) for incomplete syncs, unknown creation results and restore scope.

## Connectivity and attachments

- **TLS certificate failures.** Check the configured host and certificate chain. For a private CA, arrange trust in the appropriate CA certificate. The `verify_ssl` option is available under `elabftw` and per profile. Setting it to `false` disables certificate verification and suppresses the warning. Keep verification enabled for normal use.
- **Timeouts and ambiguous upload responses.** Normal requests use a 30-second timeout and uploads use 60 seconds. After a timeout, lost connection, 5xx response or redirect during upload, esync compares the before/after attachment lists. It continues only if the new ID, filename and SHA-256 identify the upload uniquely. Otherwise it stops automatic retries. Inspect `esync diff` and the entry's attachments before retrying.
- **Missing images.** Check the local path relative to the document directory and project root. Keep actual files inside the project, outside hidden directories and away from symlinks.
- **Upload failure.** Check the server's file size limit and your permissions. Back up any attachment you need before replacing or pruning it.

## Body text and links

**Text inside angle brackets disappears.** In Markdown mode some eLabFTW installations interpret text such as `array<string>` as HTML and remove the bracketed part even inside a code span. A pull cannot recover the deleted text. Edit the original local file to use an alternative like `array of strings`, review it, then push again.

**Escaped text remains after pull.** Files pulled by v1.0.4 or earlier may still contain `&gt;` or `&amp;`. Since v1.0.5, pull decodes these entities, but it skips unchanged documents. Save any local edits elsewhere before refreshing a specific entry with `esync pull --id 42 --entity items --force`.

**An eLabFTW entry contains a relative path to another target.** Older versions through v1.0.2 could leave links like `../other_dir/note.md` unchanged. Verify that the destination is tracked on the same instance. Push the source document again using v1.0.3 or later. For an unchanged source, first inspect the remote copy before considering `esync push --force docs/note.md`.
