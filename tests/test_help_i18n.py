"""Language selection, help text and the generated workspace."""

import argparse
import re
import sys

import pytest
import yaml

from elab_doc_sync import cli
from elab_doc_sync.i18n import get_language, use_language


def _help_pages(parser):
    yield parser.format_help()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for child in action.choices.values():
                yield from _help_pages(child)


def test_english_help_covers_every_subcommand():
    with use_language("en"):
        pages = list(_help_pages(cli.build_parser()))
    assert "Synchronize Markdown" in pages[0]
    assert "Examples:" in pages[0]
    assert len(pages) > 30
    for page in pages:
        assert not re.search(r"[ぁ-んァ-ヶ一-龯]", page), page


@pytest.mark.parametrize("option, expected", [
    (["--lang", "en"], "Check synchronization status"),
    (["--lang=ja"], "同期状態を確認"),
    (["--la", "en"], "Check synchronization status"),
    (["-c", "project.yaml", "--lan=en"], "Check synchronization status"),
    (["--lang", "auto"], "Check synchronization status"),
    ([], "同期状態を確認"),
])
def test_language_precedes_help_and_is_scoped(monkeypatch, capsys, option, expected):
    monkeypatch.setenv("ESYNC_LANG", "ja")
    monkeypatch.setenv("LC_ALL", "C")
    monkeypatch.setattr(sys, "argv", ["esync", *option, "--help"])
    with pytest.raises(SystemExit) as exit_info:
        cli.main()
    assert exit_info.value.code == 0
    assert expected in capsys.readouterr().out
    assert get_language() == "ja"


def test_language_with_default_push_and_shared_options(monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "cmd_sync", lambda args: calls.append((args, get_language())))
    for command in ([], ["push"]):
        monkeypatch.setattr(sys, "argv", ["esync", "--lang", "en", "-n", "-c", "file.yaml", "-t", "A", *command])
        cli.main()
    assert len(calls) == 2
    for args, lang in calls:
        assert lang == "en"
        assert args.dry_run and args.config == "file.yaml" and args.target == "A"


def test_language_abbreviation_does_not_consume_subcommand_options(monkeypatch):
    calls = []
    monkeypatch.setenv("ESYNC_LANG", "ja")
    monkeypatch.setattr(cli, "cmd_log", lambda args: calls.append((args.limit, get_language())))
    monkeypatch.setattr(sys, "argv", ["esync", "--l", "en", "log", "--l", "5"])
    cli.main()
    assert calls == [(5, "en")]


def test_invalid_language_never_pushes(monkeypatch):
    monkeypatch.setattr(cli, "cmd_sync", lambda args: pytest.fail("unexpected push"))
    monkeypatch.setattr(sys, "argv", ["esync", "--lang", "unknown"])
    with pytest.raises(SystemExit) as exit_info:
        cli.main()
    assert exit_info.value.code == 2


@pytest.mark.parametrize("lang, heading, prompt", [
    ("en", "# Sync Markdown with eLabFTW", "eLabFTW URL"),
    ("ja", "# ドキュメント同期", "eLabFTW の URL"),
])
def test_localized_init_keeps_configuration_and_filenames(monkeypatch, tmp_path, lang, heading, prompt):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["esync", "--lang", lang, "init"])
    answers = iter(["https://elab.example.test", "", "", "", "resources", ""])
    prompts = []

    def answer(question):
        prompts.append(question)
        return next(answers)

    monkeypatch.setattr("builtins.input", answer)
    cli.main()
    assert prompt in prompts[0]
    assert (tmp_path / "README.md").read_text(encoding="utf-8").startswith(heading)
    assert not (tmp_path / "README.en.md").exists()
    config = yaml.safe_load((tmp_path / ".elab-sync.yaml").read_text(encoding="utf-8"))
    assert config["elabftw"]["verify_ssl"] is True
    assert config["targets"][0] == {
        "entity": "items", "mode": "each", "title": "", "pattern": "*.md",
        "docs_dir": "docs/", "body_format": "md",
    }
    assert (tmp_path / "docs").is_dir()
    assert ".elab-sync.yaml" in (tmp_path / ".gitignore").read_text(encoding="utf-8")
    with use_language("ja" if lang == "en" else "en"):
        cli._copy_template_files("docs/")
    assert (tmp_path / "README.md").read_text(encoding="utf-8").startswith(heading)
