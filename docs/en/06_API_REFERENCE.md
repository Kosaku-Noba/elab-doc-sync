# Python API and command results

[日本語](../06_API_REFERENCE.md) · [CLI](05_CLI_REFERENCE.md) · [Sync engine](07_SYNC_ENGINE.md) · [HTTP endpoints](08_PERFORMANCE.md)

esync is designed for a single-process, single-threaded CLI. The top-level package exports `ELabFTWClient`, `EachDocsSyncer`, `ConflictError`, `load_config`, `Config`, `TargetConfig` and `sync_log`. Importing the package briefly calls `os.umask()` to cache the process setting. Treat other symbols, especially underscore-prefixed helpers, as implementation details subject to change. The links below point to the Python implementation.

## [Synchronization](../../src/elab_doc_sync/sync.py)

`EachDocsSyncer(client, target, project_root)` manages one file per entry. Its `inspect()` method evaluates state, and `sync()` performs push. It also supplies the state, tracking and comparison operations used by pull, diff, mv, rm and link. `ConflictError` signals a remote conflict. `LinkTargets` maps tracked documents to actual paths across targets on the same host, port and installation path.

### Asset handling

| Helper | Behavior |
|---|---|
| `_body_links(body)` | Identify rendered inline images and file links with their URLs and source positions. Skip empty destinations. Fail if the replacement range for a local link is ambiguous. |
| `_resolve_asset_path(docs_dir, project_root, source, strict=False)` | Resolve a local asset while rejecting paths outside the project, hidden paths and symlinks. |
| `_rewrite_images(...)` | Upload local images and substitute their remote URLs. |
| `_rewrite_videos(...)` | Upload videos and build `<video>` markup. |
| `_rewrite_file_links(...)` | Upload linked files other than images and videos and rewrite the destination URLs. |
| `_download_images(body, entity, entity_id, client, docs_dir, strict=False, ...)` | Retrieve eligible remote images and localize their references. |
| `_download_attachments(entity, entity_id, client, attachments_dir, strict=False, ...)` | Retrieve attachments into a configured destination. |
| `_normalize_remote_image_urls(body, entity, entity_id, client, uploads=None)` | Normalize a document's remote image URLs. |

The three rewrite functions accept `body, entity, entity_id, client, docs_dir, project_root` followed by optional arguments. The sync engine rechecks the remote list and content before updating a body.

| Optional argument | Role |
|---|---|
| `strict=False` | Control errors when resolving and processing assets. |
| `stale_out=None` | Collect candidate IDs for replaced uploads. |
| `uploaded=None` | Collect new IDs, names, sizes and SHA-256 digests. |
| `verified=None` | Record verified hashes by reference. |
| `record=None` | Callback accepting a receipt, even when the URL is not ready. |
| `preferred=()` | Verified IDs to check when resuming work. |
| `used_urls=None` | Track IDs and URLs actually selected for the outgoing body. |

### Body, title and link conversion

| Helper | Behavior |
|---|---|
| `resolve_title(...)` | Apply the [title rules](04_CONFIGURATION.md#resolving-an-entry-title) to a local document. |
| `_md_to_html(text)` | Protect math expressions during Markdown-to-HTML conversion. |
| `_remote_markdown(data, target)` | Convert HTML to Markdown or unescape a Markdown body from the server. |
| `_dropped_angle_fragments(sent, stored)` | Identify angle-bracket text stripped by the server. |
| `_rewrite_local_links(body, entity, base_url, mapping, all_mappings=None, *, source=None, links=None)` | Convert Markdown document paths into eLabFTW entry URLs. With `links` available, resolve relative paths from the supplied source across compatible targets. |
| `_rewrite_elab_links_to_local(body, base_url, mapping, entity, all_mappings=None, target_docs_dir="", *, source=None, links=None)` | Reverse recognized entry URLs to paths relative to the source. |
| `EachDocsSyncer.link_targets(mapping=None)` | Build the cross-target document index. |
| `_hosts_match(base_url, link_base)` | Compare parsed hosts, ports and installation paths while ignoring credentials. |

### Detection, counts and updates

- `_count_local_images(body)`, `_count_local_videos(body)` and `_count_local_file_links(body)` count the respective types of local references. `_is_image(filename)` and `_is_video(filename)` recognize extensions.
- `_compute_hash(body)` returns the first 16 hex digits of the UTF-8 body's SHA-256. `_compute_file_hash(path)` computes a file's SHA-256. `_compute_meta_hash(title, category, tags)` hashes the title, category and sorted tags.
- `_sync_tags(client, entity_type, entity_id, desired_tags)` preserves existing tags and appends missing ones. A null list represents no tags. `_sync_category(client, entity_type, entity_id, category, current=None)` avoids a redundant category update. Both return true for success or no action, false on failure.
- `_sync_links(client, entity_type, entity_id, desired_links)` adds missing relationships and keeps existing ones. Failure on one destination does not prevent the others, but the return value is false if any failed.
- `_shell_quote(value, windows=None)` quotes paths in suggested shell or PowerShell commands.

| Constant | Purpose or value |
|---|---|
| `_ELAB_URL_RE` | Recognize entry URLs on pull. |
| `UPLOAD_ID_RE`, `UPLOAD_LONGNAME_RE` | Extract numeric upload path IDs and the `f` parameter holding a long filename. |
| `IMAGE_EXTENSIONS` | `.png`, `.jpg`, `.jpeg`, `.gif`, `.svg`, `.webp`, `.bmp`, `.ico` |
| `VIDEO_EXTENSIONS` | `.mp4`, `.webm` |
| `MD_EXTENSIONS` | `tables`, `fenced_code`, `codehilite`, `toc`, `nl2br` |

## [Merge](../../src/elab_doc_sync/merge.py)

`merge_text(base, local, remote, remote_label="")` returns `(merged_text, conflict_count)` using a line-based three-way comparison. With `base=None` all differing regions become conflicts. `has_conflict_markers(text)` recognizes the paired esync opening and closing lines. The persisted markers use `LOCAL_MARKER` (`<<<<<<< ローカル`), `SEPARATOR` (`=======`), and `REMOTE_MARKER` (`>>>>>>> eLabFTW`) with an optional remote label. A separator alone is also valid Markdown, so it does not establish a conflict.

## [Local write safety](../../src/elab_doc_sync/safety.py)

| Symbol | Behavior |
|---|---|
| `atomic_write(path, data, mode=None, *, exclusive=False)` | Write and fsync a temporary file in the same directory, then replace the destination. |
| `write_json(path, data)` | Store JSON via an atomic write. |
| `safe_path(root, relative)` | Reject symlinks and paths escaping the root. |
| `project_lock(root)` | Acquire an OS-level per-project lock with `fcntl` or `msvcrt`. |
| `project_command(fn)` | Decorate a write command with locking and checks for unresolved recovery records. |
| `snapshot(root, paths, reason, remote=None)` | Save a backup and return its ID. |
| `read_snapshot(root, backup_id)` | Read saved backup metadata. |
| `local_transaction(root, paths, reason, *, recovering=False)` | Context manager covering local changes with a backup and a recovery record. |
| `restore(root, backup_id, dry_run=False)` | Preview or restore recorded paths. A real restore also backs up the previous state. |
| `BACKUPS`, `RECOVERY` | `.elab-sync-backups` and `.elab-sync-recovery.json`. |

## [eLabFTW client](../../src/elab_doc_sync/client.py)

`ELabFTWClient(base_url, api_key, verify_ssl=True)` wraps API v2. In the shorthand below, `type` and `id` stand for `entity_type` and `entity_id`. Use the actual keyword names in Python.

| Methods | Behavior |
|---|---|
| `get_user_info()`, `get_active_team()` | Read the current user and team (ID, optional name). |
| `list_items()`, `list_experiments()` | List resources or experiments. |
| `get_item(item_id)`, `get_experiment(exp_id)` | Fetch an entry. A deleted entry with `state=3` raises the equivalent of a 404. |
| `create_item(title="", body="")`, `create_experiment(title="", body="")` | Create an entry and return its ID. |
| `update_item(item_id, **fields)`, `update_experiment(exp_id, **fields)` | Patch the supplied fields. |
| `delete_item(item_id)`, `delete_experiment(exp_id)` | Delete a remote entry. These methods are distinct from local CLI untracking. |
| `search_experiments(tags)` | Search experiments by tags. The general CLI search uses [search.py](../../src/elab_doc_sync/search.py) for both types. |
| `append_body(exp_id, text)`, `replace_body(exp_id, body)` | Append text or replace an experiment body. |
| `get_entity(type, id)`, `patch_entity(type, id, **fields)` | Generic GET and PATCH. Generic GET does not interpret deleted state. |
| `list_uploads(type, id)`, `delete_upload(type, id, upload_id)` | List uploads or remove one. |
| `list_resources_categories()`, `list_experiments_categories()`, `list_categories(entity_type)` | Read categories for the current team by type. Resource listing can fall back to `list_items_types()` on older servers. |
| `list_items_types()` | List resource templates, historically resource categories. |
| `resolve_category_id(type, category, current=None)`, `resolve_category_name(type, category_id)` | Resolve names to IDs or vice versa. The current entry's `category_title` can resolve a missing listing. |
| `get_tags(type, id)`, `add_tag(type, id, tag)` | Read tags, treating null as an empty list, or add one. |
| `remove_tag(type, id, tag_id)`, `untag_by_name(type, id, tag_name)` | Delete by ID or unassign by name. Unassignment returns true when performed. |
| `get_metadata(type, id)`, `get_metadata_raw(type, id, *, exact_numbers=False)` | Parsed metadata falls back to an empty dict for null, invalid JSON or non-objects. Use the raw accessor for more precise handling. |
| `update_metadata(type, id, metadata)` | Patch the metadata. |
| `list_links(type, id, link_type)` | List relationships to `experiments` or `items`. |
| `add_link(type, id, link_type, target_id)`, `remove_link(type, id, link_type, target_id)` | Create or remove a relationship, leaving the linked entry intact. |

### Upload receipts

`upload_file(entity_type, entity_id, filepath, comment="")` sends one POST. A resolved upload includes a URL and a receipt with `id`, `name`, `size` and `sha256`. The server's new Location ID is preferred. If an acknowledged ID or its filename, long name or storage information has not appeared yet, the response can include a receipt and `url=None`. Numeric storage value zero is valid.

Without a usable Location, the normal-response fallback checks new same-name candidates. It verifies legacy hashes against downloaded content, prefers matching digests, then candidates with no hash, choosing the largest ID within a group. With no eligible candidate the URL remains unset. After an uncertain response the client requires one unambiguous new ID, name and digest match. Otherwise `UploadConfirmationError` carries instructions and a `receipt` if an ID was received. Verify before retrying.

`upload_digest(*, entity_type, entity_id, upload_id)` streams the remote bytes and returns a hexadecimal SHA-256 for comparison. `download_upload(*, entity_type, entity_id, upload_id, real_name=None, expected_hash=None, expected_size=None)` requests binary content. For potentially ambiguous text, HTML or JSON responses it checks a listed SHA-256 or legacy MD5 where available, otherwise size and filename as applicable. Without reliable metadata a proxy response can still be indistinguishable from an attachment.

## [Configuration](../../src/elab_doc_sync/config.py)

- `read_config(path)` reports validation errors through `ConfigError`, a `ValueError` subclass. The compatibility wrapper `load_config(path)` prints the reason and raises `SystemExit(2)` on invalid configuration.
- `Config` holds `url`, `api_key`, `verify_ssl`, `targets` and `profiles`. See the [target fields](04_CONFIGURATION.md#targets) for `TargetConfig`. `ProfileConfig` holds `name`, `url`, `api_key`, `verify_ssl`, `team` and `api_key_env`. The environment is read when loading the configuration. Reload after changing credentials.
- `get_client_for_target(config, target)` and `profile_connection(profile)` return `(url, api_key, verify_ssl)`. A missing required environment variable raises a value error identifying the variable without disclosing a credential.
- `update_target_in_yaml(config_path, target_index, **fields)` edits one target. `append_target_to_yaml(config_path, target_data)` adds one.
- `BODY_FORMAT_DEFAULT` is `html`. `BODY_FORMAT_INIT` is `md`.

## [Sync log](../../src/elab_doc_sync/sync_log.py)

`record(log_path, *, action, target, entity, entity_id, files=None, user=None)` appends JSONL with a JST timestamp and optional user. A failed log write is ignored. `read_log(log_path, limit=20)` skips malformed lines and returns the last entries in chronological order. `format_log(entries)` prepares display text. `DEFAULT_LOG_PATH` is `.elab-sync-ids/sync-log.jsonl`.

## [Display language](../../src/elab_doc_sync/i18n.py)

`get_language()` resolves the active language. `use_language(language)` is a context manager that scopes an override and restores the previous choice on exit. `tr(ja, en)` selects a translated template before formatting values. `state_label(state)` presents the stable synchronization state to a human. Keep serialized identifiers, file paths, entry text, and protocol values outside the translation layer.

## Command results

The [result module](../../src/elab_doc_sync/result.py) defines `CommandResult`. [CLI handlers](../../src/elab_doc_sync/cli.py) named `run_*` accept an argument namespace and optional `echo`. Without a callback they collect output. CLI adapters can pass `cli_echo` and return the exit code.

| Method or helper | Contract |
|---|---|
| `say(message="")` | Append a message and optionally echo it. |
| `warn(message)` | Record a warning or error and optionally echo it on stderr. |
| `fail(message, exit_code=1)` | Warn, set the code and return the result. |
| `to_dict()` | Return `exit_code`, JSON-compatible `data`, `messages` and `warnings`. |
| `returns_partial_result(fn)` | Attach the first result created during a failed call to the exception as `partial_result`. Exceptions raised before result creation have no such record. |
| `cli_echo(message, stderr=False)` | Write a line to the chosen CLI stream. |
| `redact(text, *secrets)` | Replace supplied secrets and their supported printable, byte and multiline representations with `***`. |

Treat human-facing messages as localizable. Inspect structured fields, not message wording. Request and configuration failures can propagate as exceptions. They are mapped to CLI exit codes by the caller. A remote write can be recorded before submission. If a change has no `result`, its completion is unconfirmed. Check the server before retrying.

### Data by operation

The table gives principal fields. Depending on the action, a field may be absent. Mutation results include `dry_run`. Destination URLs in connection fields omit credentials. User-authored bodies and metadata can still contain sensitive data.

| Handler | Main data and interpretation |
|---|---|
| `run_status` | `documents` with target, file, type, ID, state, remote changes, errors and next actions. `recovery_pending` flags incomplete recovery. A conflict can return 1. |
| `run_diff` | `documents` with path, ID, state and relevant diff lines. `has_diff` is independent of a successful exit. A read failure returns 1 and invalid selectors return 2. |
| `run_log`, `run_list` | `entries` for history, or `entity` and `results` containing ID, title and status. |
| `run_search` | `results`, `count`, `has_more`, `next_offset` and `truncated`, independent of the CLI JSON flag. |
| `run_whoami` | `profiles` with user and team details or an individual `error`. A profile failure need not set a nonzero code. |
| `run_verify` | `documents` with `ok` and `problem`, plus `unsynced_targets` and `issues`. Check those fields even when exit code is 0. |
| `run_backup`, `run_profile_list` | `backups` with ID and reason, or `profiles` with name, URL, key availability and TLS verification. Malformed URLs are represented by a diagnostic placeholder. |
| `run_tag` | `action`, `unsynced_targets` and `entities` with tags or a single tag and `result`. Possible outcomes include `added`, `exists`, `would_add`, `removed`, `not_found` and `would_remove`. |
| `run_relate` | `sources` and their links, or `changes` with source and destination types and IDs. Outcomes also include `self`. |
| `run_metadata` | `entities` with metadata, `updated` or `would_update` and possibly `unreadable_existing`. |
| `run_category` | `categories` for listing, `category` for a single entry, or `category_id` and result `set`, `already` or `would_set`. |
| `run_entity_status` | `entities` with status or result `changed`, `would_change` or `already`. A mutation includes `status_id` and can indicate `cancelled`. Bulk writes without an ID require a `confirm(prompt)` callback. |
| `run_new` | `templates` for listing, or `path`, `title`, `template_id`, `template_title` and `created` for file creation. |
| `run_push` | Per-target counts, errors and, in dry runs, document-level names, change flags, IDs and asset counts. Inspect `error` first. A pruning preview can include `prune_candidates` with IDs and names. A document with server-side content loss counts as both updated and failed. A target interruption adds an overall failure. |
| `run_pull` | `documents` with actual, planned, skipped and failed retrievals. `conflict_files` identifies conflicts created by this merge. Existing unresolved markers and other failures appear as document errors. |
| `run_clone` | Destination `path`, server, type and per-ID results. A real run can include `cloned`. URL validation and missing credentials can return only `dry_run` and an empty `documents` list. |
| `run_link`, `run_mv` | Associated path and ID, or source, destination and ID. |
| `run_rm` | `documents` and `local`. `tracking` is `would_untrack`, `unconfirmed` or `untracked`. Only `file_absent: true` confirms local file removal when requested. |
| `run_restore` | Backup ID and `paths`. Preview kinds are `directory`, `file` and `absent`. The last means restoring a previously absent path by removing it. |

`run_pull(args, echo=None, choose_target=None)` can call `choose_target(config, entity, title)` for ambiguous routing. Return an existing target, `"SKIP"` to skip, or `None` to create a new target. With no callback, a required choice can yield `needs_target` and count as skipped. Previews do not prompt. Missing type for an ID returns 2. Retrieval errors and unresolved conflicts return 1. For push, pull and clone review per-document details as well as totals.

A real clone checks local locking and unresolved recovery before validating its URL. An invalid URL returns 2 and a missing or blank `ELABFTW_API_KEY` returns 1. Dry runs skip the write lock check. Some handler-level input errors, including missing tag ID/type pairs or invalid metadata assignments, can produce a result with code 1 and a warning. See the [CLI](05_CLI_REFERENCE.md#exit-codes) for command-level conventions.

### MCP and diagnostics

[MCP tooling](../../src/elab_doc_sync/mcp_server.py) wraps selected commands. Examine `structuredContent.warnings` and individual `data` errors, including `data.profiles[].error` for identity checks. SDK validation can reject a call before any structured content exists. Inspect `isError` and `content` in that case.

MCP masks supported URL credentials in strings and dictionary keys, numbering colliding masked keys to preserve their values. Normal content preserves query and fragment text where possible. Diagnostic masking can also obscure parts of an address containing `@` in a query. Malformed URLs and raw unsupported characters can defeat masking. Review all content before sharing logs or research records.
