"""Locale selection, translations, protocol stability and MCP isolation."""

import ast
import asyncio
import json
import re
from pathlib import Path
from string import Formatter
from types import SimpleNamespace

import pytest

from elab_doc_sync import cli, i18n, mcp_server
from elab_doc_sync.result import error_text


@pytest.mark.parametrize(("env", "expected"), [
    ({"LANG": "ja_JP.UTF-8"}, "ja"),
    ({"LANG": "ja-JP"}, "ja"),
    ({"LANG": "de_DE", "LC_MESSAGES": "ja_JP"}, "ja"),
    ({"LANG": "ja_JP", "LC_MESSAGES": "ja", "LC_ALL": "C.UTF-8"}, "en"),
    ({"LANG": "ja_JP", "ESYNC_LANG": "en"}, "en"),
    ({"LANG": "C", "ESYNC_LANG": "JA"}, "ja"),
    ({"LANG": "ja_JP", "ESYNC_LANG": "auto"}, "ja"),
    ({"LANG": "fr_FR", "ESYNC_LANG": "unknown"}, "en"),
])
def test_automatic_selection_and_overrides(monkeypatch, env, expected):
    for key in ("LANG", "LC_ALL", "LC_MESSAGES", "ESYNC_LANG"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert i18n.get_language() == expected
    with i18n.use_language("ja"):
        assert i18n.get_language() == "ja"
        with i18n.use_language("en"):
            assert i18n.get_language() == "en"
        assert i18n.get_language() == "ja"
    assert i18n.get_language() == expected


def test_windows_locale_without_posix_environment(monkeypatch):
    for key in ("LANG", "LC_ALL", "LC_MESSAGES", "ESYNC_LANG"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(i18n.locale, "getlocale", lambda: ("Japanese_Japan", "932"))
    assert i18n.get_language() == "ja"
    monkeypatch.setattr(i18n.locale, "getlocale", lambda: (None, None))
    assert i18n.get_language() == "en"


def test_literal_translation_pairs_match():
    """Prevent missing/reordered arguments or leftover Japanese in English templates."""
    def fields(text):
        return sorted((field, fmt, conversion) for _, field, fmt, conversion
                      in Formatter().parse(text) if field is not None)

    for source in Path(cli.__file__).parent.glob("*.py"):
        for call in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                    and call.func.id == "tr" and all(isinstance(x, ast.Constant) for x in call.args)):
                continue
            ja, en = (x.value for x in call.args)
            where = f"{source.name}:{call.lineno}"
            assert fields(ja) == fields(en), where
            assert not re.search("[ぁ-んァ-ヶ一-龯]", en), where


def test_english_commands_preserve_user_values_and_protect_credentials(tmp_path):
    cfg = tmp_path / ".elab-sync.yaml"
    cfg.write_text("elabftw:\n  url: https://user:secret@example.test\n  api_key: test_key\n"
                   "targets:\n  - docs_dir: docs\n", encoding="utf-8")
    with i18n.use_language("en"):
        output = cli.run_profile_list(SimpleNamespace(config=str(cfg)))
        assert "TLS verification enabled" in output.messages[0]
        assert "secret" not in str(output.to_dict()) and "test_key" not in str(output.to_dict())
        denied = ValueError("https://user:secret@example.test")
        denied.response = SimpleNamespace(status_code=403)
        assert error_text(denied) == "HTTP 403 (Permission denied)"
        assert i18n.state_label("Unknown state {x}") == "Unknown state {x}"
        assert cli._backup_reason("rm:追跡解除") == "rm: stop tracking"
        assert cli._backup_reason("pull:items/123") == "pull:items/123"


def test_mcp_schema_changes_only_descriptions():
    def schemas(language):
        with i18n.use_language(language):
            return {key: item[0] for key, item in mcp_server._bindings().items()}

    def without_descriptions(obj):
        if isinstance(obj, dict):
            return {k: without_descriptions(v) for k, v in obj.items() if k != "description"}
        return obj

    en, ja = schemas("en"), schemas("ja")
    assert without_descriptions(en) == without_descriptions(ja)
    assert "configuration directory" in en["push"]["properties"]["files"]["description"]
    assert not re.search("[ぁ-んァ-ヶ一-龯]", json.dumps(en, ensure_ascii=False))
    for name, operation in mcp_server.OPERATIONS.items():
        assert operation.ja and operation.en and operation.ja != operation.en
        if operation.write:
            assert en[name]["properties"]["dry_run"]["default"] is True


def test_mcp_servers_keep_their_own_language(tmp_path):
    pytest.importorskip("mcp")
    from mcp.shared.memory import create_connected_server_and_client_session

    async def check(language):
        with i18n.use_language(language):
            server = mcp_server.create_server(tmp_path / "missing.yaml")
        # Invoke the server from the opposite locale, including the worker thread.
        with i18n.use_language("ja" if language == "en" else "en"):
            async with create_connected_server_and_client_session(server) as client:
                tools = {t.name: t for t in (await client.list_tools()).tools}
                assert set(tools) == set(mcp_server.OPERATIONS)
                for name, tool in tools.items():
                    operation = mcp_server.OPERATIONS[name]
                    assert tool.description == getattr(operation, language)
                    assert tool.annotations.readOnlyHint == (not operation.write)
                response = await client.call_tool("pull", {})
                assert response.isError and response.structuredContent["exit_code"] == 2
                warning = response.structuredContent["warnings"][0]
                assert ("pull requires" if language == "en" else "pull には") in warning
                log = await client.call_tool("log", {})
                assert not log.isError
                assert log.structuredContent["messages"] == [
                    "No sync history yet." if language == "en" else "同期ログはまだありません"
                ]

    async def run():
        await asyncio.gather(check("en"), check("ja"))

    asyncio.run(run())


@pytest.mark.parametrize(("status", "title", "display", "stored"), [
    (None, None, "Unknown", "不明"),
    (4, None, "Unknown", "不明"),
    ({"id": 4, "title": "進行中"}, None, "進行中", "進行中"),
    (4, "不明", "不明", "不明"),
])
def test_status_title_is_user_data(mock_client, monkeypatch, sample_config_path, status, title, display, stored):
    mock_client.get_entity.return_value = {"status": status, "status_title": title}
    monkeypatch.setattr(cli, "_make_client_for_target", lambda *_: mock_client)
    args = SimpleNamespace(config=str(sample_config_path), target=None, status_action="show", id=42)
    with i18n.use_language("en"):
        result = cli.run_entity_status(args)
    assert result.data["entities"][0]["status"] == stored
    assert result.messages[0].endswith(": " + display)
