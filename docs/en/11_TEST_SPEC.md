# Test specification

[日本語](../11_TEST_SPEC.md) · [Requirements](10_REQUIREMENTS.md) · [Documentation index](01_README.md)

## Running the tests

Run the following commands from the repository root. The first suite uses mocks and a stateful fake server. Temporary projects live under pytest's `tmp_path`. Individual tests must run independently.

```sh
uv sync --extra test --extra mcp
UV_CACHE_DIR=/tmp/uv-cache uv run --extra test --extra mcp pytest -q -m "not integration"
uv run --extra test --extra mcp pytest tests/test_cli.py -v
```

### Live integration tests

**These tests create, modify and delete temporary entries and attachments.** Use only an authorized test instance. The integration marker separates these cases from the normal suite. Without connection details, they are skipped.

```sh
ELABFTW_TEST_CONFIG=/path/to/test-config.yaml \
  UV_CACHE_DIR=/tmp/uv-cache uv run --extra test --extra mcp pytest \
  tests/test_integration.py tests/test_integration_v1.py -v
```

- `tests/integration_support.py` selects the server. `ELABFTW_TEST_CONFIG` supplies a configuration path for both test modules.
- Only `test_integration.py` also accepts `ELABFTW_DEMO_API_KEY` without a configuration file.
- Optionally set `ELABFTW_TEST_JOURNAL` to a file path for a record of created and deleted IDs.

## Acceptance criteria for v1

1. Distinguish local-only, remote-only, concurrent and title-only edits.
2. Round-trip text, images, attachments, document links, URL fragments and equations.
3. Avoid duplicate creation on HTTP 401, 403, 404, 429 and 500 or a timeout.
4. Recover when a POST outcome is unknown, a connection drops before or after a PATCH, or only part of a batch succeeds.
5. Back up before overwriting. Test restore, undoing a restore, corrupt backups and rejection of symbolic links.
6. Exercise failed atomic writes, concurrent commands, interrupted local changes and recovery.
7. Verify that read-only commands and previews make no project changes.
8. Preserve associations on `mv`. Test untracking, relinking and new documents. Retain previously issued creation IDs across restores.
9. Migrate old hashes and mappings. Separate identical IDs across servers. Reject legacy `merge` mode and check exit codes.

See [Release validation](14_RELEASE_VALIDATION.md) for historical results by environment.

## Coverage by module

The counts in the second column are the historical **v1.1.2** collection after parameter expansion. The total of 574 includes 11 live cases and five PowerShell quoting cases that depend on the environment. The later modules described below are separate from that total.

| Module under `tests/` | v1.1.2 | Coverage |
|---|---:|---|
| `test_cli.py` | 136 | Subcommands, options, target selection, profiles, prompts and suggested commands |
| `test_v1.py` | 137 | State transitions and recovery across operations against a stateful fake server |
| `test_sync.py` | 108 | Synchronization, document conversion and media handling |
| `test_client.py` | 57 | API client and response normalization |
| `test_rm.py` | 48 | Selecting documents for untracking |
| `test_config.py` | 36 | Reading and validating configuration |
| `test_push_select.py` | 18 | Pushing selected documents |
| `test_sync_log.py` | 13 | Recording, reading and displaying sync history |
| `test_merge.py` | 10 | Three-way text merges |
| `test_integration.py` | 6 | Original live round-trip suite |
| `test_integration_v1.py` | 5 | Additional live cases since v1.0 |

### Configuration and API client

- Check URL, credential and target validation. Test `ELABFTW_API_KEY` precedence, explicitly named `api_key_env` variables, empty/missing values, named profiles and invalid variable names without exposing credentials. Exercise `profile add --api-key-env` and `profile list` through the CLI.
- Verify defaults for `mode`, `entity` and `body_format`, the `resources` alias for `items`, valid and invalid relationships, tags and categories. Test UTF-8, CP932 fallback and UTF-8 on save. Cover team-based profile selection.
- Exercise resource and experiment CRUD and handle `state=3` as a deleted entry. Confirm upload ID resolution from `Location`, ambiguous POST outcomes, list reconciliation, same-name attachments and missing URLs.
- Cover null tags, tag removal by name, metadata that is null, malformed or a list, and category resolution by ID/name including absent or unlisted categories. Check the `resources_categories` endpoint with `items_types` fallback, and team `experiments_categories` when template and category IDs overlap.
- Test listing, adding and removing relationships, generic API calls, HTTP failures and the TLS verification setting.

### Synchronization, CLI and local files

- Exercise hashing, local image counts, Markdown conversion, new/changed/skipped/forced documents, per-document mappings and partial target updates. Check image, video and file replacement, removal of old versions, URL-encoded links, nested paths, cross-target links and HTML entity decoding.
- Use a stateful fake server to verify `.base` and `.synced` compatibility, local and remote diffs, conflict detection and three-way merges. Cover edits on only one side, overlapping lines, missing baselines and text resembling markers.
- Test interrupted writes, server-rewritten bodies, unknown creation results, deleted entries, failed checks, backup and restore. Verify category preflight, detection of stripped angle-bracket text, tag failures and link retry records.
- Exercise push, pull, clone, log, init, update, diff, status, tag, category, metadata, entity-status, whoami, new, list, link, verify, profile and relate. Include ID and path selectors, `--from`, routing, attachments, preview and command suggestions. Run PowerShell quoting tests on Windows.
- Check files, directories, globs, regular expressions and explicit IDs. Deduplicate selections. Invalid expressions and unmatched selections must leave the project intact. Ensure excluded and unselected documents are skipped, including with `--local` or `--dry-run` where applicable.
- Check log directory creation, multiple writes, user fields, write failures, record limits, malformed lines, broken UTF-8 and missing or empty logs.

### Later test modules

- **`test_search.py`** (23 cases in the original v1.3.0 record). Test `q`, `extended`, `owner`, `cat` and `tags[]`, literal quoting, wildcards, invalid date ranges and IDs across types. Check pagination, server offsets, scan limits, client-side date filtering, ordering and pinned entries. Verify team filters when team data is missing, correct host/path associations, `-t` in pull suggestions and optional Markdown bodies in JSON.
- **`test_dry_run_writes.py`** (19 recorded cases). Preview tag, relationship, metadata, category, status and template operations. Read current values, detect already-applied changes and reject nonnumeric status IDs. Preview must avoid writes, locks, legacy mapping migration and multi-entry prompts. `init` and `profile add/remove` reject dry-run.
- **`test_command_result.py`** (15 recorded cases). Check structured results for read commands without printing, credential redaction in failures and profiles, read-only verification and incremental CLI output if an exception occurs.
- **`test_command_result_remote.py`** (15 recorded cases). Check per-entry results, warnings, stderr, invalid metadata arguments before reading, explicit multi-entry confirmation, distinct servers sharing IDs and partial results that distinguish completed changes from unknown outcomes.
- **`test_command_result_local.py`**. Check local previews, locking, partial failures, server/profile consistency, collisions between articles and attachments, preservation of edits during downloads and replacement, and recovery across mount points.
- **`test_mcp_server.py`**. Exercise the stdio tool interface, preview and apply behavior, partial failures, clone credentials, destination validation and attachment cleanup previews.

### Live coverage

Check image and attachment upload/download, idempotent push–pull–push, Markdown and HTML round trips, conflict recovery, restore, the first tag on an untagged entry, resuming after a body save and replacing an image. Use a regression fixture to model servers that escape text on save when the live server preserves it.

## Fixtures and isolation

`tests/conftest.py` provides the shared fixtures. The `test` extra installs pytest and Hypothesis. The optional `mcp` extra enables the MCP tests.

| Fixture | Purpose |
|---|---|
| `mock_client` | A `MagicMock` with the `ELabFTWClient` interface and mocked API calls |
| `each_target`, `merge_target` | Current and legacy compatibility instances of `TargetConfig` |
| `docs_dir` | Example documents under `tmp_path/docs/` |
| `sample_config_path` | Temporary `.elab-sync.yaml` |

The shared setup isolates ambient API credentials and update checks. Historical Japanese output assertions run with Japanese selected. Locale-specific tests should select a language explicitly or clear the override to exercise automatic detection. Keep machine-readable values, tracked IDs and user text stable across languages.
