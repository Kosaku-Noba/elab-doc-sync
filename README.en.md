# elab-doc-sync (esync)

[日本語](README.md) | English

**Work with eLabFTW experiments and resources as local Markdown files.**

esync is an independently developed companion tool for [eLabFTW](https://www.elabftw.net/). Use your preferred editor to write research notes, protocols, and documentation, then synchronize them with eLabFTW through its API. You can also retrieve existing entries into local Markdown files and merge edits made on both sides.

The project includes a Python CLI, a VS Code extension, and a Model Context Protocol (MCP) server. It does not replace or require changes to the eLabFTW server.

> This is an English getting-started guide. The existing CLI and VS Code extension currently display Japanese messages; commands and configuration keys are unchanged.

## What you can do

- Push new or changed Markdown documents to experiments or resources and pull existing entries back to your workspace.
- Inspect synchronization status and differences before writing.
- Perform three-way merges using the last synchronized body; resolve conflicting edits in your editor.
- Upload referenced images and attachments, and convert links between tracked Markdown documents and eLabFTW entries in both directions.
- Preserve the association between a local file and its eLabFTW entry when renaming it.
- Search entries, work with experiment templates, tags, categories, entity status, metadata, and relationships.
- Manage multiple targets and connection profiles for different servers or teams.
- Use the VS Code extension to review changes, search entries, and push or pull selected files.
- Integrate workflows with scripts or MCP clients. MCP mutation tools default to dry-run.

## Quick start

### 1. Install

Requirements: Python 3.10 or later and [uv](https://docs.astral.sh/uv/).

```sh
uv tool install --force git+https://github.com/Kosaku-Noba/elab-doc-sync.git
esync --version
```

This installs the current default branch. For a specific release, see [GitHub Releases](https://github.com/Kosaku-Noba/elab-doc-sync/releases).

### 2. Configure a test workspace

Create a directory for your notes and run:

```sh
mkdir lab-notes
cd lab-notes
esync init
```

The interactive setup asks for your eLabFTW URL, TLS certificate verification preference, local Markdown directory, file pattern, destination (resources or experiments), and body format.

Alternatively, create `.elab-sync.yaml` manually:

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

Keep TLS certificate verification enabled. Use the base URL of your instance, including the deployment path if applicable. Choose `entity: items` (or `resources`) for resource entries instead.

Create an API key in your eLabFTW user settings. Use a key with write permissions when synchronizing changes; the key must also have access to the intended team and entries. Set it in your shell:

```sh
export ELABFTW_API_KEY="your_api_key"
esync whoami
```

In PowerShell:

```powershell
$env:ELABFTW_API_KEY = "your_api_key"
esync whoami
```

Do not commit your real API key. The generated configuration and the state/backup files may contain credentials or research records. If `esync init` encounters an existing `.gitignore`, add the following entries yourself:

```gitignore
.elab-sync.yaml
.elab-sync-ids/
.elab-sync-backups/
.elab-displaced-*/
.elab-sync-operations/
.elab-sync-recovery.json
```

If you configure a custom `id_file`, ignore its entire dedicated parent directory as well. Keep the local state and backups for recovery; ignoring them in Git does not mean deleting them.

### 3. Create and synchronize a Markdown document

Create `docs/example.md` in your workspace:

```markdown
# Example experiment

## Objective

Evaluate a new sample preparation workflow.

## Observations

- Record conditions and observations here.
```

First preview the planned operation on a test instance or test entry:

```sh
esync push --dry-run docs/example.md
```

Then create the experiment and check its synchronization state:

```sh
esync push docs/example.md
esync status
```

esync tracks the assigned eLabFTW entry ID so subsequent pushes update the same entry. It skips unchanged documents. For existing entries, pull or explicitly link the corresponding local file before pushing; otherwise a new entry may be created.

### 4. Retrieve and review changes

```sh
esync pull --id 42 --entity experiments --dry-run
esync pull --id 42 --entity experiments
esync status
esync diff
```

Replace 42 with the actual experiment ID. For resources, use `--entity items`. To refresh already tracked documents:

```sh
esync pull
esync diff docs/example.md
```

## Working safely with two-way synchronization

Use `status` and `diff` to decide whether a document needs to be pushed, pulled, or merged.

| State | Action |
|---|---|
| Up to date | No action needed. |
| Local changes / pending push | Review the diff and push the local document. |
| Remote changes / pending pull | Pull the current eLabFTW entry. |
| Both sides changed / conflict | Pull to merge against the last synchronized body; resolve remaining conflict markers, save, review, and push. |
| Unresolved conflict markers | Resolve them before pushing. |
| Missing baseline or interrupted operation | Inspect the diff and recovery records before deciding which version to keep. |
| Remote entry deleted | Confirm the desired action before untracking or creating a new entry. |

A merge does not automatically send the result back to eLabFTW. Review it and run push separately. If the same lines were edited on both sides, both versions remain in the file with conflict markers. A push is blocked while esync conflict markers remain.

```sh
esync status
esync diff docs/example.md
esync pull --dry-run
esync backup list
```

Use `--force` only after deciding which version should prevail: `push --force` takes the local version; `pull --force` takes the remote version. esync saves backup/recovery data before overwrites. A saved remote body is extracted as JSON on restore and must be reviewed and applied manually.

Always preview a restore:

```sh
esync restore BACKUP_ID --dry-run
esync restore BACKUP_ID
```

A restore can cover a whole directory or file, and can remove files created after that backup. Deleted remote attachments cannot be restored from esync's backup. Use a test entry to learn the workflow and keep independent backups of important research data.

## Images, attachments, and links

An image referenced in Markdown can be uploaded when the document is synchronized:

```markdown
![Measurement plot](images/plot.png)
```

For non-image files, configure an attachment directory in your target and reference a particular file using an inline Markdown link:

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

esync uploads referenced attachments rather than every file in the shared attachment directory. It reuses identical, already-uploaded files when possible and may remove an old referenced attachment when replacing it. Review attachment changes before pushing. The optional `--prune-attachments` operation can delete orphaned remote attachments; inspect its dry-run output before considering it.

Local links between tracked Markdown documents are converted to eLabFTW entry links on push and back to local paths on pull, when the destination can be resolved. Files outside the project, hidden paths, and symbolic links are not accepted as upload sources.

## Common commands

| Command | Purpose |
|---|---|
| `esync init` | Create configuration interactively. |
| `esync whoami` | Check the API identity and current team. |
| `esync push [path]` | Create/update entries for selected local documents. Bare `esync` also pushes. |
| `esync pull [path]` | Retrieve tracked entries; use `--id` and `--entity` for other entries. |
| `esync status` | Inspect synchronization state. |
| `esync diff [path]` | Compare local and remote changes against the last sync. |
| `esync search [query]` | Search experiments/resources, optionally using filters and JSON output. |
| `esync list` | List remote entries. |
| `esync clone` | Create a local project from existing entries. |
| `esync link ID --file FILE` | Associate an existing entry with a local file (relative to its target's `docs_dir`). |
| `esync mv OLD NEW` | Rename/move a document while retaining its association. |
| `esync rm PATH` | Stop tracking a document without deleting its remote entry; `--local` also deletes the local file. |
| `esync backup list` / `esync restore ID` | Inspect and restore local backup/recovery data. |
| `esync new --list` | List experiment templates. |
| `esync tag`, `esync category`, `esync relate`, `esync metadata`, `esync entity-status` | Inspect or manage entry properties and links. |
| `esync verify`, `esync log` | Check tracked associations and review synchronization history. |
| `esync profile` | Manage connection profiles. |
| `esync update` | Update the CLI. |

Use `--dry-run` (or `-n`) with supported mutation commands to preview changes, `--config` (or `-c`) to select a configuration file, and `--target` (or `-t`) to select a target. Use `esync COMMAND --help` for command-specific options.

Examples:

```sh
esync push docs/example.md
esync search PCR --json
esync search --author me --updated-since 2026-11-01 --json
esync tag --dry-run add reviewed --id 42 --entity experiments
esync relate list --from docs/example.md
```

For scripts, stop on a failed pull rather than pushing over an unresolved conflict. Exit codes are 0 for success/no change, 1 for operational failure or unresolved conflict, and 2 for invalid configuration or arguments. JSON output is supported by selected commands including `search`, `diff`, and `pull`.

## Multiple targets and profiles

A single workspace can contain separate collections of experiments and resources:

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

The extension uses the installed esync CLI (v1.5.0 or later for extension v0.5.0), with the same configuration and API credentials.

- Search experiments and resources and open or retrieve them as local Markdown.
- See synchronization status for the active file and the whole workspace.
- Inspect body and attachment changes before pushing.
- Pull, merge, and synchronize selected documents in batches.
- Access entry tags, links, metadata, templates, and sync logs.

Install the VSIX from the matching [GitHub release](https://github.com/Kosaku-Noba/elab-doc-sync/releases), using **Extensions: Install from VSIX...** in VS Code. Open the folder containing `.elab-sync.yaml`.

See the [English VS Code guide](vscode-extension/README.en.md) for setup and usage.

## MCP (Model Context Protocol)

For compatible MCP clients, an optional stdio server exposes esync tools for search, status, diff, metadata, entry relationships and synchronization. Mutation tools default to `dry_run: true`.

Clone the repository and install the optional dependency:

```sh
git clone https://github.com/Kosaku-Noba/elab-doc-sync.git
cd elab-doc-sync
uv sync --extra mcp
```

Example client configuration (replace both absolute paths):

```json
{
  "mcpServers": {
    "elab-doc-sync": {
      "command": "uv",
      "args": [
        "run", "--project", "/absolute/path/to/elab-doc-sync",
        "--extra", "mcp", "elab-doc-sync-mcp",
        "--config", "/absolute/path/to/lab-notes/.elab-sync.yaml"
      ]
    }
  }
}
```

Ensure the MCP process can obtain the API key. Inspect the structured tool responses, including exit code, messages and warnings. Only set `dry_run: false` after reviewing the intended changes; a client can otherwise request writes to the configured eLabFTW entries. Start with a test workspace and grant only the permissions needed.

## Documentation and development

This English guide focuses on installation, common workflows and safety. The detailed specifications, release verification, migration and troubleshooting documentation are currently written in Japanese:

- [Configuration reference](docs/04_CONFIGURATION.md)
- [CLI reference](docs/05_CLI_REFERENCE.md)
- [Synchronization engine](docs/07_SYNC_ENGINE.md)
- [Troubleshooting](docs/09_TROUBLESHOOTING.md)
- [Migration and recovery](docs/13_MIGRATION_V1.md)
- [Release validation](docs/14_RELEASE_VALIDATION.md)
- [Changelog](CHANGELOG.md)

Run the non-integration tests without connecting to an eLabFTW instance:

```sh
uv sync --extra test --extra mcp
uv run --extra test --extra mcp pytest -q -m "not integration"
```

## License

MIT (see the [Japanese project README](README.md)).

esync is a third-party companion project, not an official eLabFTW component. Feedback and contributions are welcome.
