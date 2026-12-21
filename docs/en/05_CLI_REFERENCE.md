# CLI reference

[日本語](../05_CLI_REFERENCE.md) · [Configuration](04_CONFIGURATION.md) · [Python API](06_API_REFERENCE.md)

The commands `esync` and `elab-doc-sync` invoke the same program. **Running `esync` without a subcommand pushes changes.** Use `esync --help` for help and `esync status` for a read-only inspection.

| Workflow | Commands |
|---|---|
| Set up and check connections | [init](#init), [clone](#clone), [profile](#profile), [whoami](#whoami), [update](#update) |
| Inspect and synchronize | [status](#status), [diff](#diff), [push](#push), [pull](#pull) |
| Manage local tracking | [link](#link), [mv](#mv), [rm](#rm), [verify](#verify), [log](#log), [backup and restore](#backup-and-restore) |
| Find or create documents | [list](#list), [search](#search), [new](#new) |
| Edit entry properties | [tag](#tag), [category](#category), [relate](#relate), [metadata](#metadata), [entity-status](#entity-status) |
| Integrate other tools | [Entry guards](#entry-guards), [MCP](#mcp), [exit codes](#exit-codes) |

## Common options

```sh
esync --lang en --help
esync --lang ja status --help
esync -t Reports push --dry-run
esync push -t Reports --dry-run
esync tag -t Reports --dry-run add reviewed --id 42 --entity items
```

Set `--lang` **before** the subcommand. Other shared flags can generally go before or after the first command name. Place them before nested actions such as `add` or `set`. For `whoami` or `update`, put global options before the command. When repeated on both sides, the later setting takes precedence. Only options meaningful to the command have an effect.

| Option | Purpose |
|---|---|
| `--lang en`, `--lang ja`, `--lang auto` | Choose English, Japanese or automatic selection. `ESYNC_LANG` sets the environment preference. |
| `--version`, `-V` | Print the installed version. Use at the top level. |
| `--help`, `-h` | Show help for the program, a command, or a nested action. |
| `--config PATH`, `-c PATH` | Use a different configuration. Default is `.elab-sync.yaml`. Its parent is the project root. |
| `--target NAME`, `-t NAME` | Select a target by `title` or `docs_dir`. Unscoped bulk operations can affect all targets. Some commands use this option to choose one connection. |
| `--dry-run`, `-n` | Preview supported operations. Some previews still read remote data. |
| `--force`, `-f` | Push the local version, overwrite local content on pull, or allow an existing output file for `new`. |
| `--prune-attachments` | On push only, remove eligible unreferenced non-image uploads. Review the deletion preview first. |

Dry runs are supported for push, pull, clone, rm, mv, link, restore, new, tag add/remove, relate add/remove, metadata set, entity-status set and category set. Previews avoid migrating legacy associations. `init` and `profile add/remove` reject dry runs with exit code 2. Read-only commands do not need a dry run. An update installs software. Do not use `--dry-run` as a general-purpose write blocker.

Resource entries are `items` or `resources`. Experiment entries are `experiments`. Numeric IDs can be reused across types or servers.

## Selecting documents

For push, pull, diff, and rm, supply files, directories, quoted globs using `*`, `?` or `[]`, and/or repeated `--regex PATTERN` arguments. Paths are relative to the working directory. Use quotes to let esync interpret globs. Matching a directory includes eligible documents recursively. Regular expressions search only the filename including its extension. Multiple selectors form a union, and matches are deduplicated. A malformed expression or a selector with no eligible match can stop the operation before any write.

```sh
esync diff docs/a.md docs/b.md
esync push --dry-run docs/subdir
esync push --dry-run 'docs/note*.md'
esync pull --dry-run --regex '^2026-'
esync rm --dry-run 'docs/archive/*'
```

Target directories and their configured patterns constrain the selection. Untracked files may become new entries on push. Files explicitly excluded with `rm` are skipped in broader selections. A push explicitly naming an excluded file fails. Use the dedicated `link --file` convention described [below](#link) for associations.

## Entry guards

For a single selected document in a single target, `push`, `pull` and `mv` can verify the mapping before acting. Use `--expect-id ID` with the optional `--expect-server URL` and `--expect-entity TYPE`. Use the credential-free `server` from `diff --json`. If necessary pass its `selector` to `--target`. An ID is mandatory when using either of the other two guards. A mismatch or ambiguous selection returns code 2. These guards also apply to forced synchronization.

```sh
esync push --target notes --expect-id 42 --expect-server https://elab.example.com --expect-entity items -- docs/a.md
```

`tag`, `relate` and `metadata` accept `--json` and `--expect-article-url URL` before the nested action. Use the entry `url` from `status --json` or `diff --json` to verify the intended target, type and ID. The URL may be absent if esync cannot verify the previously recorded destination. Pull has its own search-result guard described below.

## Status

```sh
esync status
esync status -t Reports --json
```

Status contacts the server. It reports local and remote changes, conflicts, pending operations, uncertain creations, missing baselines, untracked or deleted documents and verification failures. It suggests next steps for each document and identifies changed remote fields. See the [state table](07_SYNC_ENGINE.md#state-inspection).

Run suggested commands from the project root. Quoting targets POSIX shells and PowerShell. An unqualified `esync pull` can act on all targets, even if suggested under one document.

JSON contains `documents` and `recovery_pending`. A document's `selector` names a unique target or is `null`. Its `path` is relative to the configuration directory, absolute for an external location, or `null` for a missing file. Inspect the returned documents even on exit code 1. For backward compatibility, stored and machine-readable state labels may remain Japanese in an English session. Use the structured fields rather than parsing localized messages.

## Diff

```sh
esync diff
esync diff docs/example.md
esync diff --json --bodies docs/example.md
```

Local and remote unified diffs use separate baselines from the last sync. This suppresses differences caused solely by rendering or path conversion. Remote changes also include title, format, category, tags and upload information. Local asset or configuration changes can exist without a body change. A merged but unpushed file can include incoming edits in its local diff.

For records created before v1.0.4, the local baseline may be absent. The direct comparison can include server rewrites until a real push or pull establishes a new baseline. Skipping an unchanged document does not establish one.

`--json` returns `documents` and `has_diff`. Each matching target contributes a result. Rename detection runs in memory and can expose a previous filename and an inherited ID. Use `selector` to disambiguate. Look for `error` before consuming the other fields. Exit code 0 covers both changed and unchanged results. A partial retrieval failure returns 1 and invalid selectors return 2.

| Field | Meaning |
|---|---|
| `local_diff`, `remote_diff`, `direct_diff` | Applicable local, remote, or legacy direct comparison lines. |
| `asset_changes` | Referenced local uploads compared with remote listings. Each has `path`, `name`, and `action` of `add`, `replace`, `missing` or `unverified`. |
| `base_label`, `base_body` | With `--json --bodies`, the previous local version, current remote version for a missing baseline, or empty body for a new entry. |
| `local_body` | Current file body with outer whitespace trimmed. |
| `remote_base_body`, `remote_body` | Previous and current remote bodies when a remote comparison exists. |
| `preview_token` | Opaque token used to check a selected outgoing change before submission. |

Unavailable comparisons omit their body fields, for instance after retrieval errors, missing local files or ambiguous renames. Body and diff output can contain sensitive research text and URLs. Review it before sharing.

## Push

```sh
esync push --dry-run docs/example.md
esync push docs/example.md
esync push -t Reports --dry-run --prune-attachments
```

With no selectors, push processes all eligible files in scope. A path-selected push leaves other changes pending, although rename detection considers the full target. Automatic rename detection requires a unique matching body hash. Use `mv` for a move accompanied by edits.

The first pass establishes entry IDs. The second pass resolves Markdown links, uploads and verifies referenced files, updates the body and applies tags, category and configured relationships. See [push sequence](07_SYNC_ENGINE.md#push-sequence).

- `--force` backs up the remote body and favors the local version. It cannot bypass connection errors, a deleted entry or unresolved esync conflict markers.
- `--expect-preview TOKEN` on a normal one-document push rechecks the reviewed body, referenced files, resolved links and destination. Use `esync push --expect-preview TOKEN --target SELECTOR -- docs/example.md` with fresh values from diff. Combining it with `--dry-run`, `--force` or `--prune-attachments` returns 2. If validation fails, inspect a fresh diff.
- A body containing angle-bracket text such as `array<string>` can lose content when saved by eLabFTW in Markdown mode. esync reports the loss and returns 1. The remote write may have completed. Revise the original local file and push again. Pull cannot recover removed text.
- When a write fails partway through, inspect `esync diff` and the remote entry. Retry a regular push for the same document after resolving the cause. If creation is uncertain, check whether the entry exists before using `link` or `link --new`.

### Attachment replacement and cleanup

Use inline Markdown links to ordinary files inside the project. Avoid hidden paths and symbolic links. Inline code and fenced examples do not upload files. A shared `attachments_dir` does not cause the entire directory to be sent.

When a referenced same-name file changes, push can remove the old, previously referenced version after the document is synchronized, **even without pruning**. The old upload must no longer be referenced. A failed cleanup may leave a warning or pending work. Successful changes to one document are not rolled back when another fails.

`--prune-attachments` can additionally delete remote non-image attachments matching `attachments_pattern` if the configured attachment directory exists, has no same-named file and the body has no protecting reference. Inspect candidate names and IDs with `--dry-run` first. The preview can fail per document. Check errors and remote state before resuming. Deleted remote attachments cannot be recovered from esync's body backups.

## Pull

```sh
esync pull --dry-run
esync pull --id 42 --id 43 --entity items --dry-run
esync pull --id 42 --entity items -t Reports
esync pull --json docs/example.md
```

By default pull refreshes tracked documents. A selector limits retrieval to matching tracked files. An untracked selection returns `untracked`. After a rename, move the association first with `esync mv`. File selectors and `--regex` cannot be combined with `--id` or `--dir`.

| Option | Behavior |
|---|---|
| `--id ID` | Retrieve one entry. Repeat for several. A matching `--entity` is required. |
| `--entity TYPE` | Specify resources or experiments. |
| `--dir DIR` | Select the output directory. Existing target ownership, entity type, URL, API key and TLS options must agree. |
| `--auto` | Choose the highest-scoring target without asking when routing is ambiguous. |
| `--dry-run` | Inspect intended changes, including asset paths, without updating files, settings or state. |
| `--force` | Back up and replace the local version instead of merging. Collision checks remain active. |
| `--json` | Emit per-document results and totals without interactive target selection. Warnings go to stderr. |
| `--expect-id ID` | Check a single selected mapping. See [entry guards](#entry-guards). |
| `--expect-article-url URL` | For one search result, match the entry URL, ID, type and selected connection. Return `existing` and its path if already tracked. |
| `--incoming-only` | On a normal single-file pull with `--expect-id`, require the file still to be pending an incoming update. |
| `--expect-path PATH` | With an ID or article URL guard, verify the destination from the dry-run result. |

**Routing.** Existing associations take precedence. A single compatible target is preferred. For multiple candidates on the same connection, title glob and category matches each contribute 10 points, and matching tags contribute up to 5 points by coverage plus a specificity bonus. Choose interactively or use `--auto`. If multiple connections are possible, name the intended target even in automatic mode. With no matching target, esync may create one from the remote category, first tag or entry type. Check a dry run before bulk retrieval.

**Merging.** Unchanged local files can be refreshed. Local-only changes are preserved. When both sides changed, pull merges against the last remote baseline. With no baseline for a merge, differing regions are marked. Overlapping edits remain between esync markers and return 1. Resolve the marked sections, save, review the diff and push. Existing unresolved markers block regular pull and all pushes. A forced pull replaces even those markers. If an attachment changed differently on both sides, or the merged text might reference a stale file, the operation can stop for review.

**Links and renames.** A changed remote title can rename the local file. Titles containing slash, backslash, colon, question mark, asterisk, angle brackets, double quote, vertical bar or NUL must be corrected on the server. After a successful retrieval, esync can rewrite known article URLs in previously retrieved, unedited documents across targets. Path-selected or article-URL-guarded retrieval narrows rewriting to the documents actually retrieved. Dry runs and `--dir` skip this postprocessing. See [document links](07_SYNC_ENGINE.md#document-links).

**Path collisions.** Bodies and uploads cannot overwrite other tracked documents, other connections' files, or each other, even under `--force`. Avoid overlapping recursive patterns and duplicate basenames. Attachment names are compared case-insensitively on every OS. A previously shared non-image attachment can be reused when its tracked content and the incoming SHA-256 match. Distinct uploads for one entry targeting the same download path can still collide. Missing or damaged ownership records can block writes to that directory. If a batch collides, earlier successful files remain and independent documents can continue. Some collision-safe writes require hard-link support. Concurrently created or edited files can cause a stop. Inspect original and displaced copies before [restoring](#backup-and-restore).

**JSON.** Inspect `documents`, `pulled`, `skipped`, `failed` and `conflict_files`. For `pulled`, `would_pull` and `skipped`, results include target, type, ID, credential-free server URL, conflict flag and path. The planned path accounts for title changes. A skipped edit retains its current location. `untracked` includes target, entity and path. `needs_target` gives the entity and ID. A failed entry can have `error` without `result` or `path`. Check both errors and newly generated conflicts.

## Init

`esync init [--config PATH]` prompts for the base URL, TLS verification, document directory, pattern, entry type and body format. It validates the trimmed URL and uses `each` mode. See [setup](03_SETUP_GUIDE.md).

## Clone

```sh
esync clone --url https://elab.example.com --entity items --id 42 --id 43 --dir trial --dry-run
```

Set `ELABFTW_API_KEY` first. Omit `--dry-run` after inspection to create the workspace. `--entity` defaults to `items` and `--dir` defaults to `elab-clone-<first-ID>`. `--no-verify` disables TLS verification. Keep verification enabled for normal use.

A real clone checks its destination lock and recovery record before URL validation. An invalid URL then returns 2 before creating project files. Avoid credentials in `--url` because the generated configuration retains them even though output masks them. The ignore file is created after retrieval. If interrupted, check the [ignore rules](03_SETUP_GUIDE.md#protect-local-data) before sharing. Document or attachment name collisions can leave a partial clone and exit code 1.

## Update

`esync update` runs a uv tool reinstall from Git. It checks whether a project virtual environment shadows the installed executable. Use `esync --version` to verify the result. If testing a development checkout, reinstall from that checkout when needed. For update notification settings, see [environment variables](04_CONFIGURATION.md#environment-variables).

## Link

```sh
esync link 42 --file note.md --target docs --dry-run
esync link 42 --file note.md --target docs
esync diff docs/note.md
```

`--file` is relative to the selected target's `docs_dir`. Linking records the current remote version as the baseline. Differences in an older local copy are then treated as local edits. Inspect and manually integrate any remote-only text before pushing. Use `esync link --new --file note.md --target docs` only after confirming there is no corresponding remote entry. It permits a later push to create one.

## Mv

```sh
esync mv docs/old.md docs/new.md --dry-run
esync mv docs/old.md docs/new.md
```

Move a file and its association within the same target. The next push updates the remote title as applicable. Paths are relative to the working directory. The [entry guards](#entry-guards) verify the source association.

## Rm

```sh
esync rm docs/note.md --dry-run
esync rm --id 42 --id 43 --entity resources --target Reports --dry-run
esync rm 'docs/archive/*' --local --dry-run
```

Remove the association and synchronization hashes and exclude the filename from subsequent push and status operations. Ordinary pull no longer fetches the removed ID. Remote entries remain. `--local` also deletes selected local Markdown files. It preserves images, other attachments and directories. If any selected file is a symbolic link, even a broken one, `--local` stops before changes.

Directories and matching directory globs select tracked or excluded files recursively. Quote globs to prevent the shell from adding untracked paths. An invalid selector stops the operation. Repeated IDs require `--entity`. Use a target when IDs are ambiguous. Tracking information can be removed even if the local file is missing.

Exclusions persist in `excluded.json`, including after recreating the filename. Explicit pull by ID alone does not clear an exclusion. Use [link](#link) to resume tracking. Before pushing documents that referenced the removed file, replace any remaining local links with the remote URL.

## Backup and restore

```sh
esync backup list
esync restore BACKUP_ID --dry-run
```

After reviewing the preview, `esync restore BACKUP_ID` restores the recorded paths and takes a snapshot immediately before restoration. A directory restore can remove newer files. Copy needed work outside the restore scope first. A saved remote body is extracted as JSON for manual review and reapplication. The command never restores a server entry directly.

A displaced original can be in `.elab-sync-backups/<ID>/displaced/`. Across mounts the backup can contain a copy, with the actual open file retained at `.elab-displaced-*/body`. Check `displaced-location.json` for its project-relative location. When a restore overlaps the displaced file, close the editor, move that file outside the restore scope and preview again. On Windows an open editor may block renaming.

To recover one file from the state just before restoration, find the backup with reason `restore:<restored-ID>`. Open its `manifest.json`, look up the original relative path in `files` and copy the file named by its `sha256` to a separate location. Restore the original filename and inspect it. See [migration and recovery](13_MIGRATION_V1.md#backups-and-restore).

## Verify

`esync verify [-t TARGET]` checks whether each mapped file exists and whether the destination entry is readable using its profile. Inspect the reported issues even if the command exits successfully.

## Log

`esync log [--limit N]` or `esync log -l N` displays the most recent N records from `.elab-sync-ids/sync-log.jsonl` in chronological order. The default is 20.

## Tag

```sh
esync tag list
esync tag -t Reports --json list --id 42 --entity items
esync tag -t Reports --dry-run add reviewed --id 42 --entity items
esync tag -t Reports --dry-run remove draft --id 42 --entity items
```

Supply both `--id` and `--entity` or neither. Without them, all synced documents in scope are affected using each target's profile. A direct ID uses the target connection or the default connection. A missing explicit target for direct mode returns 2. Remove a tag by name. Removing it from the YAML alone does not unassign it from existing entries.

## Category

```sh
esync category list --entity items
esync category show --id 42 --entity items
esync category --dry-run set Protocols --id 42 --entity items
esync category --dry-run set 7 --id 42 --entity experiments
```

List the current API team's categories. The default type is resources. The experiment category listing requires a server supporting experiment categories. Use `show` to inspect a particular entry, including categories absent from the list. `set` accepts a name or numeric ID. An unchanged category succeeds without a write. Select a connection with `-t` before the action.

## Relate

```sh
esync relate list --id 42 --entity items
esync relate --dry-run add 12 15 --to experiments --id 42 --entity items
esync relate --dry-run remove 15 --to experiments --id 42 --entity items
esync relate --dry-run add protocols/setup.md --from experiments/run.md
esync relate list --from experiments/run.md
```

- Put destinations before `--from`. Numeric destinations require `--to items`, `--to resources` or `--to experiments`. Tracked paths, directories and globs can supply destination types. If mixed with IDs, their types must match `--to`.
- Use one or more tracked source paths after `--from`, or a paired `--id` and `--entity`. They are mutually exclusive. Without either form, **all synced documents in scope** are sources.
- A normal scoped bulk operation with no matching target can do nothing successfully. A source path that fails to match or a direct ID with an unknown target fails with 2. Cross-server destinations, mismatched types, missing tracking and changed server/type associations are rejected before submission. Verify the new destination and re-link if necessary.
- Existing additions, absent removals and self-links are skipped. Removing a relationship preserves the destination entry. See [automatic relationships](04_CONFIGURATION.md#relationships).

## Metadata

```sh
esync metadata -t Reports --json get --id 42
esync metadata -t Reports --dry-run set project=A phase=2 --id 42
```

Use a specific target. `--id` takes its type from each selected target and has no `--entity` counterpart. The same ID can affect both experiments and resources on several connections. Without `--id` the command uses all synced entries in scope.

`set` merges string `key=value` pairs into the existing metadata object. An ordinary write can warn and overwrite unreadable metadata. A write guarded by `--expect-article-url` rejects unreadable JSON, values that would lose decimal precision and string replacement of object or array fields.

For an editor integration, read `metadata --json` with the same target and expected URL. Use `entities[0].fields[]` to display the field's `text` and obtain its `token`. Pass `set --id 42 --edit-stdin` with JSON such as `{"key":"owner","value":"B","previous_token":"TOKEN"}`. Supply a nonempty string key and a string value. Omit `previous_token` only for a new key. The existing value is checked again before writing. A concurrent write between the final read and update can still be missed.

## Entity-status

```sh
esync entity-status -t Reports show
esync entity-status -t Reports --dry-run set 2 --id 42
```

The first argument to `set` is the numeric status ID in team settings. With multiple records and no `--id`, an actual modification requires confirmation. With an explicit ID, every matching target can be changed without a prompt. Restrict the target as for [metadata](#metadata).

## List

`esync list [--entity TYPE] [--limit N]` lists resources by default, up to 20 entries. Server limits can reduce the result. Use `esync list -t Experiments --entity experiments --limit 100` for a specified connection and type.

## Search

```sh
esync search calibration
esync search --author me --updated-since 2026-11-01
esync search --entity experiments --author Smith --since 2026-04-01 --until 2026-09-30
esync search --tag report --tag 2026 --category Protocols
esync search calibration --json --body --limit 5
```

Filters combine with AND. Use `-t` to select the connection.

| Input | Meaning |
|---|---|
| Positional keywords | Words joined into one search string for title, body or eLabID. |
| `--entity` | `all` by default, or `items`, `resources`, `experiments`. |
| `--author` | Partial first/last name, `me`, or a numeric user ID. |
| `--since`, `--until` | Inclusive entry dates in YYYY-MM-DD. The entry date is the web form's date, usually the creation date. |
| `--updated-since`, `--updated-until` | Inclusive last-modified date range in YYYY-MM-DD. |
| `--tag` | Repeat for entries containing all selected tags. |
| `--category`, `--status` | Exact case-insensitive name or numeric ID. With IDs select one entity type. |
| `--scope` | `mine`, `team` or `all` readable entries. If omitted, use the server preference. |
| `--order` | `date`, `lastchange`, `title`, `id`, `cat`, `status`, `user`, `rating`, `customid` or `comment`. Combined and modified-date searches default to `lastchange`. |
| `--sort` | `asc` or `desc`. Default descending when esync specifies the order. |
| `--limit`, `--offset` | Page size and skipped records. Defaults are 20 and 0. |
| `--body` | Fetch the Markdown body once per entry. Text mode shows up to 300 characters. JSON includes the full body. |
| `--json` | Return structured results suitable for scripts. |

Text output shows the author, dates, category, status, tags and any known local path. Untracked results include guidance for retrieval. Example JSON with `--body` follows.

```json
{
  "results": [{
    "entity": "items", "id": 42, "title": "Calibration", "author": "A. Smith",
    "userid": 7, "date": "2026-11-02", "created_at": "2026-11-02 10:00:00",
    "modified_at": "2026-11-05 18:12:03", "category": {"id": 4, "title": "Protocols"},
    "status": {"id": 1, "title": "Running"}, "tags": ["report"],
    "url": "https://elab.example.com/database.php?mode=view&id=42",
    "local_path": "docs/Calibration.md", "pull_command": null, "body": "Example"
  }],
  "count": 1, "has_more": false, "next_offset": null, "truncated": false
}
```

`local_path` is relative to the working directory for a tracked document on the same installation. `pull_command` suggests how to retrieve an untracked entry. Check `truncated` before using `next_offset`. A truncated scan may omit records and returns a null next offset even when `has_more` is true for another entity type.

Modified dates are filtered during pagination. A descending `lastchange` scan can stop once entries are too old. Team scope also checks current-team membership locally, excluding entries whose team cannot be established. Resolving the current team is mandatory. Combined results are sorted across types, including pinned entries. Modified-date, team and all-type searches scan at most **5,000 entries per type**, including large offsets. Narrow the server-side search when truncated. A single-type search without these client-side filters can use server offsets directly.

## Profile

```sh
esync profile list
esync profile add team-b --url https://elab.example.com --api-key-env TEAM_B_KEY
esync profile remove team-b
```

`add` accepts either `--api-key KEY` or `--api-key-env NAME`. Prefer the variable name to avoid storing the key in YAML. `--no-verify` disables TLS verification. The profile list reports whether a key is set and whether TLS is verified, masks URL credentials and flags invalid URLs. An invalid URL is rejected before saving. See [connections](04_CONFIGURATION.md#connections).

## Whoami

`esync whoami` checks each profile and shows the user, email, user ID and current team where available. Inspect each connection's error independently of the process exit code.

## New

```sh
esync new --json --list-targets
esync new -t Experiments --list
esync new -t Experiments --template-id 3 --title "Trial 1" --dry-run
```

`new` converts an experiment template to a local Markdown file. Push it separately to create the remote entry. The template name supplies the default title. `--output PATH` or `-o PATH` overrides the default file under the target's `docs_dir`. Without `-t`, the first target supplies the default output directory. `--force` permits replacement of an existing file subject to tracking and collision checks. Choose a different name if another document, association or creation record could cause a collision.

`--json --list-targets` includes empty directories and returns a `profile` and, where unique, a `selector`. Use that selector with `--json --list` or `--json --template-id ID`. Read the created document's `path` from the result.

## MCP

See [MCP setup](../../README.en.md) for the stdio server and configuration. For English tool descriptions, start the server with `elab-doc-sync-mcp --lang en --config /path/to/.elab-sync.yaml`. Its tools share CLI handlers and expose selected arguments through the tool schema. Write tools default to `dry_run: true`. Review the changes before setting it to `false`. Direct paths are relative to the configuration directory, except `link.file` which is relative to the target's document directory. Supply `auto: true` or `dir` for pull. Clone requires `ELABFTW_API_KEY` and a configured default server or startup `--clone-url`. Use the CLI to run setup, update, profile mutations and entity status changes.

## Exit codes

Sync commands return 0 for success or no changes, 1 for conflicts, communication errors or partial failures, and 2 for configuration or argument errors. Status can report 1 when action is needed. Review per-document and per-profile details. For programmatic exceptions, partial results and commands such as `verify` or `whoami`, see the [result contract](06_API_REFERENCE.md#command-results).
