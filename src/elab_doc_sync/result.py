"""コマンドの実行結果。

`run_*` 関数は CommandResult を返す。CLI（`cmd_*`）は echo=cli_echo を渡して従来どおり 1 行ずつ
表示し、exit_code を終了コードにする。MCP サーバーは echo を渡さず、data を JSON で返す。
"""

import re
import sys
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from typing import Callable

from .i18n import tr

# returns_partial_result の実行中に作られた CommandResult
_created: ContextVar[list | None] = ContextVar("elab_doc_sync_created_results", default=None)


def cli_echo(message: str, stderr: bool = False) -> None:
    """CLI 用の表示先。警告・エラーは標準エラー出力に出す。"""
    print(message, file=sys.stderr if stderr else sys.stdout)


@dataclass
class CommandResult:
    exit_code: int = 0
    data: dict = field(default_factory=dict)
    messages: list[str] = field(default_factory=list)
    # 警告・エラー（CLI では標準エラー出力）。messages には含めない
    warnings: list[str] = field(default_factory=list)
    # 表示先 echo(message, stderr=False)。CLI は cli_echo を渡し、途中で例外になってもそこまでの表示を残す
    echo: Callable[..., None] | None = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        created = _created.get()
        if created is not None:
            created.append(self)

    def say(self, message: str = "") -> None:
        """人向けの表示を 1 行（改行を含んでもよい）追加する。"""
        self.messages.append(message)
        if self.echo is not None:
            self.echo(message)

    def warn(self, message: str) -> None:
        """警告・エラーを 1 行追加する。"""
        self.warnings.append(message)
        if self.echo is not None:
            self.echo(message, stderr=True)

    def fail(self, message: str, exit_code: int = 1) -> "CommandResult":
        """エラーを追加して終了コードを設定し、自身を返す（`return res.fail(...)` で使う）。"""
        self.warn(message)
        self.exit_code = exit_code
        return self

    def to_dict(self) -> dict:
        return {"exit_code": self.exit_code, "data": self.data, "messages": self.messages,
                "warnings": self.warnings}


def progress(message: str = "", *, warning: bool = False) -> None:
    """深い同期処理の進捗を現在の結果へ渡す。単独で使う場合は CLI に表示する。"""
    created = _created.get()
    if created:
        result = created[0]
        if warning:
            result.warnings.append(message)
            if result.echo is not None:
                result.echo(message)  # 従来の CLI では同期エンジンの通知を stdout に出す
        else:
            result.say(message)
    else:
        cli_echo(message)


def returns_partial_result(fn):
    """run_* 用。途中で例外になったら、それまでの CommandResult を例外の partial_result に付ける。

    書き換え系では一部の変更が済んだ後に失敗することがあるため、呼び出し元（MCP など）が
    済んだ変更を確認できるようにする。
    """
    @wraps(fn)
    def wrapper(*args, **kwargs):
        token = _created.set([])
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            created = _created.get()
            if created and getattr(exc, "partial_result", None) is None:
                exc.partial_result = created[0]
            raise
        finally:
            _created.reset(token)
    return wrapper


def redact(text: str, *secrets: str | None) -> str:
    """text に含まれる秘密値（API キーなど）を *** に置き換える。

    例外メッセージは値を repr やバイト列の表記で含むことがあるため、それらの表記と、
    改行で区切られた各部分（4 文字以上）も置き換える。
    """
    for secret in secrets:
        if not isinstance(secret, str) or not secret:
            continue
        variants = {secret, repr(secret)[1:-1], repr(secret.encode("utf-8"))[2:-1]}
        variants.update(part for part in secret.splitlines() if len(part.strip()) >= 4)
        for variant in sorted(variants, key=len, reverse=True):
            if variant:
                text = text.replace(variant, "***")
    return text


# URL に埋め込まれたユーザー名・パスワード（scheme://user:pass@host）の、:// の後ろの部分。
# 認証情報に使える文字は URL_USERINFO_CHARS（設定の読み込みも同じ文字だけを受け付ける。ほかは %xx と書く）。
# これで設定が受け付けた認証情報は必ず全体を伏せ、引用符・カンマ・括弧・空白・全角文字の先までは伏せない。
# ホストとの区切りはその範囲の最後の @（記事本文などには生の @ を含む旧い形式もありうる）。
URL_USERINFO_CHARS = "A-Za-z0-9._~%!$&*+;=:-"
_URL_USERINFO = re.compile(rf"[@{URL_USERINFO_CHARS}]*[{URL_USERINFO_CHARS}]@")
# エラー文・警告用。設定の検証を通らない URL（記事本文や入力値由来など）も入りうるので、次の / か空白より前の
# 最後の @ までを、文字の種類を問わず伏せる（短い文なので、伏せすぎても読める）。空白を含む認証情報は伏せきれない。
_LOOSE_USERINFO = re.compile(r"[^/\s]*@")
_SCHEME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789+.-")


def redact_url_credentials(text: str, *, loose: bool = False) -> str:
    """文中の URL に含まれるユーザー名・パスワード（scheme://user:pass@）を *** にする。

    日本語の直後に続く URL も対象にする。長い本文でも線形時間で済むよう、:// の位置から調べる。
    loose=True（エラー文・警告用）では、次の / か空白より前の最後の @ までを、文字の種類を問わず伏せる。
    """
    userinfo = _LOOSE_USERINFO if loose else _URL_USERINFO
    parts = []
    last = 0
    start = text.find("://")
    while start != -1:
        scheme = start
        while scheme > 0 and text[scheme - 1] in _SCHEME_CHARS:
            scheme -= 1
        # スキームは英字で始まる。差分の行頭の + や - などはスキームに含めない。
        while scheme < start and not text[scheme].isalpha():
            scheme += 1
        rest = start + 3
        found = userinfo.match(text, rest)
        if scheme < start and text[scheme].isalpha() and found:
            parts.append(text[last:rest] + "***@")
            last = found.end()
            start = text.find("://", last)
        else:
            start = text.find("://", rest)
    parts.append(text[last:])
    return "".join(parts)




def error_text(exc: Exception, api_key: str | None = None) -> str:
    """HTTP エラーは URL を省き、それ以外の例外文では接続先の API キーと URL の認証情報を伏せる。"""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if status is not None:
        reason = {
            401: tr("認証エラー", "Authentication failed"),
            403: tr("権限がありません", "Permission denied"),
            404: tr("見つかりません", "Not found"),
        }.get(status)
        return f"HTTP {status}" + (tr("（{}）", " ({})").format(reason) if reason else "")
    return redact_url_credentials(redact(str(exc), api_key), loose=True)
