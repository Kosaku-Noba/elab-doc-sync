# Release validation

[日本語](../14_RELEASE_VALIDATION.md) · [Test specification](11_TEST_SPEC.md) · [Requirements](10_REQUIREMENTS.md)

This page summarizes the [original validation record](../14_RELEASE_VALIDATION.md) from v1.0.0 through **v1.4.0**. It describes historical test runs. These results do not establish compatibility for later releases or the current localization changes.

## Test matrix

Counts apply to **each** listed Linux Python version. Live tests were run separately where indicated. In a row with 16 skipped tests, 11 required a live server and five required PowerShell. The 17th skip in v1.4.0 was a Windows-only sharing check.

| Release | Date | Linux Python | Passed | Skipped | Live eLabFTW checks |
|---|---|---|---:|---:|---|
| 1.0.0 | 2026-09-15 | 3.10.20, 3.12.3, 3.14.3 | 385 | 9 | 9 passed on 5.5.14 |
| 1.0.1 | 2026-09-18 | 3.10.20, 3.12.3, 3.14.3 | 411 | 9 | No repeat round trip |
| 1.0.2 | 2026-10-04 | 3.10.20, 3.12.3, 3.14.3 | 429 | 11 | 11 passed on 5.5.14 |
| 1.0.3 | 2026-10-05 | 3.10.20, 3.12.3, 3.14.3 | 437 | 11 | Read-only link checks |
| 1.0.4 | 2026-10-08 | 3.10.20, 3.12.3, 3.14.3 | 500 | 16 | Mocked |
| 1.0.5 | 2026-10-12 | 3.10, 3.12, 3.14 | 507 | 16 | Mocked |
| 1.1.0 | 2026-10-20 | 3.10, 3.12, 3.14 | 538 | 16 | Mocked |
| 1.1.1 | 2026-10-20 | 3.10, 3.12, 3.14 | 557 | 16 | Mocked |
| 1.1.2 | 2026-10-20 | 3.10, 3.12, 3.14 | 558 | 16 | Mocked |
| 1.2.0 | 2026-10-26 | 3.12 | 589 | 16 | Mocked |
| 1.3.0 | 2026-11-09 | 3.12 | 612 | 16 | Read-only search on 5.5.x |
| 1.4.0 | 2026-11-24 | 3.12 with MCP SDK | 849 | 17 | 11 passed before issue #18 was integrated |
| 1.4.0 after #18 | Follow-up run | 3.12 with MCP SDK | 861 | 17 | New cases used a simulated remote |

The original records also report wheel and source distribution builds, and smoke tests using a wheel installed in an isolated environment. The entries below distinguish live, simulated and platform-specific evidence. See the [test specification](11_TEST_SPEC.md) for commands and authorized integration test setup.

## v1.0.0

The original release criteria were passing unit, CLI and recovery tests on supported Python versions, building both packages, starting the installed CLI, round-tripping bodies and files against a designated server, and addressing post-commit review findings. Creating a tag or publishing packages was outside the validation run. Windows/Python 3.12 was added to CI and was not run locally.

The installed wheel passed `esync --help`. The server's `/api/v2/info` reported eLabFTW 5.5.14. The live suite combined six existing tests with three newer ones. It covered Markdown/HTML, images, attachments, conflicts, forced pull, backup restore and the first tag on an untagged entry. Every temporary entry was checked for deletion after cleanup.

- **Deleted entries.** On that server a GET could succeed after DELETE with `state=3`. esync treats this as a deleted entry, equivalent to HTTP 404, and stops even a forced push. See [eLabFTW state definitions](https://github.com/elabftw/elabftw/blob/master/src/Enums/State.php).
- **Empty tags.** A v0.5.3 path attempted to iterate over `tags: null`. Regression cases cover absent, null, empty-string and empty-array tags. The live CLI retrieved, edited and pushed an untagged entry and added its first tag.

## v1.0.1

The change affected local selection for `rm` by directory, glob and filename regular expression. It preserved the remote API behavior tested in v1.0.0. The installed Python 3.12 wheel passed the version and `rm --help` checks.

## v1.0.2

The fixes addressed inaccessible category names, resuming after server-side body normalization, identifying changed fields in status/diff and removing replaced images. Live testing also exposed a case where a same-name replacement left the body pointing to the old image. The fixed version passed both new integration cases.

- `test_real_resume_after_server_rewrites_body` verified that the server rewrote a leading `>` and a normal push resumed a sync interrupted after the body update.
- `test_real_replaced_image_old_version_is_deleted` verified that the body referenced the new image and the old upload was gone.

Cleanup was verified by GET. An unlisted category returning 403 on direct access could not be reproduced with temporary entries, so a stateful mock replayed the reported response. The wheel passed version, `diff --help` and `category --help` checks.

## v1.0.3

Read-only inspection confirmed that links to another target could remain relative and that an HTML entry URL with `&amp;id=` became `&id=` after Markdown conversion. The fix restores local paths when pulling on another computer. Only document conversion and local state changed, so no live round trip was repeated. The wheel passed version and `pull --help` checks.

## v1.0.4

This release added category preflight (#4), document selection for push, three-way merges, conflict markers, diff against the last sync and suggested next actions. Stateful mocks represented server rewrites, renames, deletions and multiple targets, including the order of category lookup before a body update.

GitHub Actions passed on Windows/Python 3.12 and Ubuntu/Python 3.10, 3.12 and 3.14. The Windows run confirmed that filenames containing `$(...)` or curly quotes remained single PowerShell arguments. The package included `merge.py`. The wheel passed version, `push --help` and `diff --help` checks.

**Known environment limitation.** With `LC_ALL=C` and `PYTHONUTF8=0`, eight existing Japanese filename tests failed under both v1.0.3 and v1.0.4.

## v1.0.5

Mocks reproduced escaping of `>` and `&` and removal of angle-bracket text such as `<string>`. Tests included merges using old baselines, changes to `body_format` and a literal `&gt;` in the original document. The updated `.base` representation remained backward compatible. The wheel passed version and `pull --help` checks.

## v1.1.0–v1.1.2

- **1.1.0** introduced `relate` and configured `links`, and corrected target profile selection for tags. State records gained relationship information only where configured. Mocked cases included adding, removing and retrying links and using each target's profile. The wheel passed version and `relate --help` checks.
- **1.1.1** added source and destination paths for `relate` without changing the state format. Tests covered files, folders, globs, spaces, nested paths and combinations with IDs. Unpushed files, wrong types, different instances including those on the same host, and changed connections or types were rejected before writes.
- **1.1.2** allowed multiple shell-expanded paths after `--from`. Tests exercised both multiple paths containing spaces and repeated `--from` options, from parsing through mocked writes. Both 1.1.1 and 1.1.2 passed installed version and `relate add --help` checks.

## v1.2.0

PRs #5 and #6 covered duplicate upload suppression, update notifications and optional automatic updates via `ELAB_SYNC_AUTO_UPDATE=1`. Mocked checks covered caching, terminal-only behavior, notification-only major upgrades, one attempt per version, and retry intervals when a tag was unavailable.

Additional coverage included common options before subcommands, target profiles for metadata, status, verification, categories, listing and templates, preservation of the default team with `ELABFTW_API_KEY` and expanded generated ignore rules. The state format stayed unchanged. The wheel passed version and `--help` checks.

## v1.3.0

PR #8 added read-only search across experiments and resources. Live checks used keywords, the current user and author names, entry dates, modification dates, a merged update order, two tags with a category, experiment-only selection and team scope. `--json --body` was checked for converted Markdown, URLs, tracked `local_path` values and untracked `pull_command` suggestions including `-t`.

The list endpoint returned fields including `team`, `is_pinned` and `modified_at` without body text. The instance did not use statuses, so filtering by status name was not validated on live data. The wheel passed version and `search --help` checks.

## v1.4.0

The [Windows job](https://github.com/Kosaku-Noba/elab-doc-sync/actions/runs/45310877878/job/138166001439) at `33de02f` included a check that a directory could not be renamed during restore. A wheel built from the source distribution was installed with MCP dependencies in a clean Python 3.12 environment. `esync --version` returned 1.4.0. A stdio client connected to `elab-doc-sync-mcp`, enumerated 30 tools and called `profile_list`. The response contained no API key.

The live suite covered bodies, images, attachments, conflicts, restore, tags, recovery after saving a body and the target and removal of a replaced image. One status check immediately after an HTML round trip failed once, then passed both in isolation and in the full 11-case rerun. All temporary entries were checked after deletion. This server preserved a leading `>`, so escaping during recovery was covered by regression tests.

**After integrating #18**, the Linux suite grew from 849 to 861 passing cases. Simulated tests covered selecting documents across targets sharing a directory, reusing attachment IDs on forced push, resending a CSV edited after pull, edits to both copies of an attachment during merge and protecting edits saved during download. The 11 live passes predate this integration.
