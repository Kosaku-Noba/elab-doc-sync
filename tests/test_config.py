"""Tests for config.py (C-01 ~ C-18)."""

import os
from pathlib import Path

import pytest
import yaml

from elab_doc_sync.config import load_config


def _write_config(tmp_path, data):
    p = tmp_path / ".elab-sync.yaml"
    p.write_text(yaml.dump(data, allow_unicode=True), encoding="utf-8")
    return p


def _base_data(**overrides):
    d = {
        "elabftw": {"url": "https://elab.example.com", "api_key": "key123", "verify_ssl": False},
        "targets": [{"title": "T", "docs_dir": "docs/", "mode": "each", "entity": "items"}],
    }
    d.update(overrides)
    return d


# C-01
def test_load_config_normal(tmp_path, monkeypatch):
    monkeypatch.delenv("ELABFTW_API_KEY", raising=False)
    cfg = load_config(_write_config(tmp_path, _base_data()))
    assert cfg.url == "https://elab.example.com"
    assert cfg.api_key == "key123"
    assert len(cfg.targets) == 1
    assert cfg.targets[0].title == "T"


# C-02
def test_env_api_key_priority(tmp_path, monkeypatch):
    monkeypatch.setenv("ELABFTW_API_KEY", "env-key")
    cfg = load_config(_write_config(tmp_path, _base_data()))
    assert cfg.api_key == "env-key"


# C-03
def test_missing_url(tmp_path):
    data = _base_data()
    data["elabftw"]["url"] = ""
    with pytest.raises(SystemExit):
        load_config(_write_config(tmp_path, data))


# C-04
def test_missing_api_key(tmp_path, monkeypatch):
    monkeypatch.delenv("ELABFTW_API_KEY", raising=False)
    data = _base_data()
    data["elabftw"]["api_key"] = ""
    with pytest.raises(SystemExit):
        load_config(_write_config(tmp_path, data))


# C-05
def test_no_targets(tmp_path):
    data = _base_data()
    data["targets"] = []
    with pytest.raises(SystemExit):
        load_config(_write_config(tmp_path, data))


# C-06
def test_missing_config_file(tmp_path):
    with pytest.raises(SystemExit):
        load_config(tmp_path / "nonexistent.yaml")


# C-07
def test_default_mode_entity(tmp_path):
    data = _base_data()
    del data["targets"][0]["mode"]
    del data["targets"][0]["entity"]
    cfg = load_config(_write_config(tmp_path, data))
    assert cfg.targets[0].mode == "each"
    assert cfg.targets[0].entity == "items"


# C-08
def test_each_experiments(tmp_path):
    data = _base_data()
    data["targets"][0]["mode"] = "each"
    data["targets"][0]["entity"] = "experiments"
    cfg = load_config(_write_config(tmp_path, data))
    assert cfg.targets[0].mode == "each"
    assert cfg.targets[0].entity == "experiments"


# C-09: tags フィールドの読み込み
def test_config_tags(tmp_path):
    from elab_doc_sync.config import load_config
    data = {
        "elabftw": {"url": "https://x.com", "api_key": "k"},
        "targets": [{"title": "T", "docs_dir": "docs/", "tags": ["alpha", "beta"]}],
    }
    p = tmp_path / ".elab-sync.yaml"
    p.write_text(yaml.dump(data, allow_unicode=True), encoding="utf-8")
    config = load_config(p)
    assert config.targets[0].tags == ["alpha", "beta"]


# C-10: tags フィールド省略時はデフォルト空リスト
def test_config_tags_default(tmp_path):
    from elab_doc_sync.config import load_config
    data = {
        "elabftw": {"url": "https://x.com", "api_key": "k"},
        "targets": [{"title": "T", "docs_dir": "docs/"}],
    }
    p = tmp_path / ".elab-sync.yaml"
    p.write_text(yaml.dump(data, allow_unicode=True), encoding="utf-8")
    config = load_config(p)
    assert config.targets[0].tags == []


# C-11: entity に resources を指定すると items に正規化される
def test_config_entity_resources_alias(tmp_path):
    from elab_doc_sync.config import load_config
    data = {
        "elabftw": {"url": "https://x.com", "api_key": "k"},
        "targets": [{"title": "T", "docs_dir": "docs/", "entity": "resources"}],
    }
    p = tmp_path / ".elab-sync.yaml"
    p.write_text(yaml.dump(data, allow_unicode=True), encoding="utf-8")
    config = load_config(p)
    assert config.targets[0].entity == "items"


# C-12: body_format 未指定時は html（既存設定互換 — load_config 経路）
def test_config_body_format_default(tmp_path):
    from elab_doc_sync.config import load_config
    data = {
        "elabftw": {"url": "https://x.com", "api_key": "k"},
        "targets": [{"title": "T", "docs_dir": "docs/"}],
    }
    p = tmp_path / ".elab-sync.yaml"
    p.write_text(yaml.dump(data, allow_unicode=True), encoding="utf-8")
    config = load_config(p)
    assert config.targets[0].body_format == "html"


# C-13: body_format=md を明示指定すると md になる
def test_config_body_format_md(tmp_path):
    from elab_doc_sync.config import load_config
    data = {
        "elabftw": {"url": "https://x.com", "api_key": "k"},
        "targets": [{"title": "T", "docs_dir": "docs/", "body_format": "md"}],
    }
    p = tmp_path / ".elab-sync.yaml"
    p.write_text(yaml.dump(data, allow_unicode=True), encoding="utf-8")
    config = load_config(p)
    assert config.targets[0].body_format == "md"


# C-14: cp932 で保存された設定ファイルをフォールバックで読めること
def test_load_config_cp932_fallback(tmp_path):
    """cp932 で保存された設定ファイルをフォールバックで読めること。"""
    data = _base_data()
    data["targets"][0]["title"] = "実験メモ"
    p = tmp_path / ".elab-sync.yaml"
    p.write_bytes(yaml.dump(data, allow_unicode=True).encode("cp932"))
    cfg = load_config(p)
    assert cfg.targets[0].title == "実験メモ"


# C-15: UTF-8 ファイルは cp932 フォールバックなしで読めること
def test_read_yaml_text_utf8_preferred(tmp_path):
    """UTF-8 ファイルは cp932 フォールバックなしで読めること。"""
    from elab_doc_sync.config import _read_yaml_text
    p = tmp_path / "test.yaml"
    p.write_text("title: テスト", encoding="utf-8")
    assert "テスト" in _read_yaml_text(p)


# C-16: cp932 設定を _ensure_target_in_config で読み→UTF-8 で再保存
def test_ensure_target_rewrites_cp932_to_utf8(tmp_path):
    from elab_doc_sync.cli import _ensure_target_in_config
    data = _base_data()
    data["targets"][0]["title"] = "実験メモ"
    p = tmp_path / ".elab-sync.yaml"
    p.write_bytes(yaml.dump(data, allow_unicode=True).encode("cp932"))
    config = load_config(p)
    _ensure_target_in_config(p, "experiments", config)
    # 再保存後は UTF-8 で読め、日本語タイトルが保持されること
    raw = p.read_text(encoding="utf-8")
    assert "experiments" in raw
    assert "実験メモ" in raw


# C-17: category フィールドの読み込み
def test_config_category(tmp_path):
    data = _base_data()
    data["targets"][0]["category"] = "試薬"
    cfg = load_config(_write_config(tmp_path, data))
    assert cfg.targets[0].category == "試薬"


# C-18: category フィールド省略時は None
def test_config_category_default(tmp_path):
    cfg = load_config(_write_config(tmp_path, _base_data()))
    assert cfg.targets[0].category is None


# ─────────────────────────────────────────────────────────────
# Team フィールド関連テスト
# ─────────────────────────────────────────────────────────────

# C-19: target に team フィールドを指定できる
def test_config_target_team(tmp_path):
    data = _base_data()
    data["targets"][0]["team"] = "CellStats"
    cfg = load_config(_write_config(tmp_path, data))
    assert cfg.targets[0].team == "CellStats"


# C-20: target の team フィールド省略時は None
def test_config_target_team_default(tmp_path):
    cfg = load_config(_write_config(tmp_path, _base_data()))
    assert cfg.targets[0].team is None


# C-21: target の team に数値IDを指定できる
def test_config_target_team_id(tmp_path):
    data = _base_data()
    data["targets"][0]["team"] = 12
    cfg = load_config(_write_config(tmp_path, data))
    assert cfg.targets[0].team == 12


# C-22: profiles に team フィールドを指定できる
def test_config_profile_team(tmp_path):
    data = {
        "profiles": {
            "cellstats": {
                "url": "https://elab.example.com",
                "api_key": "key-cs",
                "team": "CellStats",
            }
        },
        "targets": [{"title": "T", "docs_dir": "docs/"}],
    }
    cfg = load_config(_write_config(tmp_path, data))
    assert cfg.profiles["cellstats"].team == "CellStats"


# C-23: get_client_for_target - team 指定でプロファイル自動選択
def test_get_client_for_target_team_match(tmp_path):
    from elab_doc_sync.config import get_client_for_target, Config, ProfileConfig, TargetConfig
    profiles = {
        "default": ProfileConfig(name="default", url="https://a.com", api_key="key-a", team="TeamA"),
        "teamb": ProfileConfig(name="teamb", url="https://b.com", api_key="key-b", team="TeamB"),
    }
    config = Config(url="https://a.com", api_key="key-a", verify_ssl=False, targets=[], profiles=profiles)
    target = TargetConfig(title="", docs_dir="docs", id_file="x", team="TeamB")
    url, api_key, _ = get_client_for_target(config, target)
    assert api_key == "key-b"
    assert url == "https://b.com"


# C-24: get_client_for_target - team 指定（数値ID）でプロファイル自動選択
def test_get_client_for_target_team_match_by_id(tmp_path):
    from elab_doc_sync.config import get_client_for_target, Config, ProfileConfig, TargetConfig
    profiles = {
        "default": ProfileConfig(name="default", url="https://a.com", api_key="key-a", team=1),
        "membrane": ProfileConfig(name="membrane", url="https://a.com", api_key="key-m", team=12),
    }
    config = Config(url="https://a.com", api_key="key-a", verify_ssl=False, targets=[], profiles=profiles)
    target = TargetConfig(title="", docs_dir="docs", id_file="x", team=12)
    url, api_key, _ = get_client_for_target(config, target)
    assert api_key == "key-m"


# C-25: get_client_for_target - team 数値文字列と int の混在マッチ
def test_get_client_for_target_team_match_mixed_types(tmp_path):
    from elab_doc_sync.config import get_client_for_target, Config, ProfileConfig, TargetConfig
    profiles = {
        "default": ProfileConfig(name="default", url="https://a.com", api_key="key-a", team="12"),
    }
    config = Config(url="https://a.com", api_key="key-a", verify_ssl=False, targets=[], profiles=profiles)
    target = TargetConfig(title="", docs_dir="docs", id_file="x", team=12)
    url, api_key, _ = get_client_for_target(config, target)
    assert api_key == "key-a"


# C-26: get_client_for_target - profile 明示指定は team より優先
def test_get_client_for_target_profile_overrides_team(tmp_path):
    from elab_doc_sync.config import get_client_for_target, Config, ProfileConfig, TargetConfig
    profiles = {
        "default": ProfileConfig(name="default", url="https://a.com", api_key="key-a", team="TeamA"),
        "teamb": ProfileConfig(name="teamb", url="https://b.com", api_key="key-b", team="TeamB"),
        "special": ProfileConfig(name="special", url="https://s.com", api_key="key-s", team="TeamA"),
    }
    config = Config(url="https://a.com", api_key="key-a", verify_ssl=False, targets=[], profiles=profiles)
    # team=TeamB だが profile=special を明示 → special が優先
    target = TargetConfig(title="", docs_dir="docs", id_file="x", team="TeamB", profile="special")
    url, api_key, _ = get_client_for_target(config, target)
    assert api_key == "key-s"
    assert url == "https://s.com"


# C-27: get_client_for_target - team 不一致時は default にフォールバック + 警告
def test_get_client_for_target_team_no_match_fallback(tmp_path, capsys):
    from elab_doc_sync.config import get_client_for_target, Config, ProfileConfig, TargetConfig
    profiles = {
        "default": ProfileConfig(name="default", url="https://a.com", api_key="key-a", team="TeamA"),
    }
    config = Config(url="https://a.com", api_key="key-a", verify_ssl=False, targets=[], profiles=profiles)
    target = TargetConfig(title="", docs_dir="docs", id_file="x", team="NonExistentTeam")
    url, api_key, _ = get_client_for_target(config, target)
    assert api_key == "key-a"  # fallback to default
    captured = capsys.readouterr()
    assert "NonExistentTeam" in captured.err


# C-28: _team_matches - 大文字小文字を無視したマッチ
def test_team_matches_case_insensitive():
    from elab_doc_sync.config import _team_matches
    assert _team_matches("CellStats", "cellstats") is True
    assert _team_matches("FLAIRS", "flairs") is True
    assert _team_matches("TeamA", "TeamB") is False


# C-links: links の読み込み（resources は items に正規化、重複は除去）
def test_config_links(tmp_path):
    from elab_doc_sync.config import load_config
    data = {
        "elabftw": {"url": "https://x.com", "api_key": "k"},
        "targets": [{"title": "T", "docs_dir": "docs/",
                     "links": {"experiments": [15, 12, 15], "resources": [42], "items": [3], }}],
    }
    p = tmp_path / ".elab-sync.yaml"
    p.write_text(yaml.dump(data, allow_unicode=True), encoding="utf-8")
    assert load_config(p).targets[0].links == {"experiments": [12, 15], "items": [3, 42]}


def test_config_links_default(tmp_path):
    from elab_doc_sync.config import load_config
    data = {"elabftw": {"url": "https://x.com", "api_key": "k"}, "targets": [{"docs_dir": "docs/"}]}
    p = tmp_path / ".elab-sync.yaml"
    p.write_text(yaml.dump(data), encoding="utf-8")
    assert load_config(p).targets[0].links == {}


@pytest.mark.parametrize("links", [[1, 2], {"notes": [1]}, {"items": "1"}, {"items": [0]}, {"items": ["a"]}, {"items": [True]}])
def test_config_links_invalid(tmp_path, links):
    from elab_doc_sync.config import load_config
    data = {"elabftw": {"url": "https://x.com", "api_key": "k"}, "targets": [{"docs_dir": "docs/", "links": links}]}
    p = tmp_path / ".elab-sync.yaml"
    p.write_text(yaml.dump(data), encoding="utf-8")
    with pytest.raises(SystemExit):
        load_config(p)


def test_env_api_key_keeps_default_profile_team(tmp_path, monkeypatch):
    """ELABFTW_API_KEY で default の api_key を上書きしても team は残る。"""
    from elab_doc_sync.config import get_client_for_target
    monkeypatch.setenv("ELABFTW_API_KEY", "env-key")
    p = _write_config(tmp_path, {
        "profiles": {"default": {"url": "https://a.example", "api_key": "file-key", "team": "TeamA"},
                     "other": {"url": "https://b.example", "api_key": "key-b", "team": "TeamB"}},
        "targets": [{"docs_dir": "docs/", "team": "TeamA"}],
    })
    cfg = load_config(p)
    assert cfg.profiles["default"].team == "TeamA"
    assert get_client_for_target(cfg, cfg.targets[0]) == ("https://a.example", "env-key", True)


def test_init_template_gitignore_lists_all_local_state():
    """init で置く .gitignore に、clone と同じ同期用のローカルファイルを含める。"""
    text = (Path(__file__).resolve().parents[1] / "template" / ".gitignore").read_text(encoding="utf-8")
    for entry in (".elab-sync.yaml", ".elab-sync-ids/", ".elab-sync-backups/",
                  ".elab-sync-operations/", ".elab-sync-recovery.json"):
        assert entry in text.splitlines()



# ── api_key_env（API キーを読む環境変数の名前を設定で指定する） ──

def _env_data(**profiles):
    return {"profiles": profiles, "targets": [{"docs_dir": "docs/"}]}


def test_api_key_env_beats_elabftw_api_key_for_default(tmp_path, monkeypatch):
    """default に api_key_env があれば、ELABFTW_API_KEY があってもその環境変数を使う。"""
    from elab_doc_sync.config import get_client_for_target
    monkeypatch.setenv("ELABFTW_API_KEY", "generic-key")
    monkeypatch.setenv("UPTEST_KEY", "uptest-key")
    p = _write_config(tmp_path, _env_data(default={
        "url": "https://a.example", "api_key": "file-key", "api_key_env": "UPTEST_KEY", "team": "TeamA"}))
    cfg = load_config(p)
    assert cfg.api_key == "uptest-key"
    assert cfg.profiles["default"].team == "TeamA"
    assert get_client_for_target(cfg, cfg.targets[0]) == ("https://a.example", "uptest-key", True)


def test_default_without_api_key_env_keeps_old_priority(tmp_path, monkeypatch):
    """api_key_env を書かない設定は従来どおり（ELABFTW_API_KEY > ファイルの api_key）。"""
    monkeypatch.setenv("UPTEST_KEY", "uptest-key")  # 書いていないので使われない
    monkeypatch.setenv("ELABFTW_API_KEY", "generic-key")
    cfg = load_config(_write_config(tmp_path, _env_data(default={
        "url": "https://a.example", "api_key": "file-key"})))
    assert cfg.api_key == "generic-key"
    monkeypatch.delenv("ELABFTW_API_KEY")
    cfg = load_config(_write_config(tmp_path, _env_data(default={
        "url": "https://a.example", "api_key": "file-key"})))
    assert cfg.api_key == "file-key"


def test_api_key_env_legacy_elabftw_section(tmp_path, monkeypatch):
    monkeypatch.setenv("ELABFTW_API_KEY", "generic-key")
    monkeypatch.setenv("UPTEST_KEY", "uptest-key")
    data = _base_data()
    data["elabftw"]["api_key_env"] = "UPTEST_KEY"
    cfg = load_config(_write_config(tmp_path, data))
    assert cfg.api_key == "uptest-key"
    assert cfg.profiles["default"].api_key == "uptest-key"


@pytest.mark.parametrize("value", [None, "", "  "])
def test_api_key_env_unset_or_empty_default_aborts_without_fallback(tmp_path, monkeypatch, capsys, value):
    """api_key_env の環境変数が無い・空なら、ELABFTW_API_KEY にもファイルの api_key にも戻らず名前を示して終了する。"""
    monkeypatch.setenv("ELABFTW_API_KEY", "generic-key-VALUE")
    if value is None:
        monkeypatch.delenv("UPTEST_KEY", raising=False)
    else:
        monkeypatch.setenv("UPTEST_KEY", value)
    p = _write_config(tmp_path, _env_data(default={
        "url": "https://a.example", "api_key": "file-key-VALUE", "api_key_env": "UPTEST_KEY"}))
    with pytest.raises(SystemExit) as exc:
        load_config(p)
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "UPTEST_KEY" in err
    assert "generic-key-VALUE" not in err and "file-key-VALUE" not in err


@pytest.mark.parametrize("value", [None, "", "   "])
def test_api_key_env_blank_key_is_error_default(tmp_path, monkeypatch, capsys, value):
    """api_key_env: のキーがあって空・null・空白だけなら、ELABFTW_API_KEY・api_key に戻らずエラーにする。"""
    monkeypatch.setenv("ELABFTW_API_KEY", "generic-key-VALUE")
    p = _write_config(tmp_path, _env_data(default={
        "url": "https://a.example", "api_key": "file-key-VALUE", "api_key_env": value}))
    with pytest.raises(SystemExit) as exc:
        load_config(p)
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "api_key_env" in err
    assert "generic-key-VALUE" not in err and "file-key-VALUE" not in err


@pytest.mark.parametrize("value", [None, "", "   "])
def test_api_key_env_blank_key_is_error_named_profile(tmp_path, monkeypatch, capsys, value):
    monkeypatch.setenv("ELABFTW_API_KEY", "generic-key-VALUE")
    p = _write_config(tmp_path, _env_data(
        default={"url": "https://a.example", "api_key": "file-a"},
        b={"url": "https://b.example", "api_key": "file-key-VALUE", "api_key_env": value}))
    with pytest.raises(SystemExit) as exc:
        load_config(p)
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "profiles.b.api_key_env" in err
    assert "generic-key-VALUE" not in err and "file-key-VALUE" not in err


@pytest.mark.parametrize("value", [None, "", "   "])
def test_api_key_env_blank_key_is_error_legacy_section(tmp_path, monkeypatch, capsys, value):
    monkeypatch.setenv("ELABFTW_API_KEY", "generic-key-VALUE")
    data = _base_data()
    data["elabftw"]["api_key_env"] = value
    with pytest.raises(SystemExit) as exc:
        load_config(_write_config(tmp_path, data))
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "elabftw.api_key_env" in err
    assert "generic-key-VALUE" not in err


def test_api_key_env_legacy_section_unset_aborts(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ELABFTW_API_KEY", "generic-key")
    monkeypatch.delenv("UPTEST_KEY", raising=False)
    data = _base_data()
    data["elabftw"]["api_key_env"] = "UPTEST_KEY"
    with pytest.raises(SystemExit):
        load_config(_write_config(tmp_path, data))
    assert "UPTEST_KEY" in capsys.readouterr().err


def test_api_key_env_named_profile(tmp_path, monkeypatch):
    """名前付きのプロファイルは自分の api_key_env だけを見る。ELABFTW_API_KEY の影響は受けない。"""
    from elab_doc_sync.config import get_client_for_target
    monkeypatch.setenv("ELABFTW_API_KEY", "generic-key")
    monkeypatch.setenv("KEY_B", "key-b")
    data = _env_data(
        default={"url": "https://a.example", "api_key": "file-a"},
        b={"url": "https://b.example", "api_key_env": "KEY_B", "team": "TeamB"},
    )
    data["targets"] = [{"docs_dir": "docs/", "profile": "b"}, {"docs_dir": "other/", "team": "TeamB"}]
    cfg = load_config(_write_config(tmp_path, data))
    assert cfg.profiles["default"].api_key == "generic-key"
    assert cfg.profiles["b"].api_key == "key-b"
    assert get_client_for_target(cfg, cfg.targets[0]) == ("https://b.example", "key-b", True)
    assert get_client_for_target(cfg, cfg.targets[1]) == ("https://b.example", "key-b", True)


def test_api_key_env_named_profile_unset_errors_only_when_used(tmp_path, monkeypatch):
    """使わない名前付きプロファイルの環境変数が無くても読み込める。使うときは名前を示す ValueError。"""
    from elab_doc_sync.config import get_client_for_target
    monkeypatch.delenv("ELABFTW_API_KEY", raising=False)
    monkeypatch.delenv("KEY_B", raising=False)
    data = _env_data(
        default={"url": "https://a.example", "api_key": "file-a"},
        b={"url": "https://b.example", "api_key": "file-b-VALUE", "api_key_env": "KEY_B"},
    )
    data["targets"] = [{"docs_dir": "docs/"}, {"docs_dir": "other/", "profile": "b"}]
    cfg = load_config(_write_config(tmp_path, data))
    assert get_client_for_target(cfg, cfg.targets[0])[1] == "file-a"
    with pytest.raises(ValueError) as exc:
        get_client_for_target(cfg, cfg.targets[1])
    assert "KEY_B" in str(exc.value)
    assert "file-b-VALUE" not in str(exc.value)


def test_named_profile_without_api_key_env_ignores_generic_env(tmp_path, monkeypatch):
    """api_key_env を書かない名前付きプロファイルは従来どおりファイルの api_key。"""
    from elab_doc_sync.config import get_client_for_target
    monkeypatch.setenv("ELABFTW_API_KEY", "generic-key")
    data = _env_data(default={"url": "https://a.example", "api_key": "file-a"},
                     b={"url": "https://b.example", "api_key": "file-b"})
    data["targets"] = [{"docs_dir": "docs/", "profile": "b"}]
    cfg = load_config(_write_config(tmp_path, data))
    assert get_client_for_target(cfg, cfg.targets[0])[1] == "file-b"


@pytest.mark.parametrize("bad", ["sk-1234 5678", "59-abcdef", 123, ["A"], "A=B"])
def test_api_key_env_invalid_name_does_not_echo_value(tmp_path, capsys, bad):
    p = _write_config(tmp_path, _env_data(default={
        "url": "https://a.example", "api_key": "k", "api_key_env": bad}))
    with pytest.raises(SystemExit):
        load_config(p)
    err = capsys.readouterr().err
    assert "api_key_env" in err
    assert str(bad) not in err


# ---------------------------------------------------------------------------
# title_map property tests
# Feature: dedup-upload-and-title-alias
# ---------------------------------------------------------------------------
import contextlib
import io as _io
import tempfile

from hypothesis import given, settings, strategies as st


_fname = st.text(
    alphabet=st.characters(whitelist_categories=("Ll", "Lu", "Nd"), whitelist_characters="_-"),
    min_size=1, max_size=15,
).map(lambda s: f"{s}.md")

_title = st.text(
    alphabet=st.characters(blacklist_categories=("Cc", "Cs")),
    min_size=1, max_size=30,
).filter(lambda s: bool(s.strip()))


def _load_with_title_map(value):
    """title_map=value を持つ設定を一時ファイルに書いて load_config する。

    @given 配下では function-scoped フィクスチャ (tmp_path 等) を使えないため、
    tempfile で都度ファイルを作る。
    """
    data = _base_data()
    data["targets"][0]["title_map"] = value
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / ".elab-sync.yaml"
        p.write_text(yaml.dump(data, allow_unicode=True), encoding="utf-8")
        return load_config(p)


# Property 2: title_map のパースは入力マッピングを保存する
# Validates: Requirements 2.1, 2.2
@settings(max_examples=150)
@given(mapping=st.dictionaries(_fname, _title, max_size=6))
def test_title_map_roundtrip(mapping):
    cfg = _load_with_title_map(mapping) if mapping else _load_with_title_map({})
    assert cfg.targets[0].title_map == dict(mapping)


# Property 7: 不正な title_map (dict 以外) は終了コード 2 で拒否される
# Validates: Requirement 2.4
@settings(max_examples=100)
@given(bad=st.one_of(st.text(min_size=1), st.integers(), st.lists(st.text()), st.booleans()))
def test_title_map_non_dict_rejected(bad):
    err = _io.StringIO()
    with pytest.raises(SystemExit) as exc, contextlib.redirect_stderr(err):
        _load_with_title_map(bad)
    assert exc.value.code == 2
    assert err.getvalue().strip()


# Property 7: 非文字列/空のタイトルは終了コード 2 で拒否される
# Validates: Requirement 2.5
@settings(max_examples=100)
@given(
    key=st.text(min_size=1, max_size=10).filter(lambda s: bool(s)),
    bad_value=st.one_of(st.integers(), st.booleans(), st.just(""), st.just("   ")),
)
def test_title_map_bad_value_rejected(key, bad_value):
    err = _io.StringIO()
    with pytest.raises(SystemExit) as exc, contextlib.redirect_stderr(err):
        _load_with_title_map({key: bad_value})
    assert exc.value.code == 2
    assert err.getvalue().strip()


# 回帰: title_map 未指定の既存 YAML は従来どおり読め、title_map == {}
# Validates: Requirement 6.3
def test_title_map_absent_defaults_empty(tmp_path):
    cfg = load_config(_write_config(tmp_path, _base_data()))
    assert cfg.targets[0].title_map == {}
