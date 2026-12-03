"""Tests for client.py (CL-01 ~ CL-16)."""

from unittest.mock import patch, MagicMock, mock_open
import json
import pytest

from elab_doc_sync.client import ELabFTWClient


@pytest.fixture
def client():
    return ELabFTWClient("https://elab.example.com", "api-key-123", verify_ssl=True)


def _mock_response(json_data=None, status_code=200, headers=None):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = json_data or {}
    resp.headers = headers or {}
    resp.raise_for_status.return_value = None
    return resp


# CL-01
@patch("elab_doc_sync.client.requests.request")
def test_get_item(mock_req, client):
    mock_req.return_value = _mock_response({"id": 42, "title": "t"})
    result = client.get_item(42)
    mock_req.assert_called_once()
    assert mock_req.call_args[0] == ("GET", "https://elab.example.com/api/v2/items/42")
    assert result["id"] == 42


# CL-02
@patch("elab_doc_sync.client.requests.request")
def test_create_item(mock_req, client):
    post_resp = _mock_response({"id": 10}, headers={"location": "/api/v2/items/10"})
    patch_resp = _mock_response()
    mock_req.side_effect = [post_resp, patch_resp]
    item_id = client.create_item(title="New", body="<p>hi</p>")
    assert item_id == 10
    assert mock_req.call_count == 2


# CL-03
@patch("elab_doc_sync.client.requests.request")
def test_update_item(mock_req, client):
    mock_req.return_value = _mock_response()
    client.update_item(5, body="<p>updated</p>", title="T")
    assert mock_req.call_args[1]["json"] == {"body": "<p>updated</p>", "title": "T"}


# CL-04
@patch("elab_doc_sync.client.requests.request")
def test_delete_item(mock_req, client):
    mock_req.return_value = _mock_response()
    client.delete_item(5)
    assert mock_req.call_args[0] == ("DELETE", "https://elab.example.com/api/v2/items/5")


# CL-05
@patch("elab_doc_sync.client.requests.request")
def test_experiment_crud(mock_req, client):
    mock_req.return_value = _mock_response({"id": 3})
    client.get_experiment(3)
    assert "/experiments/3" in mock_req.call_args[0][1]

    post_resp = _mock_response({"id": 7}, headers={"location": "/api/v2/experiments/7"})
    patch_resp = _mock_response()
    mock_req.side_effect = [post_resp, patch_resp]
    eid = client.create_experiment(title="Exp")
    assert eid == 7

    mock_req.side_effect = None
    mock_req.return_value = _mock_response()
    client.update_experiment(7, body="<p>x</p>")
    assert mock_req.call_args[1]["json"] == {"body": "<p>x</p>"}


# CL-06
@patch("elab_doc_sync.client.requests.request")
def test_upload_file(mock_req, client, tmp_path):
    img = tmp_path / "img.png"
    img.write_bytes(b"\x89PNG")
    upload_resp = _mock_response()
    list_resp = _mock_response([{"real_name": "img.png", "long_name": "abc123", "storage": "1", "id": 99}])
    mock_req.side_effect = [_mock_response([]), upload_resp, list_resp]
    result = client.upload_file("items", 1, str(img))
    assert result["url"] is not None
    assert "img.png" in result["url"]


# CL-06b: 一覧が新しい順でも、Location の ID でアップロードした添付を選ぶ
@patch("elab_doc_sync.client.requests.request")
def test_upload_file_picks_new_upload_by_location(mock_req, client, tmp_path):
    img = tmp_path / "img.png"
    img.write_bytes(b"new")
    upload_resp = _mock_response(headers={"location": "https://elab.example.com/api/v2/items/1/uploads/101"})
    list_resp = _mock_response([
        {"real_name": "img.png", "long_name": "new-blob", "storage": "2", "id": 101},
        {"real_name": "img.png", "long_name": "old-blob", "storage": "2", "id": 100},
    ])
    mock_req.side_effect = [_mock_response([]), upload_resp, list_resp]
    result = client.upload_file("items", 1, str(img))
    assert result["id"] == 101
    assert "new-blob" in result["url"]


# CL-06c: Location がなければ同じハッシュで ID が最大の添付を選ぶ（一覧の順序に依存しない）
@patch("elab_doc_sync.client.requests.request")
def test_upload_file_without_location_picks_matching_hash(mock_req, client, tmp_path):
    import hashlib
    img = tmp_path / "img.png"
    img.write_bytes(b"new")
    list_resp = _mock_response([
        {"real_name": "img.png", "long_name": "new-blob", "storage": "2", "id": 101, "hash": hashlib.sha256(b"new").hexdigest()},
        {"real_name": "img.png", "long_name": "old-blob", "storage": "2", "id": 100, "hash": hashlib.sha256(b"old").hexdigest()},
    ])
    mock_req.side_effect = [_mock_response([]), _mock_response(), list_resp]
    assert client.upload_file("items", 1, str(img))["id"] == 101


# CL-06d: ハッシュが分かっていて一致しなければ、旧版を返さず特定失敗にする
@patch("elab_doc_sync.client.requests.request")
def test_upload_file_without_location_rejects_hash_mismatch(mock_req, client, tmp_path):
    import hashlib
    img = tmp_path / "img.png"
    img.write_bytes(b"new")
    list_resp = _mock_response([
        {"real_name": "img.png", "long_name": "old-blob", "storage": "2", "id": 100, "hash": hashlib.sha256(b"old").hexdigest()},
    ])
    mock_req.side_effect = [_mock_response([]), _mock_response(), list_resp]
    assert client.upload_file("items", 1, str(img))["url"] is None


# CL-06e: ハッシュを返さないサーバーでは、ハッシュなしの同名添付のうち最大 ID を使う
@patch("elab_doc_sync.client.requests.request")
def test_upload_file_without_location_or_hash_picks_highest_id(mock_req, client, tmp_path):
    img = tmp_path / "img.png"
    img.write_bytes(b"new")
    list_resp = _mock_response([
        {"real_name": "img.png", "long_name": "new-blob", "storage": "2", "id": 101},
        {"real_name": "img.png", "long_name": "old-blob", "storage": "2", "id": 100},
    ])
    mock_req.side_effect = [_mock_response([]), _mock_response(), list_resp]
    assert client.upload_file("items", 1, str(img))["id"] == 101


# CL-07
@patch("elab_doc_sync.client.requests.request")
def test_upload_file_no_url(mock_req, client, tmp_path):
    img = tmp_path / "img.png"
    img.write_bytes(b"\x89PNG")
    mock_req.side_effect = [_mock_response([]), _mock_response(), _mock_response([])]
    result = client.upload_file("items", 1, str(img))
    assert result["url"] is None


# CL-08
@patch("elab_doc_sync.client.requests.request")
def test_http_error(mock_req, client):
    resp = _mock_response()
    resp.raise_for_status.side_effect = Exception("404")
    mock_req.return_value = resp
    with pytest.raises(Exception, match="404"):
        client.get_item(999)


# CL-09
def test_verify_ssl_false():
    c = ELabFTWClient("https://x.com", "k", verify_ssl=False)
    assert c.verify_ssl is False


# CL-10
@patch("elab_doc_sync.client.requests.request")
def test_add_remove_tag(mock_req, client):
    mock_req.return_value = _mock_response()
    client.add_tag("items", 1, "mytag")
    assert mock_req.call_args[1]["json"] == {"tag": "mytag"}

    client.remove_tag("items", 1, 5)
    assert "/tags/5" in mock_req.call_args[0][1]


# CL-11
@patch("elab_doc_sync.client.requests.request")
def test_list_items_experiments(mock_req, client):
    mock_req.return_value = _mock_response([{"id": 1}, {"id": 2}])
    items = client.list_items()
    assert len(items) == 2
    exps = client.list_experiments()
    assert len(exps) == 2


# CL-12
@patch("elab_doc_sync.client.requests.request")
def test_delete_experiment(mock_req, client):
    mock_req.return_value = _mock_response()
    client.delete_experiment(3)
    assert mock_req.call_args[0] == ("DELETE", "https://elab.example.com/api/v2/experiments/3")


# CL-13
@patch("elab_doc_sync.client.requests.request")
def test_update_metadata(mock_req, client):
    mock_req.return_value = _mock_response()
    client.update_metadata("items", 1, {"key": "val"})
    call_json = mock_req.call_args[1]["json"]
    assert "metadata" in call_json
    assert json.loads(call_json["metadata"]) == {"key": "val"}


# CL-14
@patch("elab_doc_sync.client.requests.request")
def test_search_experiments(mock_req, client):
    mock_req.return_value = _mock_response([{"id": 5}])
    result = client.search_experiments(["tag1"])
    assert result == [{"id": 5}]
    assert mock_req.call_args[1]["params"] == {"tags[]": ["tag1"]}


# CL-15
@patch("elab_doc_sync.client.requests.request")
def test_append_body(mock_req, client):
    get_resp = _mock_response({"id": 1, "body": "<p>old</p>"})
    patch_resp = _mock_response()
    mock_req.side_effect = [get_resp, patch_resp]
    client.append_body(1, "new text")
    patched_body = mock_req.call_args_list[1][1]["json"]["body"]
    assert "old" in patched_body
    assert "new text" in patched_body


# CL-16
@patch("elab_doc_sync.client.requests.request")
def test_replace_body(mock_req, client):
    mock_req.return_value = _mock_response()
    client.replace_body(1, "<p>replaced</p>")
    assert mock_req.call_args[1]["json"] == {"body": "<p>replaced</p>"}


# ── FR-15/16/17 新メソッドのテスト ──────────────────────────


# CL-17: get_tags
@patch("elab_doc_sync.client.requests.request")
def test_get_tags(mock_req, client):
    mock_req.return_value = _mock_response([{"id": 1, "tag": "alpha"}, {"id": 2, "tag": "beta"}])
    tags = client.get_tags("items", 42)
    assert len(tags) == 2
    assert tags[0]["tag"] == "alpha"
    assert "/items/42/tags" in mock_req.call_args[0][1]


# CL-18: untag_by_name — タグが見つかる場合
@patch("elab_doc_sync.client.requests.request")
def test_untag_by_name_found(mock_req, client):
    get_resp = _mock_response([{"id": 5, "tag": "remove-me"}, {"id": 6, "tag": "keep"}])
    patch_resp = _mock_response()
    mock_req.side_effect = [get_resp, patch_resp]
    result = client.untag_by_name("items", 1, "remove-me")
    assert result is True
    assert mock_req.call_args[1]["json"] == {"action": "unreference"}
    assert "/tags/5" in mock_req.call_args[0][1]


# CL-19: untag_by_name — タグが見つからない場合
@patch("elab_doc_sync.client.requests.request")
def test_untag_by_name_not_found(mock_req, client):
    mock_req.return_value = _mock_response([{"id": 1, "tag": "other"}])
    result = client.untag_by_name("items", 1, "nonexistent")
    assert result is False


# CL-20: get_metadata — 正常な JSON object
@patch("elab_doc_sync.client.requests.request")
def test_get_metadata_normal(mock_req, client):
    mock_req.return_value = _mock_response({"id": 1, "metadata": '{"key": "val"}'})
    meta = client.get_metadata("items", 1)
    assert meta == {"key": "val"}


# CL-21: get_metadata — null/空
@patch("elab_doc_sync.client.requests.request")
def test_get_metadata_null(mock_req, client):
    mock_req.return_value = _mock_response({"id": 1, "metadata": None})
    assert client.get_metadata("items", 1) == {}


# CL-22: get_metadata — 不正 JSON
@patch("elab_doc_sync.client.requests.request")
def test_get_metadata_invalid_json(mock_req, client):
    mock_req.return_value = _mock_response({"id": 1, "metadata": "not-json{"})
    assert client.get_metadata("items", 1) == {}


# CL-23: get_metadata — list 型（非 dict）
@patch("elab_doc_sync.client.requests.request")
def test_get_metadata_list_type(mock_req, client):
    mock_req.return_value = _mock_response({"id": 1, "metadata": '[1, 2]'})
    assert client.get_metadata("items", 1) == {}


# CL-24: get_entity / patch_entity
@patch("elab_doc_sync.client.requests.request")
def test_get_entity(mock_req, client):
    mock_req.return_value = _mock_response({"id": 1, "status_title": "Running"})
    entity = client.get_entity("experiments", 1)
    assert entity["status_title"] == "Running"


@patch("elab_doc_sync.client.requests.request")
def test_patch_entity(mock_req, client):
    mock_req.return_value = _mock_response()
    client.patch_entity("experiments", 1, status=2)
    assert mock_req.call_args[1]["json"] == {"status": 2}


# CL-25: list_uploads
@patch("elab_doc_sync.client.requests.request")
def test_list_uploads(mock_req, client):
    mock_req.return_value = _mock_response([{"id": 1, "real_name": "img.png", "long_name": "abc.png"}])
    result = client.list_uploads("items", 42)
    assert len(result) == 1
    assert result[0]["real_name"] == "img.png"


# CL-26: download_upload via API v2 with Accept + format=binary
@patch("elab_doc_sync.client.requests.request")
def test_download_upload(mock_req, client):
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.content = b"\x89PNG"
    resp.headers = {"Content-Type": "image/png"}
    mock_req.return_value = resp
    data = client.download_upload(
        
        entity_type="items", entity_id=42, upload_id=10,
    )
    assert data == b"\x89PNG"
    call_kwargs = mock_req.call_args
    assert call_kwargs[1].get("params") == {"format": "binary"}
    assert "application/octet-stream" in call_kwargs[1]["headers"]["Accept"]


# CL-27: download_upload raises on HTTP error (4xx/5xx)
@patch("elab_doc_sync.client.requests.request")
def test_download_upload_raises_on_http_error(mock_req, client):
    from requests.exceptions import HTTPError
    resp = MagicMock()
    resp.raise_for_status.side_effect = HTTPError("404 Not Found")
    mock_req.return_value = resp
    with pytest.raises(HTTPError):
        client.download_upload(
            
            entity_type="items", entity_id=1, upload_id=999,
        )


# CL-28: download_upload raises RuntimeError when JSON is returned
@patch("elab_doc_sync.client.requests.request")
def test_download_upload_raises_on_json_response(mock_req, client):
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.content = b'{"id": 10}'
    resp.headers = {"Content-Type": "application/json"}
    mock_req.return_value = resp
    with pytest.raises(RuntimeError, match="format=binary"):
        client.download_upload(
            entity_type="items", entity_id=1, upload_id=10,
        )


# CL-28b: download_upload raises RuntimeError when HTML is returned
@patch("elab_doc_sync.client.requests.request")
def test_download_upload_raises_on_html_response(mock_req, client):
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.content = b"<html>login</html>"
    resp.headers = {"Content-Type": "text/html"}
    mock_req.return_value = resp
    with pytest.raises(RuntimeError):
        client.download_upload(
            entity_type="items", entity_id=1, upload_id=10,
        )


# CL-30: list_uploads returns expected schema fields
@patch("elab_doc_sync.client.requests.request")
def test_list_uploads_schema(mock_req, client):
    mock_req.return_value = _mock_response([
        {"id": 1, "real_name": "a.png", "long_name": "abc.png", "storage": 2, "filesize": 1024},
    ])
    uploads = client.list_uploads("items", 42)
    u = uploads[0]
    # download_upload が必要とするフィールドが存在すること
    assert "long_name" in u
    assert "real_name" in u
    assert "storage" in u


# CL-31: download_upload rejects positional arguments (keyword-only enforcement)
def test_download_upload_rejects_positional(client):
    with pytest.raises(TypeError):
        client.download_upload("items", 1, 1)


# CL-32: _download_images passes correct list_uploads fields to download_upload
def test_download_images_passes_upload_fields(tmp_path):
    """list_uploads → _download_images → download_upload の結合契約テスト。
    list_uploads の long_name/real_name/storage が download_upload に正しく渡されることを検証。"""
    from elab_doc_sync.sync import _download_images
    client = MagicMock(base_url="https://elab.example.com")
    client.list_uploads.return_value = [
        {"id": 10, "long_name": "hash123.png", "real_name": "photo.png", "storage": 2, "filesize": 500},
    ]
    client.download_upload.return_value = b"\x89PNG"
    body = "![a](https://elab.example.com/app/download.php?f=hash123.png&name=photo.png&storage=2)"
    _download_images(body, "items", 42, client, tmp_path)
    client.download_upload.assert_called_once_with(
        entity_type="items", entity_id=42, upload_id=10,
    )


# ── カテゴリ解決テスト ────────────────────────


def test_resolve_category_id_by_int(client):
    assert client.resolve_category_id("items", 3) == 3
    assert client.resolve_category_id("items", "5") == 5


@patch("elab_doc_sync.client.requests.request")
def test_resolve_category_id_by_name(mock_req, client):
    mock_req.return_value = _mock_response([{"id": 1, "title": "試薬"}, {"id": 2, "title": "機器"}])
    assert client.resolve_category_id("items", "試薬") == 1


@patch("elab_doc_sync.client.requests.request")
def test_resolve_category_id_not_found(mock_req, client):
    mock_req.return_value = _mock_response([{"id": 1, "title": "試薬"}])
    with pytest.raises(ValueError, match="見つかりません"):
        client.resolve_category_id("items", "存在しない")


@patch("elab_doc_sync.client.requests.request")
def test_resolve_category_id_uses_current_entity_for_unlisted_category(mock_req, client):
    # 読み取り権限のないカテゴリは一覧に出ないが、文書側の category_title で解決できる
    mock_req.return_value = _mock_response([{"id": 65, "title": "OTHER"}])
    current = {"category": 64, "category_title": "SPECIFICATION"}
    assert client.resolve_category_id("items", "SPECIFICATION", current=current) == 64
    mock_req.assert_not_called()


@patch("elab_doc_sync.client.requests.request")
def test_resolve_category_id_not_found_suggests_numeric_id(mock_req, client):
    mock_req.return_value = _mock_response([{"id": 65, "title": "OTHER"}])
    with pytest.raises(ValueError, match="数字で指定"):
        client.resolve_category_id("items", "SPECIFICATION", current={"category": 65, "category_title": "OTHER"})


# ── カテゴリ一覧の取得先テスト ────────────────────────


def _http_error_response(status_code):
    import requests
    resp = _mock_response({"code": status_code}, status_code=status_code)
    resp.raise_for_status.side_effect = requests.HTTPError(f"{status_code}", response=resp)
    return resp


@patch("elab_doc_sync.client.requests.request")
def test_list_categories_items_uses_resources_categories(mock_req, client):
    # 新しい eLabFTW では items_types はテンプレート一覧。カテゴリはチームの resources_categories から読む
    mock_req.return_value = _mock_response([{"id": 7, "title": "試薬"}, {"id": 8, "title": "機器"}])
    assert client.list_categories("items") == [{"id": 7, "title": "試薬"}, {"id": 8, "title": "機器"}]
    mock_req.assert_called_once()
    assert mock_req.call_args[0] == ("GET", "https://elab.example.com/api/v2/teams/current/resources_categories")


@pytest.mark.parametrize("status_code", [400, 404])
@patch("elab_doc_sync.client.requests.request")
def test_list_categories_items_falls_back_to_items_types(mock_req, client, status_code):
    # resources_categories がない旧版のサーバーでは、カテゴリ一覧だった items_types を使う
    mock_req.side_effect = [_http_error_response(status_code), _mock_response([{"id": 3, "title": "試薬"}])]
    assert client.list_categories("items") == [{"id": 3, "title": "試薬"}]
    assert [c[0] for c in mock_req.call_args_list] == [
        ("GET", "https://elab.example.com/api/v2/teams/current/resources_categories"),
        ("GET", "https://elab.example.com/api/v2/items_types"),
    ]


@patch("elab_doc_sync.client.requests.request")
def test_list_categories_items_other_errors_are_raised(mock_req, client):
    import requests
    mock_req.return_value = _http_error_response(403)
    with pytest.raises(requests.HTTPError):
        client.list_categories("items")
    mock_req.assert_called_once()


@patch("elab_doc_sync.client.requests.request")
def test_list_categories_experiments_uses_team_endpoint(mock_req, client):
    # /api/v2/experiments_categories は存在せず 400 になる。チームのサブモデルから読む
    mock_req.return_value = _mock_response([{"id": 5, "title": "合成"}])
    assert client.list_categories("experiments") == [{"id": 5, "title": "合成"}]
    assert mock_req.call_args[0] == ("GET", "https://elab.example.com/api/v2/teams/current/experiments_categories")


@patch("elab_doc_sync.client.requests.request")
def test_list_categories_experiments_has_no_fallback(mock_req, client):
    # /api/v2/experiments_categories はどの版にもないため、代替の API は呼ばない
    import requests
    mock_req.return_value = _http_error_response(400)
    with pytest.raises(requests.HTTPError):
        client.list_categories("experiments")
    mock_req.assert_called_once()


@patch("elab_doc_sync.client.requests.request")
def test_list_categories_null_response_is_empty(mock_req, client):
    resp = _mock_response()
    resp.json.return_value = None
    mock_req.return_value = resp
    assert client.list_categories("items") == []
    assert client.list_categories("experiments") == []


@patch("elab_doc_sync.client.requests.request")
def test_resolve_category_by_resources_categories_not_templates(mock_req, client):
    # テンプレートとカテゴリの ID が重なっても、カテゴリ一覧の名前で解決する
    templates = [{"id": 12, "title": "テンプレートA", "category": 12, "category_title": "依頼"}]
    categories = [{"id": 11, "title": "仕様書"}, {"id": 12, "title": "依頼"}]

    def fake_request(method, url, **kwargs):
        return _mock_response(categories if url.endswith("/resources_categories") else templates)

    mock_req.side_effect = fake_request
    assert client.resolve_category_name("items", 12) == "依頼"
    assert client.resolve_category_id("items", "仕様書") == 11


@pytest.mark.parametrize("outcome", ["timeout", "disconnect", "server_error", "cut_response", "redirect"])
@pytest.mark.parametrize("new_count", [0, 1, 2])
@patch("elab_doc_sync.client.requests.request")
def test_upload_unknown_response_is_never_reposted(mock_req, client, tmp_path, outcome, new_count):
    import hashlib
    import requests
    img = tmp_path / "upload.png"
    img.write_bytes(b"image")
    entry = {"real_name": img.name, "long_name": "old", "storage": "1", "id": 10,
             "sha256": hashlib.sha256(b"image").hexdigest()}
    entries = [entry] + [dict(entry, id=11 + i, long_name=f"new{i}") for i in range(new_count)]
    failure = requests.Timeout() if outcome == "timeout" else requests.ConnectionError()
    if outcome == "server_error":
        failure = _mock_response()
        failure.status_code = 503
        failure.raise_for_status.side_effect = requests.HTTPError(response=failure)
    if outcome == "cut_response":
        failure = requests.exceptions.ChunkedEncodingError()
    if outcome == "redirect":
        failure = _mock_response(status_code=307, headers={"location": "/elsewhere"})
    mock_req.side_effect = [_mock_response([entry]), failure, _mock_response(entries)]
    if new_count == 1:
        assert client.upload_file("items", 1, str(img))["id"] == 11
    else:
        with pytest.raises(RuntimeError, match="添付一覧"):
            client.upload_file("items", 1, str(img))
    assert [c.args[0] for c in mock_req.call_args_list] == ["GET", "POST", "GET"]
    assert mock_req.call_args_list[1].kwargs["allow_redirects"] is False


@patch("elab_doc_sync.client.requests.request")
def test_upload_file_no_retry_on_4xx(mock_req, client, tmp_path):
    from requests.exceptions import HTTPError
    img = tmp_path / "fail.png"
    img.write_bytes(b"image")
    denied = _mock_response()
    denied.status_code = 403
    denied.raise_for_status.side_effect = HTTPError(response=denied)
    mock_req.side_effect = [_mock_response([]), denied]
    with pytest.raises(HTTPError):
        client.upload_file("items", 1, str(img))
    assert [c.args[0] for c in mock_req.call_args_list] == ["GET", "POST"]


# User Info / Team 関連テスト
# ─────────────────────────────────────────────────────────────

# CL-37: get_user_info は /api/v2/users/me を呼ぶ
@patch("elab_doc_sync.client.requests.request")
def test_get_user_info(mock_req, client):
    user_data = {"userid": 2, "firstname": "Test", "lastname": "User", "team": 1, "teams": [{"id": 1, "name": "CellStats"}]}
    mock_req.return_value = _mock_response(user_data)
    result = client.get_user_info()
    assert result["userid"] == 2
    assert result["team"] == 1
    assert mock_req.call_args[0] == ("GET", "https://elab.example.com/api/v2/users/me")


# CL-38: get_active_team はアクティブチームの (id, name) を返す
@patch("elab_doc_sync.client.requests.request")
def test_get_active_team(mock_req, client):
    user_data = {"userid": 2, "team": 12, "teams": [
        {"id": 1, "name": "CellStats"},
        {"id": 12, "name": "高耐久膜チーム"},
    ]}
    mock_req.return_value = _mock_response(user_data)
    team_id, team_name = client.get_active_team()
    assert team_id == 12
    assert team_name == "高耐久膜チーム"


# CL-39: get_active_team - teams にアクティブチームが見つからない場合は (id, None)
@patch("elab_doc_sync.client.requests.request")
def test_get_active_team_name_not_found(mock_req, client):
    user_data = {"userid": 2, "team": 99, "teams": [{"id": 1, "name": "CellStats"}]}
    mock_req.return_value = _mock_response(user_data)
    team_id, team_name = client.get_active_team()
    assert team_id == 99
    assert team_name is None


# CL-40: get_active_team - team フィールドがない場合は (0, None)
@patch("elab_doc_sync.client.requests.request")
def test_get_active_team_no_team_field(mock_req, client):
    user_data = {"userid": 2, "teams": []}
    mock_req.return_value = _mock_response(user_data)
    team_id, team_name = client.get_active_team()
    assert team_id == 0
    assert team_name is None


@pytest.mark.parametrize("method", ["get_item", "get_experiment"])
@pytest.mark.parametrize("state", [3, "3"])
@patch("elab_doc_sync.client.requests.request")
def test_soft_deleted_entity_is_missing(mock_req, method, state, client):
    from requests import HTTPError
    mock_req.return_value = _mock_response({"id": 42, "state": state})
    with pytest.raises(HTTPError) as error:
        getattr(client, method)(42)
    assert error.value.response.status_code == 404


@patch("elab_doc_sync.client.requests.request")
def test_get_tags_null_is_empty(mock_req, client):
    response = _mock_response()
    response.json.return_value = None
    mock_req.return_value = response
    assert client.get_tags("items", 42) == []


# CL-links: リンクの一覧・追加・削除
@patch("elab_doc_sync.client.requests.request")
def test_links_endpoints(mock_req, client):
    mock_req.return_value = _mock_response([{"entityid": 7, "title": "x"}])
    assert client.list_links("experiments", 1, "items") == [{"entityid": 7, "title": "x"}]
    assert mock_req.call_args[0][0] == "GET"
    assert mock_req.call_args[0][1].endswith("/api/v2/experiments/1/items_links")

    mock_req.return_value = _mock_response()
    client.add_link("items", 2, "experiments", 9)
    assert mock_req.call_args[0][0] == "POST"
    assert mock_req.call_args[0][1].endswith("/api/v2/items/2/experiments_links/9")
    assert mock_req.call_args[1]["json"] == {"action": "create"}

    client.remove_link("items", 2, "experiments", 9)
    assert mock_req.call_args[0][0] == "DELETE"
    assert mock_req.call_args[0][1].endswith("/api/v2/items/2/experiments_links/9")


@patch("elab_doc_sync.client.requests.request")
def test_list_links_null_is_empty(mock_req, client):
    mock_req.return_value = _mock_response()
    mock_req.return_value.json.return_value = None
    assert client.list_links("items", 1, "experiments") == []


def test_upload_digest_reads_text_attachment_in_chunks(client):
    import hashlib
    with patch.object(client, "_req") as request:
        response = request.return_value.__enter__.return_value
        response.headers = {"Content-Type": "text/plain"}
        response.iter_content.return_value = [b"protocol", b" notes"]
        digest = client.upload_digest(entity_type="items", entity_id=1, upload_id=44)
    assert digest == hashlib.sha256(b"protocol notes").hexdigest()
    assert request.call_args.kwargs["stream"]
    response.iter_content.assert_called_once_with(chunk_size=1024 * 1024)

@patch("elab_doc_sync.client.requests.request")
def test_preserve_upload_receipt_after_listing_failure(mock_req, client, tmp_path):
    import hashlib
    from requests import Timeout
    from elab_doc_sync.client import UploadConfirmationError

    path = tmp_path / "data.csv"
    path.write_bytes(b"values")
    mock_req.side_effect = [_mock_response([]), _mock_response(headers={"location": "/uploads/8"}), Timeout()]
    with pytest.raises(UploadConfirmationError) as error:
        client.upload_file("items", 1, str(path))
    assert error.value.receipt == {"id": 8, "name": "data.csv", "size": 6,
                                   "sha256": hashlib.sha256(b"values").hexdigest()}


@patch("elab_doc_sync.client.requests.request")
def test_acknowledged_id_missing_from_listing_returns_receipt(mock_req, client, tmp_path):
    path = tmp_path / "table.csv"
    path.write_bytes(b"test")
    mock_req.side_effect = [_mock_response([]), _mock_response(headers={"location": "/uploads/8"}),
                            _mock_response([{"id": 9, "real_name": path.name, "long_name": "other", "storage": 1}])]
    result = client.upload_file("items", 1, str(path))
    assert result["url"] is None and result["receipt"]["id"] == 8


@pytest.mark.parametrize("storage,available", [("", False), (0, True)])
@patch("elab_doc_sync.client.requests.request")
def test_storage_required_before_returning_download_url(mock_req, client, tmp_path, storage, available):
    path = tmp_path / "table.csv"
    path.write_bytes(b"values")
    entry = {"id": 4, "real_name": path.name, "long_name": "blob", "storage": storage}
    mock_req.side_effect = [_mock_response([]), _mock_response(headers={"location": "/uploads/4"}),
                            _mock_response([entry])]
    result = client.upload_file("items", 1, str(path))
    assert bool(result["url"]) is available and result["receipt"]["id"] == 4


@patch("elab_doc_sync.client.requests.request")
def test_successful_upload_without_location_verifies_legacy_digest(mock_req, client, tmp_path):
    from hashlib import md5
    path = tmp_path / "table.csv"
    path.write_bytes(b"values")
    entry = {"id": 4, "real_name": path.name, "long_name": "blob", "storage": 0, "hash": md5(b"values").hexdigest()}
    binary = _mock_response()
    binary.__enter__.return_value = binary
    binary.iter_content.return_value = [b"val", b"ues"]
    mock_req.side_effect = [_mock_response([]), _mock_response(), _mock_response([entry]), binary]
    assert client.upload_file("items", 1, str(path))["id"] == 4


def test_upload_url_encodes_query_values():
    from urllib.parse import parse_qs, urlsplit
    from elab_doc_sync.client import upload_url
    from elab_doc_sync.sync import _article_upload

    url = upload_url("https://elab.example", {"long_name": "a/b#1", "real_name": "測定&A+(1).pdf", "storage": 0})
    assert parse_qs(urlsplit(url).query) == {"f": ["a/b#1"], "name": ["測定&A+(1).pdf"], "storage": ["0"]}
    assert not urlsplit(url).fragment
    assert _article_upload(url, {"a/b#1": {"id": 7}}, {}, "https://elab.example", "items", 1) == {"id": 7}


def test_article_upload_requires_the_configured_installation_path():
    from elab_doc_sync.sync import _article_upload

    base = "https://elab.example/lab"
    item = {"id": 7}
    def resolve(url):
        return _article_upload(url, {"file": item}, {"7": item}, base, "items", 1)

    assert resolve("./app/download.php?f=file") == item
    assert resolve("/lab/api/v2/items/1/uploads/7") == item
    assert resolve("/api/v2/items/1/uploads/7") is None
    assert resolve("https://elab.example/app/download.php?f=file") is None


# CL-28c: 画像でない添付（.txt など）の text/plain 応答は、元の名前が分かれば実体として受け取る
@pytest.mark.parametrize("real_name", ["notes.md.txt", "plan.md", "data.csv", "log"])
@patch("elab_doc_sync.client.requests.request")
def test_download_upload_accepts_text_attachment(mock_req, client, real_name):
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.content = "# 構想\n本文".encode("utf-8")
    resp.headers = {"Content-Type": "text/plain;charset=UTF-8"}
    mock_req.return_value = resp
    data = client.download_upload(entity_type="experiments", entity_id=2612, upload_id=23108,
                                  real_name=real_name)
    assert data == resp.content


# CL-28d: 元の名前が無い・画像やバイナリの名前のときは、text/plain を従来どおり拒否する
@pytest.mark.parametrize("real_name", [None, "photo.png", "report.pdf"])
@patch("elab_doc_sync.client.requests.request")
def test_download_upload_rejects_text_for_binary_names(mock_req, client, real_name):
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.content = b"proxy error"
    resp.headers = {"Content-Type": "text/plain;charset=UTF-8"}
    mock_req.return_value = resp
    with pytest.raises(RuntimeError, match="format=binary"):
        client.download_upload(entity_type="items", entity_id=1, upload_id=10, real_name=real_name)


# CL-28e: .json の添付は受け取り、アップロードのメタデータ応答は拒否する
@patch("elab_doc_sync.client.requests.request")
def test_download_upload_json_attachment_vs_metadata(mock_req, client):
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.headers = {"Content-Type": "application/json"}
    mock_req.return_value = resp
    resp.content = b'{"wells": 96}'
    assert client.download_upload(entity_type="items", entity_id=1, upload_id=10,
                                  real_name="recipe.json") == b'{"wells": 96}'
    resp.content = b'{"id": 10, "real_name": "recipe.json", "long_name": "ab/abc.json"}'
    with pytest.raises(RuntimeError):
        client.download_upload(entity_type="items", entity_id=1, upload_id=10, real_name="recipe.json")
    with pytest.raises(RuntimeError):
        client.download_upload(entity_type="items", entity_id=1, upload_id=10, real_name="notes.txt")


# CL-28f: text/html は .html の添付のときだけ受け取る
@patch("elab_doc_sync.client.requests.request")
def test_download_upload_html_only_for_html_names(mock_req, client):
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.content = b"<html>page</html>"
    resp.headers = {"Content-Type": "text/html; charset=UTF-8"}
    mock_req.return_value = resp
    assert client.download_upload(entity_type="items", entity_id=1, upload_id=10,
                                  real_name="page.html") == resp.content
    with pytest.raises(RuntimeError):
        client.download_upload(entity_type="items", entity_id=1, upload_id=10, real_name="notes.txt")


# CL-28g: push の既存添付との照合（strict）は、text/plain の添付でも止まらない
@patch("elab_doc_sync.client.requests.request")
def test_matching_upload_compares_text_attachment(mock_req, client):
    import hashlib
    from elab_doc_sync.sync import _matching_upload
    body = "# 計画\n".encode("utf-8")
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.headers = {"Content-Type": "text/plain;charset=UTF-8"}
    resp.iter_content.return_value = [body]
    resp.__enter__.return_value = resp
    mock_req.return_value = resp
    entry = {"id": 23108, "size": len(body), "url": "u"}
    found = _matching_upload([entry], "plan.md.txt", len(body), hashlib.sha256(body).hexdigest(),
                             client, "experiments", 2612, True, ())
    assert found is entry


# CL-28h: 一覧の SHA-256 があるときは、名前でなく本文の SHA-256 で実体かを決める
@patch("elab_doc_sync.client.requests.request")
def test_download_upload_verifies_sha256_of_text_response(mock_req, client):
    import hashlib
    body = b"real attachment"
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.headers = {"Content-Type": "text/plain"}
    mock_req.return_value = resp
    digest = hashlib.sha256(body).hexdigest()
    # 一致: 受け取る（メタデータと同じ形の JSON 添付も、名前に関係なく受け取る）
    resp.content = body
    assert client.download_upload(entity_type="items", entity_id=1, upload_id=10,
                                  real_name="a.txt", expected_hash=digest) == body
    meta_like = b'{"real_name": "x", "long_name": "y"}'
    resp.headers = {"Content-Type": "application/json"}
    resp.content = meta_like
    assert client.download_upload(entity_type="items", entity_id=1, upload_id=10, real_name="a.json",
                                  expected_hash=hashlib.sha256(meta_like).hexdigest()) == meta_like
    # 不一致: .txt でも、プロキシのエラーページとして拒否する
    resp.headers = {"Content-Type": "text/plain"}
    resp.content = b"502 Bad Gateway"
    with pytest.raises(RuntimeError, match="format=binary"):
        client.download_upload(entity_type="items", entity_id=1, upload_id=10,
                               real_name="a.txt", expected_hash=digest)


# CL-28i: SHA-256 が無い旧添付は、一覧のサイズと本文のバイト数が違うと拒否する
@patch("elab_doc_sync.client.requests.request")
def test_download_upload_checks_size_without_sha256(mock_req, client):
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.headers = {"Content-Type": "text/plain"}
    mock_req.return_value = resp
    resp.content = b"502 Bad Gateway"
    with pytest.raises(RuntimeError, match="一致しませんでした"):
        client.download_upload(entity_type="items", entity_id=1, upload_id=10,
                               real_name="a.txt", expected_size=5000)
    resp.content = b"hello"
    assert client.download_upload(entity_type="items", entity_id=1, upload_id=10,
                                  real_name="a.txt", expected_size=5) == b"hello"


# CL-28j: サイズ 0 も有効な期待値。旧添付の MD5 でも本文を照合する。拒否の理由は表示で分かる
@patch("elab_doc_sync.client.requests.request")
def test_download_upload_zero_size_md5_and_reasons(mock_req, client):
    import hashlib
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.headers = {"Content-Type": "text/plain"}
    mock_req.return_value = resp
    resp.content = b"502 Bad Gateway"
    with pytest.raises(RuntimeError, match="サイズ"):
        client.download_upload(entity_type="items", entity_id=1, upload_id=10,
                               real_name="empty.txt", expected_size=0)
    resp.content = b""
    assert client.download_upload(entity_type="items", entity_id=1, upload_id=10,
                                  real_name="empty.txt", expected_size=0) == b""
    resp.content = b"old file"
    md5 = hashlib.md5(b"old file").hexdigest()
    assert client.download_upload(entity_type="items", entity_id=1, upload_id=10,
                                  real_name="old.txt", expected_hash=md5) == b"old file"
    resp.content = b"502 Bad Gateway"
    with pytest.raises(RuntimeError, match="ハッシュ"):
        client.download_upload(entity_type="items", entity_id=1, upload_id=10,
                               real_name="old.txt", expected_hash=md5)
    # サイズが合っていても名前が合わなければ、サイズの不一致とは表示しない
    resp.content = b"12345"
    with pytest.raises(RuntimeError, match="名前が画像") as exc:
        client.download_upload(entity_type="items", entity_id=1, upload_id=10,
                               real_name="a.png", expected_size=5)
    assert "サイズ" not in str(exc.value).split("eLabFTW")[0]
