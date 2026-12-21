# Architecture

[日本語](../02_SYSTEM_OVERVIEW.md) · [Index](01_README.md) · [Setup](03_SETUP_GUIDE.md)

## Source tree

The Python package lives in [src/elab_doc_sync](../../src/elab_doc_sync/).

| Module | Responsibility |
|---|---|
| `__init__.py`, `__main__.py` | Public exports and the `python -m elab_doc_sync` entry point |
| `cli.py` | Argument parsing, target resolution, orchestration and CLI output |
| `i18n.py` | UI language selection and translated messages |
| `config.py` | YAML parsing, validation, profiles and targets |
| `client.py` | eLabFTW API v2 requests and response handling |
| `sync.py` | Change detection, entry associations, upload and download logic, link conversion and rename detection |
| `merge.py` | Three-way body merges and recognition of conflict markers |
| `safety.py` | Path checks, atomic writes, locks, snapshots and restoration |
| `sync_log.py` | Recording, reading and displaying synchronization history |
| `result.py` | Structured command results, messages and redaction |
| `search.py` | Search filters, pagination, result ordering and entry URLs |
| `mcp_server.py` | Optional stdio interface for MCP clients |
| `update_check.py` | Version checks and optional background upgrades |

The repository also contains `template/` for new projects, `tests/`, `vscode-extension/`, documentation and a `pyproject.toml` that defines dependencies and console entry points. The root `mcp_server.py` serves development workflows. Start the packaged integration with `elab-doc-sync-mcp`.

## Workspace and persistent state

A workspace is rooted at the directory containing its configuration. This example uses one target with a custom attachment directory. Most state files appear only as needed.

```text
lab-notes/
├── docs/                            Markdown documents
├── attachments/                     optional non-image downloads
├── .elab-sync.yaml                  connections and targets
├── .elab-sync-ids/
│   ├── docs/                        state for the docs/ target
│   │   ├── mapping.json             filename to remote ID
│   │   ├── excluded.json            documents excluded by rm
│   │   ├── pending.json             unfinished synchronization work
│   │   ├── <filename>.state.json    hashes, remote signature and links
│   │   ├── <filename>.base          previous remote body for merging
│   │   ├── <filename>.synced        previous local body for diff
│   │   └── <filename>.hash          legacy compatibility files
│   └── sync-log.jsonl               synchronization history
├── .elab-sync-backups/              snapshots before overwriting
├── .elab-sync-operations/           creation records to avoid duplicates
├── .elab-sync-recovery.json         interrupted local transaction
├── .gitignore
└── README.md
```

Each target stores state in the parent of `id_file`. By default the name `notes/weekly/` becomes `.elab-sync-ids/notes_weekly/default.id`. The `default.id` file itself is not created. Keep distinct state directories for different targets. Legacy files can include `.remote_hash`, `.meta_hash` and `.assets_hash`. Local operations may also retain displaced bodies under `.elab-displaced-*/`. The process lock lives under the OS temporary directory in `elab-doc-sync-locks-<uid>/`.

## How a request moves through esync

The CLI loads profiles and targets, selects an API client for each destination and constructs `EachDocsSyncer` instances. Their link maps resolve references across compatible targets. File mutations use `safety.py`. The merge module operates on text and the logging module records completed operations. See the [module reference](06_API_REFERENCE.md) for call-level details.

### Push

1. Load mappings, exclusions, and pending operations. Detect renames and resolve category names once per target.
2. Establish IDs for selected documents. Record new requests before creating entries so an uncertain response does not silently trigger another creation.
3. Upload referenced assets, convert video and document links, and prepare Markdown or HTML. Recheck the remote state, update the entry, and apply configured properties and relationships.
4. Reconcile replaced attachments and save the new state and baselines. An interrupted write can leave partial remote changes. Inspect the status before retrying.

### Pull

1. Read each entry and select its destination. Compare it with the previous synchronization state.
2. Convert HTML or decode escaped Markdown, download eligible assets and convert known entry links back to local paths.
3. If both sides changed, merge the bodies. Back up affected files before replacing them. Save the resulting document, mapping and synchronization state.

See the [sync engine](07_SYNC_ENGINE.md) for detailed behavior.

## Dependencies

The project's [pyproject.toml](../../pyproject.toml) defines requests ≥2.28 for HTTP, idna ≥3 for hostnames, markdown ≥3.4 and markdownify ≥0.11 for body conversion, PyYAML ≥6.0 for configuration, and urllib3 ≥2.0 for transport support. Optional extras install the MCP SDK (`mcp`) or pytest and Hypothesis (`test`).
