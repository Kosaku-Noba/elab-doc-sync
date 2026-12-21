# Requirements and roadmap

[日本語](../10_REQUIREMENTS.md) · [Troubleshooting](09_TROUBLESHOOTING.md) · [Test specification](11_TEST_SPEC.md)

## Implemented requirements

The identifiers below match the original requirements register. For changes beyond that register, see the [changelog](../../CHANGELOG.md) and [CLI reference](05_CLI_REFERENCE.md).

| ID | Implemented feature |
|---|---|
| FR-01 | Push changed documents, select a target with `-t`, preview with `--dry-run` or override with `--force`. |
| FR-02 | Support `each` mode and provide migration guidance for the legacy `merge` mode. |
| FR-03 | Support resources (`items` or `resources`) and experiments (`experiments`). |
| FR-04 | Upload local images and rewrite image URLs. |
| FR-05 | Pull entries from eLabFTW, including by `--id` or with `--force`. |
| FR-06 | Show unified diffs per document for local and remote changes since the last sync. |
| FR-07 | Report synchronization status. |
| FR-08 | Set up a project interactively with `init`. |
| FR-09 | Update the tool, with optional automatic updates. |
| FR-10 | Provide both `esync` and `elab-doc-sync` commands. |
| FR-11 | Detect conflicts by comparing remote hashes and signatures. |
| FR-12 | Clone remote entries into a new project. |
| FR-13 | Record a JSONL sync log and display its contents. |
| FR-15 | Manage tags and metadata from the CLI. |
| FR-16 | Read and change entry status with `entity-status show/set`. |
| FR-17 | Identify the current user and team with `whoami`. |
| FR-18 | Create a document from a template with `new`. |
| FR-19 | List remote entries with `list`. |
| FR-20 | Link a local document to an existing entry with `link`. |
| FR-21 | Verify tracked associations with `verify`. |
| FR-22 | Choose connection profiles for different servers and teams. |
| FR-23 | Route pulls by tags, category and title, with an optional `--auto` choice. |
| FR-24 | Store non-image attachments in `attachments_dir` and support explicit `--prune-attachments`. |
| FR-25 | Choose Markdown or HTML with `body_format` and support MathJax. |
| FR-26 | Manage categories through `category list/show/set` and resolve names before applying categories on push. |
| FR-29 | Untrack by file, directory, glob, `--regex` or ID, optionally deleting the local file with `--local` (v1.0.1). |
| FR-30 | Remove superseded versions of replaced images and attachments (v1.0.2). |
| FR-31 | Convert Markdown links across targets (v1.0.3). |
| FR-32 | Select documents for push and diff (v1.0.4). |
| FR-33 | Perform a three-way merge on pull and mark conflicts (v1.0.4). |
| FR-34 | Suggest commands for each state, including PowerShell-compatible quoting (v1.0.4). |
| FR-35 | Decode HTML entities in Markdown and warn when a server removes `<…>` (v1.0.5). |
| FR-36 | Relate experiments and resources through `relate` and the target's `links` setting (v1.1.0). |
| FR-37 | Select source and destination entries by tracked document path with `relate` (v1.1.1). |

## v1 synchronization guarantees

- Pull refreshes unchanged local files and preserves local-only edits. From v1.0.4, pull merges concurrent body edits and marks overlaps.
- Status compares body, title and attachments on both sides and reports partial failures.
- Backups support local restoration. A forced push saves the previous remote body.
- A failed read never justifies creating a replacement. esync records known creation IDs and uncertain outcomes.
- `mv` preserves associations. `link` clears an exclusion and `link --new` resumes tracking for a new entry.
- Local writes use atomic replacement, a project lock and recovery guidance for interrupted operations.
- Exit codes are `0` for success or no change, `1` for operational failure or conflict, and `2` for invalid configuration or arguments.

See [Release validation](14_RELEASE_VALIDATION.md) for the tested versions and environments.

## Nonfunctional requirements

| ID | Requirement |
|---|---|
| NFR-01 | Prefer environment-provided credentials. Keep local state and credentials out of version control. |
| NFR-02 | Provide actionable diagnostics and defined fallback behavior. |
| NFR-03 | Use hashes to skip redundant updates. |
| NFR-04 | Support Japanese and English presentation while preserving the identity of user content and tracked entries. Use `ESYNC_LANG` or the global `--lang` for the CLI and the VS Code display locale for the extension. |
| NFR-05 | Prefer UTF-8 and fall back to CP932 for legacy configuration files. |

## Roadmap

These features remain unimplemented in the original requirements register.

| Priority | ID | Proposed feature |
|---|---|---|
| Medium | FR-14 | Watch files and synchronize automatically using watchdog. |
| Low | FR-27 | Upload images and attachments in parallel. |
| Low | FR-28 | Wait automatically after HTTP 429 responses. |

## Credentials and local state

Each profile can have its own API key. For the default connection, `ELABFTW_API_KEY` takes precedence over a key in the configuration. If a profile specifies `api_key_env`, only that variable is used. A missing or empty value fails without switching keys. Keep TLS verification enabled. Setting `verify_ssl: false` also suppresses urllib3's `InsecureRequestWarning`. Ignore `.elab-sync-ids/` and the other [local state and recovery files](13_MIGRATION_V1.md#keeping-local-state-private).

## Dependencies

[pyproject.toml](../../pyproject.toml) defines the supported versions. Python 3.10 or later is required.

| Package | Version | Use |
|---|---|---|
| requests | >=2.28 | HTTP requests |
| idna | >=3 | Hostname handling |
| markdown | >=3.4 | Markdown to HTML conversion |
| markdownify | >=0.11 | HTML to Markdown conversion |
| pyyaml | >=6.0 | Configuration files |
| urllib3 | >=2.0 | HTTP transport and TLS warning handling |
| pytest, hypothesis | >=7.0, >=6.0 | Optional `test` dependencies |
| mcp | >=1.30, <2 | Optional `mcp` server dependency |
