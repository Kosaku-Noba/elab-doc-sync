"""Display language for esync. Never translate entry content or protocol keys."""

import locale
import os
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

_LANG: ContextVar[str | None] = ContextVar("esync_language", default=None)


def _automatic() -> str:
    # Do not change the process locale (in particular, file or number handling).
    for key in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(key, "").strip()
        if value:
            break
    else:
        try:
            value = locale.getlocale()[0] or ""
        except (ValueError, locale.Error):
            value = ""
    code = value.lower().split(".", 1)[0].replace("-", "_").split("_", 1)[0]
    return "ja" if code in ("ja", "japanese") else "en"


def _resolve(language: str | None) -> str:
    value = language if language is not None else os.environ.get("ESYNC_LANG", "auto")
    value = value.strip().lower()
    return value if value in ("ja", "en") else _automatic()


def get_language() -> str:
    return _LANG.get() or _resolve(None)


@contextmanager
def use_language(language: str | None) -> Iterator[None]:
    """Pin a CLI invocation or MCP request to one locale, including worker threads."""
    token = _LANG.set(_resolve(language))
    try:
        yield
    finally:
        _LANG.reset(token)


def tr(ja: str, en: str) -> str:
    """Choose a display string. Pass templates before interpolating user data."""
    return ja if get_language() == "ja" else en


# The CLI and VS Code share these original state values over JSON. Only format
# them for human display, never use the translated strings in state comparisons.
_STATE_EN = {
    "最新": "Up to date",
    "未追跡": "Untracked",
    "送信待ち": "Pending push",
    "取得待ち": "Pending pull",
    "競合": "Conflict",
    "競合マーカーあり": "Unresolved conflict markers",
    "基準情報なし": "Missing baseline",
    "リモート削除": "Deleted on server",
    "同期未完了": "Incomplete sync",
    "確認失敗": "Check failed",
    "作成結果不明": "Creation unconfirmed",
    "リネーム予定": "Pending rename",
    "ローカル削除": "Deleted locally",
    "ローカルにファイルなし": "Missing local file",
    "再開不可": "Cannot resume",
}


def state_label(state: str) -> str:
    return tr(state, _STATE_EN.get(state, state))
