# Configuration reference

[日本語](../04_CONFIGURATION.md) · [Setup](03_SETUP_GUIDE.md) · [CLI reference](05_CLI_REFERENCE.md)

Keep `.elab-sync.yaml` at the workspace root. `esync init` generates one interactively. The reader tries UTF-8 first and falls back to CP932. See the [sample configuration](../../.elab-sync.en.yaml.example). The examples below use placeholders and environment variables. Replace the URLs and identifiers with those for your instance.

## Connections

### One server

```yaml
elabftw:
  url: "https://elab.example.com"
  verify_ssl: true
targets:
  - docs_dir: "notes/"
    entity: experiments
    body_format: md
```

Set `ELABFTW_API_KEY` before using this configuration. The `elabftw` section defines an implicit default profile. An explicit `profiles.default` takes precedence.

### Multiple servers or teams

```yaml
profiles:
  default:
    url: "https://elab.example.com"
    api_key_env: TEAM_A_KEY
    verify_ssl: true
    team: TeamA
  team-b:
    url: "https://elab.example.com"
    api_key_env: TEAM_B_KEY
    team: TeamB
  staging:
    url: "https://test.example.com/elab"
    api_key_env: STAGING_KEY
targets:
  - title: Reports
    docs_dir: "weekly_reports/"
    entity: items
    tags: [weekly]
    title_pattern: "*Weekly*"
  - title: Experiments
    docs_dir: "experiments/"
    entity: experiments
    body_format: md
    links:
      items: [42, 43]
      experiments: [12]
  - title: Shared
    docs_dir: "shared_docs/"
    profile: team-b
    tags: [collaboration]
  - title: Sandbox
    docs_dir: "test/"
    profile: staging
```

When neither `profiles.default` nor `elabftw` exists, the first named profile supplies the default connection. Use `esync profile list`, `add`, and `remove` to manage profiles.

| Key | Default | Meaning |
|---|---|---|
| `url` | Required | HTTP or HTTPS base URL including the host and installation path. |
| `api_key` | None | Key stored in the file. Supply credentials through an environment variable instead where possible. |
| `api_key_env` | None | Name of the variable containing the key. Must match `[A-Za-z_][A-Za-z0-9_]*`. Null, empty and whitespace-only names are invalid. |
| `verify_ssl` | `true` | Verify TLS certificates. |
| `team` | None | Team name or ID for selecting a profile by the target's team. |

**Key resolution.** If `api_key_env` is present, esync reads only that variable. A missing or empty value produces an error identifying the variable. It never falls through to another credential. The default connection is checked during configuration loading. Other named profiles are checked when selected. Without `api_key_env`, the default profile and `elabftw` section first check `ELABFTW_API_KEY`, then `api_key`. Other named profiles use their own `api_key`. Provision each key for the corresponding eLabFTW team.

**URL validation.** Use a valid host and an optional decimal port from 0 through 65535. Avoid embedding credentials. If necessary, user information can contain ASCII alphanumerics and `. _ ~ % ! $ & * + ; = : -`. Percent-encode other symbols such as `@` (`%40`), parentheses, quotes and commas. Decoded credentials must also be ASCII. Whitespace and invisible characters such as U+200B are invalid. `init` trims outer whitespace before validating and asks again for invalid values. Direct YAML edits are validated without trimming. `profile add` and `clone` reject invalid URLs with exit code 2 when they reach URL validation. A malformed URL in any profile can prevent a command from loading the configuration, even when the profile is unused. `profile list` masks credentials and flags malformed URLs.

## Targets

A target maps a set of local files to an entry type on one connection. Use unique names for predictable selection in the CLI and the editor.

```yaml
targets:
  - title: Protocols
    docs_dir: "docs/"
    pattern: "*.md"
    entity: items
    body_format: html
    tags: [reviewed, internal]
    category: Protocols
    title_pattern: "*Protocol*"
    profile: default
    attachments_dir: "attachments/"
    attachments_pattern: "*.csv"
    title_map:
      report01.md: "First quarter report"
      memo.md: "Design notes"
```

| Key | Default | Meaning |
|---|---|---|
| `docs_dir` | Required | Directory containing Markdown documents. |
| `title` | Empty | Selector for `--target` or `-t`. The document title is resolved separately. |
| `pattern` | `*.md` | Glob for local documents. Reserved `.elab-displaced-*/` directories are always excluded, case-insensitively. |
| `mode` | `each` | One file per entry. Legacy `merge` exits with code 2. See [migration](13_MIGRATION_V1.md#moving-from-merge). |
| `entity` | `items` | `items` or `resources` for resources, `experiments` for experiments. |
| `profile` | `default` | Connection profile. |
| `team` | None | Match a profile by team name or ID. |
| `tags` | `[]` | Tags to add on push and use for routing on pull. |
| `category` | None | Category name or numeric ID, also used for routing. |
| `links` | `{}` | Relationships to add on push. Keys are `items`, `resources` or `experiments` and each value is a list of positive integer IDs. |
| `title_map` | `{}` | Exact filename, including extension, to nonempty title string. |
| `title_pattern` | None | Glob used to score the remote title during pull. |
| `body_format` | `html` if omitted | Choose `md` for Markdown or `html` for conversion. Interactive `init` suggests `md`. |
| `attachments_dir` | None | Local non-image downloads. Each document's inline links select files for upload. |
| `attachments_pattern` | `*` | Glob restricting deletion candidates for `--prune-attachments`. Linked uploads are independent of this filter. |
| `id_file` | Derived | The **parent directory** contains this target's tracking files. |

### Choosing a connection

1. A non-default `profile` takes precedence. A missing profile is an error.
2. When `team` is set, match case-insensitive names or numeric IDs. A missing match raises a warning, then selection continues.
3. Use the configured profile, normally `default`, or the default connection.

Push, pull, tag, relate, metadata, entity status, and verification use the relevant target connection. `category`, `list` and `search` can select a connection via `-t`. For template creation, specify `-t` to identify the destination. Use an explicit target when the same ID exists on several servers. See [pull routing](05_CLI_REFERENCE.md#pull).

### Resolving an entry title

esync tries these sources in order for each local document.

1. A nonempty string in the leading YAML front matter's `title` field.
2. A first nonblank body line of the form `# title: Project notes`. The marker is case-insensitive and requires an ATX level-one heading.
3. An exact filename match in `title_map`. For `sub/report01.md` the key is `report01.md`.
4. The filename stem.

Ordinary headings such as `# Results` stay in the body. A missing, malformed, empty or non-string front matter title permits the next candidate. The same title resolution is used in rename handling, conflict checks and pull.

### Categories and tags

A category name is resolved once per target before push. If the key cannot list a category, supply its numeric ID. When name resolution fails, documents requiring category assignment are skipped before remote changes. This includes new entries, changes to configuration, title or body format, forced pushes and resumptions. Body-only changes can still proceed. Configured tags are additive. Remove unwanted tags explicitly using `esync tag remove`.

### Relationships

`links` adds missing relationships from each document to the listed entries, excluding self-links. Removing an ID from YAML leaves the existing relationship intact. The engine records completed operations in the document's `.state.json`. An unrecorded configured ID makes the document eligible for a link-only push, without reapplying tags and category. Pull and `esync link` establish tracking but defer configured relationships to the next push.

If adding one relationship fails, esync attempts the others and reports the document as failed. Its body or other properties may already have been saved. Check the target ID and permissions before retrying. A regular push retries missing work. To recreate a previously recorded relationship that someone removed, use `esync relate add`. A forced push also reapplies the body, tags, and category.

## State paths and local safety

The default `id_file` is `.elab-sync-ids/{docs_dir_name}/default.id`. The directory name drops the trailing slash and substitutes underscores for interior slashes or backslashes. For instance, `weekly/` maps to `.elab-sync-ids/weekly/` and `notes/weekly/` to `.elab-sync-ids/notes_weekly/`. The placeholder `default.id` itself is never created.

Keep documents, downloads and state within the project, without symbolic links. Give each target and server a separate state directory. If two normalized paths collide, set distinct `id_file` parents. Ignore each entire state directory in Git because it contains mappings and copies of bodies. See [file layout](02_SYSTEM_OVERVIEW.md).

## Environment variables

| Variable | Use |
|---|---|
| `ESYNC_LANG` | `en`, `ja` or `auto` for message language. Override for one invocation with `esync --lang en …`. |
| `ELABFTW_API_KEY` | Default credential and the credential for `clone`. Explicit `api_key_env` takes precedence for a profile. |
| Variable named by `api_key_env` | The corresponding profile's credential. |
| `ELAB_SYNC_NO_UPDATE_CHECK=1` | Disable version checks and optional automatic updates. |
| `ELAB_SYNC_AUTO_UPDATE=1` | Opt in to compatible automatic updates. |
| `ELABFTW_TEST_CONFIG` | Configuration for live tests only. See [tests](11_TEST_SPEC.md). |
