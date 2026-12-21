# Sync engine

[日本語](../07_SYNC_ENGINE.md) · [Python API](06_API_REFERENCE.md) · [Performance](08_PERFORMANCE.md)

## State inspection

`EachDocsSyncer.inspect()` performs a read-only comparison shared by status, push and pull. The following descriptions explain the states independently of the display language.

| State | Trigger | Ordinary pull |
|---|---|---|
| Up to date | No change since synchronization | Skip. |
| Pending push | Local text, settings or assets changed, a configured relationship is outstanding, or stripped angle-bracket text remains unresolved | Keep the local edits. |
| Pending pull | Remote body, title, category, tags or attachments changed | Back up and retrieve. |
| Conflict | Both sides changed | Three-way merge. Mark overlapping edits. |
| Unresolved markers | The document contains esync conflict markers | Stop. Even a forced push is blocked. Forced pull can replace the file. |
| Missing baseline | No reliable saved comparison | Protect existing files. |
| Untracked | Local file without an association | Protect a same-named file when retrieving by ID. |
| Local file missing | Association without the expected local file | An explicit retrieval can restore it. |
| Remote entry deleted | HTTP 404 or recognized deleted state | Never recreate automatically. |
| Check failed | Authentication, transport, or state error | Stop the affected operation. |

Status also identifies uncertain creation results and unfinished synchronization. Inspect the actual server state before retrying an uncertain creation.

## Baselines and three-way merging

`<filename>.synced` records the local body after synchronization for the local side of `diff`. `<filename>.base` records the remote baseline in pull-compatible form, with localized paths for images and known documents. Markdown baselines can store HTML escaping. The merge compares the previous baseline, the local body and the incoming remote text. Local representation differences, such as the original spelling of an image path, can be retained as local edits.

After merging, esync updates the remote state and merge baseline. It leaves the previous local body and asset hashes and the `.synced` baseline in place because the merge has not been pushed. A later diff can therefore include remote edits in the local changes. Unsynced configuration changes keep their previous configuration hash. Otherwise the hash is recalculated using the current filename so that taking a remote title change does not inadvertently reapply local tag and category settings.

## Push sequence

1. Load exclusions, associations and pending operations. Reject ambiguous renames.
2. Inspect the local documents and existing entries. An authentication error does not establish that an entry is missing. Block unresolved esync conflict markers.
3. Resolve category names once per target. On failure, skip the documents that require category assignment before writing them. See [configuration](04_CONFIGURATION.md#categories-and-tags).
4. Before creating a new entry, write a creation record. Save its returned ID before updating the body. Establishing IDs first lets documents link to one another.
5. Resolve links and upload referenced images, videos and other files. Check the new upload's ID, filename, size and SHA-256. If required, read remote content in chunks to compute the hash. Validate upload listings and URLs, then check the entry again before PATCH. New entries use the state read after creation. On an unexpected change, stop. After saving the body, retain its saved form in the pending record.
6. Apply any required tags, category and configured relationships. A relationship-only retry avoids reapplying tags or categories.
7. After the document succeeds, remove older same-name versions that have been replaced and are no longer used by its body. A deletion failure can leave the older copy and a warning. An interrupted cleanup can resume on another push. Other unreferenced uploads stay in place unless explicitly selected with `--prune-attachments`.
8. Persist the completed state and clear the pending record. If eLabFTW stripped angle-bracket content from a Markdown body, report the loss and count a failure in the exit status.

The final read and PATCH are separate requests. Another user can still write between them. Do not rely on exclusive access or an atomic compare-and-set. See the [eLabFTW API reference](https://doc.elabftw.net/api/elabapi-html/) and [request constraints](08_PERFORMANCE.md).

## Document links

A local link such as `[Setup](./setup.md#install)` can become `[Setup](https://elab.example.com/database.php?mode=view&id=42#install)`. Pull reconstructs a path relative to the current file's real location on this machine.

- Only resolvable, tracked Markdown documents participate. Images, external links and standalone anchors use other paths or remain unchanged. Encoded filenames and valid fragments are supported.
- Cross-target links require matching host, port and installation path. Embedded credentials do not identify the installation. When the stored server differs from the current one, esync avoids the old association. Legacy records without server information cannot provide this check.
- Push first tries the supplied path. For a bare filename missing at that location, it can use a unique tracked match of the source type, or a unique match of the other type when no same-type candidate exists.
- Pull recognizes a complete entry URL ending in `database.php?mode=view&id=7` or `experiments.php?mode=view&id=7` with an optional fragment. Balanced parentheses in fragments are supported. Extra parameters, unbalanced fragment parentheses and unresolved links leave the original URL intact. Review the original text for embedded credentials before sharing.
- When a destination is retrieved later, pull can repair links in previously downloaded, unedited documents across configured targets, even with `--id` or `--target`. A path-selected pull only rewrites selected documents actually retrieved. Unreadable files and local edits are skipped. Affected files and state are backed up.

## Persistent records

The parent of `id_file` contains `mapping.json`, `excluded.json`, `pending.json` and per-document state. See the [workspace layout](02_SYSTEM_OVERVIEW.md).

- `*.state.json` stores local text, asset and configuration hashes, destination details (`server`, `entity`, `profile` and `team`), body format, remote comparison data and any recorded `links`.
- `*.base` and `*.synced` hold the separate merge and diff baselines described above.
- `pending.json` can retain upload receipts before the body PATCH, creation and update progress, and attachment verification details. An unfinished operation may have stopped either before or after the body was saved.
- `excluded.json` lists files untracked with `esync rm`. Legacy hash files support migration.
- The project's `.elab-sync-operations/` retains creation records across local restores to prevent duplicate requests.

State writes use a temporary file in the same directory, flush it to disk and replace the target. Multi-file local operations use snapshots and a recovery record. CLI writes use a project-level process lock.

## Pull sequence

1. Select the server and destination from the explicit target, existing mapping or routing criteria. Require a target if multiple connections could supply the ID.
2. Compare the body, title and upload state against the previous synchronization.
3. Check for local edits, name collisions and unsafe paths.
4. Back up affected directories and state.
5. Convert HTML to Markdown or decode eLabFTW's Markdown escapes such as `&gt;` and `&amp;`. Download eligible images and attachments. When both sides changed, merge against `.base`.
6. Write the document, remove the old filename when necessary, and persist the association and state.

A failed image or file download counts as a failure. If a partial local change leaves a recovery record, further writes are blocked pending recovery. Inspect the recovery ID and [restore procedure](13_MIGRATION_V1.md#backups-and-restore).
