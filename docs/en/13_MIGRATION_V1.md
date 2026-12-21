# Migrating to v1 and recovering a project

[日本語](../13_MIGRATION_V1.md) · [Sync engine](07_SYNC_ENGINE.md) · [Release validation](14_RELEASE_VALIDATION.md)

## Changes in v1

- Each Markdown file maps to one entry. Legacy `mode: merge` stops with exit code 2. This setting is separate from merging concurrent edits on pull.
- Pull updates tracked documents with no local edits and preserves changes made only locally. From v1.0.4, it merges edits made on both sides and marks conflicting regions.
- Status checks the remote body, title and attachments. A failed remote check cannot establish that a document is up to date.
- Exit codes are `0` for success or no change, `1` for operational failure, conflict or partial failure, and `2` for invalid configuration or arguments.
- Use `esync mv` when renaming and editing a document together. `link` can clear an exclusion, but a conflicting association or failed remote read leaves the association unchanged.

## Before the upgrade

Back up the Markdown files, images, attachments, `.elab-sync.yaml` and `.elab-sync-ids/`, plus the entire parent directory of any custom `id_file`. The configuration can contain an API key. Keep this copy private.

The client can read old hashes and `mapping.json`. Migration from a shared mapping to per-target mappings creates a backup. Status, diff and dry-run do not write migrated state.

### Check existing associations before the first push

1. Only filename keys such as `note.md` in the shared `.elab-sync-ids/mapping.json` migrate automatically, and only if a matching file exists directly under the target's `docs_dir`. Path keys are skipped.
2. If only `sub/note.md` exists, check that `pattern` matches it (for example `sub/*.md`) and that no other document in that target has the same basename. Confirm the server ID, then run `esync link 42 --file sub/note.md --target Notes` with the correct ID and target.
3. Invalid IDs, including JSON `true`, and duplicate IDs stop migration before it saves the new mapping. Check the named file and confirm each positive integer ID. Before changing an invalid key such as `sub/note.md` to `note.md`, ensure that key is unused. Preserve the ID and use distinct filenames if associations collide. Duplicate JSON keys can silently lose an ID.
4. On POSIX, a literal backslash in a filename prevents migration from the shared mapping. A per-target mapping may still load, but syncing that filename is unsupported. Save the old ID and project. If an old association conflicts, initialize a separate empty project on the same server and team, with the same `entity` type. Copy the source and attachments using an unused name such as `lab-note.md`. Check relative links and the target pattern, then link that file to its original ID.

**Linking takes the current remote body as the baseline.** Differences in an older local draft will appear as local edits. Bring any remote-only additions you want to keep into the draft before pushing. Check the entity type, target, ID and changed lines.

```sh
esync status
esync diff
esync pull --dry-run
```

If the baseline is missing, esync cannot establish that either side is safe to overwrite. Inspect the diff before choosing `pull --force` to keep the remote copy or `push --force` to keep the local one. An entry flagged as missing baseline is ineligible for the normal three-way conflict merge.

## Moving from merge

Earlier versions could combine multiple files into a single entry. The migration does not automatically split an existing remote entry.

1. Preserve all original source documents.
2. To keep the existing entry, represent it as one Markdown file in a dedicated folder.
3. Set `mode: each` and use a new dedicated state location, for example `id_file: .elab-sync-ids/migrated/default.id`.
4. Link that file to the existing ID, for example `esync link 42 --file note.md --target Notes`.
5. Review `diff` and `status` before syncing.

If you want a separate new entry per source document, use a new `docs_dir` and state directory. Leave the old ID with the existing entry. It remains on the server.

## Renaming and resuming tracking

```sh
esync mv docs/old.md docs/new.md --dry-run
esync mv docs/old.md docs/new.md
esync push docs/new.md
```

`mv` takes paths relative to the current directory. It can move a file within its target or transfer the old association after an editor has already moved the file. The remote title changes on the next applicable push. Conflicting destinations, duplicate basenames or incomplete syncs can block the move.

Automatic rename detection requires a matching old body hash and one unambiguous destination. Use `mv` for an uncertain case. If the old document should simply stop syncing, untrack it with `rm`. To associate it with an existing entry again, use `link`.

```sh
esync rm docs/note.md
esync link 42 --file note.md --target docs
esync diff docs/note.md
```

## Backups and restore

```sh
esync backup list
esync restore BACKUP_ID --dry-run
```

Replace `BACKUP_ID` with the listed ID. **Restore covers each listed file or directory in full.** A file created after the backup may be removed from the restored location. Save newer edits outside the restore scope first. After checking the preview, run `esync restore BACKUP_ID`.

- Before a local change, esync saves the affected documents, state and configured attachment directories under `.elab-sync-backups/`. If backup fails, the original documents remain unchanged. A restore also takes a fresh backup of the current state.
- If a body was replaced on a separate mount, open the backup's `displaced-location.json` and resolve its `path` from the project root. Close the editor and copy any needed revision outside the restore scope. Restore preserves the actual file at the reserved `.elab-displaced-*/body` path when present, or restores the backed-up version if missing. Other filenames alongside it follow the ordinary directory restore rules. The reserved prefix is case-insensitive on every platform.
- Backups are kept until you remove them manually. Confirm you no longer need a recovery generation or a displaced revision first.
- Backups and restores reject symlinks and paths outside the project. On Windows, a reparse point such as a junction can stop cleanup. For a sharing violation, close applications using the directory and retry with the same backup ID.
- Media and linked attachments must be regular files inside the project. Hidden paths and symbolic links are rejected.
- Before a forced push, esync saves the previous remote body, server, ID, title and body format. Restore extracts that body into `.elab-sync-backups/ID-remote.json` without writing to the server. Review it, incorporate the desired text in your local Markdown and inspect the diff before pushing.
- Remote attachments removed by `--prune-attachments` cannot be recovered from a backed-up remote body. Save required files locally before pruning.

## Recovering an interrupted operation

**Interrupted local write.** `.elab-sync-recovery.json` records the backup ID. Preview and run the indicated restore before resuming. The operating system releases the lock when the process exits. No manual lock-file deletion is needed.

**Partially completed remote update.** Retry a normal push after inspecting the state. Completed documents are skipped and unfinished ones are rechecked. Unexpected changes to categories, tags or attachments can stop the resume. If the origin of a change is uncertain, compare `esync diff` with the server UI before selecting which side to retain.

**Unknown creation result.** If a creation response was lost, esync stops to avoid duplicate entries. In the following example, the target is `Weekly`, its `docs_dir` is `notes` and `notes/note.md` should map to an experiment. Run commands from the project root, using `items` for resources.

```sh
esync list --limit 100 --target Weekly --entity experiments
```

The server may cap the number of entries returned. Also check the web UI. Choose **one** of the following paths.

- If the server created the entry, use its ID to reconnect the file. The `--file` path is relative to `docs_dir`.

  ```sh
  esync link 42 --file note.md --target Weekly
  esync diff notes/note.md
  ```

- Only after confirming the entry does not exist, resume tracking as new and create it on push. The push path is relative to the current directory.

  ```sh
  esync link --new --file note.md --target Weekly
  esync push notes/note.md --target Weekly
  ```

The creation records under `.elab-sync-operations/` are outside the scope of local restore. This retains known creation IDs even when a restore rolls back a mapping.

## Keeping local state private

Keep these entries in `.gitignore`, along with the dedicated parent directory of a custom `id_file`.

```gitignore
.elab-sync.yaml
.elab-sync-ids/
.elab-sync-backups/
.elab-displaced-*/
.elab-sync-operations/
.elab-sync-recovery.json
```

## Limits of recovery

A multi-request API update and local file writes cannot commit as a single transaction. esync stops on failure and records backups, creation IDs and unfinished work to support recovery. Concurrent edits can still occur between a final check and a remote write.

The [eLabFTW import/export format](https://doc.elabftw.net/docs/usage/import-export/) uses `content_type` 1 for HTML and 2 for Markdown. HTML-to-Markdown conversion aims to preserve visible content. It cannot reproduce arbitrary HTML exactly.
