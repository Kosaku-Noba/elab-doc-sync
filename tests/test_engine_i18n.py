"""Language selection affects diagnostics and labels, never stored document data."""

import pytest

from elab_doc_sync import client, config, safety, search, sync, sync_log, update_check
from elab_doc_sync.i18n import use_language
from elab_doc_sync.merge import has_conflict_markers, merge_text


def test_switching_languages_keeps_state_and_conflict_markers(mock_client, each_target, docs_dir, tmp_path):
    syncer = sync.EachDocsSyncer(mock_client, each_target, tmp_path)
    name = "a.md"
    path = docs_dir / name
    body = path.read_text(encoding="utf-8")
    data = {"id": 7, "title": "競合 {0}", "body": body}
    with use_language("ja"):
        syncer._save_baseline(name, body, data, [])
        assert syncer.inspect(name, 7, data, [])["state"] == "最新"
        marker_text, _ = merge_text("base", "local", "remote", "#7")
    with use_language("en"):
        assert syncer.inspect(name, 7, data, [])["state"] == "最新"
        assert has_conflict_markers(marker_text)
        assert merge_text("base", "local", "remote", "#7") == (marker_text, 1)
        path.write_text(marker_text, encoding="utf-8")
        state = syncer.inspect(name, 7, data, [])["state"]
        assert state == "競合マーカーあり"
        assert "Resolve the conflict markers" in syncer.next_actions(state, name, 7)[0]
        changed = dict(data, title="最新 {1}")
        lines, _, _ = syncer.describe_remote_changes(name, changed, [])
        assert lines == ["Title: '競合 {0}' → '最新 {1}'"]
        assert syncer.remote_changes(name, changed, []) == ["title"]
        assert sync.remote_field_label("title") == "Title"
    with use_language("ja"):
        assert sync.remote_field_label("title") == "タイトル"
        assert "マーカーを消して" in syncer.next_actions(state, name, 7)[0]


def test_render_search_results_in_both_languages_without_changing_user_data():
    record = search.to_record("items", {"id": 42, "title": "実験ノート {0}"}, "https://example.org", None)
    record["body"] = "送信待ち {0}"
    with use_language("en"):
        output = search.format_text([record], True, 1, truncated=True)
        assert "[Resource] #42: 実験ノート {0}" in output and "送信待ち {0}" in output
        assert "Author: Unknown" in output and "Narrow your search" in output
        assert "esync pull --id 42 --entity items" in output
    with use_language("ja"):
        output = search.format_text([record], True, 1, truncated=True)
        assert "[リソース] #42: 実験ノート {0}" in output and "送信待ち {0}" in output
        assert "作成者: 不明" in output and "条件を絞ってください" in output


def test_english_errors_keep_path_and_key_redaction(tmp_path):
    with use_language("en"):
        with pytest.raises(config.ConfigError, match="Configuration file not found"):
            config.read_config(tmp_path / "missing.yaml")
        with pytest.raises(config.ConfigError, match="environment variable name") as error:
            config._parse_api_key_env({"api_key_env": "a-secret-key"}, "elabftw")
        assert "a-secret-key" not in str(error.value)
        with pytest.raises(ValueError, match="Unsafe path") as error:
            safety.safe_path(tmp_path, "../ローカル{1}")
        assert "../ローカル{1}" in str(error.value)
        assert "image or binary" in client._text_response_problem("text/plain", b"error", "plot.png")
        assert sync_log.format_log([]) == "No sync history yet."


def test_english_update_notice(monkeypatch, capsys):
    monkeypatch.delenv(update_check.DISABLE_ENV)
    monkeypatch.setenv(update_check.AUTO_UPDATE_ENV, "1")
    monkeypatch.setattr(update_check.sys.stderr, "isatty", lambda: True)
    monkeypatch.setattr(update_check, "get_latest_version", lambda: "2.0.0")
    with use_language("en"):
        update_check.notify_if_update_available("1.5.0")
    notice = capsys.readouterr().err
    assert "1.5.0 → 2.0.0" in notice and "major versions require a manual update" in notice
