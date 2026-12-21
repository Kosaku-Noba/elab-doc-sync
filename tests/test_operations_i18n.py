"""Locale-specific output must keep entry content and stable identifiers intact."""

from argparse import Namespace
from unittest.mock import MagicMock

import pytest

from elab_doc_sync import cli
from elab_doc_sync.i18n import use_language


@pytest.mark.parametrize("language,display", [("ja", "未追跡"), ("en", "Untracked")])
def test_status_localizes_labels_only(sample_config_path, tmp_path, language, display):
    folder = tmp_path / "docs"
    folder.mkdir()
    name = "送信待ち{title}.md"
    (folder / name).write_text("競合 {state}", encoding="utf-8")
    with use_language(language):
        result = cli.run_status(Namespace(config=str(sample_config_path), target=None))
    [document] = result.data["documents"]
    assert result.exit_code == 0
    assert document["file"] == name
    assert document["state"] == "未追跡"
    assert f"[{name}] {display}" in result.messages[0]


def test_status_preserves_remote_field_identifiers(sample_config_path, monkeypatch):
    syncer = MagicMock()
    syncer._load_mapping.return_value = {"a.md": 23}
    syncer._pending.return_value = {}
    syncer.collect_files.return_value = []
    syncer._load_excluded.return_value = set()
    syncer.inspect.return_value = {"state": "取得待ち", "data": {}}
    syncer.remote_changes.return_value = ["body", "title"]
    monkeypatch.setattr(cli, "_link_syncers", lambda config, root: [syncer])
    with use_language("en"):
        result = cli.run_status(Namespace(config=str(sample_config_path), target=None))
    assert result.exit_code == 0
    assert result.data["documents"][0]["remote_changes"] == ["本文", "タイトル"]
    assert "Pending pull" in result.messages[0]
    assert "body" in result.messages[1].lower() and "title" in result.messages[1].lower()


def test_diff_localizes_headers_only(capsys):
    with use_language("en"):
        diff = cli._show_diff("前回の同期", "ローカル", "前回の同期", "ローカル")
    output = capsys.readouterr().out
    assert diff[:2] == ["--- 前回の同期", "+++ ローカル"]
    assert "--- Last sync" in output and "+++ Local" in output
    assert "-前回の同期" in output and "+ローカル" in output


def test_clone_missing_key_in_english():
    with use_language("en"):
        result = cli.run_clone(Namespace(url="https://elab.example.com", dry_run=True))
    assert result.exit_code == 1
    assert result.warnings == ["Error: Set the ELABFTW_API_KEY environment variable."]
