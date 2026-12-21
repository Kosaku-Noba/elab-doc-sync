"""eLabFTW API v2 client for items, experiments, uploads, tags, and metadata."""

import hashlib
import json
from decimal import Decimal
import logging
import re
import requests
import urllib3
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from .i18n import tr

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
logger = logging.getLogger(__name__)


def upload_sha256(entry):
    """一覧の SHA-256 だけを採用する。旧添付の MD5 などは実体の照合が必要。"""
    for field in ("sha256", "hash"):
        value = entry.get(field)
        if isinstance(value, str) and re.fullmatch(r"[A-Fa-f0-9]{64}", value):
            return value.lower()
    return None


def public_url(base_url):
    url = urlsplit(str(base_url))
    return url._replace(netloc=url.netloc.rsplit("@", 1)[-1], query="", fragment="").geturl()


def server_id(base_url):
    """同じ eLabFTW かを比べ、状態ファイルに残す接続先の表記。認証情報を除き、末尾の / をそろえる。

    以前の状態ファイルには認証情報を含む URL がそのまま記録されていることがあるので、
    比較では記録側にも必ずこの関数を通す。
    """
    return public_url(str(base_url)).rstrip("/")


_BINARY_LOOKING_SUFFIXES = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".tif", ".tiff",
    ".pdf", ".zip", ".gz", ".7z", ".xlsx", ".xls", ".docx", ".doc", ".pptx",
    ".mp4", ".webm", ".mov", ".avi", ".stl", ".step", ".stp", ".bin",
})


_HASH_ALGORITHMS = {32: "md5", 64: "sha256"}


def _listed_hash_matches(content, listed_hash):
    """一覧のハッシュ（SHA-256 または旧添付の MD5）と本文が一致するかを返す。

    形式が分からない値は None（照合しない）。
    """
    if not isinstance(listed_hash, str) or not re.fullmatch(r"[A-Fa-f0-9]+", listed_hash):
        return None
    algorithm = _HASH_ALGORITHMS.get(len(listed_hash))
    if algorithm is None:
        return None
    return hashlib.new(algorithm, content).hexdigest() == listed_hash.lower()


def _text_response_problem(content_type, content, real_name, expected_hash=None,
                           expected_size=None):
    """format=binary のテキスト系応答が添付そのものでないと言える理由を返す（問題なしは None）。

    一覧にハッシュ（expected_hash。SHA-256、旧添付は MD5）があるときは、それと
    応答の本文のハッシュが一致するかだけで決める。プロキシのエラーページや、
    アップロードのメタデータと同じ形の JSON 添付も、名前や形でなく実体で区別できる。
    ハッシュが無く、一覧にサイズ（expected_size。0 も有効）があるときは、本文の
    バイト数が一致しない応答を拒否したうえで、real_name から判定する。
    どちらも分からないときは real_name だけで判定する。real_name も無い
    （画像の取得など）ときは従来どおり受け取らない。
    """
    matched = _listed_hash_matches(content, expected_hash)
    if matched is not None:
        return None if matched else tr("一覧のハッシュと応答の本文が一致しませんでした。", "The response body does not match the listed hash.")
    if expected_size is not None and len(content) != expected_size:
        return tr("一覧のサイズと応答の本文のバイト数が一致しませんでした。", "The response body size differs from the listed size.")
    if not real_name:
        return tr("添付の名前が分からないため、テキスト系の応答は受け取れません。", "Cannot accept a text response without an attachment name.")
    suffix = Path(real_name).suffix.lower()
    ct = content_type.lower()
    if "application/json" in ct:
        if suffix != ".json":
            return tr("JSON の応答ですが、添付の名前が .json ではありません。",
                      "The response is JSON but the attachment name does not end in .json.")
        try:
            data = json.loads(content)
        except (ValueError, UnicodeDecodeError):
            return None
        # 添付のメタデータ応答（format=binary が効かなかった場合）は受け取らない
        if isinstance(data, dict) and {"real_name", "long_name"} <= data.keys():
            return tr("応答がアップロードのメタデータの形をしています。", "The response appears to contain upload metadata.")
        return None
    if "text/html" in ct:
        if suffix in (".html", ".htm"):
            return None
        return tr("HTML の応答ですが、添付の名前が .html ではありません。",
                  "The response is HTML but the attachment name does not end in .html or .htm.")
    # text/plain: 画像・バイナリ形式の名前でなければ、テキストの添付として受け取る
    if suffix in _BINARY_LOOKING_SUFFIXES:
        return tr("text/plain の応答ですが、添付の名前が画像・バイナリ形式です。", "Received text/plain for an image or binary attachment.")
    return None


def upload_url(base_url, upload):
    """eLabFTW の一覧から、取得可能な添付の URL を組み立てる。"""
    if not upload.get("long_name") or not upload.get("real_name") or upload.get("storage") in (None, ""):
        return None
    query = urlencode({"f": upload["long_name"], "name": upload["real_name"], "storage": upload["storage"]}, quote_via=quote)
    return f"{public_url(base_url)}/app/download.php?{query}"


class UploadConfirmationError(RuntimeError):
    """一覧で確認できなかった添付と、サーバーから受領した ID の記録。"""

    def __init__(self, message, receipt):
        super().__init__(message)
        self.receipt = receipt


class ELabFTWClient:
    def __init__(self, base_url: str, api_key: str, verify_ssl: bool = True):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.verify_ssl = verify_ssl
        self._json_headers = {"Authorization": api_key, "Content-Type": "application/json"}
        self._auth_headers = {"Authorization": api_key}

    # ── helpers ──────────────────────────────────────────────

    def _req(self, method: str, path: str, **kwargs) -> requests.Response:
        try:
            resp = requests.request(
                method, f"{self.base_url}{path}",
                headers=kwargs.pop("headers", self._json_headers),
                verify=self.verify_ssl, timeout=kwargs.pop("timeout", 30), **kwargs,
            )
        except requests.exceptions.InvalidHeader:
            raise ValueError(tr("HTTP ヘッダーの形式が不正です。API キーの改行などを確認してください",
                                "Invalid HTTP header. Check for line breaks in the API key.")) from None
        resp.raise_for_status()
        return resp

    def _get_entity(self, path: str) -> dict:
        response = self._req("GET", path)
        data = response.json()
        if str(data.get("state")) == "3":
            # eLabFTW can return HTTP 200 for soft-deleted entities. Present the
            # same missing-entity signal used by sync/pull for actual HTTP 404.
            missing = requests.Response()
            missing.status_code = 404
            raise requests.HTTPError(tr("削除済み記事: {0}", "Deleted entry: {0}").format(path), response=missing)
        return data

    def _parse_id(self, resp: requests.Response) -> int:
        loc = resp.headers.get("location", "")
        try:
            return int(resp.json().get("id", loc.split("/")[-1]))
        except Exception:
            return int(loc.split("/")[-1])

    # ── user info ────────────────────────────────────────────

    def get_user_info(self) -> dict:
        """現在の API キーに紐づくユーザー情報を取得する。

        返り値には userid, firstname, lastname, email, team (アクティブチームID),
        teams (所属チーム一覧) などが含まれる。
        """
        return self._req("GET", "/api/v2/users/me").json()

    def get_active_team(self) -> tuple[int, str | None]:
        """APIキーのアクティブチーム (id, name) を返す。

        name が解決できない場合は (id, None) を返す。
        """
        user = self.get_user_info()
        active_team_id = user.get("team")
        if not active_team_id:
            return (0, None)
        teams = user.get("teams", [])
        for t in teams:
            if t.get("id") == active_team_id:
                return (active_team_id, t.get("name"))
        return (active_team_id, None)

    # ── items ────────────────────────────────────────────────

    def list_items(self) -> list[dict]:
        return self._req("GET", "/api/v2/items").json()

    def get_item(self, item_id: int) -> dict:
        return self._get_entity(f"/api/v2/items/{item_id}")

    def create_item(self, title: str = "", body: str = "") -> int:
        resp = self._req("POST", "/api/v2/items")
        item_id = self._parse_id(resp)
        if title or body:
            self.update_item(item_id, title=title, body=body)
        return item_id

    def update_item(self, item_id: int, **fields) -> None:
        self._req("PATCH", f"/api/v2/items/{item_id}", json=fields)

    def delete_item(self, item_id: int) -> None:
        self._req("DELETE", f"/api/v2/items/{item_id}")

    # ── experiments ──────────────────────────────────────────

    def list_experiments(self) -> list[dict]:
        return self._req("GET", "/api/v2/experiments").json()

    def get_experiment(self, exp_id: int) -> dict:
        return self._get_entity(f"/api/v2/experiments/{exp_id}")

    def create_experiment(self, title: str = "", body: str = "") -> int:
        resp = self._req("POST", "/api/v2/experiments")
        exp_id = self._parse_id(resp)
        if title or body:
            self.update_experiment(exp_id, title=title, body=body)
        return exp_id

    def update_experiment(self, exp_id: int, **fields) -> None:
        self._req("PATCH", f"/api/v2/experiments/{exp_id}", json=fields)

    def delete_experiment(self, exp_id: int) -> None:
        self._req("DELETE", f"/api/v2/experiments/{exp_id}")

    def search_experiments(self, tags: list[str]) -> list[dict]:
        return self._req("GET", "/api/v2/experiments", params={"tags[]": tags}).json()

    def append_body(self, exp_id: int, text: str) -> None:
        exp = self.get_experiment(exp_id)
        body = (exp.get("body") or "") + "\n\n" + text
        self.update_experiment(exp_id, body=body)

    def replace_body(self, exp_id: int, body: str) -> None:
        self.update_experiment(exp_id, body=body)

    # ── uploads ──────────────────────────────────────────────

    def get_entity(self, entity_type: str, entity_id: int) -> dict:
        """汎用エンティティ取得。"""
        return self._req("GET", f"/api/v2/{entity_type}/{entity_id}").json()

    def patch_entity(self, entity_type: str, entity_id: int, **fields) -> None:
        """汎用エンティティ更新。"""
        self._req("PATCH", f"/api/v2/{entity_type}/{entity_id}", json=fields)

    # ── uploads ──────────────────────────────────────────────

    def upload_file(self, entity_type: str, entity_id: int, filepath: str, comment: str = "") -> dict:
        """成功時は Location を優先し、候補がなければ url=None を返す。

        応答不明時は再送せず、新しい添付の名前と SHA-256 を照合する。
        特定できない場合は UploadConfirmationError に確認手順を含める。
        URL を返す場合は receipt に id・name・size・sha256 を含める。
        """
        url = f"/api/v2/{entity_type}/{entity_id}/uploads"
        filename = Path(filepath).name
        previous_ids = {u["id"] for u in self.list_uploads(entity_type, entity_id)}
        payload = Path(filepath).read_bytes()
        digest = hashlib.sha256(payload).hexdigest()
        unknown = tr(
            "{0} #{1} の添付 {2!r} の送信結果を確認できません。自動再送を停止しました。esync diff と eLabFTW の添付一覧で ID・名前・内容を確認してください",
            "Could not confirm the upload of {2!r} to {0} #{1}. Automatic retries have stopped. Check the "
            "ID, name and contents using esync diff and the eLabFTW attachment list.",
        ).format(entity_type, entity_id, filename)
        response = None
        receipt = None
        try:
            response = self._req("POST", url, headers=self._auth_headers,
                                 files={"file": (filename, payload)}, data={"comment": comment}, timeout=60,
                                 allow_redirects=False)
            if 300 <= response.status_code < 400:
                response = None
            else:
                location = response.headers.get("location", "").rstrip("/").split("/")[-1]
                if location.isdecimal() and int(location) not in previous_ids:
                    receipt = {"id": int(location), "name": filename, "size": len(payload), "sha256": digest}
        except requests.HTTPError as exc:
            if exc.response is None or exc.response.status_code < 500:
                raise
        except (requests.Timeout, requests.ConnectionError, requests.exceptions.ChunkedEncodingError,
                requests.exceptions.ContentDecodingError):
            pass
        try:
            candidates = [u for u in self.list_uploads(entity_type, entity_id)
                          if u["id"] not in previous_ids and u.get("real_name") == filename
                          and upload_url(self.base_url, u)]
            if response is None:
                matches = []
                for candidate in candidates:
                    remote_digest = upload_sha256(candidate)
                    if not remote_digest:
                        remote_digest = self.upload_digest(entity_type=entity_type, entity_id=entity_id,
                                                           upload_id=candidate["id"])
                    if remote_digest == digest:
                        matches.append(candidate)
                if len(matches) != 1:
                    raise ValueError(tr("一致する新規添付を一意に特定できません", "Could not uniquely identify a matching new attachment."))
                upload = matches[0]
            else:
                location = response.headers.get("location", "").rstrip("/").split("/")[-1]
                upload = next((u for u in candidates if str(u["id"]) == location), None)
                if upload is None and receipt is None and candidates:
                    same = []
                    for candidate in candidates:
                        known = upload_sha256(candidate)
                        if not known and (candidate.get("hash") or candidate.get("sha256")):
                            known = self.upload_digest(entity_type=entity_type, entity_id=entity_id, upload_id=candidate["id"])
                        if known == digest:
                            same.append(candidate)
                    unverified = [u for u in candidates if not (u.get("sha256") or u.get("hash"))]
                    upload = max(same or unverified, key=lambda u: u["id"], default=None)
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            raise UploadConfirmationError(unknown, receipt) from exc
        if upload is None:
            return {"filename": filename, "url": None, **({"receipt": receipt, "created": True} if receipt else {})}
        return {
            "id": upload.get("id"), "filename": filename,
            "created": receipt is not None and receipt["id"] == upload["id"],
            "receipt": {"id": upload["id"], "name": filename, "size": len(payload), "sha256": digest},
            "url": upload_url(self.base_url, upload),
        }

    def delete_upload(self, entity_type: str, entity_id: int, upload_id: int) -> None:
        """添付ファイルを削除する。"""
        self._req("DELETE", f"/api/v2/{entity_type}/{entity_id}/uploads/{upload_id}")

    def list_uploads(self, entity_type: str, entity_id: int) -> list[dict]:
        """エンティティの添付ファイル一覧を返す。"""
        return self._req("GET", f"/api/v2/{entity_type}/{entity_id}/uploads").json()

    def upload_digest(self, *, entity_type: str, entity_id: int, upload_id: int) -> str:
        """照合用に添付の実体を分割して読み、MIME にかかわらず SHA-256 を返す。"""
        digest = hashlib.sha256()
        with self._req("GET", f"/api/v2/{entity_type}/{entity_id}/uploads/{upload_id}",
                       headers={**self._auth_headers, "Accept": "application/octet-stream"},
                       params={"format": "binary"}, stream=True) as response:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                digest.update(chunk)
        return digest.hexdigest()

    def download_upload(self, *, entity_type: str, entity_id: int, upload_id: int,
                        real_name: str | None = None,
                        expected_hash: str | None = None,
                        expected_size: int | None = None) -> bytes:
        """添付ファイル（画像含む全種別）のバイナリを返す。

        内部メソッド: このリポジトリ内でのみ使用。外部公開 API ではない。

        eLabFTW API v2 の /uploads/{id} に Accept: application/octet-stream と
        format=binary の両方を指定してバイナリを取得する。
        参照: https://doc.elabftw.net/api/v2/#/uploads/readUpload

        eLabFTW API v2 は format=binary 成功時にファイルの実 MIME を返す。
        テキスト系 MIME（json/html/text）が返った場合はメタデータ応答や
        プロキシ応答の可能性があるため RuntimeError を送出する。ただし
        real_name（添付の元の名前）から、その MIME が添付そのものの型と
        分かる場合（.txt・.md・.csv などの text/plain、.json の JSON、
        .html の HTML。text/plain は、画像・バイナリ形式の既知の拡張子以外すべて、
        拡張子なしを含む）は実体として受け取る。JSON はアップロードの
        メタデータ（real_name・long_name を持つ辞書）でないことも確かめる。
        expected_hash（一覧の SHA-256。旧添付は MD5）があるときは、名前でなく
        応答の本文のハッシュが一致するかだけで判定する（プロキシのエラーページを
        添付として保存しない）。ハッシュが無く expected_size（一覧のサイズ）が
        あるときは、本文のバイト数が一致することも求めたうえで名前で判定する。
        照合の順序は、(1) ハッシュ（SHA-256 の 64 桁・MD5 の 32 桁。他の形式は
        照合しない）があれば、それだけで決める（サイズは見ない）。(2) 無ければ
        サイズ、(3) 名前の順。
        ハッシュが無い添付では、プロキシのエラー応答のバイト数が一覧のサイズと
        たまたま一致する場合や、サイズも無い場合は区別できない。

        Args:
            entity_type: items / experiments
            entity_id: エンティティ ID
            upload_id: アップロード ID
            real_name: 添付の元のファイル名（分かる場合）
            expected_hash: 一覧にある添付のハッシュ（SHA-256 または MD5。分かる場合）
            expected_size: 一覧にある添付のバイト数（分かる場合）

        Raises:
            RuntimeError: 添付の型と合わないテキスト系（JSON/HTML/text）の応答の場合。
                名前や型が合っていても、一覧のハッシュ・サイズと本文が一致しないとき
        """
        resp = self._req(
            "GET", f"/api/v2/{entity_type}/{entity_id}/uploads/{upload_id}",
            headers={**self._auth_headers, "Accept": "application/octet-stream"},
            params={"format": "binary"},
        )
        ct = resp.headers.get("Content-Type", "")
        if any(t in ct for t in ("application/json", "text/html", "text/plain")):
            problem = _text_response_problem(ct, resp.content, real_name, expected_hash,
                                             expected_size)
            if problem:
                raise RuntimeError(
                    tr(
                        "添付のバイナリ取得に失敗しました（upload #{0}: Content-Type={1}）。{2}eLabFTW が format=binary "
                        "に対応していない可能性があります",
                        "Could not download the binary attachment (upload #{0}, Content-Type={1}). {2} "
                        "This eLabFTW instance may not support format=binary.",
                    ).format(upload_id, ct, problem)
                )
        return resp.content

    # ── categories ───────────────────────────────────────────

    def list_items_types(self) -> list[dict]:
        """リソースのテンプレート一覧（旧版の eLabFTW ではリソースのカテゴリ一覧）。"""
        return self._req("GET", "/api/v2/items_types").json() or []

    def list_resources_categories(self) -> list[dict]:
        """現在のチームのリソースのカテゴリ一覧。

        eLabFTW 5.3 以降は items_types がリソースのテンプレートの一覧になり、
        カテゴリは teams/{id}/resources_categories で取得する。この API がない
        旧版（5.2 以前。400 / 404）では、カテゴリ一覧だった items_types を使う。
        """
        try:
            return self._req("GET", "/api/v2/teams/current/resources_categories").json() or []
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code in (400, 404):
                return self.list_items_types()
            raise

    def list_experiments_categories(self) -> list[dict]:
        """現在のチームの実験ノートのカテゴリ一覧。

        実験ノートのカテゴリは eLabFTW 4.9 からチームのサブモデルとしてだけ提供され、
        /api/v2/experiments_categories という API はどの版にもないため、旧版向けの代替はない。
        """
        return self._req("GET", "/api/v2/teams/current/experiments_categories").json() or []

    def list_categories(self, entity_type: str) -> list[dict]:
        if entity_type == "experiments":
            return self.list_experiments_categories()
        return self.list_resources_categories()

    def resolve_category_id(self, entity_type: str, category: str | int, current: dict | None = None) -> int:
        """カテゴリ名または ID を ID に解決する。

        current にエンティティのデータを渡すと、そのカテゴリ名が一致する場合は
        一覧を引かずにその ID を使う。読み取り権限のないカテゴリは一覧 API に
        出ないが、エンティティには category_title として返るため。
        """
        try:
            return int(category)
        except (ValueError, TypeError):
            pass
        if current and current.get("category") is not None and current.get("category_title") == category:
            return int(current["category"])
        for cat in self.list_categories(entity_type):
            if cat.get("title") == category:
                return cat["id"]
        raise ValueError(tr(
            "カテゴリ「{0}」が見つかりません（API から読めないカテゴリの可能性があります）。同じカテゴリの文書から「esync category show --id <確認元の文書ID> "
            "--entity {1}」でカテゴリ ID を確認し、数字で指定してください（設定ファイル: category: 64 / CLI: esync category set 64 "
            "--id <変更対象の文書ID> --entity {1}）",
            "Category “{0}” was not found. The API may not have access to it. Run esync category show "
            "--id <SOURCE_ID> --entity {1} on an entry in that category and use its numeric category ID "
            "(configuration: category: 64 / CLI: esync category set 64 --id <TARGET_ID> --entity {1}).",
        ).format(category, entity_type))

    def resolve_category_name(self, entity_type: str, category_id: int) -> str | None:
        """カテゴリ ID を名前に解決する。見つからなければ None。"""
        for cat in self.list_categories(entity_type):
            if cat.get("id") == category_id:
                return cat.get("title")
        return None

    # ── tags ─────────────────────────────────────────────────

    def get_tags(self, entity_type: str, entity_id: int) -> list[dict]:
        data = self._req("GET", f"/api/v2/{entity_type}/{entity_id}/tags").json()
        # Untagged entities may return JSON null instead of an empty list.
        return [] if data is None else data

    def add_tag(self, entity_type: str, entity_id: int, tag: str) -> None:
        self._req("POST", f"/api/v2/{entity_type}/{entity_id}/tags", json={"tag": tag})

    def remove_tag(self, entity_type: str, entity_id: int, tag_id: int) -> None:
        self._req("DELETE", f"/api/v2/{entity_type}/{entity_id}/tags/{tag_id}")

    def untag_by_name(self, entity_type: str, entity_id: int, tag_name: str) -> bool:
        """エンティティからタグを外す（タグ自体は削除しない）。"""
        for tag in self.get_tags(entity_type, entity_id):
            if tag.get("tag") == tag_name:
                self._req("PATCH", f"/api/v2/{entity_type}/{entity_id}/tags/{tag['id']}",
                          json={"action": "unreference"})
                return True
        return False

    # ── metadata ─────────────────────────────────────────────

    def get_metadata(self, entity_type: str, entity_id: int) -> dict:
        """エンティティのメタデータを dict で返す。

        eLabFTW の metadata フィールドは JSON object 文字列または null。
        パース失敗・非 dict・falsy 値の場合は空 dict を返す（データ消失ではなく、
        eLabFTW 側にメタデータが未設定の状態と同等）。
        """
        entity = self._req("GET", f"/api/v2/{entity_type}/{entity_id}").json()
        raw = entity.get("metadata")
        if not raw:
            return {}
        try:
            parsed = json.loads(raw) if isinstance(raw, str) else raw
            return parsed if isinstance(parsed, dict) else {}
        except (json.JSONDecodeError, TypeError):
            return {}

    def get_metadata_raw(self, entity_type: str, entity_id: int, *, exact_numbers=False):
        """JSON 文字列、オブジェクト、または null を返す。編集時は数値の精度を保持する。"""
        response = self._req("GET", f"/api/v2/{entity_type}/{entity_id}")
        entity = response.json(parse_float=Decimal) if exact_numbers else response.json()
        return entity.get("metadata")

    def update_metadata(self, entity_type: str, entity_id: int, metadata: dict[str, Any]) -> None:
        self._req("PATCH", f"/api/v2/{entity_type}/{entity_id}",
                  json={"metadata": json.dumps(metadata)})

    # ── links ────────────────────────────────────────────────

    def list_links(self, entity_type: str, entity_id: int, link_type: str) -> list[dict]:
        """エンティティから link_type（experiments / items）へのリンク一覧を返す。"""
        data = self._req("GET", f"/api/v2/{entity_type}/{entity_id}/{link_type}_links").json()
        return [] if data is None else data

    def add_link(self, entity_type: str, entity_id: int, link_type: str, target_id: int) -> None:
        """エンティティから link_type の target_id へのリンクを作成する。"""
        self._req("POST", f"/api/v2/{entity_type}/{entity_id}/{link_type}_links/{target_id}",
                  json={"action": "create"})

    def remove_link(self, entity_type: str, entity_id: int, link_type: str, target_id: int) -> None:
        """エンティティから link_type の target_id へのリンクを削除する（リンク先は削除しない）。"""
        self._req("DELETE", f"/api/v2/{entity_type}/{entity_id}/{link_type}_links/{target_id}")
