# Design decisions

[日本語](../12_DESIGN_DECISIONS.md) · [Requirements](10_REQUIREMENTS.md) · [Test specification](11_TEST_SPEC.md)

## Rules introduced in v1.0

A document is complete only after its body, attachments and requested settings have succeeded. A tag or category failure produces a partial failure that a later push can retry. A regular push avoids reapplying unmodified local metadata so edits to remote tags or categories survive a pull.

Local changes use backups and recovery records. State files use atomic replacement, and a project lock serializes CLI writes. An uncertain creation response requires investigation with `list` and `link` to prevent duplicates. For details that supersede earlier design notes, see the [sync engine](07_SYNC_ENGINE.md).

## 1. Tags and metadata (FR-15)

**Tags are additive.** A target's `tags` setting only adds entries. Existing tags may come from collaborators or external systems. Use `esync tag remove` for deliberate removal.

**Treat unreadable metadata cautiously.** `get_metadata()` returns an empty dictionary if the field is null, malformed JSON or a value other than a dictionary. Before writing, `metadata set` checks the raw value with `get_metadata_raw()` so it can warn if the stored data is unreadable.

**Track partial failure.** `_sync_tags` runs after the body update. A failed tag operation leaves the saved body in place. Starting with v1.0, the command exits with code 1 and leaves the document incomplete for the next push. Earlier releases could report an up-to-date document even though tags were missing.

## 2. Entry status (FR-16)

Teams configure their own status names. Resolving a name would require knowing the team, so `entity-status set` takes the numeric ID from the team's settings. The CLI asks for confirmation before updating multiple entries. Use `--id` to select a single entry within the intended target.

## 3. Connection profiles (FR-22)

Different teams or servers can require different credentials. Define named connections under `profiles` and select each with `profile: NAME` in a target. The original `elabftw` section acts as an implicit `default` profile for compatibility. `esync profile add`, `remove` and `list` operate on the YAML configuration.

## 4. Pull routing (FR-23)

When multiple targets are eligible, esync compares each target with the remote entry. An explicit title rule or a matching category carries more weight than a partial tag match.

| Criterion | Points |
|---|---:|
| Title matches the `title_pattern` glob | 10 |
| Matching category | 10 |
| Fraction of configured target tags present remotely | 5 × matched fraction |
| Bonus for matching specific tags | 0.5 per matching tag |

`--auto` selects the highest score without prompting, which is useful in scripts. If no suitable target exists, a new target can be appended to `.elab-sync.yaml` using the remote type, tags and category. Connection and type checks still apply. Select `--target` explicitly when the candidate connections differ.

## 5. Attachments (FR-24)

Push selects the files referenced by inline Markdown links in each document. Pull stores non-image attachments in the configured `attachments_dir`.

### Explicit cleanup

`--prune-attachments` selects non-image remote attachments only if they match the configured pattern, the configured attachment directory exists but contains no same-name file, and the body does not reference them. Ordinary replacement of a referenced file can remove its old version independently of pruning.

Before pruning, esync records candidate IDs for recovery. It rereads the saved body and attachment list before each deletion. It stops on concurrent changes. It also checks existing attachments before and after preparing images, videos and other files so a changed file can stop a body update.

To identify references, esync compares the scheme, normalized host and effective port, then decodes applicable URLs and relative paths. On an HTTPS connection to `example.test`, both `https://EXAMPLE.test:443/uploads/100` and `https://%65xample.test/uploads/100` refer to ID 100. `http://example.test:443/uploads/100` uses a different scheme.

A read and a delete require separate API calls. Edits between the last check and deletion are still possible. Preview the candidate list and keep independent copies of important attachments before deleting anything.

## 6. Body format (FR-25)

| Value | Behavior |
|---|---|
| `html` | Convert local Markdown to HTML before sending. This remains the default for configurations that omit the key. |
| `md` | Send Markdown directly. The interactive setup proposes this option through `BODY_FORMAT_INIT`. |

Direct Markdown keeps mathematical expressions such as `$...$` available for MathJax. The HTML default for existing configurations preserves older workflows.

## 7. Categories (FR-26)

`category` accepts a numeric ID or a name. For a name, `resolve_category_id()` queries the API. Since v1.0.4, push resolves the ID once per target before writing. A failed lookup skips the affected documents before their bodies change, while other documents can proceed.

If permissions hide a category from the list API, an existing entry's `category_title` or another document in that target can help identify its ID. `_sync_category()` applies the category on push. A failed write is a partial failure, as with tags. The category also contributes to the pull routing score.

```sh
esync category list --entity items
esync category show --id 42 --entity items
esync category set "Reagent" --id 42 --entity items
```

## 8. Tests and varying API responses

Unit tests use mocked clients, temporary files and stateful fake servers. Only the separate integration suite accesses a live instance. Normalize API response variants at the boundary. For example, different versions can send tags as objects (`[{"id": 1, "tag": "name"}]`), strings (`["name"]`) or pipe-delimited text (`"tag1|tag2"`). Support for these variants was corrected in v0.4.1.

## 9. Three-way merge (v1.0.4)

At synchronization, esync saves a baseline for the remote body in `{filename}.base` and the local text in `{filename}.synced`. It compares changes to the appropriate baseline so server-side normalization of bullets and escapes does not repeatedly appear as a user edit.

Pull accepts changes made on only one side. Where both versions changed the same lines differently, it retains both versions with Git-style markers.

> ```text
> <<<<<<< ローカル
> local text
> =======
> remote text
> >>>>>>> eLabFTW #42
> ```

Only esync's own markers identify a conflict. A Markdown heading underlined with `=======` does not count. Even `push --force` blocks unresolved markers to keep them out of the published entry.

## 10. HTML entities in Markdown (v1.0.5)

Some servers escape `>` and `&` to `&gt;` and `&amp;` and strip text resembling HTML tags, such as `<string>`. Pull, diff and clone decode escaped text. Removed text is unrecoverable from the server. Push detects the loss, warns and leaves a pending local edit to protect the original on a later pull. The saved baseline accommodates the server's escaping while remaining readable with older baseline data.

## 11. Suggested follow-up commands (v1.0.4)

A state such as a conflict or deleted entry needs a concrete recovery action. Status, diff and failed pushes therefore suggest commands per document. The commands assume the project root as the working directory. Quoting keeps paths containing spaces and special characters in one argument for POSIX shells and PowerShell. These quoting rules do not cover `cmd.exe`.

## 12. Relationships between experiments and resources (v1.1.0–v1.1.2)

- **Additive links.** Removing a relationship from a target's `links` setting does not remove it from the server. Use `esync relate remove` explicitly.
- **Completed links.** The `links` field in the state file records which relationships esync already added. Missing records put the document in a pending-push state. This allows a newly pulled or linked document to receive configured relationships without repeatedly recreating a relationship that someone later removed in the web UI. A link-only push avoids reapplying tags or categories.
- **Connection selection.** `relate` and `tag` use the target's connection. Earlier `tag` versions used the default connection and could alter an unrelated entry sharing the same ID on another server. When using `--id`, an unmatched `-t` fails. From v1.2.0, `metadata`, `entity-status` and `verify` also use each target's profile, and `category`, `list` and `new` use the selected target's connection.
- **Path selectors.** `relate` accepts synced paths for both sources (`--from`) and destinations. Before sending anything, reject documents that have never been pushed, incompatible entry types, different servers, or types/connections changed since the last sync. Since v1.1.2, `--from` accepts several paths including expanded shell globs. Put destinations before `--from`.

## 13. Structured results for MCP clients

### Shared data and display

After v1.3.0, operations were separated into `run_*` functions returning a shared `CommandResult` and `cmd_*` functions for the CLI. The [API reference](06_API_REFERENCE.md) describes the data shape for each operation. MCP clients can consume structured fields directly without parsing localized console output.

`CommandResult.say` and `warn` call the supplied `echo` function immediately, preserving progress on long operations and earlier output if a later item fails. The CLI's `cli_echo` sends warnings to stderr. The result stores `messages` and `warnings` separately. `fail` records a reason and returns code 1 for operational failures previously handled by an immediate exit.

Multi-entry `entity-status set` accepts a confirmation callback. Without a callback, it refuses to infer consent for a bulk write.

### Partial failure and connection identity

A result item can identify its connection by `server`, a base URL without the API key. Identical type/ID pairs can exist on different servers. The `returns_partial_result` wrapper attaches the accumulated result to an exception as `partial_result`. Write operations record an item before sending, and set `result` after completion.

| Recorded value | Interpretation |
|---|---|
| `added`, `removed`, `changed`, `set`, `updated` | Confirmed change |
| `would_*` | Preview of a planned change |
| `exists`, `already`, `not_found`, `self` | No change required |
| Recorded item without `result` | Completion unknown. Inspect the server with `tag list`, `relate list` or `entity-status show` before retrying. |
| Item absent from a partial result | The operation had not yet recorded that item when it stopped. |

For `category set`, an exception with no `result` calls for `category show`. For `new`, inspect the local `path` when an exception carries `created: false`. The same value in a normal response means a preview or refused creation.

The conversion started with read commands, followed by remote writes and commands changing local files. Commands combining reads and writes, such as tags, relationships and categories, moved with remote writes.
