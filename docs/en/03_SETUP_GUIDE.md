# Setup

[日本語](../03_SETUP_GUIDE.md) · [Index](01_README.md) · [Configuration](04_CONFIGURATION.md)

You need Python 3.10+, Git, [uv](https://docs.astral.sh/uv/), an eLabFTW account with API v2 access and a key for the intended team.

## Install the CLI

```sh
uv tool install git+https://github.com/Kosaku-Noba/elab-doc-sync.git
esync --version
```

This installs the repository's default branch and provides `esync` and `elab-doc-sync`. To try a checkout without replacing your installed version, run `uv run esync --lang en --help` from that repository root. If a command is missing, check that uv's tool directory is on PATH.

## Choose a language

On a revision with language support, put `--lang` before the subcommand, or set `ESYNC_LANG` in the environment.

```sh
esync --lang en --help
esync --lang ja status --help
export ESYNC_LANG=en
```

PowerShell uses `$env:ESYNC_LANG = "en"`. The explicit command option takes precedence over `ESYNC_LANG`. In `auto` mode the first nonempty value of `LC_ALL`, `LC_MESSAGES` or `LANG` supplies the locale, with the system locale as a fallback. Japanese locales use Japanese and other locales use English. The MCP server also accepts `--lang`. The language controls presentation. Leave configuration keys, command names, and user-authored content as they are.

## Create the configuration

```sh
mkdir lab-notes
cd lab-notes
esync init
```

| Prompt | Default |
|---|---|
| eLabFTW base URL, including any installation path | Required |
| Verify the TLS certificate | Yes |
| Directory for Markdown documents | `docs/` |
| Filename pattern | `*.md` |
| Entry type | `items` (resources), or choose `experiments` |
| Body format | `md`, or choose `html` for conversion |

Keep TLS verification enabled. The only supported sync mode is `each`, one entry per file. If the configuration exists, confirm before replacing it. The setup can create `.elab-sync.yaml`, a new `.gitignore`, a README and the documents directory. You can also [write the configuration manually](04_CONFIGURATION.md).

## Supply the API key

In eLabFTW user settings, create an API key for the correct team. A push requires write access. Make the key available to the process that runs esync. In Bash, use a masked prompt.

```bash
read -rsp "eLabFTW API key: " ELABFTW_API_KEY
echo
export ELABFTW_API_KEY
```

In PowerShell versions supporting masked input, run `$env:ELABFTW_API_KEY = Read-Host "eLabFTW API key" -MaskInput`. For the default connection, this value overrides `api_key` in the YAML unless the profile explicitly selects another variable via `api_key_env`. Avoid putting real credentials in tracked files or shared command logs.

## Protect local data

If you already have a `.gitignore`, add these rules manually. The templates used by `init` and `clone` include them for new workspaces.

```gitignore
.elab-sync.yaml
.elab-sync-ids/
.elab-sync-backups/
.elab-displaced-*/
.elab-sync-operations/
.elab-sync-recovery.json
```

Also ignore the dedicated parent of any custom `id_file`. Review which notes and attachments you intend to share. State files may hold copies of research records and are needed for recovery.

## Verify and synchronize

Run `esync whoami` and confirm the user and team. For a new test entry, save a Markdown file under the configured directory, then run the preview.

```sh
esync push --dry-run docs/example.md
```

When the destination and operation are correct, run `esync push docs/example.md` and `esync status`. Bare `esync` pushes all selected documents. To start with existing entries, use [clone](05_CLI_REFERENCE.md#clone) from a fresh location or use `pull --id` in a configured workspace.

## Development and updates

```sh
git clone https://github.com/Kosaku-Noba/elab-doc-sync.git
cd elab-doc-sync
uv sync --extra test --extra mcp
uv run --extra test --extra mcp pytest -q -m "not integration"
```

See [tests](11_TEST_SPEC.md) before running any live integration tests. Read [migration and recovery](13_MIGRATION_V1.md) before upgrading from v0.x. `esync update` reinstalls the current version from Git with uv. See [troubleshooting](09_TROUBLESHOOTING.md) if an older executable still takes precedence.
