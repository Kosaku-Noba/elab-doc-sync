# elab-doc-sync documentation

[日本語](../01_README.md) · [Quick start](../../README.en.md) · [VS Code extension](../../vscode-extension/README.en.md)

esync synchronizes Markdown files with experiments and resources in eLabFTW. Write in a local editor, publish the changes to a shared lab notebook, and bring web edits back into the same working files.

## Where to start

| Goal | Guide |
|---|---|
| Install the CLI and connect a workspace | [Setup](03_SETUP_GUIDE.md) |
| Choose teams, servers, directories, and file formats | [Configuration](04_CONFIGURATION.md) |
| Check commands, flags, dry runs, search, or MCP usage | [CLI reference](05_CLI_REFERENCE.md) |
| Diagnose a problem | [Troubleshooting](09_TROUBLESHOOTING.md) |
| Upgrade from v0.x or recover an interrupted operation | [Migration and recovery](13_MIGRATION_V1.md) |
| Understand the code layout and state files | [Architecture](02_SYSTEM_OVERVIEW.md) |
| Use the Python modules | [Python API reference](06_API_REFERENCE.md) |
| Understand change detection, file handling, and merging | [Sync engine](07_SYNC_ENGINE.md) |
| Check API endpoints, request timeouts, and limitations | [Performance and constraints](08_PERFORMANCE.md) |
| Review requirements and engineering choices | [Requirements](10_REQUIREMENTS.md) · [Design decisions](12_DESIGN_DECISIONS.md) |
| Run tests or check historical validation | [Tests](11_TEST_SPEC.md) · [Release validation](14_RELEASE_VALIDATION.md) |

See the [changelog](../../CHANGELOG.md) for the release history in Japanese.

## Capabilities

- Each Markdown file maps to one entry. SHA-256 hashes and remote signatures identify changes. Inspect both sides with `esync diff` and select files by path, directory, glob, or regular expression.
- A two-pass push establishes IDs before converting cross-document links. Referenced images, videos, PDFs, and other files can be uploaded alongside the body. Video links can be converted to `<video>` tags. Replacing a referenced attachment can remove its previous version.
- Pull routes entries by tag, category, or title. It can download images and attachments and restore local links. Concurrent body edits are merged against a common baseline. Overlapping edits remain marked for review.
- Use `esync mv` to keep an entry association when moving a document. Automatic rename detection also works for unambiguous, unchanged content.
- Use `esync relate` or the `links` target setting to manage eLabFTW relationships. These are separate from Markdown links in the body.
- Configure server and team profiles. Choose Markdown for native Markdown and MathJax, or convert to HTML.
- Inspect per-document actions, resume interrupted operations and restore local snapshots. Keep independent backups of important files and remote data.
- Run `esync` or `elab-doc-sync` from a terminal, use the VS Code extension, or connect an MCP client to the optional stdio server.

## Compatibility

The CLI requires Python 3.10+ and targets Linux and Windows. The project uses uv and tests several Python versions in CI. It uses eLabFTW API v2. The project records live tests against eLabFTW 5.5.14 for specific releases. Check [release validation](14_RELEASE_VALIDATION.md) for the exact combinations tested before relying on a particular server version.
