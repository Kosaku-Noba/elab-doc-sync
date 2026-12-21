"""Atomic local storage, process locking, and recoverable local snapshots."""

from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from functools import wraps
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import time
import uuid

from .i18n import tr
from .result import progress

BACKUPS = ".elab-sync-backups"
RECOVERY = ".elab-sync-recovery.json"
DISPLACED_PREFIX = ".elab-displaced-"

# Windows では、ウイルス対策・インデクサなどが直前に書いたファイルを数 ms 掴み、
# os.replace が WinError 5（アクセス拒否）・32（共有違反）で失敗することがある。
_WINDOWS = os.name == "nt"
_REPLACE_RETRY_ERRORS = (5, 32)
_REPLACE_RETRY_DELAYS = (0.01, 0.02, 0.05, 0.1, 0.2, 0.3)


def _replace_with_retry(src, dst) -> None:
    """os.replace。Windows の一時的な PermissionError だけ、短い間隔で再試行する。"""
    for delay in _REPLACE_RETRY_DELAYS:
        try:
            os.replace(src, dst)
            return
        except PermissionError as exc:
            if not _WINDOWS or getattr(exc, "winerror", None) not in _REPLACE_RETRY_ERRORS:
                raise
        time.sleep(delay)
    os.replace(src, dst)


def atomic_write(path: Path, data: str | bytes, mode: int | None = None, *, exclusive=False) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError(tr("シンボリックリンクには書き込めません: {0}", "Cannot write to a symbolic link: {0}").format(path))
    if mode is None:
        mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data.encode("utf-8") if isinstance(data, str) else data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, mode)
        if exclusive:
            os.link(name, path)
        else:
            _replace_with_retry(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


@contextmanager
def hold_document(path: Path, backup: Path, expected_digest: str | None, *, asset=False):
    """対象のディレクトリ項目を先に移し、置換の瞬間にあった実ファイルを残す。"""
    if expected_digest is None:
        yield None
        return
    # 公開に必要な操作を本文を動かす前に、同じマウントで試す。
    with tempfile.TemporaryDirectory(prefix=".elab-publish-", dir=path.parent) as probe_dir:
        probe = Path(probe_dir) / "source"
        probe.touch()
        os.link(probe, probe.with_name("link"))
    slot = "displaced"
    if asset:
        slot = "displaced-asset-" + hashlib.sha256(str(path).encode()).hexdigest()
    location = backup / f"{slot}-location.json"
    archive = backup / slot / path.name
    archive.parent.mkdir(mode=0o700)
    held = archive
    try:
        path.rename(archive)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        held = Path(tempfile.mkdtemp(prefix=DISPLACED_PREFIX, dir=path.parent)) / "body"
        try:
            write_json(location, {"path": held.relative_to(backup.parent.parent).as_posix()})
            path.rename(held)
        except BaseException:
            if not held.exists():
                held.parent.rmdir()
                location.unlink(missing_ok=True)
            raise
    try:
        if held.is_symlink() or not held.is_file():
            raise ValueError(tr("保存先が通常の本文ファイルではなくなりました: {0}",
                                "The destination is no longer a regular document file: {0}").format(held))
        data = held.read_bytes()
        if held != archive:
            atomic_write(archive, data)
            progress(tr(
                "  別マウントの置換直前の実ファイル: {0}（場所の記録: {1}）",
                "  Original file on another mount before replacement: {0} (location recorded in {1})",
            ).format(held, location))
        if hashlib.sha256(data).hexdigest() != expected_digest:
            raise ValueError(tr(
                "取得中に本文が変更されました。退避した編集版: {0}",
                "The document changed during pull. A copy of the edited version is available at {0}.",
            ).format(archive))
        yield held
    except BaseException:
        # 作業用のコピーを返す。退避した inode とその後の作業用の編集を分ける。
        if held.is_file() and not held.is_symlink():
            try:
                atomic_write(path, held.read_bytes(), mode=held.stat().st_mode & 0o777, exclusive=True)
            except OSError:
                pass
        progress(tr(
            "  置換直前の版: {0}。restore 前に必要な編集を復元対象の外にコピーしてください",
            "  Version immediately before replacement: {0}. Before restoring, copy any edits you need "
            "outside the restore paths.",
        ).format(held), warning=True)
        raise


def write_json(path: Path, data) -> None:
    atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def safe_path(root: Path, relative: str) -> Path:
    """Reject traversal and symlinks, including symlinked parent directories."""
    root = root.resolve()
    part = Path(relative)
    if part.is_absolute() or not part.parts or any(p in ("..", ".git") for p in part.parts) or "\\" in relative:
        raise ValueError(tr("安全でないパスです: {0}", "Unsafe path: {0}").format(relative))
    dest = root / part
    for p in (dest, *dest.parents):
        if p == root:
            break
        if p.is_symlink():
            raise ValueError(tr("シンボリックリンクは対象外です: {0}", "Symbolic links are not supported: {0}").format(p))
    if not dest.resolve().is_relative_to(root) or dest == root:
        raise ValueError(tr("対象ディレクトリ外のパスです: {0}", "Path outside the target directory: {0}").format(relative))
    return dest


@contextmanager
def project_lock(root: Path):
    """OS-owned locks release automatically even when the process crashes."""
    root = root.resolve()
    lock_dir = Path(tempfile.gettempdir()) / ("elab-doc-sync-locks-" + str(getattr(os, "getuid", lambda: "user")()))
    lock_dir.mkdir(mode=0o700, exist_ok=True)
    lock_name = hashlib.sha256(str(root).encode()).hexdigest() + ".lock"
    with (lock_dir / lock_name).open("a+b") as stream:
        try:
            if os.name == "nt":
                import msvcrt
                stream.seek(0)
                if not stream.read(1):
                    stream.write(b"0")
                    stream.flush()
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError(tr("別のesyncが実行中です。終了後に再実行してください",
                                  "Another esync process is running. Wait for it to finish and try again.")) from exc
        try:
            yield
        finally:
            if os.name == "nt":
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def project_command(fn):
    @wraps(fn)
    def wrapped(args, **kwargs):
        if getattr(args, "dry_run", False):
            return fn(args, **kwargs)
        root = (Path(args.dir or f"elab-clone-{args.id[0]}").resolve() if fn.__name__ == "run_clone"
                else Path(args.config).resolve().parent)
        with project_lock(root):
            if fn.__name__ != "run_restore" and (root / RECOVERY).exists():
                pending = json.loads((root / RECOVERY).read_text(encoding="utf-8"))
                raise RuntimeError(tr(
                    "前回のローカル変更が未完了です。esync restore {0} を実行してください",
                    "A previous local operation is incomplete. Run esync restore {0}.",
                ).format(pending['backup']))
            return fn(args, **kwargs)
    return wrapped


def snapshot(root: Path, paths: list[Path], reason: str, remote: dict | None = None) -> str:
    root = root.resolve()
    selected = []
    for path in sorted(set(Path(p).absolute() for p in paths), key=lambda p: len(p.parts)):
        try:
            relative = path.relative_to(root).as_posix()
        except ValueError as exc:
            raise ValueError(tr("バックアップ対象はプロジェクト内に配置してください: {0}",
                                "Backup sources must be within the project: {0}").format(path)) from exc
        path = safe_path(root, relative)
        if relative.split("/")[0] in (BACKUPS, ".elab-sync.lock", RECOVERY, ".elab-sync-operations"):
            raise ValueError(tr("バックアップ自身は対象にできません: {0}", "A backup cannot include itself: {0}").format(relative))
        if not any(path.is_relative_to(parent) for parent in selected):
            selected.append(path)
    backup_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8]
    destination = root / BACKUPS / backup_id
    destination.mkdir(parents=True, mode=0o700)
    manifest = {"version": 1, "id": backup_id, "reason": reason, "roots": [], "files": {}, "directories": [], "remote": remote}
    try:
        for path in selected:
            rel = path.relative_to(root).as_posix()
            kind = "directory" if path.is_dir() else "file" if path.is_file() else "absent"
            manifest["roots"].append({"path": rel, "kind": kind})
            entries = [path, *sorted(path.rglob("*"))] if path.is_dir() else [path]
            for entry in entries:
                name = entry.relative_to(root).as_posix()
                safe_path(root, name)
                if entry.is_dir():
                    manifest["directories"].append(name)
                elif entry.is_file():
                    data = entry.read_bytes()
                    digest = hashlib.sha256(data).hexdigest()
                    atomic_write(destination / digest, data)
                    manifest["files"][name] = {"sha256": digest, "mode": entry.stat().st_mode & 0o777}
        write_json(destination / "manifest.json", manifest)
    except BaseException:
        shutil.rmtree(destination)
        raise
    return backup_id


def read_snapshot(root: Path, backup_id: str) -> dict:
    if Path(backup_id).name != backup_id or backup_id in ("", ".", ".."):
        raise ValueError(tr("バックアップIDが不正です", "Invalid backup ID."))
    base = safe_path(root, f"{BACKUPS}/{backup_id}")
    manifest = json.loads((base / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("version") != 1:
        raise ValueError(tr("未対応のバックアップ形式です", "Unsupported backup format."))
    roots = [safe_path(root, r["path"]) for r in manifest["roots"]]
    for path in roots:
        if path.relative_to(root.resolve()).parts[0] in (BACKUPS, RECOVERY, ".elab-sync.lock", ".elab-sync-operations"):
            raise ValueError(tr("復元対象が不正です", "Invalid restore path."))
    for name in [*manifest["files"], *manifest["directories"]]:
        path = safe_path(root, name)
        if not any(path.is_relative_to(r) for r in roots):
            raise ValueError(tr("復元対象がバックアップ範囲外です", "Restore path outside the scope of this backup."))
    for item in manifest["files"].values():
        digest = item["sha256"]
        if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError(tr("バックアップのハッシュが不正です", "Invalid backup hash."))
        if hashlib.sha256((base / digest).read_bytes()).hexdigest() != digest:
            raise ValueError(tr("バックアップが破損しています", "The backup is corrupted."))
    return manifest


@contextmanager
def local_transaction(root: Path, paths: list[Path], reason: str, *, recovering=False):
    root = root.resolve()
    if (root / RECOVERY).exists() and not recovering:
        raise RuntimeError(tr("未完了のローカル変更をrestoreしてから再実行してください",
                              "Restore the incomplete local changes before trying again."))
    backup_id = snapshot(root, paths, reason)
    write_json(root / RECOVERY, {"backup": backup_id})
    progress(tr("  バックアップ: {0}", "  Backup: {0}").format(backup_id))
    try:
        yield backup_id
    except BaseException:
        progress(tr("  未完了の変更があります。esync restore {0} で復旧してください",
                    "  An operation is incomplete. Run esync restore {0} to recover.").format(backup_id))
        raise
    else:
        (root / RECOVERY).unlink()


def _held_documents(paths):
    """復元対象に実在する管理用の退避ファイルだけを保護する。"""
    held = set()
    for path in paths:
        if path.is_symlink():
            continue
        if path.name == "body" and path.parent.name.lower().startswith(DISPLACED_PREFIX) and path.is_file():
            held.add(path)
        elif path.is_dir():
            if path.name.lower().startswith(DISPLACED_PREFIX) and (path / "body").is_file() and not (path / "body").is_symlink():
                held.add(path / "body")
            held.update(p for p in path.rglob("body") if p.parent.name.lower().startswith(DISPLACED_PREFIX)
                        and p.is_file() and not p.is_symlink())
    return held


@contextmanager
def _pin_windows_directory(directory):
    import _winapi

    # FILE_LIST_DIRECTORY participates in read/write/delete sharing checks.
    # FILE_SHARE_READ excludes renames and reparse-point writes while the handle is open.
    # OPEN_REPARSE_POINT | BACKUP_SEMANTICS opens the directory entry itself.
    handle = _winapi.CreateFile(str(directory), 1, 1, 0, 3, 0x00200000 | 0x02000000, 0)
    try:
        if directory.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(tr("再解析ポイントは復元対象外です: {0}", "Cannot restore a reparse point: {0}").format(directory))
        yield
    finally:
        _winapi.CloseHandle(handle)


def _clear_for_restore(root, path, held, directories):
    """退避本文と復元後も使うディレクトリを残して、現在の内容を消去する。"""
    keep = directories | {parent for item in held for parent in item.parents}
    if os.name == "posix":
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

        def clear(parent_fd, target):
            if target in held:
                return
            try:
                mode = os.stat(target.name, dir_fd=parent_fd, follow_symlinks=False).st_mode
            except FileNotFoundError:
                return
            if not stat.S_ISDIR(mode):
                if stat.S_ISLNK(mode):
                    raise ValueError(tr("シンボリックリンクは復元対象外です: {0}", "Cannot restore a symbolic link: {0}").format(target))
                os.unlink(target.name, dir_fd=parent_fd)
                return
            child_fd = os.open(target.name, flags, dir_fd=parent_fd)
            try:
                for name in os.listdir(child_fd):
                    clear(child_fd, target / name)
            finally:
                os.close(child_fd)
            if target not in keep:
                os.rmdir(target.name, dir_fd=parent_fd)

        with ExitStack() as stack:
            parent_fd = os.open(root, flags)
            stack.callback(os.close, parent_fd)
            for part in path.parent.relative_to(root).parts:
                try:
                    parent_fd = os.open(part, flags, dir_fd=parent_fd)
                except FileNotFoundError:
                    return
                stack.callback(os.close, parent_fd)
            clear(parent_fd, path)
        return

    def clear_path(target):
        if target in held:
            return
        try:
            info = target.lstat()
        except FileNotFoundError:
            return
        if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(tr("再解析ポイントは復元対象外です: {0}", "Cannot restore a reparse point: {0}").format(target))
        if stat.S_ISDIR(info.st_mode):
            with _pin_windows_directory(target):
                for child in target.iterdir():
                    clear_path(child)
            if target not in keep:
                target.rmdir()
        else:
            target.unlink()

    with ExitStack() as stack:
        parent = root
        stack.enter_context(_pin_windows_directory(parent))
        for part in path.parent.relative_to(root).parts:
            parent = parent / part
            try:
                stack.enter_context(_pin_windows_directory(parent))
            except FileNotFoundError:
                return
        clear_path(path)


def restore(root: Path, backup_id: str, dry_run: bool = False) -> list[dict]:
    root = root.resolve()
    pending_path = root / RECOVERY
    if pending_path.exists() and json.loads(pending_path.read_text(encoding="utf-8"))["backup"] != backup_id:
        raise ValueError(tr("まず未完了の変更に対応するバックアップをrestoreしてください",
                            "First restore the backup associated with the incomplete operation."))
    manifest = read_snapshot(root, backup_id)
    paths = [safe_path(root, entry["path"]) for entry in manifest["roots"]]
    export_path = root / BACKUPS / f"{backup_id}-remote.json"
    for entry in manifest["roots"]:
        progress(tr("  復元対象: {0} ({1})", "  Restore: {0} ({1})").format(entry['path'], entry['kind']))
    if manifest.get("remote") is not None:
        progress(tr("  リモート退避データの取り出し: {0}", "  Export saved remote data: {0}").format(export_path))
    directories = {root / name for name in manifest["directories"]}
    held = _held_documents(paths)
    for name in manifest["files"]:
        destination = root / name
        if any(p != destination and p.is_relative_to(destination) for p in held):
            raise ValueError(tr("別マウントの退避場所と復元するファイルが重なっています: {0}",
                                "A restore path overlaps a saved copy on another mount: {0}").format(name))
    if dry_run:
        return manifest["roots"]
    # Preserve everything currently present before restoring an earlier state.
    with local_transaction(root, paths, f"restore:{backup_id}", recovering=True) as saved:
        progress(tr(
            "  復元直前のファイル一覧: {0}",
            "  File manifest from immediately before the restore: {0}",
        ).format(root / BACKUPS / saved / 'manifest.json'))
        progress(tr(
            "  個別に取り出すには、files にある元のパスの sha256 と同名のファイルを、この一覧と同じディレクトリから別の場所にコピーしてください。",
            "  To recover one file, find the sha256 for its original path under files. Copy the file "
            "named with that hash from the manifest directory to a separate location.",
        ))
        for path in paths:
            _clear_for_restore(root, path, held, directories)
        for name in manifest["directories"]:
            directory = safe_path(root, name)
            mode = 0o700 if directory.name.lower().startswith(DISPLACED_PREFIX) else 0o777
            directory.mkdir(mode=mode, parents=True, exist_ok=True)
            if mode == 0o700 and os.name == "posix":
                fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fchmod(fd, mode)
                finally:
                    os.close(fd)
        base = root / BACKUPS / backup_id
        for name, item in manifest["files"].items():
            destination = safe_path(root, name)
            if destination not in held:
                atomic_write(destination, (base / item["sha256"]).read_bytes(), item["mode"])
        if manifest.get("remote") is not None:
            write_json(export_path, manifest["remote"])
    return manifest["roots"]
