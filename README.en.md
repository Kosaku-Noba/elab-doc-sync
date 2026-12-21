# elab-doc-sync (esync)

[日本語](README.md) | English

**Work with eLabFTW experiments and resources as local Markdown files.**

esync is an independently developed companion tool for [eLabFTW](https://www.elabftw.net/). Use your preferred editor to write research notes, protocols, and documentation, then synchronize them with eLabFTW through its API. You can also retrieve existing entries into local Markdown files and merge edits made on both sides.

The Python CLI, VS Code extension and optional Model Context Protocol (MCP) server support English and Japanese. They use the eLabFTW API without requiring server changes.

[Quick start](#quick-start) · [Language settings](#language-settings) · [English documentation](docs/en/01_README.md) · [VS Code](vscode-extension/README.en.md)

## What you can do

- Push new or changed Markdown documents to experiments or resources and pull existing entries back to your workspace.
- Inspect synchronization status and differences before writing.
- Use the last synchronized body for three-way merges and resolve overlapping edits in your editor.
- Upload referenced images and attachments, and convert links between tracked Markdown documents and eLabFTW entries in both directions.
- Preserve the association between a local file and its eLabFTW entry when renaming it.
- Search entries, work with experiment templates, tags, categories, entity status, metadata, and relationships.
- Manage multiple targets and connection profiles for different servers or teams.
- Use the VS Code extension to review changes, search entries, and push or pull selected files.
- Integrate workflows with scripts or MCP clients. MCP mutation tools default to dry-run.

## Quick start

### 1. Install

Install Python 3.10 or later, Git and [uv](https://docs.astral.sh/uv/).

```sh
uv tool install git+https://github.com/Kosaku-Noba/elab-doc-sync.git
esync --version
```

This installs the default branch. To install a specific checkout, run `uv tool install .` from its repository root instead. If you already have esync installed, use `uv run esync --lang en --help` inside the checkout to try its CLI without replacing your installation.

#### Language settings

The CLI and MCP server accept `--lang en`, `--lang ja` and `--lang auto`. Put the option before the CLI subcommand. Without the option, esync reads `ESYNC_LANG`, then uses the system locale. Automatic selection uses Japanese for a Japanese locale and English otherwise.

```sh
esync --lang en --help
esync --lang ja status --help
```

To set a default for a shell session, use `export ESYNC_LANG=en` or `$env:ESYNC_LANG = "en"` in PowerShell. **Bare `esync` and `esync --lang en` both push changes.** Use `--help` to inspect commands or `--dry-run` to preview a push.

Language selection changes the interface and generated workspace README. It leaves your documents, filenames, configuration keys and entry associations intact. For compatibility with existing workspaces and clients, some machine-readable values such as JSON sync states remain in Japanese. The local conflict marker `<<<<<<< ローカル` means “local”.

### 2. Configure a test workspace

Create a directory for your notes, then start the setup wizard.

```sh
mkdir lab-notes
cd lab-notes
esync init
```

Enter your eLabFTW base URL, including any deployment path. Keep TLS certificate verification enabled. For this example, accept `docs/` and `*.md`, select **`experiments`** as the destination and accept the Markdown format (`md`). The default destination, `items`, creates resources.

If you prefer manual setup, create the `docs/` directory and save the following as `.elab-sync.yaml` with your own base URL.

```yaml
elabftw:
  url: "https://your-elabftw.example.com"
  verify_ssl: true

targets:
  - title: "Experiment notes"
    docs_dir: "docs/"
    pattern: "*.md"
    entity: experiments
    mode: each
    body_format: md
```

Create an API key in your eLabFTW user settings for the intended team. Pushes require write permission. Make the key available to esync in your shell, keeping real credentials out of command history and shared logs. Run `esync whoami` and verify the user and team.

In Bash, use a masked prompt.

```bash
read -rsp "eLabFTW API key: " ELABFTW_API_KEY
echo
export ELABFTW_API_KEY
esync whoami
```

In PowerShell versions that support `-MaskInput`, use a masked prompt.

```powershell
$env:ELABFTW_API_KEY = Read-Host "eLabFTW API key" -MaskInput
esync whoami
```

Do not commit your real API key. The generated configuration and the state/backup files may contain credentials or research records. If you configured the workspace manually or `esync init` found an existing `.gitignore`, add these entries yourself.

```gitignore
.elab-sync.yaml
.elab-sync-ids/
.elab-sync-backups/
.elab-displaced-*/
.elab-sync-operations/
.elab-sync-recovery.json
```

If you configure a custom `id_file`, ignore its entire dedicated parent directory as well. Keep local copies of state files and backups for recovery.

### 3. Create and synchronize a Markdown document

Create a new file named `docs/example.md` in your test workspace.

```markdown
# Example experiment

## Objective

Evaluate a new sample preparation workflow.

## Observations

- Record conditions and observations here.
```

Preview the operation. Confirm that the file will create a new experiment on the intended test instance.

```sh
esync push --dry-run docs/example.md
```

When the destination is correct, create the experiment and check its synchronization state.

```sh
esync push docs/example.md
esync status
```

esync tracks the assigned eLabFTW entry ID so subsequent pushes update the same entry. It skips unchanged documents.

**For an existing entry**, pull it before editing. If you already have a local copy, `esync link` can associate the two. Linking takes the current remote body as the baseline, so a stale local copy can overwrite newer remote edits on your next push. Run `esync diff` after linking and reconcile differences first.

### 4. Retrieve and review changes

Edit the test experiment in eLabFTW and save it. Check the difference and preview a pull of the tracked file.

```sh
esync diff docs/example.md
esync pull --dry-run docs/example.md
```

After reviewing the preview, pull the file and check its status.

```sh
esync pull docs/example.md
esync status
```

To retrieve another experiment, replace 42 with its actual ID. For resources, use `--entity items`. Check the destination in the preview before running `esync pull --id 42 --entity experiments` with your chosen ID.

```sh
esync pull --id 42 --entity experiments --dry-run
```

## Working safely with two-way synchronization

Use `status` and `diff` to decide whether a document needs to be pushed, pulled, or merged.

| State | Action |
|---|---|
| Up to date | No action needed. |
| Pending push | Review the diff and push the local document. |
| Pending pull | Pull the current eLabFTW entry. |
| Conflict | Pull to merge against the last synchronized body. Resolve remaining conflict markers, save, review, and push. |
| Unresolved conflict markers | Resolve them before pushing. |
| Missing baseline / Incomplete sync | Inspect the diff and recovery records before deciding which version to keep. |
| Deleted on server | Confirm the desired action before untracking or creating a new entry. |

A merge does not automatically send the result back to eLabFTW. Review it and run push separately. If the same lines were edited on both sides, both versions remain in the file with conflict markers. A push is blocked while esync conflict markers remain.

```sh
esync status
esync diff docs/example.md
esync pull --dry-run
esync backup list
```

Use `--force` only after deciding which version should prevail. A forced push takes the local version and a forced pull takes the remote version. Limit the operation to the intended document. esync saves backup/recovery data before overwrites. A saved remote body is extracted as JSON on restore and must be reviewed and applied manually.

Preview a restore with `esync restore BACKUP_ID --dry-run`. A restore can cover a whole directory or file and can remove files created after that backup. Copy any later edits outside the affected paths before running `esync restore BACKUP_ID`. Deleted remote attachments cannot be restored from esync's backup. Use a test entry to learn the workflow and keep independent backups of important research data.

## Images, attachments, and links

A document in `docs/` can reference an image stored in `docs/images/`.

```markdown
![Measurement plot](images/plot.png)
```

For non-image files, add `attachments_dir` to your existing target and reference individual files using inline Markdown links. The example uses `attachments/results.csv` and a document in `docs/`.

```yaml
targets:
  - docs_dir: "docs/"
    attachments_dir: "attachments/"
    entity: experiments
    body_format: md
```

```markdown
[Measurement data](../attachments/results.csv)
```

esync uploads the attachments referenced by each document. It reuses identical uploads when possible. **Replacing a referenced file can delete the old remote attachment even on a regular push.** Review attachment changes before pushing. The optional `--prune-attachments` flag can also delete unreferenced non-image attachments. Inspect the candidates with `esync push --dry-run --prune-attachments docs/example.md` before considering it.

Local links between tracked Markdown documents are converted to eLabFTW entry links on push and back to local paths on pull, when the destination can be resolved. Files outside the project, hidden paths, and symbolic links are not accepted as upload sources.

## Common commands

| Command | Purpose |
|---|---|
| `esync init` | Create configuration interactively. |
| `esync whoami` | Check the API identity and current team. |
| `esync push [path]` | Create/update entries for selected local documents. Bare `esync` also pushes. |
| `esync pull [path]` | Retrieve tracked entries. Use `--id` and `--entity` for other entries. |
| `esync status` | Inspect synchronization state. |
| `esync diff [path]` | Compare local and remote changes against the last sync. |
| `esync search [query]` | Search experiments/resources, optionally using filters and JSON output. |
| `esync list` | List remote entries. |
| `esync clone` | Create a local project from existing entries. |
| `esync link ID --file FILE` | Associate an existing entry with a local file (relative to its target's `docs_dir`). |
| `esync mv OLD NEW` | Rename/move a document while retaining its association. |
| `esync rm PATH` | Stop tracking a document without deleting its remote entry. The flag `--local` also deletes the local file. |
| `esync backup list` / `esync restore ID` | Inspect and restore local backup/recovery data. |
| `esync new --list` | List experiment templates. |
| `esync tag`, `esync category`, `esync relate`, `esync metadata`, `esync entity-status` | Inspect or manage entry properties and links. |
| `esync verify`, `esync log` | Check tracked associations and review synchronization history. |
| `esync profile` | Manage connection profiles. |
| `esync update` | Update the CLI. |

Use `--dry-run` (or `-n`) with supported mutation commands to preview changes, `--config` (or `-c`) to select a configuration file, and `--target` (or `-t`) to select a target. Use `esync COMMAND --help` for command-specific options.

These examples preview changes and inspect existing entries.

```sh
esync push --dry-run docs/example.md
esync search PCR --json
esync search --author me --updated-since 2026-11-01 --json
esync tag --dry-run add reviewed --id 42 --entity experiments
esync relate list --from docs/example.md
```

In scripts, stop on a failed pull and inspect any unresolved conflict before pushing. Exit codes are 0 for success/no change, 1 for operational failure or unresolved conflict, and 2 for invalid configuration or arguments. JSON output is supported by selected commands including `search`, `diff`, and `pull`.

## Multiple targets and profiles

A single workspace can contain separate collections of experiments and resources.

```yaml
elabftw:
  url: "https://your-elabftw.example.com"
  verify_ssl: true
targets:
  - title: Experiments
    docs_dir: "experiments/"
    entity: experiments
    body_format: md
  - title: Protocols
    docs_dir: "protocols/"
    entity: items
    body_format: md
    tags: ["protocol"]
```

Select a target using, for example, `esync -t Protocols push --dry-run`. Connection profiles allow different targets to use different team-specific API keys or server URLs. A named profile can use `api_key_env` to specify the name of the environment variable containing its key. Never share synchronization-state directories between computers.

## VS Code

The extension follows the VS Code display language and passes it to the installed esync CLI. It uses the same configuration and API credentials as the terminal. For bilingual support in both, use the extension and CLI from the same revision.

- Search experiments and resources and open or retrieve them as local Markdown.
- See synchronization status for the active file and the whole workspace.
- Inspect body and attachment changes before pushing.
- Push or pull selected documents in batches and resolve conflicts individually.
- Access entry tags, links, metadata, templates, and sync logs.

Follow the [English VS Code guide](vscode-extension/README.en.md) to build or obtain the VSIX. In VS Code, run **Extensions: Install from VSIX...** and open the folder containing `.elab-sync.yaml`.

## MCP (Model Context Protocol)

For compatible MCP clients, an optional stdio server exposes esync tools for search, status, diff, metadata, entry relationships and synchronization. Mutation tools default to `dry_run: true`.

Clone the repository if needed, then install the optional dependency in the checkout you intend to run.

```sh
git clone https://github.com/Kosaku-Noba/elab-doc-sync.git
cd elab-doc-sync
uv sync --extra mcp
```

In your client configuration, replace both absolute paths. The first selects the source checkout and the second selects your sync project. The example requests English tool descriptions and messages. Restart the server after changing the language.

```json
{
  "mcpServers": {
    "elab-doc-sync": {
      "command": "uv",
      "args": [
        "run", "--project", "/absolute/path/to/elab-doc-sync",
        "--extra", "mcp", "elab-doc-sync-mcp",
        "--lang", "en",
        "--config", "/absolute/path/to/lab-notes/.elab-sync.yaml"
      ]
    }
  }
}
```

Ensure the MCP process can obtain the API key. Start with a test workspace and grant only the permissions needed. The client can request writes by setting `dry_run: false`. Review the intended changes, including the IDs and targets, before authorizing writes. In particular, omitting the entry ID and type from tag operations can affect all synced entries in scope. Check the exit code, messages and warnings in each tool response.

## Documentation and development

The [English documentation index](docs/en/01_README.md) covers setup, reference material, design decisions and verification.

- [Configuration reference](docs/en/04_CONFIGURATION.md)
- [CLI reference](docs/en/05_CLI_REFERENCE.md)
- [Synchronization engine](docs/en/07_SYNC_ENGINE.md)
- [Troubleshooting](docs/en/09_TROUBLESHOOTING.md)
- [Migration and recovery](docs/en/13_MIGRATION_V1.md)
- [Release validation](docs/en/14_RELEASE_VALIDATION.md)
- [Changelog in Japanese](CHANGELOG.md)

Run the non-integration tests from the repository root. These do not require an eLabFTW instance.

```sh
uv sync --extra test --extra mcp
uv run --extra test --extra mcp pytest -q -m "not integration"
```

## License

MIT (see the [Japanese project README](README.md)).

esync is an independent community project. Feedback and contributions are welcome.
