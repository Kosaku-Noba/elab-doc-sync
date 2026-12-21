"""CLI entry point for elab-doc-sync."""

import argparse
import contextlib
import difflib
import glob
import hashlib
import re
import json
import os
import shutil
import sys
from dataclasses import asdict, replace
from decimal import Decimal
from fnmatch import fnmatch
from functools import lru_cache
from unicodedata import normalize
from pathlib import Path

import yaml
from markdownify import markdownify as html_to_md

from .safety import hold_document, atomic_write, write_json, safe_path, snapshot, local_transaction, project_command, restore, BACKUPS, RECOVERY
from .config import TargetConfig
from .client import ELabFTWClient, public_url, server_id, upload_sha256
from .config import read_config as load_config, BODY_FORMAT_INIT, _read_yaml_text, update_target_in_yaml, get_client_for_target, profile_for_target, append_target_to_yaml, profile_connection, _parse_api_key_env, _valid_server_url
from .merge import merge_text
from .sync import EachDocsSyncer, ConflictError, _shell_quote, _download_images, _compute_file_hash, _is_image, _normalize_remote_image_urls, _download_attachments, _localize_attachment_links, _linked_article_upload_ids, _rewrite_elab_links_to_local, REMOTE_FIELD_LABELS, _remote_markdown, _MD_OPTS
from .search import entity_url
from .sync import remote_field_label, resolve_title
from .i18n import state_label, tr, use_language
from . import sync_log
from .result import CommandResult, cli_echo, progress, error_text, redact_url_credentials, returns_partial_result
from . import update_check

DEFAULT_CONFIG = ".elab-sync.yaml"


# eLabFTW の Web UI では items を「リソース」と表示するため、CLI でも resources を受け付ける
_ENTITY_ALIASES = {"resources": "items", "resource": "items"}


def _normalize_entity(value: str) -> str:
    """CLI 入力の entity 値を API 用に正規化する。"""
    return _ENTITY_ALIASES.get(value, value)


def _entity_label(entity_type: str) -> str:
    """API の entity 種別をユーザー向け表示名に変換する。"""
    return tr("実験ノート", "experiment") if entity_type == "experiments" else tr("リソース", "resource")


def _matches_target(target, selector):
    return not selector or target.title == selector or target.docs_dir.rstrip("/\\") == selector.rstrip("/\\")


def _make_client_for_target(config, target):
    """ターゲットのプロファイルに基づいて ELabFTWClient を生成する。"""
    url, api_key, verify_ssl = get_client_for_target(config, target)
    return ELabFTWClient(url, api_key, verify_ssl)


def _direct_client(config, selector):
    """--id 直接指定時の接続先。-t でターゲットを選んだ場合はそのプロファイルを使う。"""
    return ELabFTWClient(*_direct_connection(config, selector))


def _direct_connection(config, selector):
    targets = [t for t in config.targets if _matches_target(t, selector)] if selector else []
    if selector and not targets:
        # 送信先を取り違えないよう、指定ミスを default 接続で代用しない
        raise ValueError(tr("-t {selector} に一致するターゲットがありません", "No target matches -t {selector}").format(selector=selector))
    connections = {get_client_for_target(config, t) for t in targets}
    if len(connections) > 1:
        raise ValueError(tr("-t {selector} に一致するターゲットの接続先が複数あります。ターゲットを一意に指定してください",
                            "Targets matching -t {selector} use multiple connections. Select a unique target.").format(
                            selector=selector))
    if connections:
        return connections.pop()
    return (config.url, config.api_key, config.verify_ssl)


def _make_syncer(client, target, project_root):
    return EachDocsSyncer(client, target, project_root)


def _link_syncers(config, project_root):
    """文書間リンクの解決用に、全ターゲットの syncer を作る（各 syncer が互いを参照する）。"""
    syncers = [_make_syncer(_make_client_for_target(config, t), t, project_root) for t in config.targets]
    for syncer in syncers:
        syncer.link_syncers = syncers
    return syncers


def _relink_local_documents(syncers, only=None):
    """取得済みの文書に残る eLabFTW の記事 URL を、追跡中の文書へのローカルリンクに置き換える。

    リンク先の文書を後から pull した場合、リンク元は「最新」としてスキップされるため、
    URL のまま残る。ローカル未編集の文書だけを対象に、ローカル側の基準だけを更新する
    （次の push でも同じ URL に戻るため、リモートとの差は生じない）。
    """
    changes = []
    for syncer in syncers:
        links = syncer.link_targets()
        for name in syncer.readable_link_mapping():
            # 文書を指定した pull では、取り込んだ文書だけを書き換える。
            if only is not None and (syncer.target.docs_dir, syncer.target.id_file, name) not in only:
                continue
            try:
                path = syncer.file_path(name)
                if not path.is_file() or syncer._state(name) is None:
                    continue
                body = path.read_text(encoding="utf-8").strip()
                if syncer._has_changed(name, body):
                    continue
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
            relinked = _rewrite_elab_links_to_local(body, syncer.client.base_url, {}, syncer.entity,
                                                    source=path, links=links)
            if relinked != body:
                changes.append((syncer, name, path, relinked))
    if not changes:
        return
    # 書き換える文書と、その状態ファイルだけを退避する
    paths = [p for syncer, name, path, _ in changes
             for p in (path, syncer._hash_path(name), syncer.hash_dir / f"{name}.state.json")]
    with local_transaction(changes[0][0].project_root, paths, "pull:文書間リンクの更新"):
        for syncer, name, path, relinked in changes:
            atomic_write(path, relinked + "\n")
            syncer._refresh_local_hash(name, relinked)
            progress(tr("  [{stem}] 文書間リンクをローカルのパスに更新",
                        "  [{stem}] Converted links between entries to local paths").format(stem=path.stem))


def _score_target_match(target, remote_tags: list[str], remote_category: str | None, remote_title: str) -> float:
    """リモートエンティティとターゲットのマッチスコアを計算する。

    スコアリングルール:
    - title_pattern (glob) がマッチ: +10
    - category が一致: +10
    - タグの包含率: (一致タグ数 / ターゲットのタグ数) × 5
      ※ターゲットにタグ設定がない場合は加算なし
    """
    from fnmatch import fnmatch
    score = 0.0

    # title_pattern マッチ
    if target.title_pattern and remote_title:
        if fnmatch(remote_title, target.title_pattern):
            score += 10.0

    # カテゴリ一致
    if target.category and remote_category:
        cat_str = str(target.category)
        if cat_str == str(remote_category):
            score += 10.0

    # タグ包含率: ターゲットのタグがリモートにどれだけ含まれるか
    # タグ数が多いターゲットほどスコアが高くなる（特異性ボーナス）
    if target.tags and remote_tags:
        target_tags_set = set(target.tags)
        remote_tags_set = set(remote_tags)
        matched = target_tags_set & remote_tags_set
        if target_tags_set:
            inclusion_rate = len(matched) / len(target_tags_set)
            score += inclusion_rate * 5.0
            # 特異性ボーナス: マッチしたタグが多いほど加算（より特定的なルールを優先）
            score += len(matched) * 0.5

    return score


def _find_best_target(config, entity_type: str, remote_tags: list[str],
                      remote_category: str | None, remote_title: str,
                      exclude_entity_ids: set[int] | None = None):
    """リモートエンティティに最もマッチするターゲットを返す。

    Returns:
        (target, score) or (None, 0.0)
    """
    candidates = []
    for target in config.targets:
        if target.entity != entity_type:
            continue
        score = _score_target_match(target, remote_tags, remote_category, remote_title)
        candidates.append((target, score))

    if not candidates:
        return None, 0.0

    # スコア降順
    candidates.sort(key=lambda x: x[1], reverse=True)
    best_target, best_score = candidates[0]

    # 曖昧さチェック: 最高スコアが0の場合はマッチなし
    if best_score == 0.0:
        return None, 0.0

    # 差がない（同点）場合は曖昧
    if len(candidates) > 1 and candidates[1][1] > 0 and (best_score - candidates[1][1]) < 0.01:
        return None, -1.0  # -1 = 曖昧

    return best_target, best_score


def _resolve_pull_target_interactive(config, entity_type: str, remote_title: str) -> "TargetConfig | None":
    """既存ターゲットまたは新規作成を表す None を返す。入力終了・無効な選択は SKIP。"""
    matched = [t for t in config.targets if t.entity == entity_type]
    if not matched:
        return None

    print(tr("  [{remote_title}] ⚠ 振り分け先が不明:",
             "  [{remote_title}] ⚠ Choose a destination:").format(remote_title=remote_title))
    for i, t in enumerate(matched, 1):
        print(f"    {i}. {t.docs_dir}")
    print(tr("    {number}. 新規ディレクトリを作成", "    {number}. Create a new directory").format(number=len(matched) + 1))

    try:
        choice = input(tr("  選択: ", "  Selection: ")).strip()
        idx = int(choice) - 1
        if 0 <= idx < len(matched):
            return matched[idx]
        elif idx == len(matched):
            return None  # 新規作成シグナル
        else:
            print(tr("  無効な番号です。スキップします。", "  Invalid selection. Skipping."))
            return "SKIP"
    except (ValueError, EOFError):
        return "SKIP"


def _is_entity_already_tracked(config, project_root: Path, entity_type: str, entity_id: int) -> str | None:
    """指定 entity_id が既にどこかの mapping に存在するか確認する。

    Returns:
        存在する場合は docs_dir を返す。なければ None。
    """
    for target in config.targets:
        if target.entity != entity_type:
            continue
        if target.mode != "each":
            continue
        mapping_file = (project_root / target.id_file).parent / "mapping.json"
        if mapping_file.exists():
            import json
            mapping = json.loads(mapping_file.read_text(encoding="utf-8"))
            if entity_id in mapping.values():
                return target.docs_dir
    return None


def _find_target_by_mapping(config, project_root: Path, entity_type: str, entity_id: int):
    """mapping から entity_id が紐付いているターゲットを返す。なければ None。"""
    for target in config.targets:
        if target.entity != entity_type:
            continue
        mapping_file = (project_root / target.id_file).parent / "mapping.json"
        if mapping_file.exists():
            mapping = json.loads(mapping_file.read_text(encoding="utf-8"))
            if entity_id in mapping.values():
                return target
    return None


def _target_selector(config, target):
    """ターゲットを一意に指定できる --target の値（title または docs_dir）。なければ None。"""
    return next((value for value in (target.title, target.docs_dir) if value and
                 sum(_matches_target(t, value) for t in config.targets) == 1), None)


def _article_scope(config, args, eid=None, *, connection_only=False):
    """表示済みの記事を直接操作する場合、現在の設定でも同じ記事を指すことを確認する。"""
    expected = getattr(args, "expect_article_url", None)
    if expected is None:
        return
    targets = [t for t in config.targets if _matches_target(t, args.target)]
    eid = getattr(args, "id", None) if eid is None else eid
    if not args.target or len(targets) != 1 or not isinstance(eid, int) or eid <= 0:
        raise ValueError(tr("記事の照合には一意な --target と正の --id が必要です",
                            "To verify the entry, specify a unique --target and a positive --id."))
    target = targets[0]
    entity = _normalize_entity(getattr(args, "entity", None) or target.entity)
    url, _, _ = get_client_for_target(config, target)
    if (not connection_only and entity != target.entity) or entity_url(url, entity, eid) != expected:
        raise ValueError(tr("送信先が変わりました。一覧を更新してください。", "The destination has changed. Refresh the list."))


def _print_command_result(operation, args):
    if not getattr(args, "json", False):
        return operation(args, echo=cli_echo).exit_code
    result = operation(args)
    for warning in result.warnings:
        cli_echo(warning, stderr=True)
    print(json.dumps(result.data, ensure_ascii=False))
    return result.exit_code


def _expectations(args):
    """照合の指定があるか。--expect-server・--expect-entity は --expect-id がないと照合できないので、それだけなら誤り。"""
    if getattr(args, "expect_id", None) is not None:
        return True
    if getattr(args, "expect_server", None) is not None or getattr(args, "expect_entity", None) is not None:
        raise ValueError(tr("--expect-server・--expect-entity は --expect-id と一緒に指定してください",
                            "Use --expect-server and --expect-entity with --expect-id."))
    return False


def _article_mismatch(config, target, eid, args):
    """--expect-id/--expect-server/--expect-entity: 確認した記事と、これから書き換える記事が同じかを照合する。"""
    expected_id = getattr(args, "expect_id", None)
    if expected_id is None:
        return None
    now = tr("未追跡", "untracked") if eid is None else f"#{eid}"
    if eid != expected_id:
        return tr("紐付けが確認時と異なります（確認時 #{expected_id}、現在 {now}）。差分を開き直してください",
                  "The linked entry has changed (reviewed #{expected_id}, now {now}). Reopen the diff.").format(
                  expected_id=expected_id, now=now)
    server = getattr(args, "expect_server", None)
    current = public_url(get_client_for_target(config, target)[0]).rstrip("/")
    if server is not None and server.rstrip("/") != current:
        # 指定値には認証情報が含まれうるので表示しない。
        return tr("接続先が確認時と異なります（現在 {current}）。差分を開き直してください",
                  "The server has changed (now {current}). Reopen the diff.").format(current=current)
    entity = getattr(args, "expect_entity", None)
    if entity is not None and _normalize_entity(entity) != target.entity:
        return tr("記事の種別が確認時と異なります（確認時 {entity}、現在 {current_entity}）。差分を開き直してください",
                  "The entry type has changed (reviewed {entity}, now {current_entity}). Reopen the diff.").format(
                  entity=entity, current_entity=target.entity)
    return None


def _expected_id_error(config, pairs, selected, args):
    """指定した1文書が、確認した記事（接続先・種別・ID）に紐付いたままかを書き込み前に照合する。問題があれば理由を返す。"""
    if not selected or sum(map(len, selected.values())) != 1:
        return (tr("--expect-id は、選択結果が1つのターゲットの1文書になるように指定してください（同じファイルが複数のターゲットに一致する場合は --target で絞る）",
                   "Use --expect-id with a single document in one target. If the file matches multiple targets, specify --target."))
    [(index, names)] = selected.items()
    [name] = names
    target, syncer = pairs[index]
    problem = _article_mismatch(config, target, syncer._load_mapping(migrate=False).get(name), args)
    return tr("{name} の{problem}", "{name}: {problem}").format(name=name, problem=problem) if problem else None


@project_command
@returns_partial_result
def run_push(args, echo=None) -> CommandResult:
    res = CommandResult(data={"dry_run": args.dry_run, "targets": []}, echo=echo)
    config_path = Path(args.config)
    project_root = config_path.parent or Path(".")
    config = load_config(config_path)

    updated = failed = skipped = 0
    pairs = [(t, s) for t, s in zip(config.targets, _link_syncers(config, project_root)) if _matches_target(t, args.target)]
    files, regex_expressions = getattr(args, "files", None) or [], getattr(args, "regex", None)
    selected = None
    if files or regex_expressions:
        try:
            selected = _select_documents(pairs, files, _compile_regexes(regex_expressions))
        except ValueError as e:
            return res.fail(tr("エラー: {e}", "Error: {e}").format(e=e), 2)
    try:
        expecting = _expectations(args)
    except ValueError as e:
        return res.fail(tr("エラー: {e}", "Error: {e}").format(e=e), 2)
    if expecting:
        problem = _expected_id_error(config, pairs, selected, args)
        if problem:
            return res.fail(tr("エラー: {problem}", "Error: {problem}").format(problem=problem), 2)
    prune_previews = {}
    expected_preview = getattr(args, "expect_preview", None)
    if expected_preview is not None and (not selected or sum(map(len, selected.values())) != 1
                                         or args.dry_run or args.force or args.prune_attachments):
        return res.fail(tr("--expect-preview は 1 つのターゲットの 1 文書に対する通常の push で指定してください",
                           "Use --expect-preview with a regular push of a single document in one target."), 2)
    if not args.dry_run and getattr(args, "prune_attachments", False):
        # Freeze every selected target before the first write can change cross-target links.
        for index, (target, syncer) in enumerate(pairs):
            only = None if selected is None else selected.get(index)
            if target.attachments_dir and (selected is None or only):
                try:
                    prune_previews[index] = syncer.dry_run(only=only, prune_attachments=True)
                except Exception as exc:
                    reason = error_text(exc, get_client_for_target(config, target)[1])
                    return res.fail(tr("[{docs_dir}] 添付削除の事前確認に失敗: {reason}",
                                       "[{docs_dir}] Could not preview attachment removal: {reason}").format(
                                       docs_dir=target.docs_dir, reason=reason), 1)
    for index, (target, syncer) in enumerate(pairs):
        only = None if selected is None else selected.get(index)
        if selected is not None and not only:
            continue

        summary = {"target": target.title or target.docs_dir, "entity": target.entity}
        res.data["targets"].append(summary)
        if args.dry_run:
            entity_label = _entity_label(target.entity)
            results = syncer.dry_run(only=only, prune_attachments=getattr(args, "prune_attachments", False))
            summary["documents"] = results
            if not results:
                res.say(tr("  [each: {docs_dir}] ドキュメントなし",
                           "  [each: {docs_dir}] No documents").format(docs_dir=target.docs_dir))
                continue
            for r in results:
                if "error" in r:
                    failed += 1
                    res.warn(tr("  [{filename}] #{entity_id} プレビューに失敗: {error}",
                                "  [{filename}] #{entity_id} Preview failed: {error}").format(
                                filename=r['filename'], entity_id=r['entity_id'], error=r['error']))
                    continue
                status = tr("変更あり", "Changed") if r["changed"] else tr("変更なし（スキップ）", "Unchanged (skipped)")
                if r["entity_id"]:
                    dest = f"{entity_label} #{r['entity_id']}"
                else:
                    dest = tr("新しい{entity}", "New {entity}").format(entity=entity_label)
                video_str = tr("  動画: {videos}件", "  Videos: {videos}").format(videos=r['videos']) if r.get("videos") else ""
                flink_str = tr("  リンクファイル: {file_links}件",
                               "  Linked files: {file_links}").format(file_links=r['file_links']) if r.get("file_links") else ""
                if getattr(args, "prune_attachments", False):
                    status = tr("添付の整理を含む送信予定", "Would push and prune attachments")
                res.say(f"  [{r['title']}] {status}")
                for attachment in r.get("prune_candidates", []):
                    res.say(tr("    添付削除候補: #{id} {name}",
                               "    Attachment to remove: #{id} {name}").format(
                               id=attachment['id'], name=attachment['name']))
                res.say(tr("    画像: {images}件{video_str}{flink_str}  → {dest}",
                           "    Images: {images}{video_str}{flink_str}  → {dest}").format(
                           images=r['images'], video_str=video_str, flink_str=flink_str, dest=dest))
            continue

        try:
            options = {"prune_preview": prune_previews[index]} if index in prune_previews else {}
            if expected_preview is not None:
                options["expected_preview"] = expected_preview
            count = syncer.sync(force=args.force, prune_attachments=args.prune_attachments, only=only, **options)
        except Exception as exc:
            count = syncer.updated
            reason = error_text(exc, get_client_for_target(config, target)[1])
            summary["error"] = reason
            failed += 1
            if isinstance(exc, ConflictError):
                res.warn(tr("  ⚠ 競合検出: {reason}", "  ⚠ Conflict detected: {reason}").format(reason=reason))
            else:
                label = target.title or f"each: {target.docs_dir}"
                res.warn(tr("  [{label}] エラー: {reason}", "  [{label}] Error: {reason}").format(label=label, reason=reason))
        summary.update(updated=count, failed=syncer.failures, skipped=syncer.skipped)
        updated += count
        failed += syncer.failures
        skipped += syncer.skipped
        if (project_root / RECOVERY).exists():
            break

    if not args.dry_run:
        res.say(tr("\n完了: {updated} 件更新、{skipped} 件スキップ、{failed} 件失敗",
                   "\nDone: {updated} updated, {skipped} skipped, {failed} failed").format(
                   updated=updated, skipped=skipped, failed=failed))
    res.data.update(updated=updated, skipped=skipped, failed=failed)
    res.exit_code = int(bool(failed))
    return res


def cmd_sync(args):
    return run_push(args, echo=cli_echo).exit_code


@returns_partial_result
def run_status(args, echo=None) -> CommandResult:
    config_path = Path(args.config).resolve()
    config = load_config(config_path)
    res = CommandResult(data={"documents": [], "recovery_pending": False}, echo=echo)
    failed = False
    for target, syncer in zip(config.targets, _link_syncers(config, config_path.parent)):
        if not _matches_target(target, args.target):
            continue
        mapping = syncer._load_mapping(migrate=False)
        files = {f.name: f for f in syncer.collect_files()}
        names = (set(mapping) | set(syncer._pending()) | set(files)) - syncer._load_excluded()
        for name in sorted(names):
            result = syncer.inspect(name, mapping.get(name))
            pending = syncer._pending().get(name)
            state = ("作成結果不明" if not pending.get("eid") else "同期未完了") if pending else result["state"]
            doc = {"target": target.title or target.docs_dir, "selector": _target_selector(config, target),
                   "file": name, "entity": target.entity,
                   "entity_id": mapping.get(name), "state": state, "remote_changes": [], "error": None,
                   "next_actions": []}
            if doc["entity_id"] is not None and result.get("binding_checked"):
                doc["url"] = entity_url(get_client_for_target(config, target)[0], target.entity, doc["entity_id"])
            path = files.get(name)
            if path is not None:
                path = path.resolve()
            if path is not None and path.is_relative_to(config_path.parent):
                path = path.relative_to(config_path.parent)
            doc["path"] = path.as_posix() if path is not None else None
            reference = f"#{mapping[name]}" if name in mapping else tr("#未作成", "not created")
            res.say(tr("  [{name}] {state}（{ref}）", "  [{name}] {state} ({ref})").format(
                name=name, state=state_label(state), ref=reference))
            if state in ("競合", "取得待ち") and result.get("data") is not None and hasattr(syncer, "remote_changes"):
                changes = syncer.remote_changes(name, result["data"], result.get("uploads", []))
                if changes:
                    doc["remote_changes"] = [REMOTE_FIELD_LABELS[k] for k in changes]
                    fields = ", ".join(remote_field_label(k) for k in changes)
                    res.say(tr("    eLabFTW 側の変更: {fields}（詳細は esync diff）",
                               "    Remote changes: {fields} (see esync diff for details)").format(fields=fields))
            if result.get("error") and state != "リモート削除":
                doc["error"] = str(result["error"])
                res.say(f"    {result['error']}")
            doc["next_actions"] = list(syncer.next_actions(state, name, mapping.get(name)))
            for action in doc["next_actions"]:
                res.say(f"    → {action}")
            res.data["documents"].append(doc)
            failed |= state in ("競合", "確認失敗", "リモート削除", "作成結果不明", "同期未完了", "競合マーカーあり")
    if (config_path.parent / RECOVERY).exists():
        res.say(tr("  未完了のローカル変更があります。backup list と restore で復旧してください",
                   "  Local changes are incomplete. Use esync backup list and esync restore to recover them."))
        res.data["recovery_pending"] = True
        failed = True
    res.exit_code = int(failed)
    return res


def cmd_status(args):
    if getattr(args, "json", False):
        result = run_status(args)
        print(json.dumps(result.data, ensure_ascii=False))
        return result.exit_code
    return run_status(args, echo=cli_echo).exit_code


def _ensure_target_in_config(config_path: Path, entity: str, config: "Config"):
    """--id pull 時に該当 entity のターゲットが yaml に無ければ自動追加する。"""
    entity = _normalize_entity(entity)
    if any(t.entity == entity for t in config.targets):
        return config

    docs_dir = f"{entity}/"
    id_file = f".elab-sync-ids/{entity}.id"
    new_target = {"docs_dir": docs_dir, "pattern": "*.md", "mode": "each",
                  "entity": entity, "title": "", "id_file": id_file}

    # yaml ファイルに追記
    raw = yaml.safe_load(_read_yaml_text(config_path)) or {}
    raw.setdefault("targets", []).append(new_target)
    atomic_write(config_path, yaml.dump(raw, default_flow_style=False, allow_unicode=True))

    label = _entity_label(entity)
    print(tr("  ℹ {label}用ターゲットを .elab-sync.yaml に追加しました（docs_dir: {docs_dir}）",
             "  ℹ Added a target for this entry type ({label}) to .elab-sync.yaml (docs_dir: {docs_dir})").format(
             label=label, docs_dir=docs_dir))

    # config を再読み込み
    return load_config(config_path)


def _sync_remote_metadata_to_yaml(client, config, config_path, target, entity_type, mapping):
    """pull 後にリモートのタグ・カテゴリを YAML に書き戻す。best-effort。"""
    if not mapping:
        return
    try:
        target_index = config.targets.index(target)
    except ValueError:
        return

    # 全エンティティのタグを集約（重複排除）
    all_tags = set()
    category_name = None
    for eid in mapping.values():
        try:
            remote_tags = client.get_tags(entity_type, eid)
            all_tags.update(
                (t.get("tag") if isinstance(t, dict) else str(t))
                for t in remote_tags
                if (t.get("tag") if isinstance(t, dict) else t)
            )
        except Exception:
            pass
        try:
            entity_data = client.get_entity(entity_type, eid)
            cat_id = entity_data.get("category")
            if cat_id and category_name is None:
                category_name = client.resolve_category_name(entity_type, cat_id)
        except Exception:
            pass

    updates = {}
    new_tags = sorted(all_tags)
    if new_tags != sorted(target.tags or []):
        updates["tags"] = new_tags
    if category_name is not None and category_name != target.category:
        updates["category"] = category_name
    elif category_name is None and target.category is not None:
        updates["category"] = None

    if updates:
        try:
            update_target_in_yaml(config_path, target_index, **updates)
        except Exception:
            return
        for k, v in updates.items():
            if k == "tags":
                print(tr("    YAML 更新: tags → {v}", "    Updated YAML: tags → {v}").format(v=v))
            elif k == "category":
                print(tr("    YAML 更新: category → {category}", "    Updated YAML: category → {category}").format(
                    category=v or tr("(なし)", "(none)")))


@project_command
@returns_partial_result
def run_pull(args, echo=None, choose_target=None) -> CommandResult:
    """Fetch remote changes without replacing unsynchronized local edits."""
    res = CommandResult(data={"dry_run": getattr(args, "dry_run", False), "documents": []}, echo=echo)
    if args.id and not getattr(args, "entity", None):
        return res.fail(tr("エラー: --id 指定時は --entity も指定してください", "Error: --id requires --entity."), 2)
    files, regex_expressions = getattr(args, "files", None) or [], getattr(args, "regex", None)
    if (files or regex_expressions) and (args.id or getattr(args, "dir", None)):
        return res.fail(tr("エラー: 文書の指定は --id・--dir と併用できません",
                           "Error: Document selectors cannot be combined with --id or --dir."), 2)
    try:
        expecting = _expectations(args)
    except ValueError as e:
        return res.fail(tr("エラー: {e}", "Error: {e}").format(e=e), 2)
    if expecting and not (files or regex_expressions):
        return res.fail(tr("エラー: --expect-id は文書を1つ指定して使ってください", "Error: Specify one document when using --expect-id."), 2)
    config_path = Path(args.config).resolve()
    root = config_path.parent
    config = load_config(config_path)
    article_url = getattr(args, "expect_article_url", None)
    expected_path = getattr(args, "expect_path", None)
    if expected_path and not (article_url or getattr(args, "incoming_only", False)):
        return res.fail(tr("--expect-path は記事 URL の照合または --incoming-only と併用してください",
                           "Use --expect-path with entry URL verification or --incoming-only."), 2)
    if article_url is not None:
        if len(args.id or []) != 1 or args.force or getattr(args, "dir", None):
            return res.fail(tr("記事 URL の照合には、取得する記事を1件指定してください", "Select one entry to pull when verifying its URL."), 2)
        _article_scope(config, args, args.id[0], connection_only=True)
    incoming_only = getattr(args, "incoming_only", False)
    if incoming_only and (not expecting or args.force or len(files) != 1 or regex_expressions):
        return res.fail(tr("--incoming-only は --expect-id と文書1件を指定して使います",
                           "Use --incoming-only with --expect-id and a single document."), 2)
    dry_run = getattr(args, "dry_run", False)
    targets = [t for t in config.targets if _matches_target(t, args.target)]
    if not targets:
        raise ValueError(tr("ターゲットが見つかりません: {target}", "Target not found: {target}").format(target=args.target))
    export = Path(args.dir) if getattr(args, "dir", None) else None
    pulled = skipped = failed = 0
    conflict_files = []
    jobs = []
    if args.id:
        entity = _normalize_entity(args.entity)
        candidates = [t for t in targets if t.entity == entity]
        source_target = None
        if args.target and not candidates:
            if not article_url:
                raise ValueError(tr("指定したターゲットの種別が --entity と一致しません", "The target type does not match --entity."))
            source_target = targets[0]
            connection = get_client_for_target(config, source_target)
            candidates = [t for t in config.targets if t.entity == entity and get_client_for_target(config, t) == connection]
        routing = replace(config, targets=candidates)
        initially_configured = bool(candidates)
        for eid in args.id:
            tracked = [t for t in candidates if eid in EachDocsSyncer(None, t, root)._load_mapping(migrate=False).values()]
            if len(tracked) > 1:
                raise ValueError(tr("#{eid} が複数接続先で追跡されています。--target を指定してください",
                                    "Multiple connections track #{eid}. Specify --target.").format(eid=eid))
            target = tracked[0] if tracked else None
            if article_url and target:
                syncer = EachDocsSyncer(_make_client_for_target(config, target), target, root)
                name = next(name for name, mapped_id in syncer._load_mapping(migrate=False).items() if mapped_id == eid)
                local = syncer.file_path(name)
                if local.is_file():
                    syncer.checked_state(name)
                    existing_path = _project_relative(local, root)
                    if expected_path and expected_path != existing_path:
                        raise ValueError(tr("記事の保存先が変わりました。検索し直してください", "The entry destination has changed. Search again."))
                    res.data["documents"].append({"entity": entity, "entity_id": eid, "result": "existing",
                                                  "path": existing_path})
                    skipped += 1
                    continue
            source = target or (candidates[0] if len(candidates) == 1 else source_target)
            if source is None and len({get_client_for_target(config, t) for t in candidates}) > 1:
                raise ValueError(tr("複数の接続先があります。--target を指定してください",
                                    "Multiple connections are available. Specify --target."))
            connection = (get_client_for_target(config, source or candidates[0]) if source or candidates else
                          (config.url, config.api_key, config.verify_ssl))
            directory_target = _pull_destination(config, root, export, entity, connection) if export else None
            client = ELabFTWClient(*connection)
            try:
                data = client.get_experiment(eid) if entity == "experiments" else client.get_item(eid)
                if export:
                    target = directory_target or target or source
                if target is None:
                    if initially_configured and len(candidates) == 1:
                        target = candidates[0]
                    elif initially_configured and candidates:
                        raw_tags = data.get("tags") or []
                        tags = raw_tags.split("|") if isinstance(raw_tags, str) else [t.get("tag", "") if isinstance(t, dict) else t for t in raw_tags]
                        target, score = _find_best_target(routing, entity, tags, data.get("category_title") or data.get("category"), data.get("title", ""))
                        if target is None:
                            if getattr(args, "auto", False):
                                target = max(candidates, key=lambda t: _score_target_match(t, tags, data.get("category_title") or data.get("category"), data.get("title", "")))
                            elif dry_run or choose_target is None:
                                res.say(tr("  #{eid}: 保存先の選択が必要です（--target または --auto）",
                                           "  #{eid}: Choose a destination with --target or --auto.").format(eid=eid))
                                res.data["documents"].append({"entity_id": eid, "entity": entity, "result": "needs_target"})
                                skipped += 1
                                continue
                            else:
                                target = choose_target(routing, entity, data.get("title", ""))
                                if target == "SKIP":
                                    res.data["documents"].append({"entity_id": eid, "entity": entity, "result": "skipped"})
                                    skipped += 1
                                    continue
                if target is None:
                    raw_tags = data.get("tags") or []
                    tags = raw_tags.split("|") if isinstance(raw_tags, str) else [t.get("tag", "") if isinstance(t, dict) else t for t in raw_tags]
                    category = data.get("category_title") or data.get("category")
                    folder = str(export) if export else (str(category or (tags[0] if tags else entity)).replace("/", "_").replace("\\", "_") + "/")
                    safe_path(root, folder)
                    target = _pull_destination(config, root, Path(folder), entity, connection)
                    if target is None:
                        id_file = f".elab-sync-ids/{folder.rstrip('/')}/default.id"
                        if any((root / t.id_file).parent.resolve() == (root / id_file).parent.resolve()
                               for t in config.targets):
                            raise ValueError(tr("新しい保存先の追跡情報が既存ターゲットと重複します",
                                                "The new destination would share tracking data with an existing target."))
                        origin = source or (candidates[0] if candidates else None)
                        target = TargetConfig(title="", docs_dir=folder, id_file=id_file, entity=entity,
                                              tags=tags, category=category,
                                              profile=origin.profile if origin else "default",
                                              team=origin.team if origin else None)
                        if expected_path:
                            title = data.get("title") or f"untitled_{eid}"
                            if _project_relative(safe_path(root / folder, title + ".md"), root) != expected_path:
                                raise ValueError(tr("保存先が変わりました。取り込み予定を確認し直してください",
                                                    "The destination has changed. Review the pull preview again."))
                        if not dry_run:
                            append_target_to_yaml(config_path, asdict(target))
                        config.targets.append(target)
                        candidates.append(target)
                        message = tr("  新規ターゲット予定: {folder}", "  Would add a new target: {folder}") if dry_run else tr(
                            "  新規ターゲット追加: {folder}", "  Added a new target: {folder}")
                        res.say(message.format(folder=folder))
                # Never reuse data fetched with another target's credentials.
                destination = get_client_for_target(config, target)
                if connection != destination:
                    raise ValueError(tr("保存先の接続先が取得元と異なります", "The destination and the source use different connections."))
                jobs.append((client, target, eid, data))
            except Exception as exc:
                reason = error_text(exc, connection[1])
                res.data["documents"].append({"entity": entity, "server": public_url(connection[0]), "entity_id": eid,
                                              "error": reason})
                res.warn(tr("  #{eid} の取得に失敗: {reason}",
                            "  Failed to fetch #{eid}: {reason}").format(eid=eid, reason=reason))
                failed += 1
    else:
        if export:
            for target in targets:
                _pull_destination(config, root, export, target.entity, get_client_for_target(config, target))
        # push・diff と同じ指定で、取り込む文書を追跡中の文書から選ぶ。
        selected = None
        if files or regex_expressions:
            pairs = [(t, EachDocsSyncer(None, t, root)) for t in targets]
            try:
                selected = _select_documents(pairs, files, _compile_regexes(regex_expressions))
            except ValueError as e:
                return res.fail(tr("エラー: {e}", "Error: {e}").format(e=e), 2)
            if expecting:
                problem = _expected_id_error(config, pairs, selected, args)
                if problem:
                    return res.fail(tr("エラー: {problem}", "Error: {problem}").format(problem=problem), 2)
        for index, target in enumerate(targets):
            only = None if selected is None else selected.get(index, set())
            if only is not None and not only:
                continue
            client = _make_client_for_target(config, target)
            syncer = EachDocsSyncer(client, target, root)
            mapping = syncer._load_mapping(migrate=False)
            for name in sorted((only or set()) - set(mapping)):
                # 指定された文書がまだ eLabFTW の記事と紐付いていない（未追跡・改名後など）。
                res.data["documents"].append({"target": target.docs_dir, "entity": target.entity,
                                              "path": _project_relative(syncer.file_path(name), root),
                                              "result": "untracked"})
                res.say(tr("  {name}: 追跡していない文書のため取得しません（改名した場合は esync mv で紐付けを移してください）",
                           "  {name}: Skipping untracked document. If you renamed it, use esync mv to move the existing link.").format(
                           name=name))
            for name, eid in mapping.items():
                if only is not None and name not in only:
                    continue
                if name in syncer._load_excluded():
                    continue
                try:
                    jobs.append((client, target, eid, syncer._get_entity(eid)))
                except Exception as exc:
                    reason = error_text(exc, get_client_for_target(config, target)[1])
                    res.data["documents"].append({"entity": target.entity, "server": public_url(client.base_url),
                                                  "target": target.docs_dir, "entity_id": eid, "error": reason})
                    res.warn(tr("  #{eid} の取得に失敗: {reason}",
                                "  Failed to fetch #{eid}: {reason}").format(eid=eid, reason=reason))
                    failed += 1
    outputs = _PullOutputs()
    outputs.protect_tracked_attachments(config, root)
    pulled_docs = []
    for client, target, eid, data in jobs:
        doc = {"target": target.docs_dir, "entity": target.entity, "entity_id": eid, "server": public_url(client.base_url)}
        res.data["documents"].append(doc)
        try:
            conflicts_before = len(conflict_files)
            report = {}
            result = _pull_entity_to_target(client, config, config_path, target, root, eid, data, target.entity,
                                            args.force, export, dry_run=dry_run, conflict_files=conflict_files, outputs=outputs,
                                            report=report, incoming_only=incoming_only, expected_path=expected_path)
            doc["result"] = ("would_pull" if dry_run else "pulled") if result else "skipped"
            doc["conflict"] = len(conflict_files) > conflicts_before
            if "path" in report:
                doc["path"] = _project_relative(report["path"], root)
                if result and not dry_run:
                    pulled_docs.append((target, Path(report["path"]).name))
            pulled += result
            skipped += int(result == 0)
        except Exception as exc:
            reason = error_text(exc, get_client_for_target(config, target)[1])
            doc["error"] = reason
            res.warn(tr("  #{eid} の取得に失敗: {reason}", "  Failed to fetch #{eid}: {reason}").format(eid=eid, reason=reason))
            failed += 1
            if (root / RECOVERY).exists():
                break
    if pulled and not dry_run and not export:
        only = None
        if files or regex_expressions or article_url:
            only = {(target.docs_dir, target.id_file, name) for target, name in pulled_docs}
        _relink_local_documents(_link_syncers(config, root), only)
    summary = (tr("\n確認: {pulled} 件取得予定、{skipped} 件スキップ、{failed} 件失敗",
                  "\nPreview: {pulled} to pull, {skipped} skipped, {failed} failed") if dry_run else
               tr("\n完了: {pulled} 件取得、{skipped} 件スキップ、{failed} 件失敗",
                  "\nDone: {pulled} pulled, {skipped} skipped, {failed} failed"))
    res.say(summary.format(pulled=pulled, skipped=skipped, failed=failed))
    if conflict_files:
        res.say(tr("競合マーカーが残っている文書: {count} 件",
                   "Documents with unresolved conflict markers: {count}").format(count=len(conflict_files)))
        for path in conflict_files:
            res.say(f"  {path}")
    res.data.update(pulled=pulled, skipped=skipped, failed=failed, conflict_files=[str(p) for p in conflict_files])
    res.exit_code = int(bool(failed or conflict_files))
    return res


def _project_relative(path, root):
    """プロジェクトのルートからの相対パス。ルートの外なら絶対パス。"""
    try:
        return Path(path).resolve().relative_to(root).as_posix()
    except ValueError:
        return str(Path(path).resolve())


def cmd_pull(args):
    if getattr(args, "json", False):
        # 保存先を対話で選ばない。選べない記事は needs_target として返す。
        # 同期処理が直接 print する通知で JSON が壊れないよう、実行中の標準出力は標準エラーへ回す。
        with contextlib.redirect_stdout(sys.stderr):
            result = run_pull(args)
        for warning in result.warnings:
            cli_echo(warning, stderr=True)
        print(json.dumps(result.data, ensure_ascii=False))
        return result.exit_code
    result = run_pull(args, echo=cli_echo, choose_target=_resolve_pull_target_interactive)
    if result.exit_code == 2:
        raise SystemExit(result.exit_code)
    return result.exit_code


def _pull_destination(config, root, directory, entity, connection):
    """既存の保存先を照合し、別種別・別接続先の管理下には書き込ませない。"""
    dest = (root / directory).resolve()
    match = None
    for target in config.targets:
        docs_dir = (root / target.docs_dir).resolve()
        if not dest.is_relative_to(docs_dir):
            continue
        if target.entity != entity or get_client_for_target(config, target) != connection:
            raise ValueError(tr("保存先ターゲットの種別または接続先が取得元と異なります",
                                "The destination target uses a different entry type or connection from the source."))
        if dest == docs_dir:
            if match is not None and Path(target.id_file).parent != Path(match.id_file).parent:
                raise ValueError(tr("保存先の追跡情報を一意に選べません",
                                    "Cannot uniquely identify the tracking data for this destination."))
            match = target
    return match


def _find_or_create_target_for_pull(config, config_path, project_root, entity_type,
                                    docs_dir, remote_tags, remote_category, remote_title):
    """pull 先のターゲットを探し、なければ作成して YAML に追記する。"""
    # 既存ターゲットで docs_dir が一致するものがあれば使う
    for t in config.targets:
        if t.entity == entity_type and t.docs_dir == docs_dir:
            return t
    # 新規作成
    return _create_target_from_remote(
        config, config_path, project_root, entity_type,
        remote_tags, remote_category, remote_title, docs_dir_override=docs_dir)


def _create_target_from_remote(config, config_path, project_root, entity_type,
                               remote_tags, remote_category, remote_title,
                               docs_dir_override=None):
    """リモート情報から新しいターゲットを作成し YAML に追記する。"""
    if docs_dir_override:
        new_docs_dir = docs_dir_override
    else:
        # タイトルやカテゴリから適切なディレクトリ名を生成
        if remote_category:
            dir_name = str(remote_category).replace(" ", "_").replace("/", "_")
        elif remote_tags:
            dir_name = remote_tags[0].replace(" ", "_").replace("/", "_")
        else:
            dir_name = f"pulled_{entity_type}"
        new_docs_dir = f"{dir_name}/"

    # ディレクトリ作成
    (project_root / new_docs_dir).mkdir(parents=True, exist_ok=True)

    new_target = {
        "docs_dir": new_docs_dir,
        "pattern": "*.md",
        "mode": "each",
        "entity": entity_type,
        "title": "",
    }
    if remote_tags:
        new_target["tags"] = list(remote_tags)
    if remote_category:
        new_target["category"] = str(remote_category)

    append_target_to_yaml(config_path, new_target)
    print(tr("  ℹ 新規ターゲットを追加: docs_dir={new_docs_dir}",
             "  ℹ Added a new target: docs_dir={new_docs_dir}").format(new_docs_dir=new_docs_dir))

    # reload して新しいターゲットを返す
    new_config = load_config(config_path)
    for t in new_config.targets:
        if t.docs_dir == new_docs_dir and t.entity == entity_type:
            return t
    return new_config.targets[-1]


def _matches_relative_glob(path, pattern):
    """まだ存在しないファイルも Path.glob と同じ階層単位で照合する。"""
    names, parts = path.parts, Path(pattern).parts

    @lru_cache(None)
    def match(i, j):
        if j == len(parts):
            return i == len(names)
        if parts[j] == "**":
            return match(i, j + 1) or (i < len(names) and match(i + 1, j))
        return i < len(names) and fnmatch(names[i], parts[j]) and match(i + 1, j + 1)

    return match(0, 0)


class _PullOutputs:
    """一回の取得で文書・添付が必要とするファイル、ディレクトリ、追跡名。"""

    def __init__(self):
        self.files = {}
        self.directories = set()
        self.spellings = {}
        self.names = {}
        self.owners = {}
        self.unknown_directories = set()
        self.missing_records = set()
        self.upload_ids = {}
        self.released = set()

    @staticmethod
    def key(path):
        return normalize("NFC", path.as_posix()).casefold()

    def protect_tracked_attachments(self, config, root):
        # 保存済みの同期記録だけを読むため、通信失敗や記事の取得順に左右されない。
        for target in config.targets:
            if not target.attachments_dir:
                continue
            directory = root / target.attachments_dir
            syncer = EachDocsSyncer(None, target, root)
            try:
                server = server_id(get_client_for_target(config, target)[0])
                for name, eid in syncer._load_mapping(migrate=False).items():
                    state = syncer._state(name)
                    if state is None:
                        self.missing_records.add(self.key(directory))
                        continue
                    owner_server = server_id(state.get("server") or server)
                    owner = (owner_server, state.get("entity") or target.entity, eid)
                    uploads = state["remote"]["uploads"]
                    if not isinstance(uploads, list):
                        raise ValueError(tr("添付一覧を確認できません", "Could not verify the attachment list."))
                    for upload in uploads:
                        real_name = upload["real_name"]
                        if not isinstance(real_name, str) or not real_name:
                            raise ValueError(tr("添付名を確認できません", "Could not verify the attachment name."))
                        if real_name and not _is_image(real_name):
                            key = self.key(directory / Path(real_name).name)
                            self.owners.setdefault(key, set()).add(owner)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                # 所有者が読めない添付ディレクトリだけを保護し、独立した記事の取得は続ける。
                self.unknown_directories.add(self.key(directory))

    def include(self, other):
        self.files.update(other.files)
        self.directories.update(other.directories)
        self.spellings.update(other.spellings)
        self.names.update(other.names)
        self.released.difference_update(other.files)
        self.released.update(other.released)
        if other.released:
            for path in other.released:
                self.files.pop(path, None)
                self.spellings.pop(self.key(path), None)
            self.names = {key: value for key, value in self.names.items() if value not in other.released}


def _pull_entity_to_target(client, config, config_path, target, project_root,
                           eid, data, entity_type, force, pull_dir_override, dry_run=False, conflict_files=None, outputs=None,
                           report=None, incoming_only=False, expected_path=None):
    docs_dir = project_root / (pull_dir_override or Path(target.docs_dir))
    is_temp_export = docs_dir.resolve() != (project_root / target.docs_dir).resolve()
    syncer = EachDocsSyncer(client, target, project_root)
    syncer.link_syncers = _link_syncers(config, project_root)
    mapping = syncer._load_mapping(migrate=False)
    article = _PullOutputs()
    outputs = outputs or _PullOutputs()

    def check_path(path, *, asset=False):
        connection = get_client_for_target(config, target)
        _pull_destination(config, project_root, path.parent, entity_type, connection)
        for owner in syncer.link_syncers:
            if not path.is_relative_to(owner.docs_dir.resolve()):
                continue
            relative = path.relative_to(owner.docs_dir.resolve())
            if _matches_relative_glob(relative, owner.target.pattern):
                key = (owner.docs_dir.resolve(), owner.target.pattern, path.name)
                previous = outputs.names.get(key, article.names.setdefault(key, path))
                if previous != path:
                    raise ConflictError(tr("{path} と {previous} の追跡名が重複しています",
                                           "{path} and {previous} have the same tracking name.").format(
                                           path=path, previous=previous))
                for local in owner._document_files():
                    if local.is_file() and local.name == path.name and local != path and local not in outputs.released:
                        raise ConflictError(tr("{path} は既存ファイル {local} と同名です",
                                               "{path} has the same name as an existing file: {local}").format(
                                               path=path, local=local))
            for name, tracked_id in owner._load_mapping(migrate=False).items():
                if normalize("NFC", name).casefold() != normalize("NFC", path.name).casefold():
                    continue
                # docs/note.md と docs/sub/note.md を別々に追跡できるパターンもある。
                tracked = owner.file_path(name)
                if tracked in outputs.released:
                    continue
                same_path = tracked.resolve() == path.resolve() or (
                    tracked.exists() and path.exists() and tracked.samefile(path))
                if same_path:
                    if asset or tracked_id != eid:
                        raise ConflictError(tr("{path} は追跡済みの別文書です",
                                               "{path} is already tracked as a different document.").format(path=path))
                elif name == path.name and _matches_relative_glob(
                        path.relative_to(owner.docs_dir.resolve()), owner.target.pattern):
                    raise ConflictError(tr("{path} は既存の追跡名 {name} と重複します",
                                           "{path} conflicts with the existing tracking name {name}.").format(
                                           path=path, name=name))

    result = _pull_each_entity(client, syncer, target, project_root, docs_dir, mapping,
                             {v: k for k, v in mapping.items()}, eid, data, entity_type,
                             force, is_temp_export, dry_run=dry_run, conflict_files=conflict_files, check_path=check_path,
                             outputs=outputs, article=article, report=report, incoming_only=incoming_only, expected_path=expected_path)
    outputs.include(article)
    return result


def _pull_each_entity(client, syncer, target, project_root, docs_dir,
                      mapping, reverse_mapping, eid, data, entity_type,
                      force, is_temp_export, dry_run=False, conflict_files=None, check_path=None, outputs=None, article=None,
                      report=None, incoming_only=False, expected_path=None):
    title = data.get("title") or f"untitled_{eid}"
    if any(c in title for c in '/\\\x00<>:"|?*') or title in (".", ".."):
        raise ValueError(tr("ファイル名にできないタイトルです: {title!r}",
                            "The entry title cannot be used as a filename: {title!r}").format(title=title))
    filename = f"{title}.md"
    old_name = reverse_mapping.get(eid) if not is_temp_export else None
    old_path = syncer.file_path(old_name) if old_name else None
    # Keep a tracked document's subdirectory when the remote title changes.
    parent = old_path.parent if old_path else docs_dir
    filepath = safe_path(parent, filename)
    if expected_path and _project_relative(filepath, project_root) != expected_path:
        raise ValueError(tr("保存先が変わりました。取り込み予定を確認し直してください", "The destination has changed. Review the pull preview again."))
    if report is not None:
        # 本文の保存先（タイトルの変更による改名後の名前）。dry-run でも同じ規則で決まる。
        report["path"] = filepath
    outputs = outputs or _PullOutputs()
    article = article or _PullOutputs()

    exclusive_paths = set(outputs.released)
    initially_absent = not filepath.exists()
    if initially_absent:
        exclusive_paths.add(filepath)

    destinations = {}

    def validate_output(path, *, asset=False, upload_id=None, upload=None):
        if asset and upload is not None:
            destinations[path] = upload
        safe_path(project_root, path.relative_to(project_root).as_posix())
        if any(p.exists() and not p.is_dir() for p in path.parents):
            raise ConflictError(tr("保存先の親がディレクトリではありません: {path}",
                                   "The parent of the destination is not a directory: {path}").format(path=path))
        if path.exists() and not path.is_file():
            raise ConflictError(tr("保存先が通常ファイルではありません: {path}",
                                   "The destination is not a regular file: {path}").format(path=path))
        key = outputs.key(path)
        server = server_id(client.base_url)
        source = (server, entity_type, eid, asset, upload_id)
        owner = (server, entity_type, eid)
        owners = outputs.owners.get(key, set())
        directory = outputs.key(path.parent)
        if directory in outputs.unknown_directories or (directory in outputs.missing_records and path.exists()):
            raise ConflictError(tr("添付の同期記録を読み取れず、保存先の所有者を確認できません: {path}",
                                   "Cannot verify who owns this destination because the attachment tracking data is unreadable: {path}").format(
                                   path=path))
        if directory in outputs.missing_records:
            exclusive_paths.add(path)
        if not dry_run and path in outputs.released and path.exists():
            raise ConflictError(tr("解放した保存先に別のファイルが作成されています: {path}",
                                   "Another file was created at the vacated destination: {path}").format(path=path))
        if asset and article.upload_ids.setdefault(key, upload_id) != upload_id:
            raise ConflictError(tr("異なる添付 ID の保存先が重複しています: {path}",
                                   "Different attachment IDs map to the same destination: {path}").format(path=path))
        if owners - {owner}:
            digest = (upload or {}).get("sha256") or (upload or {}).get("hash")
            if owner not in owners or not digest or not path.is_file() or _compute_file_hash(path) != digest:
                raise ConflictError(tr("{path} は別記事の追跡済み添付です",
                                       "{path} is tracked as an attachment of another entry.").format(path=path))
            # push が複数記事に添付した既知の同一データは、ダウンロードでも再利用する。
            source = ("shared", digest)
        parents = [outputs.key(p) for p in path.parents]
        if asset and path.parent.is_dir():
            for sibling in path.parent.iterdir():
                if sibling.name != path.name and outputs.key(sibling) == key:
                    raise ConflictError(tr("添付名の大文字・小文字が既存ファイルと衝突しています: {path}",
                                           "This attachment name differs from an existing filename only in case: {path}").format(
                                           path=path))
        for plan in (outputs, article):
            spelling = plan.spellings.get(key)
            if spelling and (asset or spelling[1]) and spelling[0] != path.as_posix():
                raise ConflictError(tr("添付の保存先が大文字・小文字だけ異なります: {path}",
                                       "Attachment destinations differ only in case: {path}").format(path=path))
            if plan.files.get(path, source) != source or key in plan.directories or any(p in plan.spellings for p in parents):
                raise ConflictError(tr("取得するファイルの保存先が重複しています: {path}",
                                       "Multiple files would be downloaded to the same destination: {path}").format(
                                       path=path))
        article.files[path] = source
        article.spellings[key] = (path.as_posix(), asset)
        article.directories.update(parents)
        if asset:
            for document in (filepath, old_path):
                if document and (path == document or
                                 (path.exists() and document.exists() and path.samefile(document))):
                    raise ConflictError(tr("画像・添付の保存先が本文と重複しています: {path}",
                                           "An image or attachment would overwrite the document: {path}").format(
                                           path=path))
        if check_path:
            check_path(path, asset=asset)

    validate_output(filepath)
    if old_path and old_path != filepath:
        validate_output(old_path)
    if filename in mapping and mapping[filename] != eid and not is_temp_export and filepath not in outputs.released:
        raise ConflictError(tr("{filename} は別のIDに紐付いています",
                               "{filename} is linked to a different ID.").format(filename=filename))
    if old_path and old_path != filepath and filepath.exists() and filepath not in outputs.released:
        raise ConflictError(tr("リネーム先 {filename} が既に存在するため変更をスキップします",
                               "Skipping changes because the rename destination already exists: {filename}").format(
                               filename=filename))
    # 同期前からある本文が、添付取得中に編集されても旧内容で処理しない。
    tracked_path = old_path or filepath
    initial_digest = None
    if tracked_path != filepath or not initially_absent:
        if tracked_path.is_file():
            initial_digest = _compute_file_hash(tracked_path)

    uploads = client.list_uploads(entity_type, eid)
    body_md = _remote_markdown(data, target)
    if target.attachments_dir:
        for upload in uploads:
            name = upload.get("real_name")
            if name and not _is_image(name) and Path(name).name not in ("", ".", ".."):
                validate_output(safe_path(project_root / target.attachments_dir, Path(name).name), asset=True, upload_id=upload.get("id"), upload=upload)
    _download_images(body_md, entity_type, eid, client, parent, uploads=uploads,
                     check_path=validate_output, preview=True)
    merge = False
    if incoming_only and not (old_path and old_path.is_file()):
        raise ConflictError(tr("取得対象のファイルが変わりました。一覧を更新してください", "The file selected for pull has changed. Refresh the list."))
    if old_name and old_path.is_file():
        status = syncer.inspect(old_name, eid, data, uploads)
        state = status["state"]
        if incoming_only and state != "取得待ち":
            raise ConflictError(tr("同期状態が「{state}」に変わりました。個別に確認してください",
                                   "The sync status changed to “{state}”. Review this document individually.").format(
                                   state=state_label(state)))
        if state == "確認失敗":
            raise ConflictError(status.get("error", state))
        if not force:
            if state == "競合マーカーあり":
                raise ConflictError(tr("{old_name}: 競合マーカーが残っています。マーカーを解消してから push してください",
                                       "{old_name}: Resolve the remaining conflict markers before pushing.").format(
                                       old_name=old_name))
            if state == "基準情報なし":
                raise ConflictError(tr("{old_name}: {state}。esync diff で確認してください",
                                       "{old_name}: {state}. Review the changes with esync diff.").format(
                                       old_name=old_name, state=state_label(state)))
            # Both sides changed: merge the remote body into the local edits.
            merge = state == "競合" and not is_temp_export
            metadata_pending = merge and syncer._has_meta_changed(
                old_name, resolve_title(status["body"], old_name, target), target.category, target.tags)
            if state == "送信待ち":
                progress(tr("  [{title}] ローカル編集を保持（送信待ち）",
                            "  [{title}] Kept local edits (pending push)").format(title=title))
                if report is not None:
                    report["path"] = old_path  # 取得しないので、本文は今の場所に残る
                return 0
            if state == "最新" and old_path == filepath:
                progress(tr("  [{title}] 最新（スキップ）", "  [{title}] Up to date (skipped)").format(title=title))
                return 0
    elif filepath.exists() and filepath not in outputs.released and not force:
        raise ConflictError(tr("{filename}: 既にローカルに存在、基準情報なし。--force の前に差分を確認してください",
                               "{filename}: The file exists locally with no sync baseline. Review the diff before using --force.").format(
                               filename=filename))
    if merge:
        syncer.check_merge_asset_sources(old_name, uploads, destinations)
    previous_paths = syncer.previous_asset_paths(old_name) if merge and destinations else set()
    linked_ids = _linked_article_upload_ids(uploads, body_md, 2, client.base_url, entity_type, eid) if merge and destinations else set()
    downloaded = {}
    expected_files = {}
    keep_paths = set()
    # Compare each file with its own baseline, even when only the article text needs a merge.
    state = syncer._state(old_name) if old_name and destinations and not force else None
    previous = {}
    for entry in (state or {}).get("remote", {}).get("uploads", []):
        previous.setdefault(entry["real_name"], []).append(entry)
    for dest, upload in destinations.items():
        name = upload.get("real_name")
        digest = _compute_file_hash(dest) if dest.is_file() else None
        expected_files[dest] = digest
        if force or digest is None:
            continue
        history = previous.get(name, [])
        # A flat local name cannot establish which of several previous upload IDs it represented.
        old = history[0] if len(history) == 1 else {}
        old_hash = upload_sha256(old)
        if old_hash == digest:
            continue
        remote_hash = upload_sha256(upload) or client.upload_digest(entity_type=entity_type, entity_id=eid,
                                                                  upload_id=upload["id"])
        old_digest = old.get("hash")
        same_legacy_hash = (isinstance(old_digest, str) and re.fullmatch(r"[a-fA-F0-9]{32}", old_digest)
                            and old_digest == upload.get("hash") and old.get("id") == upload.get("id"))
        unchanged_remote = old_hash == remote_hash or same_legacy_hash
        if digest == remote_hash or (merge and unchanged_remote and
                (dest in previous_paths or upload.get("id") not in linked_ids)):
            keep_paths.add(dest)
            continue
        raise ConflictError(tr("ローカルの添付を上書きできません: {dest}。内容を確認し、必要なら別名で保存してください",
                               "Cannot overwrite the local attachment {dest}. Check its contents and save it under a different name if needed.").format(
                               dest=dest))
    if old_path and old_path != filepath:
        article.released.add(old_path)
    if dry_run:
        action = tr("ローカル編集とマージ予定", "would merge with local edits") if merge else tr("取得予定", "would pull")
        progress(tr("  [{title}] #{eid} → {filepath}（{action}）",
                    "  [{title}] #{eid} → {filepath} ({action})").format(
                    title=title, eid=eid, filepath=filepath, action=action))
        return 1
    paths = [docs_dir] if is_temp_export else syncer.backup_paths()
    if target.attachments_dir:
        paths.append(project_root / target.attachments_dir)
    with local_transaction(project_root, paths, f"pull:{entity_type}/{eid}") as backup_id:
        docs_dir.mkdir(parents=True, exist_ok=True)
        body_md = _download_images(body_md, entity_type, eid, client, parent, strict=True, uploads=uploads,
                                   check_path=validate_output, exclusive_paths=exclusive_paths, digests=downloaded,
                                   backup=project_root / BACKUPS / backup_id, expected_files=expected_files, keep_paths=keep_paths)
        new_mapping = dict(mapping)
        if old_name:
            new_mapping.pop(old_name, None)
        new_mapping[filename] = eid
        links = syncer.link_targets(new_mapping)
        links.add(entity_type, eid, filepath)
        body_md = _rewrite_elab_links_to_local(body_md, client.base_url, new_mapping, entity_type,
                                               target_docs_dir=target.docs_dir, source=filepath, links=links)
        if target.attachments_dir:
            _download_attachments(entity_type, eid, client, project_root / target.attachments_dir, strict=True,
                                  uploads=uploads, exclusive_paths=exclusive_paths, expected_files=expected_files,
                                  backup=project_root / BACKUPS / backup_id, keep_paths=keep_paths, digests=downloaded)
            body_md = _localize_attachment_links(body_md, uploads, project_root / target.attachments_dir,
                                                filepath, client.base_url, entity_type, eid)
        with hold_document(tracked_path, project_root / BACKUPS / backup_id, initial_digest) as held:
            local_md, conflicts = body_md, 0
            if merge:
                local_md, conflicts = merge_text(syncer.load_base(old_name), held.read_text(encoding="utf-8").strip(),
                                                 body_md, remote_label=f"#{eid}")
            if tracked_path != filepath and tracked_path.exists():
                raise ConflictError(tr("取得中に改名元に本文が保存されました: {tracked_path}",
                                       "A document was saved at the original path during the pull: {tracked_path}").format(
                                       tracked_path=tracked_path))
            # 元のディレクトリ項目は退避済み。その後のエディタ保存には上書きしない。
            mode = held.stat().st_mode & 0o777 if held is not None else None
            atomic_write(filepath, local_md + "\n", mode=mode, exclusive=True)
            if tracked_path != filepath and tracked_path.exists():
                raise ConflictError(tr("本文の保存中に改名元が再作成されました: {tracked_path}",
                                       "The original path was recreated while saving the document: {tracked_path}").format(
                                       tracked_path=tracked_path))
        if not is_temp_export:
            applied_links = syncer.applied_links(old_name or filename)
            if old_name and old_name != filename:
                for suffix in syncer.SUFFIXES:
                    src = syncer.hash_dir / f"{old_name}{suffix}"
                    if merge and src.exists():
                        src.replace(syncer.hash_dir / f"{filename}{suffix}")
                    src.unlink(missing_ok=True)
            mapping.clear()
            mapping.update(new_mapping)
            reverse_mapping[eid] = filename
            syncer._save_mapping(mapping)
            if merge:
                syncer.save_merge_baseline(filename, body_md, data, uploads, metadata_pending)
            else:
                assets_hash = syncer._compute_assets_hash(body_md, filename, downloaded=downloaded)
                syncer._save_baseline(filename, body_md, data, uploads, links=applied_links, assets_hash=assets_hash)
            pending = syncer._pending()
            pending.pop(old_name or filename, None)
            syncer._save_pending(pending)
        sync_log.record(project_root / sync_log.DEFAULT_LOG_PATH, action="pull", target=title,
                        entity=entity_type, entity_id=eid, files=[filename])
    if conflicts:
        progress(tr("  [{title}] #{eid} → {filepath}（競合 {conflicts} 箇所。マーカーを解消してから push してください）",
                    "  [{title}] #{eid} → {filepath} (conflicts: {conflicts}). Resolve markers before pushing.").format(
                    title=title, eid=eid, filepath=filepath, conflicts=conflicts))
        if conflict_files is not None:
            conflict_files.append(filepath)
    elif merge:
        progress(tr("  [{title}] #{eid} → {filepath}（ローカル編集とマージしました。push で送信してください）",
                    "  [{title}] #{eid} → {filepath} (merged with local edits). Run esync push to send the result.").format(
                    title=title, eid=eid, filepath=filepath))
    else:
        progress(f"  [{title}] #{eid} → {filepath}")
    return 1


def _show_diff(old_text, new_text, old_label, new_label):
    """unified diff の各行を表示して返す。"""
    diff = list(difflib.unified_diff(old_text.splitlines(), new_text.splitlines(),
                                     fromfile=old_label, tofile=new_label, lineterm=""))
    # Keep structured diff headers stable, localize only the displayed labels.
    for index, line in enumerate(diff):
        if index == 0 and old_label == "前回の同期":
            line = tr("--- 前回の同期", "--- Last sync")
        elif index == 1 and old_label != "/dev/null" and new_label == "ローカル":
            line = tr("+++ ローカル", "+++ Local")
        progress(f"    {line}")
    return diff


def _show_document_diff(syncer, target, filename, eid, data, uploads, local_path, mapping, links, doc, local_md=None,
                        bodies=False):
    """1文書の差分を「ローカルの変更」と「eLabFTW 側の変更」に分けて表示する。差分があれば True。

    どちらも前回の同期時点と比べるため、eLabFTW が保存時に本文を書き換えた分
    （箇条書きの記号など）は差分に出ない。bodies なら比較した本文も doc に入れる。
    """
    if local_md is None:
        local_md = local_path.read_text(encoding="utf-8").strip()
    synced_local = syncer.load_synced_local(filename)
    shown = False
    if synced_local is None:
        remote_md = syncer.remote_base(data, uploads, eid, mapping, links, local_path)
        if remote_md != local_md:
            progress(tr("  ローカルと eLabFTW の本文の差（前回同期時の本文が未記録のため直接比較。eLabFTW による書き換えも差分に出ます）:",
                        "  Local vs. eLabFTW body (no saved baseline, so this direct comparison includes changes made by eLabFTW):"))
            doc["direct_diff"] = _show_diff(remote_md, local_md, "eLabFTW", "ローカル")
            shown = bool(doc["direct_diff"])
        base, base_label = remote_md, "eLabFTW"
    else:
        base, base_label = synced_local.strip(), "前回の同期"
        if base != local_md:
            progress(tr("  ローカルの変更（前回の同期 → 現在のファイル）:", "  Local changes (last sync → current file):"))
            doc["local_diff"] = _show_diff(base, local_md, "前回の同期", "ローカル")
            shown = bool(doc["local_diff"])
    if bodies:
        doc.update(base_body=base, base_label=base_label, local_body=local_md)
    lines, old_body, new_body = syncer.describe_remote_changes(filename, data, uploads)
    if old_body is not None and old_body != new_body:
        old_md = _remote_markdown({"body": old_body, "content_type": data.get("content_type")}, target)
        new_md = _remote_markdown(data, target)
    else:
        old_md = new_md = None
    doc["remote_changes"] = lines
    if lines or old_md != new_md:
        progress(tr("  eLabFTW 側の変更（前回の同期 → 現在の eLabFTW）:", "  Remote changes (last sync → current eLabFTW entry):"))
        for line in lines:
            progress(f"    {line}")
        if old_md != new_md:
            doc["remote_diff"] = _show_diff(old_md, new_md, "前回の同期", "eLabFTW")
            if bodies:
                doc.update(remote_base_body=old_md, remote_body=new_md)
        shown = True
    return shown


@returns_partial_result
def run_diff(args, echo=None) -> CommandResult:
    """ローカルと eLabFTW の差分を、前回の同期からの変更として文書ごとに表示する。"""
    res = CommandResult(data={"documents": []}, echo=echo)
    config_path = Path(args.config)
    project_root = (config_path.parent or Path(".")).resolve()
    config = load_config(config_path)
    pairs = [(t, s) for t, s in zip(config.targets, _link_syncers(config, project_root)) if _matches_target(t, args.target)]
    files, regex_expressions = getattr(args, "files", None) or [], getattr(args, "regex", None)
    selected = None
    if files or regex_expressions:
        try:
            selected = _select_documents(pairs, files, _compile_regexes(regex_expressions))
        except ValueError as e:
            return res.fail(tr("エラー: {e}", "Error: {e}").format(e=e), 2)

    has_diff = failed = False
    for index, (target, syncer) in enumerate(pairs):
        only = None if selected is None else selected.get(index)
        if selected is not None and not only:
            continue
        mapping = syncer._load_mapping(migrate=False)
        preview = getattr(args, "json", False)
        bodies = preview and getattr(args, "bodies", False)
        planned = mapping.copy()
        old_names = {}
        preview_error = None
        if preview:
            selector = _target_selector(config, target)
            server = public_url(syncer.client.base_url)
            try:
                planned, old_names = syncer.preview_mapping(mapping, syncer.collect_files())
            except ConflictError as exc:
                preview_error = str(exc)
                failed = True
        links = syncer.link_targets(planned)
        for filename in sorted(planned if only is None else only):
            eid = planned.get(filename)
            local_path = syncer.file_path(filename)
            try:
                label = local_path.resolve().relative_to(project_root).as_posix()
            except ValueError:
                label = str(local_path)
            doc = {"path": label, "entity": target.entity, "entity_id": eid}
            res.data["documents"].append(doc)
            baseline = old_names.get(eid, filename)
            local_md = None
            if preview:
                doc.update(target=target.title or target.docs_dir, selector=selector,
                           server=server, renamed_from=old_names.get(eid))
                if preview_error:
                    doc["error"] = preview_error
                    continue
                if eid is not None:
                    try:
                        recorded = syncer.checked_state(baseline)
                    except (OSError, ValueError, TypeError, KeyError) as exc:
                        doc["error"] = error_text(exc)
                        res.warn(doc["error"])
                        failed = True
                        continue
                    if recorded is not None:
                        doc["url"] = entity_url(server, target.entity, eid)
                if local_path.is_file():
                    raw = local_path.read_text(encoding="utf-8")
                    local_md = raw.strip()
                    observed = {} if bodies else None
                    assets_hash = syncer._compute_assets_hash(local_md, filename, observed=observed)
                    doc["preview_token"] = syncer.preview_token(local_path, eid, local_md, assets_hash, planned, links)
                    if eid is None:
                        doc["local_diff"] = _show_diff("", raw, "/dev/null", label)
                        if bodies:
                            doc.update(base_body="", base_label="新規作成", local_body=local_md,
                                       asset_changes=syncer.asset_changes(filename, local_md, observed, []))
            if eid is None:
                doc["state"] = "未追跡"
                res.say(tr("━━ {label}（未追跡）━━\n  push で eLabFTW に新規作成されます\n",
                           "━━ {label} (untracked) ━━\n  Pushing will create a new eLabFTW entry.\n").format(label=label))
                has_diff = True
                continue
            res.say(tr("━━ {label}（{entity} #{eid}）━━",
                       "━━ {label} ({entity} #{eid}) ━━").format(label=label, entity=target.entity, eid=eid))
            if not local_path.is_file():
                doc["state"] = "ローカルにファイルなし"
                res.say(tr("  ローカルにファイルなし（eLabFTW にのみ存在）\n", "  File missing locally (only available in eLabFTW)\n"))
                has_diff = True
                continue
            try:
                data = syncer._get_entity(eid)
                uploads = syncer.client.list_uploads(target.entity, eid)
            except Exception as e:
                reason = error_text(e, get_client_for_target(config, target)[1])
                doc["error"] = reason
                failed = True
                res.warn(tr("  eLabFTW #{eid} の取得に失敗: {reason}\n",
                            "  Failed to fetch eLabFTW entry #{eid}: {reason}\n").format(eid=eid, reason=reason))
                continue
            if bodies:
                doc["asset_changes"] = syncer.asset_changes(filename, local_md, observed, uploads)
            result = syncer.inspect(filename, eid, data, uploads)
            doc["state"] = "リネーム予定" if filename != baseline else result["state"]
            if filename != baseline:
                previous = syncer.inspect(baseline, eid, data, uploads)
                if previous.get("remote_changed"):
                    doc["state"] = "競合"
                if previous.get("error"):
                    doc["error"] = previous["error"]
                    failed = True
            res.say(tr("  状態: {state}", "  Status: {state}").format(state=state_label(result['state'])))
            syncer._print_next_actions(result["state"], filename, eid)
            if _show_document_diff(syncer, target, baseline, eid, data, uploads, local_path, mapping, links, doc, local_md,
                                   bodies=bodies):
                has_diff = True
            elif result.get("local_changed"):
                doc["local_changed"] = True
                # Body unchanged, but images, attachments or settings (tags, category, format) changed.
                res.say(tr("  本文の差分なし（画像・添付ファイル、または設定のタグ・カテゴリ・本文形式が変わっています。push で送信されます）",
                           "  Body unchanged. Push to send changes to images, attachments, or configured tags, category or body format."))
                has_diff = True
            elif result["state"] != "最新":
                res.say(tr("  本文の差分なし", "  Body unchanged"))
                has_diff = True
            else:
                res.say(tr("  差分なし", "  No changes"))
            res.say()

    if not has_diff and not failed:
        res.say(tr("すべて最新です", "Everything is up to date."))
    res.data["has_diff"] = has_diff
    res.exit_code = int(failed)
    return res


def cmd_diff(args):
    if getattr(args, "json", False):
        result = run_diff(args)
        for warning in result.warnings:
            cli_echo(warning, stderr=True)
        print(json.dumps(result.data, ensure_ascii=False))
        return result.exit_code
    return run_diff(args, echo=cli_echo).exit_code


def _template_dir():
    """Find the templates in a wheel or an editable source checkout."""
    package = Path(__file__).resolve().parent
    bundled = package / "template"
    if not bundled.is_dir() and package.parent.name == "src" and (package.parent.parent / "pyproject.toml").is_file():
        return package.parent.parent / "template"
    return bundled


def _copy_template_files(docs_dir):
    """テンプレートファイル (.gitignore, README.md, docs/) をコピーする。"""
    tmpl = _template_dir()
    if not tmpl.is_dir():
        return

    for name in [".gitignore", "README.md"]:
        src = tmpl / name
        if name == "README.md":
            src = tmpl / tr("README.md", "README.en.md")
        if not src.exists():
            continue
        dst = Path(name)
        if dst.exists():
            print(tr("  {} は既に存在するためスキップ", "  Skipping existing {}").format(name))
        else:
            shutil.copy2(src, dst)
            print(tr("  {} を作成しました", "  Created {}").format(name))

    docs_path = Path(docs_dir)
    if not docs_path.exists():
        docs_path.mkdir(parents=True)
        (docs_path / ".gitkeep").touch()
        print(tr("  {} ディレクトリを作成しました", "  Created directory {}").format(docs_dir))


def cmd_init(args):
    config_path = Path(args.config)

    if config_path.exists():
        ans = input(tr("{} は既に存在します。上書きしますか？ [y/N]: ",
                       "{} already exists. Overwrite it? [y/N]: ").format(config_path)).strip().lower()
        if ans != "y":
            print(tr("中止しました", "Cancelled."))
            return

    print(tr("=== elab-doc-sync セットアップ ===\n", "=== elab-doc-sync setup ===\n"))

    url = ""
    while not url:
        url = input(tr("eLabFTW の URL: ", "eLabFTW URL: ")).strip().rstrip("/")
        # 設定の読み込みと同じ条件で確かめる（保存した設定を push・pull で読めるように）。値は表示しない。
        if url and not _valid_server_url(url):
            print(tr("  URL が不正です。https://elab.example.com のように、空白を含まない http:// または https:// の URL を入力してください",
                     "  Invalid URL. Enter an http:// or https:// URL without spaces, such as https://elab.example.com."))
            url = ""

    ssl_input = input(tr("SSL 証明書を検証しますか？ [Y/n]: ", "Verify TLS certificates? [Y/n]: ")).strip().lower()
    verify_ssl = ssl_input != "n"

    docs_dir = input(tr("Markdown ファイルを置くディレクトリ（空欄で docs/）: ",
                        "Directory for Markdown files [docs/]: ")).strip() or "docs/"
    pattern = input(tr("同期する Markdown のファイルパターン（空欄で *.md）: ",
                       "Markdown file pattern [*.md]: ")).strip() or "*.md"

    entity_input = input(tr("送信先 — items(resources): リソース / experiments: 実験ノート [items]: ",
                            "Destination (items = resources, experiments = experiment records) [items]: ")).strip().lower() or "items"
    entity_input = _normalize_entity(entity_input)

    fmt_input = input(tr("送信形式 — md: Markdown のまま / html: HTML に変換 [{}]: ",
                         "Body format (md for Markdown or html to convert to HTML) [{}]: "
                         ).format(BODY_FORMAT_INIT)).strip().lower() or BODY_FORMAT_INIT

    target = {"docs_dir": docs_dir, "pattern": pattern, "mode": "each", "entity": entity_input, "body_format": fmt_input, "title": ""}

    data = {
        "elabftw": {"url": url, "api_key": "", "verify_ssl": verify_ssl},
        "targets": [target],
    }

    atomic_write(config_path, yaml.dump(data, default_flow_style=False, allow_unicode=True))

    print(tr("  Git管理対象外: ", "  Keep these files and directories out of Git: ")
          + ".elab-sync.yaml, .elab-sync-ids/, .elab-sync-backups/, .elab-displaced-*/, .elab-sync-operations/, .elab-sync-recovery.json")

    # テンプレートファイルのコピー
    print(tr("\nテンプレートファイルを展開中...", "\nCopying project templates..."))
    _copy_template_files(docs_dir)

    print(tr("\n✅ 設定ファイルを作成しました: {}", "\n✅ Created configuration file: {}").format(config_path))
    print(tr(
        "\n次に、eLabFTW の API キーを設定してください:\n"
        "  {} の elabftw.api_key にキーを記入するか、\n"
        "  環境変数 ELABFTW_API_KEY を設定してください（環境変数が優先されます）。\n"
        "\n準備ができたら以下で同期を開始できます:\n"
        "  uv run elab-doc-sync --dry-run  （確認）\n"
        "  uv run elab-doc-sync            （実行）",
        "\nSet the ELABFTW_API_KEY environment variable or fill in elabftw.api_key in {}.\n"
        "The environment variable takes precedence.\n"
        "\nWhen ready, run these commands to preview changes and then push them:\n"
        "  esync --dry-run\n"
        "  esync"
    ).format(config_path))


@project_command
@returns_partial_result
def run_clone(args, echo=None) -> CommandResult:
    """リモートの eLabFTW エンティティからローカルプロジェクトを構築する。"""
    import os as _os

    res = CommandResult(data={"dry_run": getattr(args, "dry_run", False), "documents": []}, echo=echo)

    url = args.url.rstrip("/")
    if not _valid_server_url(url):
        return res.fail(tr("エラー: --url が不正です。https://elab.example.com のように、空白を含まない http:// または https:// の URL を指定してください",
                           "Error: Invalid --url. Use an http:// or https:// URL without spaces, such as https://elab.example.com."), 2)
    api_key = _os.environ.get("ELABFTW_API_KEY", "").strip()
    if not api_key:
        return res.fail(tr("エラー: 環境変数 ELABFTW_API_KEY を設定してください", "Error: Set the ELABFTW_API_KEY environment variable."))

    entity = _normalize_entity(args.entity)
    ids = args.id
    project_dir = Path(args.dir or f"elab-clone-{ids[0]}")
    res.data.update(path=str(project_dir), entity=entity, server=public_url(url))
    docs_dir = "docs/"

    # 既存ディレクトリへの上書き防止
    dir_created = False
    if project_dir.exists() and any(project_dir.iterdir()):
        return res.fail(tr("エラー: {project_dir} は既に存在し、空ではありません",
                           "Error: {project_dir} already exists and is not empty.").format(project_dir=project_dir))
    if not project_dir.exists():
        dir_created = True

    res.say(f"=== esync clone: {public_url(url)} ===\n")

    client = ELabFTWClient(url, api_key, verify_ssl=not args.no_verify)
    get_fn = client.get_experiment if entity == "experiments" else client.get_item

    outputs = _PullOutputs()
    if getattr(args, "dry_run", False):
        preview_target = TargetConfig(title="", docs_dir=docs_dir, id_file=".elab-sync-ids/default.id",
                                      entity=entity, attachments_dir="attachments")
        preview_syncer = EachDocsSyncer(client, preview_target, project_dir)
        failed = False
        for eid in ids:
            doc = {"entity_id": eid}
            res.data["documents"].append(doc)
            try:
                data = get_fn(eid)
                article = _PullOutputs()
                _pull_each_entity(client, preview_syncer, preview_target, project_dir.resolve(),
                                  (project_dir / docs_dir).resolve(), {}, {}, eid, data, entity,
                                  False, False, dry_run=True, outputs=outputs, article=article)
                outputs.include(article)
                doc["result"] = "would_clone"
            except Exception as exc:
                reason = error_text(exc, api_key)
                doc["error"] = reason
                failed = True
                res.warn(tr("  #{eid} の確認に失敗: {reason}",
                            "  Failed to check #{eid}: {reason}").format(eid=eid, reason=reason))
        res.exit_code = int(failed)
        return res

    # プロジェクトディレクトリ作成
    project_dir.mkdir(parents=True, exist_ok=True)
    docs_path = project_dir / docs_dir
    docs_path.mkdir(parents=True, exist_ok=True)

    # .elab-sync.yaml 生成
    config_data = {
        "elabftw": {"url": url, "api_key": "", "verify_ssl": not args.no_verify},
        "targets": [{"docs_dir": docs_dir, "pattern": "*.md", "mode": "each", "entity": entity, "title": "", "id_file": ".elab-sync-ids/default.id", "attachments_dir": "attachments"}],
    }
    config_path = project_dir / ".elab-sync.yaml"
    atomic_write(config_path, yaml.dump(config_data, default_flow_style=False, allow_unicode=True))
    res.say(tr("  {config_path} を作成しました", "  Created {config_path}").format(config_path=config_path))

    # エンティティ取得・保存
    target = __import__("elab_doc_sync.config", fromlist=["TargetConfig"]).TargetConfig(
        title="", docs_dir=docs_dir, id_file=".elab-sync-ids/default.id",
        pattern="*.md", mode="each", entity=entity, attachments_dir="attachments",
    )
    syncer = EachDocsSyncer(client, target, project_dir)
    mapping = {}
    entity_label = _entity_label(entity)
    cloned = 0

    for eid in ids:
        doc = {"entity_id": eid}
        res.data["documents"].append(doc)
        try:
            data = get_fn(eid)
        except Exception as e:
            reason = error_text(e, api_key)
            doc["error"] = reason
            res.warn(tr("  {entity_label} #{eid} の取得に失敗: {reason}",
                        "  Failed to fetch {entity_label} #{eid}: {reason}").format(
                        entity_label=entity_label, eid=eid, reason=reason))
            continue

        try:
            article = _PullOutputs()
            count = _pull_each_entity(client, syncer, target, project_dir.resolve(), docs_path.resolve(),
                                        mapping, {v: k for k, v in mapping.items()}, eid, data, entity,
                                        False, False, outputs=outputs, article=article)
            outputs.include(article)
            cloned += count
            doc["result"] = "cloned" if count else "skipped"
        except Exception as exc:
            reason = error_text(exc, api_key)
            doc["error"] = reason
            res.warn(tr("  #{eid} の取得に失敗: {reason}", "  Failed to fetch #{eid}: {reason}").format(eid=eid, reason=reason))
            if (project_dir / RECOVERY).exists():
                raise RuntimeError(reason) from None

    if cloned == 0:
        # clone が作成したディレクトリのみ削除（既存ディレクトリは残す）
        if dir_created:
            shutil.rmtree(project_dir, ignore_errors=True)
        else:
            # clone が生成したファイルだけ削除
            for p in [config_path, project_dir / ".gitignore"]:
                p.unlink(missing_ok=True)
            shutil.rmtree(docs_path, ignore_errors=True)
            shutil.rmtree(project_dir / ".elab-sync-ids", ignore_errors=True)
        return res.fail(tr("\nエラー: エンティティを1件も取得できませんでした", "\nError: Could not retrieve any entries."))

    syncer._save_mapping(mapping)

    # .gitignore（API キーを含む設定ファイルも除外）
    gitignore = project_dir / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text(".elab-sync-ids/\n.elab-sync.yaml\n.elab-sync-backups/\n.elab-displaced-*/\n.elab-sync-operations/\n.elab-sync-recovery.json\n")

    res.say(tr("\n✅ プロジェクトを作成しました: {project_dir}/ ({cloned} 件)",
               "\n✅ Created project: {project_dir}/ (entries: {cloned})").format(project_dir=project_dir, cloned=cloned))
    res.say(tr("   API キーを設定してください:", "   Configure your API key:"))
    res.say(tr("     環境変数: export ELABFTW_API_KEY=\"your_key\"",
               "     Environment variable: export ELABFTW_API_KEY=\"your_key\""))
    res.say(tr("     または {config_path} の elabftw.api_key に記入",
               "     Or set elabftw.api_key in {config_path}").format(config_path=config_path))
    res.data["cloned"] = cloned
    res.exit_code = int(cloned != len(ids))
    return res


def cmd_clone(args):
    result = run_clone(args, echo=cli_echo)
    if result.exit_code and not result.data.get("cloned") and not result.data["dry_run"]:
        raise SystemExit(result.exit_code)
    return result.exit_code


REPO_URL = update_check.REPO_URL


@returns_partial_result
def run_log(args, echo=None) -> CommandResult:
    """同期ログを返す。"""
    config_path = Path(args.config)
    project_root = config_path.parent or Path(".")
    entries = sync_log.read_log(project_root / sync_log.DEFAULT_LOG_PATH, limit=args.limit)
    res = CommandResult(data={"entries": entries}, echo=echo)
    res.say(sync_log.format_log(entries))
    return res


def cmd_log(args):
    """同期ログを表示する。"""
    return run_log(args, echo=cli_echo).exit_code


def _check_path_priority():
    """update 後に PATH 上の esync が .venv 内のものでないか確認する。

    .venv/Scripts/esync や .venv/bin/esync が PATH 上で優先されていると、
    uv tool でインストールした最新版ではなく .venv の古い版が実行される。
    """
    import subprocess
    try:
        if sys.platform == "win32":
            result = subprocess.run(["where", "esync"], capture_output=True, text=True)
        else:
            result = subprocess.run(["which", "esync"], capture_output=True, text=True)
        paths = [p.strip() for p in result.stdout.strip().splitlines() if p.strip()]
        if not paths:
            return

        resolved = Path(paths[0])
        parts_lower = [p.lower() for p in resolved.parts]
        if ".venv" in parts_lower or "venv" in parts_lower:
            print(tr("\n⚠ 警告: PATH 上で .venv 内の esync が優先されています",
                     "\n⚠ Warning: PATH selects esync from a virtual environment."))
            print(tr("  実行パス: {0}", "  Executable: {0}").format(resolved))
            print(tr("  → .venv 内の古いバージョンが使われている可能性があります", "  → This may be an older version of esync."))
            print(f"")
            print(tr("  解決方法:", "  To fix this:"))
            print(tr("    1. プロジェクトディレクトリで `uv sync` を実行して .venv をクリーンアップ",
                     "    1. Run `uv sync` in your project directory to clean up .venv."))
            print(tr("    2. または .venv/{0}/esync を手動削除",
                     "    2. Alternatively, remove .venv/{0}/esync manually.").format('Scripts' if sys.platform == 'win32' else 'bin'))
            print(tr("    3. 新しいターミナルを開いて `esync --version` で確認",
                     "    3. Open a new terminal and run `esync --version`."))
    except Exception:
        pass


def cmd_update(args):
    """ツール自体を最新版に更新する。"""
    import subprocess
    print(tr("elab-doc-sync を最新版に更新しています...", "Updating elab-doc-sync to the latest version..."))
    try:
        subprocess.run(["uv", "tool", "install", "--force", REPO_URL], check=True)
        # 更新後のバージョンを表示
        try:
            result = subprocess.run(
                ["uv", "tool", "run", "esync", "--version"],
                capture_output=True, text=True)
            ver = result.stdout.strip()
            print(tr("\n✅ 更新が完了しました（{0}）", "\n✅ Update complete ({0})").format(ver))
        except Exception:
            print(tr("\n✅ 更新が完了しました", "\n✅ Update complete"))
    except FileNotFoundError:
        print(tr("エラー: uv が見つかりません。https://docs.astral.sh/uv/ からインストールしてください", "Error: uv was not found. Install it from https://docs.astral.sh/uv/"), file=sys.stderr)
        sys.exit(1)
    except subprocess.CalledProcessError:
        print(tr("⚠ 自動更新に失敗しました。手動で実行してください:", "⚠ Automatic update failed. Run this command manually:"), file=sys.stderr)
        print(f"  uv tool install --force {REPO_URL}", file=sys.stderr)
        sys.exit(1)

    # PATH 優先度チェック: .venv 内に esync が残っていると古いバージョンが優先される
    _check_path_priority()


HELP_EPILOG = """\
使用例:
  elab-doc-sync                  ローカル → eLabFTW に同期（push）
  elab-doc-sync push docs/a.md   指定した文書だけ push（ディレクトリ・glob・--regex も可）
  elab-doc-sync pull             eLabFTW → ローカルに取得
  elab-doc-sync pull --id 42     指定 ID のエンティティを取得
  elab-doc-sync diff             ローカルと eLabFTW の差分を表示
  elab-doc-sync status           同期状態を確認
  elab-doc-sync search 語 --author me --tag T --since 2026-01-01 --json
                                 作成者・日付・タグ・カテゴリで検索
  elab-doc-sync tag list         リモートのタグ一覧を表示
  elab-doc-sync tag add "タグ"   タグを追加
  elab-doc-sync tag remove "タグ" タグを外す
  elab-doc-sync metadata get     メタデータを表示
  elab-doc-sync metadata set k=v メタデータを設定
  elab-doc-sync entity-status show ステータスを表示
  elab-doc-sync entity-status set 1 ステータスを変更
  elab-doc-sync category list    カテゴリ一覧を表示
  elab-doc-sync category show --id 42 --entity items 現在のカテゴリを表示
  elab-doc-sync category set "名前" --id 42 --entity items カテゴリを設定
  elab-doc-sync whoami           現在のユーザー情報を表示
  elab-doc-sync new --list       テンプレート一覧を表示
  elab-doc-sync new --template-id 1 テンプレートからファイル作成
  elab-doc-sync init             対話的に設定ファイルを作成
  elab-doc-sync update           ツールを最新版に更新
"""


def _get_entity_ids(client, syncer, target, args_id=None, migrate=True):
    """ターゲットに紐づくエンティティ ID のリストを返す。migrate=False（dry-run）では旧紐付けを移行しない。"""
    if args_id:
        return [(args_id, target.entity)]
    if target.mode == "each":
        mapping = syncer._load_mapping(migrate=migrate)
        return [(eid, target.entity) for eid in mapping.values()] if mapping else []
    eid = syncer.read_item_id()
    return [(eid, target.entity)] if eid else []


@returns_partial_result
def run_tag(args, echo=None) -> CommandResult:
    config_path = Path(args.config)
    project_root = config_path.parent or Path(".")
    config = load_config(config_path)
    _article_scope(config, args)
    dry_run = getattr(args, "dry_run", False)
    res = CommandResult(data={"action": args.tag_action, "dry_run": dry_run, "entities": [],
                              "unsynced_targets": []}, echo=echo)

    # --id と --entity が指定されたら直接操作
    direct_id = getattr(args, "id", None)
    direct_entity = getattr(args, "entity", None)
    if direct_entity and not direct_id:
        return res.fail(tr("エラー: --entity 指定時は --id も指定してください", "Error: --entity requires --id."))
    if direct_id and not direct_entity:
        return res.fail(tr("エラー: --id 指定時は --entity も指定してください（items / experiments / resources）", "Error: --id requires --entity (items / experiments / resources)."))
    if direct_id and direct_entity:
        entity_type = _normalize_entity(direct_entity)
        _tag_action(res, _direct_client(config, args.target), args, entity_type, direct_id)
        return res

    for target in config.targets:
        if not _matches_target(target, args.target):
            continue
        client = _make_client_for_target(config, target)
        syncer = _make_syncer(client, target, project_root)
        ids = _get_entity_ids(client, syncer, target, direct_id, migrate=not dry_run)
        if not ids:
            res.data["unsynced_targets"].append(target.title or target.docs_dir)
            res.say(tr("  [{0}] 同期済みエンティティなし", "  [{0}] No synced entries").format(target.title or target.docs_dir))
            continue

        for eid, etype in ids:
            _tag_action(res, client, args, etype, eid, target.title or target.docs_dir)
    return res


def cmd_tag(args):
    return _print_command_result(run_tag, args)


def _tag_names(client, entity_type, entity_id):
    return [(t.get("tag", "?") if isinstance(t, dict) else str(t)) for t in client.get_tags(entity_type, entity_id)]


def _tag_action(res, client, args, entity_type, entity_id, target=None):
    """1 件のタグ操作。result は added / exists / would_add / removed / not_found / would_remove。"""
    label = f"{_entity_label(entity_type)} #{entity_id}"
    dry_run = getattr(args, "dry_run", False)
    # 別サーバーに同じ種別・ID があり得るため、接続先（ベース URL。API キーは含めない）も返す
    entry = {"target": target, "server": public_url(client.base_url), "entity": entity_type, "entity_id": entity_id}
    res.data["entities"].append(entry)
    if args.tag_action == "list":
        tag_names = _tag_names(client, entity_type, entity_id)
        entry["tags"] = tag_names
        res.say("  {0}: {1}".format(label, ', '.join(tag_names) if tag_names else tr("(タグなし)", "(no tags)")))
        return
    entry["tag"] = args.tag_name
    if args.tag_action == "add":
        if dry_run:
            if args.tag_name in _tag_names(client, entity_type, entity_id):
                entry["result"] = "exists"
                res.say(tr("  {0}: タグ「{1}」は既にあります", "  {0}: Tag “{1}” already exists").format(label, args.tag_name))
            else:
                entry["result"] = "would_add"
                res.say(tr("  {0}: タグ「{1}」を追加予定", "  {0}: Would add tag “{1}”").format(label, args.tag_name))
            return
        client.add_tag(entity_type, entity_id, args.tag_name)
        entry["result"] = "added"
        res.say(tr("  {0}: タグ「{1}」を追加しました", "  {0}: Added tag “{1}”").format(label, args.tag_name))
    elif args.tag_action == "remove":
        if dry_run:
            found = args.tag_name in _tag_names(client, entity_type, entity_id)
            entry["result"] = "would_remove" if found else "not_found"
            message = (tr("  {0}: タグ「{1}」を外す予定", "  {0}: Would remove tag “{1}”") if found
                       else tr("  {0}: タグ「{1}」が見つかりません", "  {0}: Tag “{1}” not found"))
            res.say(message.format(label, args.tag_name))
            return
        if client.untag_by_name(entity_type, entity_id, args.tag_name):
            entry["result"] = "removed"
            res.say(tr("  {0}: タグ「{1}」を外しました", "  {0}: Removed tag “{1}”").format(label, args.tag_name))
        else:
            entry["result"] = "not_found"
            res.say(tr("  {0}: タグ「{1}」が見つかりません", "  {0}: Tag “{1}” not found").format(label, args.tag_name))


def _tracked_documents(config, project_root, targets):
    """同期済みの文書を (ターゲット, パス, エンティティ ID, docs_dir からの相対パス, 紐付けが現在の設定と一致するか) で列挙する。"""
    docs = []
    for target in targets:
        syncer = _make_syncer(None, target, project_root)
        server = server_id(get_client_for_target(config, target)[0])
        for name, eid in (syncer._load_mapping(migrate=False) or {}).items():
            # 同期エンジンのキーはファイル名。状態ファイル由来の外部パスは扱わない。
            if Path(name).name != name or name in ("", ".", ".."):
                continue
            try:
                path = syncer.file_path(name)
            except ValueError:
                continue  # 同名ファイルが複数ある文書は特定できない
            # 同期後に接続先や種別を変えた紐付けの ID は、別の記事を指す
            state = syncer._state(name)
            current = state is None or (server_id(state["server"]) == server and state["entity"] == target.entity)
            docs.append((target, path, eid, path.relative_to(syncer.docs_dir).as_posix(), current))
    return docs


def _select_tracked(docs, spec, hint):
    """push と同じ解釈（ファイル・ディレクトリ・glob）で同期済みの文書を選ぶ。"""
    matches = _path_selector("file", spec)
    hits = [doc for doc in docs if matches(doc[1])]
    if not hits:
        raise ValueError(tr("同期済みの文書が見つかりません: {0}（{1}）", "No synced document found: {0} ({1})").format(spec, hint))
    for target, path, eid, link_file, current in hits:
        if not current:
            raise ValueError(tr("{0} は同期後に接続先または種別が変わっています。現在の接続先で ID を確認し、esync link <ID> --file {1} --target {2} で紐付け直してください（ID が変わる場合は先に esync rm {3} で解除）",
                                "The server or entry type for {0} has changed since the last sync. Verify the ID on the current server and relink with esync link <ID> --file {1} --target {2}. If the ID has changed, first untrack it with esync rm {3}.").format(path, _shell_quote(link_file), _shell_quote(target.title or target.docs_dir), _shell_quote(str(path))))
    return [(target, path, eid) for target, path, eid, link_file, current in hits]


def _resolve_link_destinations(config, project_root, specs, to):
    """リンク先の指定（ID またはパス）を [(種別, ID, 接続先 URL または None)] に解決する。"""
    to_type = _normalize_entity(to) if to else None
    docs = None
    dests = []
    for spec in map(str, specs):
        if spec.isdigit():
            if not to_type:
                raise ValueError(tr("ID {0} のリンク先の種別を --to で指定してください",
                                    "Specify the destination type for ID {0} using --to.").format(spec))
            dests.append((to_type, int(spec), None))
            continue
        if docs is None:
            docs = _tracked_documents(config, project_root, config.targets)
        for target, path, eid in _select_tracked(docs, spec, tr("push 前の文書はリンク先に指定できません", "Push the document before using it as a link destination.")):
            if to_type and target.entity != to_type:
                raise ValueError(tr("{0} は{1}です（--to {2} と一致しません）", "{0} is a {1} and does not match --to {2}.").format(path, _entity_label(target.entity), to))
            dests.append((target.entity, eid, get_client_for_target(config, target)[0]))
    return list(dict.fromkeys(dests))


@returns_partial_result
def run_relate(args, echo=None) -> CommandResult:
    config_path = Path(args.config).resolve()
    project_root = config_path.parent
    config = load_config(config_path)
    _article_scope(config, args)
    dry_run = getattr(args, "dry_run", False)
    res = CommandResult(data={"action": args.relate_action, "dry_run": dry_run, "sources": [], "changes": [],
                              "unsynced_targets": []}, echo=echo)

    # --id と --entity が指定されたら直接操作
    direct_id = getattr(args, "id", None)
    direct_entity = getattr(args, "entity", None)
    from_specs = getattr(args, "from_docs", None) or []
    if direct_entity and not direct_id:
        raise ValueError(tr("--entity 指定時は --id も指定してください", "--entity requires --id."))
    if direct_id and not direct_entity:
        raise ValueError(tr("--id 指定時は --entity も指定してください（items / experiments / resources）", "--id requires --entity (items / experiments / resources)."))
    if direct_id and from_specs:
        raise ValueError(tr("--from と --id は同時に指定できません", "Use either --from or --id."))
    dests = []
    if args.relate_action != "list":
        dests = _resolve_link_destinations(config, project_root, args.target_ids, getattr(args, "to", None))

    # リンク元を (接続先, 種別, ID) で集める。送信前にすべて解決し、指定ミスでは何も変更しない。
    sources = []
    if direct_id and direct_entity:
        sources.append((_direct_connection(config, args.target), _normalize_entity(direct_entity), direct_id))
    elif from_specs:
        targets = [t for t in config.targets if _matches_target(t, args.target)]
        docs = _tracked_documents(config, project_root, targets)
        hint = tr("push 前の文書か、-t の対象外です", "The document has not been pushed or is outside the selected target.") if args.target else tr("push 前の文書はリンク元に指定できません", "Push the document before using it as a link source.")
        for spec in from_specs:
            for target, path, eid in _select_tracked(docs, spec, hint):
                sources.append((get_client_for_target(config, target), target.entity, eid))
    else:
        for target in config.targets:
            if not _matches_target(target, args.target):
                continue
            syncer = _make_syncer(None, target, project_root)
            ids = _get_entity_ids(None, syncer, target, migrate=not dry_run)
            if not ids:
                res.data["unsynced_targets"].append(target.title or target.docs_dir)
                res.say(tr("  [{0}] 同期済みエンティティなし", "  [{0}] No synced entries").format(target.title or target.docs_dir))
                continue
            connection = get_client_for_target(config, target)
            sources.extend((connection, etype, eid) for eid, etype in ids)
    sources = list(dict.fromkeys(sources))

    for connection, etype, eid in sources:
        for dest_type, dest_id, dest_url in dests:
            # 同じホストでもパスが違えば別の eLabFTW なので、ベース URL 全体で比べる
            if dest_url is not None and dest_url.rstrip("/") != connection[0].rstrip("/"):
                raise ValueError(tr("{0} #{1} と{2} #{3} は接続先のサーバーが異なるため、リンクできません",
                                    "Cannot link {0} #{1} and {2} #{3} across different servers.").format(_entity_label(etype), eid, _entity_label(dest_type), dest_id))

    clients = {}
    for connection, etype, eid in sources:
        if connection not in clients:
            clients[connection] = ELabFTWClient(*connection)
        _relate_action(res, clients[connection], args.relate_action, etype, eid, [(t, i) for t, i, _ in dests],
                       dry_run=dry_run, server=public_url(connection[0]))
    return res


def cmd_relate(args):
    return _print_command_result(run_relate, args)


def _relate_action(res, client, action, entity_type, entity_id, dests, dry_run=False, server=None):
    """1 件のリンク元の操作。changes の result は added / exists / would_add / removed / not_found /
    would_remove / self。"""
    label = f"{_entity_label(entity_type)} #{entity_id}"
    if action == "list":
        source = {"server": server, "entity": entity_type, "entity_id": entity_id, "links": {}}
        res.data["sources"].append(source)
        res.say(f"  {label}:")
        for link_type in ("experiments", "items"):
            links = client.list_links(entity_type, entity_id, link_type)
            source["links"][link_type] = [{"id": l.get("entityid"), "title": l.get("title") or ""} for l in links]
            shown = ", ".join(f"#{l.get('entityid')} {l.get('title') or ''}".rstrip() for l in links)
            res.say("    {0}: {1}".format(_entity_label(link_type), shown or tr("(リンクなし)", "(no links)")))
        return
    res.data["sources"].append({"server": server, "entity": entity_type, "entity_id": entity_id})
    for link_type, target_id in dests:
        target_label = _entity_label(link_type)
        change = {"server": server, "entity": entity_type, "entity_id": entity_id, "to_entity": link_type,
                  "to_id": target_id}
        res.data["changes"].append(change)
        if link_type == entity_type and target_id == entity_id:
            change["result"] = "self"
            res.say(tr("  {0}: 自分自身へのリンクはスキップしました", "  {0}: Skipped self-link").format(label))
            continue
        existing = {l.get("entityid") for l in client.list_links(entity_type, entity_id, link_type)}
        if action == "add":
            if target_id in existing:
                change["result"] = "exists"
                res.say(tr("  {0}: {1} #{2} へのリンクは既にあります", "  {0}: Already linked to {1} #{2}").format(label, target_label, target_id))
            elif dry_run:
                change["result"] = "would_add"
                res.say(tr("  {0}: {1} #{2} へのリンクを追加予定", "  {0}: Would add a link to {1} #{2}").format(label, target_label, target_id))
            else:
                client.add_link(entity_type, entity_id, link_type, target_id)
                change["result"] = "added"
                res.say(tr("  {0}: {1} #{2} へのリンクを追加しました", "  {0}: Added a link to {1} #{2}").format(label, target_label, target_id))
        elif action == "remove":
            if target_id in existing and dry_run:
                change["result"] = "would_remove"
                res.say(tr("  {0}: {1} #{2} へのリンクを外す予定", "  {0}: Would remove the link to {1} #{2}").format(label, target_label, target_id))
            elif target_id in existing:
                client.remove_link(entity_type, entity_id, link_type, target_id)
                change["result"] = "removed"
                res.say(tr("  {0}: {1} #{2} へのリンクを外しました", "  {0}: Removed the link to {1} #{2}").format(label, target_label, target_id))
            else:
                change["result"] = "not_found"
                res.say(tr("  {0}: {1} #{2} へのリンクが見つかりません", "  {0}: No link found to {1} #{2}").format(label, target_label, target_id))


def _editable_metadata(raw):
    def checked_float(text):
        number = float(text)
        if not Decimal(text).is_finite() or Decimal(str(number)) != Decimal(text):
            raise ValueError(tr("精度を保てない数値が含まれています", "A numeric value would lose precision."))
        return number

    if raw is None or raw == "":
        return {}
    if isinstance(raw, str):
        value = json.loads(raw, parse_float=checked_float, parse_constant=checked_float)
    else:
        # API が JSON オブジェクトで返した場合、小数は Decimal のまま取得してある。
        value = json.loads(json.dumps(raw, default=checked_float, allow_nan=False))
    if not isinstance(value, dict):
        raise ValueError(tr("メタデータは JSON オブジェクトである必要があります", "Metadata must be a JSON object."))
    return value


def _metadata_value_token(value):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=True).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


@returns_partial_result
def run_metadata(args, echo=None) -> CommandResult:
    config_path = Path(args.config)
    project_root = config_path.parent or Path(".")
    config = load_config(config_path)
    _article_scope(config, args)
    dry_run = getattr(args, "dry_run", False)
    res = CommandResult(data={"action": args.meta_action, "dry_run": dry_run, "entities": [],
                              "unsynced_targets": []}, echo=echo)

    edit = None
    pairs = {}
    if args.meta_action == "set":
        # 送信前にすべての指定を確認する
        if getattr(args, "edit_stdin", False):
            if not getattr(args, "expect_article_url", None) or args.keyvalues:
                raise ValueError(tr("--edit-stdin には --expect-article-url が必要です。値は標準入力で指定してください", "--edit-stdin requires --expect-article-url. Supply the value on standard input."))
            edit = json.load(sys.stdin)
            if not isinstance(edit, dict) or set(edit) - {"key", "value", "previous_token"}:
                raise ValueError(tr("標準入力には key・value と任意の previous_token を指定してください", "Provide key, value and an optional previous_token on standard input."))
            if "previous_token" in edit and (not isinstance(edit["previous_token"], str) or not re.fullmatch("[0-9a-f]{64}", edit["previous_token"])):
                raise ValueError(tr("previous_token の形式が不正です", "Invalid previous_token format."))
            if not isinstance(edit.get("key"), str) or not edit["key"] or not isinstance(edit.get("value"), str):
                raise ValueError(tr("編集するキーと値を JSON 文字列で指定してください", "Provide the key and value as JSON strings."))
            pairs[edit["key"]] = edit["value"]
        elif not args.keyvalues:
            raise ValueError(tr("key=value を指定してください", "Specify key=value."))
        for kv in args.keyvalues:
            if "=" not in kv:
                return res.fail(tr("エラー: '{0}' は key=value 形式ではありません", "Error: '{0}' is not in key=value format.").format(kv))
            k, v = kv.split("=", 1)
            pairs[k] = v

    for target in config.targets:
        if not _matches_target(target, args.target):
            continue
        client = _make_client_for_target(config, target)
        syncer = _make_syncer(client, target, project_root)
        ids = _get_entity_ids(client, syncer, target, getattr(args, "id", None), migrate=not dry_run)
        if not ids:
            res.data["unsynced_targets"].append(target.title or target.docs_dir)
            res.say(tr("  [{0}] 同期済みエンティティなし", "  [{0}] No synced entries").format(target.title or target.docs_dir))
            continue

        for eid, etype in ids:
            label = f"{_entity_label(etype)} #{eid}"
            entry = {"target": target.title or target.docs_dir, "server": public_url(client.base_url), "entity": etype,
                     "entity_id": eid}
            res.data["entities"].append(entry)
            if args.meta_action == "get":
                if getattr(args, "expect_article_url", None):
                    try:
                        meta = _editable_metadata(client.get_metadata_raw(etype, eid, exact_numbers=True))
                    except ValueError as exc:
                        return res.fail(tr("既存メタデータを読み取れません: {0}", "Cannot read existing metadata: {0}").format(exc))
                    entry["fields"] = [{"key": key, "token": _metadata_value_token(value),
                                        "text": value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}
                                       for key, value in meta.items()]
                else:
                    meta = client.get_metadata(etype, eid)
                entry["metadata"] = meta
                res.say(f"  {label}:")
                res.say(f"    {json.dumps(meta, ensure_ascii=False, indent=2)}")
            elif args.meta_action == "set":
                guarded = bool(getattr(args, "expect_article_url", None))
                raw = client.get_metadata_raw(etype, eid, exact_numbers=True) if guarded else client.get_metadata_raw(etype, eid)
                if guarded:
                    try:
                        existing = _editable_metadata(raw)
                    except ValueError as exc:
                        return res.fail(tr("既存メタデータを読み取れないため更新を中止しました: {0}",
                                           "Update aborted because existing metadata could not be read: {0}").format(exc))
                    if edit is not None:
                        key = edit["key"]
                        current = _metadata_value_token(existing[key]) if key in existing else None
                        if current != edit.get("previous_token"):
                            return res.fail(tr("編集中にメタデータが変わりました。一覧を更新してやり直してください", "Metadata changed while you were editing. Refresh the list and try again."))
                    if any(isinstance(existing.get(key), (dict, list)) for key in pairs):
                        return res.fail(tr("オブジェクトや配列の値は文字列で上書きできません", "Cannot overwrite an object or array with a string."))
                else:
                    existing = client.get_metadata(etype, eid)
                if raw and not existing and not getattr(args, "expect_article_url", None):
                    entry["unreadable_existing"] = True
                    res.warn(tr("  {0}: ⚠ 既存メタデータの読み取りに失敗しました（上書きされます）",
                                "  {0}: ⚠ Could not read existing metadata. It will be overwritten.").format(label))
                existing.update(pairs)
                entry["metadata"] = existing
                if dry_run:
                    entry["result"] = "would_update"
                    res.say(tr("  {0}: メタデータを更新予定", "  {0}: Would update metadata").format(label))
                    res.say(f"    {json.dumps(existing, ensure_ascii=False, indent=2)}")
                    continue
                client.update_metadata(etype, eid, existing)
                entry["result"] = "updated"
                res.say(tr("  {0}: メタデータを更新しました", "  {0}: Updated metadata").format(label))
    return res


def cmd_metadata(args):
    return _print_command_result(run_metadata, args)


@returns_partial_result
def run_whoami(args, echo=None) -> CommandResult:
    """現在の API キーに紐づくユーザー情報を返す（API キー自体は含めない）。"""
    config_path = Path(args.config)
    config = load_config(config_path)
    res = CommandResult(data={"profiles": []}, echo=echo)

    # プロファイルごとに表示
    profiles_to_show = list(config.profiles.values()) if config.profiles else []
    if not profiles_to_show:
        # プロファイル未定義の場合はデフォルト接続情報で表示
        profiles_to_show = [None]

    for profile in profiles_to_show:
        name = redact_url_credentials(profile.name, loose=True) if profile else None
        if profile:
            res.say(f"[profile: {name}]")
            try:
                url, api_key, verify_ssl = profile_connection(profile)
            except ValueError as exc:
                reason = error_text(exc)  # 例外文に含まれる URL の認証情報を伏せる
                res.data["profiles"].append({"profile": name, "url": public_url(profile.url) if profile.url else None,
                                             "error": reason})
                res.say(tr("  エラー: {0}", "  Error: {0}").format(reason))
                res.say()
                continue
        else:
            url, api_key, verify_ssl = config.url, config.api_key, config.verify_ssl
            res.say("[default]")
        info = {"profile": name, "url": public_url(url) if url else None, "error": None}
        res.data["profiles"].append(info)

        client = ELabFTWClient(url, api_key, verify_ssl)
        try:
            user = client._req("GET", "/api/v2/users/me").json()
        except Exception as e:
            # 例外メッセージに API キーが含まれることがある（不正な文字を含むキーのヘッダーエラーなど）
            info["error"] = tr("API接続失敗 ({0})", "API connection failed ({0})").format(error_text(e, api_key))
            res.say(tr("  エラー: {0}", "  Error: {0}").format(info['error']))
            res.say()
            continue

        # 現在のAPIキーが紐づくチーム（アクティブチーム）
        active_team_id = user.get("team")
        teams = user.get("teams", [])
        active_team_name = None
        if active_team_id and teams:
            for t in teams:
                if t.get("id") == active_team_id:
                    active_team_name = t.get("name")
                    break
        info.update(firstname=user.get("firstname", ""), lastname=user.get("lastname", ""),
                    email=user.get("email"), userid=user.get("userid"),
                    team={"id": active_team_id, "name": active_team_name} if active_team_id else None,
                    teams=[{"id": t.get("id"), "name": t.get("name")} for t in teams])

        res.say(tr("  ユーザー: {0} {1}", "  User: {0} {1}").format(user.get('firstname', ''), user.get('lastname', '')))
        res.say(tr("  メール: {0}", "  Email: {0}").format(user.get('email', tr("不明", "Unknown"))))
        res.say(tr("  ユーザーID: {0}", "  User ID: {0}").format(user.get('userid', tr("不明", "Unknown"))))
        if active_team_name:
            res.say(tr("  現在のチーム: {0} (id={1})", "  Current team: {0} (id={1})").format(active_team_name, active_team_id))
        elif active_team_id:
            res.say(tr("  現在のチーム: id={0}", "  Current team: id={0}").format(active_team_id))

        # 所属チーム一覧
        if teams:
            other_teams = [t.get("name", "?") for t in teams if t.get("id") != active_team_id]
            if other_teams:
                res.say(tr("  その他の所属チーム: {0}", "  Other teams: {0}").format(', '.join(other_teams)))
        res.say()
    return res


def cmd_whoami(args):
    """現在の API キーに紐づくユーザー情報を表示する。"""
    return run_whoami(args, echo=cli_echo).exit_code


@returns_partial_result
def run_new(args, echo=None) -> CommandResult:
    """テンプレートから新規 Markdown ファイルを生成する（--list はテンプレート一覧）。"""
    config_path = Path(args.config)
    project_root = config_path.parent or Path(".")
    config = load_config(config_path)
    if getattr(args, "list_targets", False):
        if not getattr(args, "json", False):
            raise ValueError(tr("--list-targets には --json を指定してください", "--list-targets requires --json."))
        targets = []
        for target in config.targets:
            profile = profile_for_target(config, target)
            targets.append({"target": target.title or target.docs_dir, "docs_dir": target.docs_dir,
                            "selector": _target_selector(config, target), "pattern": target.pattern,
                            "profile": profile.name if profile else "default", "entity": target.entity})
        return CommandResult(data={"targets": targets})
    if getattr(args, "json", False) and args.target and sum(_matches_target(t, args.target) for t in config.targets) != 1:
        raise ValueError(tr("文書の作成先を一意に指定してください", "Select a single target for the new document."))
    client = _direct_client(config, args.target)
    dry_run = getattr(args, "dry_run", False)
    res = CommandResult(echo=echo)

    if args.list_templates:
        templates = client._req("GET", "/api/v2/experiments_templates").json()
        res.data["templates"] = [{"id": t.get("id"), "title": t.get("title")} for t in templates]
        if not templates:
            res.say(tr("  テンプレートがありません", "  No templates found"))
            return res
        for t in templates:
            res.say("  #{0}: {1}".format(t.get('id', '?'), t.get('title', tr("無題", "Untitled"))))
        return res

    if not args.template_id:
        return res.fail(tr("エラー: --template-id を指定してください（一覧は esync new --list で確認）", "Error: Specify --template-id. Run esync new --list to see available templates."))

    template = client._req("GET", f"/api/v2/experiments_templates/{args.template_id}").json()
    title = args.title or template.get("title", "untitled")
    body_html = template.get("body", "") or ""
    body_md = html_to_md(body_html, **_MD_OPTS).strip() if body_html else ""

    filename = "".join(c if c.isalnum() or c in "-_ " else "_" for c in title).replace(" ", "_") + ".md"
    if args.output:
        outpath = Path(args.output)
    else:
        # --target で指定されたターゲット、なければ最初のターゲットの docs_dir
        target = None
        if args.target:
            target = next((t for t in config.targets if _matches_target(t, args.target)), None)
        if not target and config.targets:
            target = config.targets[0]
        if target:
            outpath = project_root / target.docs_dir / filename
        else:
            outpath = project_root / filename
    if getattr(args, "json", False) and args.target:
        selected = next(t for t in config.targets if _matches_target(t, args.target))
        syncer = _make_syncer(client, selected, project_root)
        # VS Code は設定の docs_dir を解決した絶対パスを渡す。入力側のリンクや .. は safe_path で検査する。
        root = syncer.docs_dir.absolute()
        output = outpath.absolute()
        relative = output.relative_to(root if output.is_relative_to(root) else root.resolve())
        safe_path(root, relative.as_posix())
        if (not _matches_relative_glob(relative, selected.pattern) or syncer.is_displaced_path(syncer.docs_dir / relative)
                or outpath.name in syncer._load_excluded()):
            return res.fail(tr("{0} は {1} の同期対象外です。ファイル名・配置を {2} に合わせてください",
                               "{0} is outside the sync scope of {1}. Check that its filename and location match {2}.").format(relative, selected.docs_dir, selected.pattern))
    creating = not outpath.exists()
    if creating or args.force:
        destination = outpath.resolve()
        for owner in config.targets:
            docs_dir = (project_root / owner.docs_dir).resolve()
            if not destination.is_relative_to(docs_dir):
                continue
            relative = destination.relative_to(docs_dir)
            if not _matches_relative_glob(relative, owner.pattern):
                continue
            syncer = _make_syncer(None, owner, project_root)
            if any(p.name == destination.name and p.resolve() != destination for p in syncer.collect_files()):
                return res.fail(tr("同じターゲットに同名文書があります: {0}",
                                   "A document with the same name already exists in this target: {0}").format(destination.name))
            if not creating:
                continue
            # 旧共通マッピングは docs_dir 直下のファイルが現れた時点で有効になる。
            prospective = outpath.name if len(relative.parts) == 1 else None
            mapping = syncer._load_mapping(migrate=False, prospective_name=prospective)
            profile = profile_for_target(config, owner)
            base_url = (profile.url if profile else config.url).rstrip("/")
            if outpath.name in mapping or outpath.name in syncer._pending() or syncer._receipt_path(outpath.name, base_url=base_url).exists():
                return res.fail(tr("既存の記事との紐付けまたは作成記録があります: {0}",
                                   "This document already has an entry association or creation record: {0}").format(outpath.name))
    res.data.update(path=str(outpath), title=title, template_id=args.template_id,
                    template_title=template.get("title", ""), dry_run=dry_run, created=False)

    if outpath.exists() and not args.force:
        return res.fail(tr("エラー: {0} は既に存在します（--force で上書き）",
                           "Error: {0} already exists. Use --force to overwrite.").format(outpath))

    if dry_run:
        res.say(tr("  {0} を作成予定（テンプレート #{1}: {2}）", "  Would create {0} (template #{1}: {2})").format(outpath, args.template_id, template.get('title', '')))
        return res
    outpath.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(outpath, f"# {title}\n\n{body_md}\n", exclusive=not args.force)
    res.data["created"] = True
    res.say(tr("  ✅ {0} を作成しました（テンプレート #{1}: {2}）", "  ✅ Created {0} (template #{1}: {2})").format(outpath, args.template_id, template.get('title', '')))
    return res


def cmd_new(args):
    """テンプレートから新規 Markdown ファイルを生成する。"""
    return _print_command_result(run_new, args)


@returns_partial_result
def run_list(args, echo=None) -> CommandResult:
    """リモートのリソース/実験ノート一覧を返す。"""
    config_path = Path(args.config)
    config = load_config(config_path)
    client = _direct_client(config, args.target)
    entity_type = _normalize_entity(args.entity_type or "items")
    limit = args.limit or 20
    if entity_type == "items":
        entities = client._req("GET", "/api/v2/items", params={"limit": limit}).json()
    else:
        entities = client._req("GET", "/api/v2/experiments", params={"limit": limit}).json()
    label = tr("実験ノート", "Experiments") if entity_type == "experiments" else tr("リソース", "Resources")
    res = CommandResult(data={"entity": entity_type, "results": [
        {"id": e.get("id"), "title": e.get("title"), "status": e.get("status_title") or None} for e in entities]},
        echo=echo)
    if not entities:
        res.say(tr("  {0}がありません", "  No entries found ({0})").format(label))
        return res
    for e in entities:
        title = e.get("title", tr("無題", "Untitled"))
        eid = e.get("id", "?")
        status = e.get("status_title", "")
        suffix = f" [{status}]" if status else ""
        res.say(f"  #{eid}: {title}{suffix}")
    res.say(tr("\n  {0} {1} 件表示（--limit で件数変更可）",
               "\n  {0} shown: {1} (use --limit to change the count)").format(label, len(entities)))
    return res


def cmd_list(args):
    """リモートのリソース/実験ノート一覧を表示する。"""
    return run_list(args, echo=cli_echo).exit_code


@returns_partial_result
def run_search(args, echo=None) -> CommandResult:
    """ブラウザの検索と同じ条件でリソース/実験ノートを検索する。"""
    from . import search as _search
    config_path = Path(args.config)
    project_root = config_path.parent or Path(".")
    config = load_config(config_path)
    client = _direct_client(config, args.target)
    entity = _normalize_entity(args.entity_type or "all")
    query = _search.SearchQuery(
        keyword=" ".join(args.keyword or []),
        entities=_search.ENTITY_TYPES if entity == "all" else (entity,),
        author=args.author,
        since=_search.parse_date(args.since, "--since"),
        until=_search.parse_date(args.until, "--until"),
        updated_since=_search.parse_date(args.updated_since, "--updated-since"),
        updated_until=_search.parse_date(args.updated_until, "--updated-until"),
        tags=list(args.tag or []),
        category=args.category,
        status=args.status,
        scope=args.scope,
        order=args.order,
        sort=args.sort,
        limit=args.limit,
        offset=args.offset,
    )
    found = _search.search(client, query)
    locals_ = _search.local_paths(config, project_root, client.base_url)
    records = []
    for entity_type, data in found["results"]:
        record = _search.to_record(entity_type, data, client.base_url, locals_.get((entity_type, data.get("id"))),
                                   args.target)
        if args.body:
            # 一覧 API は本文を返さないことがあるため、記事ごとに取得する
            record["body"] = _search.body_markdown(client.get_entity(entity_type, data["id"]))
        records.append(record)
    data = {"results": records, "count": len(records), "has_more": found["has_more"],
            "next_offset": found["next_offset"], "truncated": found["truncated"]}
    if getattr(args, "json", False):
        message = json.dumps(data, ensure_ascii=False, indent=2)
    else:
        message = _search.format_text(records, found["has_more"], found["next_offset"], found["truncated"],
                                      args.target)
    res = CommandResult(data=data, echo=echo)
    res.say(message)
    return res


def cmd_search(args):
    """ブラウザの検索と同じ条件でリソース/実験ノートを検索する。"""
    return run_search(args, echo=cli_echo).exit_code


def _select_target(config, name):
    targets = [t for t in config.targets if _matches_target(t, name)]
    if len(targets) != 1:
        raise ValueError(tr("ターゲットを一意に選べません。--target を指定してください", "Cannot select a unique target. Specify --target."))
    return targets[0]


@project_command
@returns_partial_result
def run_link(args, echo=None) -> CommandResult:
    res = CommandResult(data={"dry_run": getattr(args, "dry_run", False)}, echo=echo)
    dry_run = getattr(args, "dry_run", False)
    config_path = Path(args.config).resolve()
    config = load_config(config_path)
    target = _select_target(config, args.target)
    if not args.file or (not getattr(args, "new", False) and (args.entity_id is None or args.entity_id <= 0)):
        raise ValueError(tr("正のIDと --file を指定してください", "Specify a positive ID and --file."))
    syncer = _make_syncer(_make_client_for_target(config, target), target, config_path.parent)
    syncer.link_syncers = _link_syncers(config, config_path.parent)
    path = safe_path(syncer.docs_dir, args.file)
    if syncer.is_displaced_path(path):
        raise ValueError(tr("本文の退避場所は指定できません", "Cannot use a displaced document location."))
    res.data.update(path=str(path), entity=target.entity, entity_id=args.entity_id, new=getattr(args, "new", False))
    filename = path.name
    if not path.is_file():
        raise ValueError(tr("ローカル文書が見つかりません: {0}", "Local document not found: {0}").format(path))
    mapping = syncer._load_mapping(migrate=False)
    if (filename in mapping and mapping[filename] != args.entity_id) or any(eid == args.entity_id and name != filename for name, eid in mapping.items()):
        raise ValueError(tr("既存の紐付けと衝突しています。rmで解除してからlinkしてください", "Conflicting entry association. Run esync rm to untrack the document before linking it."))
    if getattr(args, "new", False):
        if args.entity_id is not None or filename in mapping:
            raise ValueError(tr("--new はID未指定かつ未追跡の文書にのみ使用できます", "Use --new only with an untracked document and no ID."))
        res.say(tr("  {0}: リモートに対応記事がないことを確認済みとして、新規作成を再開します",
                   "  {0}: Resuming creation on the assumption that no matching remote entry exists.").format(filename))
        if not dry_run:
            with local_transaction(config_path.parent, [syncer.hash_dir], "link --new:新規追跡"):
                write_json(syncer.hash_dir / "excluded.json", sorted(syncer._load_excluded() - {filename}))
                pending = syncer._pending()
                pending.pop(filename, None)
                syncer._save_pending(pending)
                syncer._receipt_path(filename).unlink(missing_ok=True)
        return res
    data = syncer._get_entity(args.entity_id)
    uploads = syncer.client.list_uploads(target.entity, args.entity_id)
    res.say("  {0} → #{1} {2}".format(path, args.entity_id, tr("紐付け予定", "would link") if dry_run else tr("追跡再開", "tracking resumed")))
    if dry_run:
        return res
    mapping[filename] = args.entity_id
    normalized = _normalize_remote_image_urls(_remote_markdown(data, target), target.entity, args.entity_id,
                                              syncer.client, uploads=uploads)
    links = syncer.link_targets(mapping)
    links.add(target.entity, args.entity_id, path)
    normalized = _rewrite_elab_links_to_local(normalized, syncer.client.base_url, mapping, target.entity,
                                              source=path, links=links)
    with local_transaction(config_path.parent, [syncer.hash_dir], "link:追跡再開"):
        syncer._save_mapping(mapping)
        write_json(syncer.hash_dir / "excluded.json", sorted(syncer._load_excluded() - {filename}))
        # A link establishes the remote baseline, not a claim that local content was pushed.
        for suffix in syncer.SUFFIXES:
            (syncer.hash_dir / f"{filename}{suffix}").unlink(missing_ok=True)
        syncer._save_baseline(filename, normalized, data, uploads)
        # Keep unsent metadata visible on next push as well.
        pending = syncer._pending()
        pending.pop(filename, None)
        syncer._save_pending(pending)
    return res


def cmd_link(args):
    return run_link(args, echo=cli_echo).exit_code


@project_command
@returns_partial_result
def run_mv(args, echo=None) -> CommandResult:
    res = CommandResult(data={"dry_run": args.dry_run}, echo=echo)
    try:
        _expectations(args)
    except ValueError as e:
        return res.fail(tr("エラー: {0}", "Error: {0}").format(e), 2)
    config_path = Path(args.config).resolve()
    config = load_config(config_path)
    old_path, new_path = Path(args.old).absolute(), Path(args.new).absolute()
    matches = []
    for target in config.targets:
        if not _matches_target(target, args.target):
            continue
        syncer = _make_syncer(None, target, config_path.parent)
        try:
            old_rel = old_path.relative_to(syncer.docs_dir.absolute()).as_posix()
            new_rel = new_path.relative_to(syncer.docs_dir.absolute()).as_posix()
        except ValueError:
            continue
        safe_path(syncer.docs_dir, old_rel)
        safe_path(syncer.docs_dir, new_rel)
        if syncer.is_displaced_path(new_path) or syncer.is_displaced_path(old_path):
            raise ValueError(tr("本文の退避場所は指定できません", "Cannot use a displaced document location."))
        mapping = syncer._load_mapping(migrate=False)
        if old_path.name in mapping:
            matches.append((syncer, mapping))
    if len(matches) != 1:
        raise ValueError(tr("移動元を一意に選べません。同じターゲット内のパスを指定してください", "Cannot identify a unique source. Specify paths within the same target."))
    syncer, mapping = matches[0]
    if new_path.suffix != ".md" or not new_path.match(syncer.target.pattern):
        raise ValueError(tr("移動先が同期対象のMarkdownパターンと一致しません", "The destination does not match the configured Markdown pattern."))
    if old_path == new_path or (old_path.exists() and new_path.exists()):
        raise ValueError(tr("移動先が既に存在します", "The destination already exists."))
    if not old_path.is_file() and not new_path.is_file():
        raise ValueError(tr("移動元も移動先も存在しません", "Neither the source nor the destination exists."))
    if new_path.name != old_path.name and (new_path.name in mapping or new_path.name in syncer._load_excluded()):
        raise ValueError(tr("移動先に追跡・除外情報があります", "The destination already has tracking or exclusion records."))
    if syncer._pending():
        raise ValueError(tr("未完了の同期を解決してからmvしてください", "Resolve the incomplete sync before running esync mv."))
    problem = _article_mismatch(config, syncer.target, mapping[old_path.name], args)
    if problem:
        return res.fail(tr("エラー: {0} の{1}", "Error: {0}: {1}").format(old_path.name, problem), 2)
    res.say(tr("  {0} → {1}（リモートタイトルは次回pushで更新）",
               "  {0} → {1} (the remote title will be updated on the next push)").format(old_path, new_path))
    res.data.update(old=str(old_path), new=str(new_path), entity_id=mapping[old_path.name])
    if args.dry_run:
        return res
    with local_transaction(config_path.parent, syncer.backup_paths(), "mv:文書の移動"):
        if old_path.exists():
            new_path.parent.mkdir(parents=True, exist_ok=True)
            old_path.rename(new_path)
        if old_path.name != new_path.name:
            syncer.move_tracking(old_path.name, new_path.name, mapping)
    return res


def cmd_mv(args):
    return run_mv(args, echo=cli_echo).exit_code


def _backup_reason(reason):
    # Backup manifests can outlive the selected locale and the installed CLI.
    labels = {
        "link --new:新規追跡": "link --new: start tracking",
        "link:追跡再開": "link: resume tracking",
        "mv:文書の移動": "mv: move document",
        "rm:追跡解除": "rm: stop tracking",
        "pull:文書間リンクの更新": "pull: update document links",
        "旧紐付けの移行": "Migrate legacy associations",
        "自動リネームの紐付け変更": "Update associations after a rename",
        "強制push前のリモート本文": "Remote body before forced push",
    }
    return tr(reason, labels.get(reason, reason))


@returns_partial_result
def run_backup(args, echo=None) -> CommandResult:
    root = Path(args.config).resolve().parent
    res = CommandResult(data={"backups": []}, echo=echo)
    for path in sorted((root / BACKUPS).glob("*/manifest.json")):
        manifest = json.loads(path.read_text(encoding="utf-8"))
        res.data["backups"].append({"id": manifest["id"], "reason": manifest["reason"]})
        res.say(f"  {manifest['id']}  {_backup_reason(manifest['reason'])}")
    return res


def cmd_backup(args):
    return run_backup(args, echo=cli_echo).exit_code


@project_command
@returns_partial_result
def run_restore(args, echo=None) -> CommandResult:
    res = CommandResult(data={"backup_id": args.backup_id, "dry_run": args.dry_run}, echo=echo)
    res.data["paths"] = restore(Path(args.config).resolve().parent, args.backup_id, args.dry_run)
    return res


def cmd_restore(args):
    return run_restore(args, echo=cli_echo).exit_code


def _compile_regexes(expressions):
    regexes = []
    for expression in expressions or []:
        try:
            regexes.append(re.compile(expression))
        except re.error as exc:
            raise ValueError(tr("正規表現が不正です: {0}: {1}", "Invalid regular expression: {0}: {1}").format(expression, exc)) from exc
    return regexes


def _path_selector(kind, value):
    """Return a predicate for a file/directory/glob path or a file-name regex.

    Paths are relative to the current directory. A directory, or a glob that
    matches a directory, selects the documents under it recursively. A regex
    matches part of the file name (with extension) only.
    """
    if kind == "regex":
        return lambda path: bool(value.search(path.name))
    selector_path = Path(value).resolve()
    is_pattern = not selector_path.exists() and glob.has_magic(value)
    directories = []
    if selector_path.is_dir():
        directories = [selector_path]
    elif is_pattern:
        directories = [Path(p).resolve() for p in glob.glob(value) if Path(p).is_dir()]
    def matches(path):
        resolved = path.resolve()
        return (resolved == selector_path
                or any(resolved.is_relative_to(d) for d in directories)
                or (is_pattern and resolved.match(str(selector_path))))
    return matches


def _select_documents(targets_and_syncers, files, regexes):
    """Resolve push/diff selectors to {target index: set of file names}.

    Every selector must match at least one document that is not excluded
    with rm. A file path naming an excluded document is an error; directories,
    globs and regexes skip excluded documents.
    """
    selected = {}
    selectors = [("file", value) for value in files] + [("regex", value) for value in regexes]
    candidates = []
    for index, (target, syncer) in enumerate(targets_and_syncers):
        excluded = syncer._load_excluded()
        for path in sorted(syncer._document_files()):
            if path.is_file():
                candidates.append((index, path, path.name in excluded))
    for kind, value in selectors:
        label = value if kind == "file" else value.pattern
        matches = _path_selector(kind, value)
        hits = [(index, path, excluded) for index, path, excluded in candidates if matches(path)]
        if not hits:
            raise ValueError(tr("同期対象の文書が見つかりません: {0}", "No matching document to sync: {0}").format(label))
        if kind == "file" and Path(value).resolve().is_file():
            excluded_hits = [path for index, path, excluded in hits if excluded]
            if excluded_hits:
                raise ValueError(tr("rm で同期対象から除外された文書です: {0}（再開するには esync link で紐付けてください）",
                                    "This document was excluded by esync rm: {0}. Use esync link to resume tracking.").format(excluded_hits[0]))
        hits = [(index, path) for index, path, excluded in hits if not excluded]
        if not hits:
            raise ValueError(tr("同期対象の文書が見つかりません（rm で除外済み）: {0}",
                                "No matching document to sync (excluded by esync rm): {0}").format(label))
        for index, path in hits:
            selected.setdefault(index, set()).add(path.name)
    return selected


@project_command
@returns_partial_result
def run_rm(args, echo=None) -> CommandResult:
    """継続的に追跡解除する。文書は既定で保持し、--local 指定時に削除する。"""
    res = CommandResult(data={"dry_run": args.dry_run, "local": args.local, "documents": []}, echo=echo)
    def fail(message):
        return res.fail(tr("エラー: {0}", "Error: {0}").format(message))

    if args.id and not args.entity:
        return fail(tr("--id 指定時は --entity も指定してください", "--id requires --entity."))
    if args.entity and not args.id:
        return fail(tr("--entity は --id と一緒に指定してください", "Use --entity with --id."))
    try:
        regexes = _compile_regexes(getattr(args, "regex", None))
    except ValueError as exc:
        return fail(str(exc))
    if not args.files and not args.id and not regexes:
        return fail(tr("ファイル・ディレクトリ・パターン、--regex、または --id と --entity を指定してください", "Specify a file, directory, pattern, --regex, or --id with --entity."))

    config_path = Path(args.config).resolve()
    config = load_config(config_path)
    targets = [t for t in config.targets if _matches_target(t, args.target)]
    if not targets:
        return fail(tr("ターゲット '{0}' が見つかりません", "Target '{0}' not found.").format(args.target))
    states = []
    for target in targets:
        syncer = _make_syncer(None, target, config_path.parent)
        mapping = syncer._load_mapping(migrate=False)
        excluded = syncer._load_excluded()
        states.append((syncer, mapping, excluded, {}))

    selectors = [("file", value) for value in args.files]
    selectors += [("id", value) for value in (args.id or [])]
    selectors += [("regex", value) for value in regexes]
    for kind, value in selectors:
        path_matches = _path_selector(kind, value) if kind != "id" else None
        matches = []
        for index, (syncer, mapping, excluded, selected) in enumerate(states):
            if kind == "id" and syncer.entity != _normalize_entity(args.entity):
                continue
            for name in mapping.keys() | excluded:
                # 同期エンジンのキーはファイル名。状態ファイル由来の外部パスは扱わない。
                if Path(name).name != name or name in ("", ".", ".."):
                    continue
                paths = [p for p in syncer._document_files() if p.name == name]
                if not paths:
                    paths = [syncer.docs_dir / name]
                if path_matches:
                    matching_paths = [p for p in paths if path_matches(p)]
                else:
                    matching_paths = paths if mapping.get(name) == value else []
                if matching_paths:
                    if len(paths) > 1:
                        return fail(tr("同名ファイルが複数あり追跡情報を特定できません: {0}",
                                       "Cannot determine tracking information for duplicate filename: {0}").format(name))
                    matches.append((index, name, matching_paths[0]))
        if not matches:
            return fail(tr("追跡対象が見つかりません: {0}", "No tracked document found: {0}").format(value))
        if len({index for index, name, path in matches}) > 1:
            return fail(tr("対象が複数のターゲットに存在します: {0}（--target で絞り込んでください）",
                           "Multiple targets match {0}. Narrow the selection using --target.").format(value))
        for index, name, path in matches:
            states[index][3][name] = path

    for syncer, mapping, excluded, selected in states:
        if not selected:
            continue
        if args.local:
            for name in selected:
                path = selected[name]
                if path.is_symlink() or (path.exists() and not path.is_file()):
                    return fail(tr("通常ファイルではありません: {0}", "Not a regular file: {0}").format(path))

    for syncer, mapping, excluded, selected in states:
        if not selected:
            continue
        if any(name in mapping for name in selected):
            res.say(tr("  注意: 解除する文書への相対リンクは、今後の push でリモート URL に変換されなくなります。参照元のリンクを eLabFTW の文書 URL に変更してください。", "  Note: Relative links to untracked documents will no longer be converted to remote URLs on push. Replace them with the corresponding eLabFTW entry URLs."))
        needs_change = any(name in mapping or name not in excluded or (args.local and path.exists()) for name, path in selected.items())
        documents = [{"path": str(path), "entity_id": mapping.get(name), "entity": syncer.entity,
                      "tracking": "would_untrack" if args.dry_run else "unconfirmed"}
                     for name, path in sorted(selected.items())]
        res.data["documents"].extend(documents)
        if not args.dry_run and needs_change:
            with local_transaction(config_path.parent, syncer.backup_paths(), "rm:追跡解除"):
                syncer.untrack(set(selected), mapping)
                for doc in documents:
                    doc["tracking"] = "untracked"
                if args.local:
                    for doc in documents:
                        Path(doc["path"]).unlink(missing_ok=True)
                        doc["file_absent"] = True
        elif not args.dry_run:
            for doc in documents:
                doc["tracking"] = "untracked"
                if args.local:
                    doc["file_absent"] = True
        for name in sorted(selected):
            action = tr("追跡解除予定", "Would stop tracking") if args.dry_run else tr("追跡解除しました", "Stopped tracking")
            res.say(f"  {action}: {selected[name]}")
            if args.local:
                path = selected[name]
                action = tr("ファイル削除予定", "Would delete local file") if args.dry_run else tr("ファイル削除済み", "Local file deleted")
                res.say(f"  {action}: {path}")
    return res


def cmd_rm(args):
    return run_rm(args, echo=cli_echo).exit_code


@returns_partial_result
def run_verify(args, echo=None) -> CommandResult:
    """ローカルとリモートの整合性をチェックする。"""
    config_path = Path(args.config)
    project_root = config_path.parent or Path(".")
    config = load_config(config_path)
    res = CommandResult(data={"documents": [], "unsynced_targets": [], "issues": 0}, echo=echo)
    issues = 0

    def record(target, file, eid, problem=None):
        res.data["documents"].append({"target": target.title or target.docs_dir, "file": file,
                                      "entity": target.entity, "entity_id": eid, "ok": problem is None,
                                      "problem": problem})

    for target in config.targets:
        if not _matches_target(target, args.target):
            continue
        client = _make_client_for_target(config, target)
        syncer = _make_syncer(client, target, project_root)

        if target.mode == "each":
            # 参照系のため旧紐付けを移行しない（MCP からも呼ばれる）
            mapping = syncer._load_mapping(migrate=False) or {}
            if not mapping:
                res.data["unsynced_targets"].append(target.title or target.docs_dir)
                res.say(tr("  [{0}] マッピングなし（未同期）", "  [{0}] No tracked documents (not yet synced)").format(target.docs_dir))
                continue
            for filename, eid in mapping.items():
                filepath = project_root / target.docs_dir / filename
                if not filepath.exists():
                    record(target, filename, eid, tr("ローカルファイルが見つかりません", "Local file not found"))
                    res.say(tr("  ⚠ {0}: ローカルファイルが見つかりません（リモート #{1}）",
                               "  ⚠ {0}: Local file not found (remote #{1})").format(filename, eid))
                    issues += 1
                else:
                    try:
                        client.get_entity(target.entity, eid)
                    except Exception:
                        record(target, filename, eid, tr("リモートにアクセスできません", "Cannot access remote entry"))
                        res.say(tr("  ⚠ {0}: リモート #{1} にアクセスできません", "  ⚠ {0}: Cannot access remote entry #{1}").format(filename, eid))
                        issues += 1
                    else:
                        record(target, filename, eid)
                        res.say(f"  ✓ {filename} ↔ #{eid}")
        else:
            eid = syncer.read_item_id()
            if not eid:
                res.data["unsynced_targets"].append(target.title or target.docs_dir)
                res.say(tr("  [{0}] 未同期", "  [{0}] Not yet synced").format(target.title))
                continue
            try:
                client.get_entity(target.entity, eid)
                record(target, None, eid)
                res.say(f"  ✓ [{target.title}] ↔ #{eid}")
            except Exception:
                record(target, None, eid, tr("リモートにアクセスできません", "Cannot access remote entry"))
                res.say(tr("  ⚠ [{0}]: リモート #{1} にアクセスできません", "  ⚠ [{0}]: Cannot access remote entry #{1}").format(target.title, eid))
                issues += 1

    res.data["issues"] = issues
    if issues:
        res.say(tr("\n  {0} 件の問題が見つかりました", "\n  Issues found: {0}").format(issues))
    else:
        res.say(tr("\n  ✅ 接続チェックに問題はありません（内容の一致は esync status で確認）",
                   "\n  ✅ All connection checks passed. Use esync status to check for content changes."))
    return res


def cmd_verify(args):
    """ローカルとリモートの整合性をチェックする。"""
    return run_verify(args, echo=cli_echo).exit_code


@returns_partial_result
def run_profile_list(args, echo=None) -> CommandResult:
    """プロファイル一覧を返す。API キーは有無だけを返す。"""
    config_path = Path(args.config)
    res = CommandResult(data={"profiles": []}, echo=echo)
    if not config_path.exists():
        res.say(tr("  設定ファイルがありません", "  No configuration file found"))
        return res
    raw = yaml.safe_load(_read_yaml_text(config_path)) or {}
    profiles = raw.get("profiles", {})
    # elabftw セクションがあれば default として表示
    elab = raw.get("elabftw", {})
    if "default" not in profiles and elab.get("url"):
        profiles["default"] = elab
    if not profiles:
        res.say(tr("  プロファイルがありません", "  No profiles found"))
        return res
    for name, pdata in profiles.items():
        # URL の認証情報は表示しない。形が不正な URL は値ごと伏せる（どこまでが認証情報か判断できないため）。
        raw_url = pdata.get("url")
        url = public_url(raw_url) if raw_url and _valid_server_url(raw_url) else (tr("（不正な URL）", "(invalid URL)") if raw_url else "?")
        has_api_key = bool(pdata.get("api_key"))
        has_key = "✓" if has_api_key else "✗"
        try:
            env_name = _parse_api_key_env(pdata, name)
        except ValueError:
            has_api_key = False
            has_key = tr("api_key_env が環境変数の名前ではありません ✗", "Invalid environment variable name in api_key_env ✗")
        else:
            if env_name:
                has_api_key = bool(os.getenv(env_name, "").strip())
                has_key = tr("環境変数 {0} ", "Environment variable {0} ").format(env_name) + ("✓" if has_api_key else tr("✗（未設定）", "✗ (unset)"))
        res.data["profiles"].append({"name": name, "url": url if raw_url else None, "has_api_key": has_api_key,
                                     "verify_ssl": pdata.get("verify_ssl", True)})
        ssl = tr("SSL検証あり", "TLS verification enabled") if pdata.get("verify_ssl", True) else tr("SSL検証なし", "TLS verification disabled")
        res.say(tr("  {0}: {1} (API キー: {2}, {3})", "  {0}: {1} (API key: {2}, {3})").format(name, url, has_key, ssl))
    return res


def cmd_profile(args):
    """プロファイルの管理（add / list / remove）。"""
    config_path = Path(args.config)

    if args.profile_action == "list":
        return run_profile_list(args, echo=cli_echo).exit_code

    elif args.profile_action == "add":
        name = args.profile_name
        url = args.url
        if not _valid_server_url(url):
            # 不正な URL を保存すると、設定を検証するコマンド（push・pull など）が失敗する。値は表示しない。
            print(tr("エラー: --url が不正です。https://elab.example.com のように、http:// または https:// から始まる URL を指定してください", "Error: Invalid --url. Enter an http:// or https:// URL, such as https://elab.example.com."),
                  file=sys.stderr)
            sys.exit(2)
        api_key = args.api_key or ""
        raw_key_env = getattr(args, "api_key_env", None)
        if raw_key_env is not None and not raw_key_env.strip():
            print(tr("エラー: --api-key-env が空です。環境変数の名前を指定してください", "Error: --api-key-env is empty. Specify an environment variable name."), file=sys.stderr)
            sys.exit(2)
        api_key_env = (raw_key_env or "").strip()
        if api_key_env and api_key:
            print(tr("エラー: --api-key と --api-key-env は同時に指定できません", "Error: Use either --api-key or --api-key-env."), file=sys.stderr)
            sys.exit(2)
        if api_key_env and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", api_key_env):
            print(tr("エラー: --api-key-env には環境変数の名前を指定してください（キーの値は指定しないでください）", "Error: --api-key-env expects an environment variable name. Do not enter the API key itself."), file=sys.stderr)
            sys.exit(2)
        verify_ssl = not args.no_verify

        raw = {}
        if config_path.exists():
            raw = yaml.safe_load(_read_yaml_text(config_path)) or {}

        profiles = raw.setdefault("profiles", {})
        if name in profiles:
            ans = input(tr("  プロファイル '{0}' は既に存在します。上書きしますか？ [y/N]: ",
                           "  Profile '{0}' already exists. Overwrite it? [y/N]: ").format(name)).strip().lower()
            if ans != "y":
                print(tr("  中止しました", "  Cancelled"))
                return

        if api_key_env:
            profiles[name] = {"url": url, "api_key_env": api_key_env, "verify_ssl": verify_ssl}
        else:
            profiles[name] = {"url": url, "api_key": api_key, "verify_ssl": verify_ssl}

        content = yaml.dump(raw, default_flow_style=False, allow_unicode=True)
        atomic_write(config_path, content)
        print(tr("  ✅ プロファイル '{0}' を追加しました", "  ✅ Added profile '{0}'").format(name))
        if api_key_env:
            print(tr("     環境変数 {0} に API キーを設定してください",
                     "     Set the API key in the {0} environment variable.").format(api_key_env))
        elif not api_key:
            print(tr("     API キーを設定してください: .elab-sync.yaml の profiles.{0}.api_key",
                     "     Set profiles.{0}.api_key in .elab-sync.yaml.").format(name))

    elif args.profile_action == "remove":
        name = args.profile_name
        if not config_path.exists():
            print(tr("  設定ファイルがありません", "  No configuration file found"))
            return
        raw = yaml.safe_load(_read_yaml_text(config_path)) or {}
        profiles = raw.get("profiles", {})
        if name not in profiles:
            print(tr("  プロファイル '{0}' が見つかりません", "  Profile '{0}' not found.").format(name))
            return
        # 使用中チェック
        using_targets = [t.get("docs_dir", "?") for t in raw.get("targets", []) if t.get("profile") == name]
        if using_targets:
            print(tr("  ⚠ プロファイル '{0}' は以下のターゲットで使用中です:", "  ⚠ Profile '{0}' is used by these targets:").format(name))
            for d in using_targets:
                print(f"    - {d}")
            ans = input(tr("  削除しますか？ [y/N]: ", "  Delete it? [y/N]: ")).strip().lower()
            if ans != "y":
                print(tr("  中止しました", "  Cancelled"))
                return
        del profiles[name]
        content = yaml.dump(raw, default_flow_style=False, allow_unicode=True)
        atomic_write(config_path, content)
        print(tr("  ✅ プロファイル '{0}' を削除しました", "  ✅ Removed profile '{0}'").format(name))


@returns_partial_result
def run_entity_status(args, echo=None, confirm=None) -> CommandResult:
    """エンティティのステータスを表示または変更する。

    confirm(prompt) -> bool は、--id なしで複数件を変更するときの確認。None なら確認できないため
    何も変更せずエラーにする（MCP など対話できない呼び出し元向け）。dry-run では確認しない。
    """
    config_path = Path(args.config)
    project_root = config_path.parent or Path(".")
    config = load_config(config_path)
    dry_run = getattr(args, "dry_run", False)
    res = CommandResult(data={"action": args.status_action, "dry_run": dry_run, "entities": [],
                              "unsynced_targets": []}, echo=echo)

    # (client, ターゲット名, eid, etype): 各ターゲットの接続プロファイルで送信し、表示で接続先を区別する
    all_ids = []
    for target in config.targets:
        if not _matches_target(target, args.target):
            continue
        client = _make_client_for_target(config, target)
        syncer = _make_syncer(client, target, project_root)
        target_id = getattr(args, "id", None)
        ids = _get_entity_ids(client, syncer, target, target_id, migrate=not dry_run)
        if not ids:
            res.data["unsynced_targets"].append(target.title or target.docs_dir)
            res.say(tr("  [{0}] 同期済みエンティティなし", "  [{0}] No synced entries").format(target.title or target.docs_dir))
            continue
        label = target.title or target.docs_dir
        all_ids.extend((client, label, eid, etype) for eid, etype in ids)

    def entry(client, label, eid, etype, **kw):
        item = {"target": label, "server": public_url(client.base_url), "entity": etype, "entity_id": eid, **kw}
        res.data["entities"].append(item)
        return item

    if not all_ids:
        return res

    if args.status_action == "show":
        for client, label, eid, etype in all_ids:
            entity = client.get_entity(etype, eid)
            status = entity.get("status")
            name = entity.get("status_title") or (status.get("title") if isinstance(status, dict) else None)
            entry(client, label, eid, etype, status=name or "不明")
            display_name = name or tr("不明", "Unknown")
            res.say(f"  [{label}] {_entity_label(etype)} #{eid}: {display_name}")
    elif args.status_action == "set":
        try:
            status_id = int(args.status_id)
        except ValueError:
            raise ValueError(tr("ステータス ID は数値で指定してください: {0}", "Status ID must be a number: {0}").format(args.status_id)) from None
        res.data["status_id"] = status_id
        if dry_run:
            for client, label, eid, etype in all_ids:
                entity = client.get_entity(etype, eid)
                current = entity.get("status")
                current = current.get("id") if isinstance(current, dict) else current
                title = entity.get("status_title")
                name = title or tr("不明", "Unknown")
                head = f"  [{label}] {_entity_label(etype)} #{eid}"
                if current is not None and str(current) == str(status_id):
                    entry(client, label, eid, etype, current=title or "不明", result="already")
                    res.say(tr("{0}: すでにステータス #{1}（{2}）です", "{0}: Status is already #{1} ({2})").format(head, status_id, name))
                else:
                    entry(client, label, eid, etype, current=title or "不明", result="would_change")
                    res.say(tr("{0}: ステータスを {1} から #{2} に変更予定（{3}）",
                               "{0}: Would change status from {1} to #{2} ({3})").format(head, name, status_id, public_url(client.base_url)))
            return res
        if len(all_ids) > 1 and not getattr(args, "id", None):
            res.say(tr("  対象: {0} 件のエンティティ", "  Entries to update: {0}").format(len(all_ids)))
            for client, label, eid, etype in all_ids:
                res.say(tr("    - [{0}] {1} #{2}（{3}）", "    - [{0}] {1} #{2} ({3})").format(label, _entity_label(etype), eid, public_url(client.base_url)))
            if confirm is None:
                raise ValueError(tr("複数件のステータス変更には確認が必要です。--id で 1 件に絞ってください", "Changing multiple statuses requires confirmation. Use --id to select one entry."))
            if not confirm(tr("  全て変更しますか？ [y/N]: ", "  Update all entries? [y/N]: ")):
                res.data["cancelled"] = True
                res.say(tr("  中断しました", "  Cancelled"))
                return res
        for client, label, eid, etype in all_ids:
            # 送信前に記録し、途中で失敗したとき partial_result に result のない件（完了未確認）として残す
            item = entry(client, label, eid, etype)
            client.patch_entity(etype, eid, status=status_id)
            item["result"] = "changed"
            res.say(tr("  [{0}] {1} #{2}: ステータスを変更しました", "  [{0}] {1} #{2}: Status updated").format(label, _entity_label(etype), eid))
    return res


def cmd_entity_status(args):
    """エンティティのステータスを表示または変更する。"""
    return run_entity_status(args, echo=cli_echo,
                             confirm=lambda prompt: input(prompt).strip().lower() == "y").exit_code


@returns_partial_result
def run_category(args, echo=None) -> CommandResult:
    config_path = Path(args.config)
    config = load_config(config_path)
    client = _direct_client(config, args.target)
    dry_run = getattr(args, "dry_run", False)

    direct_id = getattr(args, "id", None)
    direct_entity = getattr(args, "entity", None)

    action = args.cat_action
    res = CommandResult(data={"action": action, "server": public_url(client.base_url)}, echo=echo)

    if action == "list":
        entity_type = _normalize_entity(direct_entity) if direct_entity else "items"
        cats = client.list_categories(entity_type)
        res.data.update(entity=entity_type, categories=[{"id": c["id"], "title": c.get("title")} for c in cats])
        for c in cats:
            res.say(f"  #{c['id']}  {c.get('title', '?')}")
        res.say(tr("  ※ API キーの現在のチームのカテゴリを表示します。一覧にないカテゴリは、文書のカテゴリを「category show」で確認できます", "  Categories are listed for the API key's current team. Run esync category show to check an entry's category if it is missing from the list."))
        return res

    entity_type = _normalize_entity(direct_entity)
    res.data.update(entity=entity_type, entity_id=direct_id)
    if action == "show":
        _category_show(res, client, entity_type, direct_id)
    elif action == "set":
        res.data["dry_run"] = dry_run
        _category_set(res, client, entity_type, direct_id, args.category_value, dry_run)
    return res


def cmd_category(args):
    return run_category(args, echo=cli_echo).exit_code


def _category_show(res, client, entity_type, entity_id):
    entity = client.get_entity(entity_type, entity_id)
    cat_id = entity.get("category")
    cat_title = entity.get("category_title")
    res.data["category"] = {"id": cat_id, "title": cat_title} if cat_id else None
    label = f"{_entity_label(entity_type)} #{entity_id}"
    if cat_title:
        res.say(f"  {label}: {cat_title} (#{cat_id})")
    elif cat_id:
        res.say(f"  {label}: #{cat_id}")
    else:
        res.say(tr("  {0}: (カテゴリ未設定)", "  {0}: (no category)").format(label))


def _category_set(res, client, entity_type, entity_id, category_value, dry_run=False):
    """result は set / already / would_set。"""
    label = f"{_entity_label(entity_type)} #{entity_id}"
    entity = client.get_entity(entity_type, entity_id)
    cat_id = client.resolve_category_id(entity_type, category_value, current=entity)
    res.data["category_id"] = cat_id
    if entity.get("category") is not None and int(entity["category"]) == cat_id:
        res.data["result"] = "already"
        res.say(tr("  {0}: すでにカテゴリ #{1} が設定されています", "  {0}: Category #{1} is already set").format(label, cat_id))
        return
    if dry_run:
        res.data["result"] = "would_set"
        res.say(tr("  {0}: カテゴリを設定予定 (#{1})", "  {0}: Would set category #{1}").format(label, cat_id))
        return
    client.patch_entity(entity_type, entity_id, category=cat_id)
    res.data["result"] = "set"
    res.say(tr("  {0}: カテゴリを設定しました (#{1})", "  {0}: Set category #{1}").format(label, cat_id))


def _installed_version():
    from importlib.metadata import version as _pkg_version
    try:
        return _pkg_version("elab-doc-sync")
    except Exception:
        return "unknown"


def _common_parsers():
    # Keep options supplied before the subcommand intact (e.g. esync -t X push).
    common = argparse.ArgumentParser(add_help=False)
    sub_common = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    for options in (common, sub_common):
        options.add_argument("--config", "-c",
                             help=tr("設定ファイルのパス（デフォルト: .elab-sync.yaml）",
                                     "Path to the configuration file (default: .elab-sync.yaml)"))
        options.add_argument("--target", "-t", help=tr(
            "対象ターゲット（title または docs_dir。省略時は全ターゲット。category・list・search・new と "
            "tag・relate の --id 指定時は接続先の選択に使い、省略時は既定の接続先）",
            "Select a target by title or docs_dir. Defaults to all targets. For category, list, search, new "
            "and tag/relate with --id, selects a connection (default: the default connection)."))
        options.add_argument("--force", "-f", action="store_true",
                             help=tr("変更がなくても強制同期 / pull 時は既存ファイルを上書き",
                                     "Force synchronization even when unchanged. On pull, overwrite local files."))
        options.add_argument("--dry-run", "-n", action="store_true",
                             help=tr("実行せずに同期内容を確認", "Preview changes without applying them"))
        options.add_argument("--prune-attachments", action="store_true", help=tr(
            "attachments_dir が存在する場合、attachments_pattern に一致し、同名のローカル添付も本文からの参照もない非画像添付を削除",
            "If attachments_dir exists, delete non-image attachments matching attachments_pattern that have "
            "neither a local file of the same name nor a reference in the body"))
    common.set_defaults(config=DEFAULT_CONFIG)
    common.add_argument("--lang", choices=("en", "ja", "auto"),
                        help=tr("表示言語（サブコマンドの前に指定。既定は ESYNC_LANG またはシステム言語）",
                                "Display language. Use before the subcommand. Defaults to ESYNC_LANG or the system locale."))
    return common, sub_common


def build_parser():
    common, sub_common = _common_parsers()
    parser = argparse.ArgumentParser(
        prog=Path(sys.argv[0]).stem if Path(sys.argv[0]).stem in ("esync", "elab-doc-sync") else "elab-doc-sync",
        description=tr("Markdown ドキュメントを eLabFTW に同期する CLI ツール", "Synchronize Markdown documents with eLabFTW"),
        epilog=tr(HELP_EPILOG, HELP_EPILOG_EN),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[common],
    )
    parser.add_argument("--version", "-V", action="version", version=f"%(prog)s {_installed_version()}")

    sub = parser.add_subparsers(dest="command")
    status_parser = sub.add_parser("status", help=tr("同期状態を確認", "Check synchronization status"), parents=[sub_common])
    status_parser.add_argument("--json", action="store_true",
        help=tr("文書の状態とローカルパスを JSON で出力", "Print document states and local paths as JSON"))
    push_parser = sub.add_parser("push",
        help=tr("ローカル → eLabFTW に同期（esync と同じ）",
                "Push local documents to eLabFTW (same as running esync)"), parents=[sub_common])
    push_parser.add_argument("files", nargs="*",
        help=tr("同期するファイル・ディレクトリ・glob（カレントディレクトリ基準、複数指定可。省略時は全文書）",
                "Files, directories or globs to push, relative to the current directory (default: all documents)"))
    push_parser.add_argument("--regex", action="append",
        help=tr("同期するファイル名に部分一致する正規表現（複数指定可）", "Match filenames to push by regular expression (repeatable)"))
    push_parser.add_argument("--expect-preview", metavar="TOKEN",
        help=tr("diff --json で確認した 1 文書だけを送信", "Push only the single document reviewed with diff --json"))
    push_parser.add_argument("--expect-id", type=int, metavar="ID",
        help=tr("指定した1文書の紐付けがこの記事 ID と異なる場合は、送信せず終了コード 2（--force と併用できる）",
                "Exit with code 2 without pushing if the selected document is not linked to this entry ID (also works with --force)"))
    push_parser.add_argument("--expect-server", metavar="URL",
        help=tr("--expect-id と併用。確認時の接続先（認証情報を除いた URL）と照合する",
                "With --expect-id, check the server URL against the reviewed URL without credentials"))
    push_parser.add_argument("--expect-entity", choices=["items", "experiments", "resources"],
                             help=tr("--expect-id と併用。確認時の記事の種別と照合する",
                                     "With --expect-id, check the entry type against the reviewed type"))
    sub.add_parser("init", help=tr("対話的に設定ファイルを作成", "Create a configuration file interactively"), parents=[sub_common])
    diff_parser = sub.add_parser("diff",
        help=tr("前回の同期からのローカルと eLabFTW の変更を表示",
                "Show local and eLabFTW changes since the last sync"), parents=[sub_common])
    diff_parser.add_argument("--json", action="store_true",
        help=tr("送信先、改名予定、差分を JSON で出力", "Print destinations, pending renames and differences as JSON"))
    diff_parser.add_argument("--bodies", action="store_true",
                             help=tr("--json と併用。比較した本文（前回の同期またはeLabFTW、ローカル、eLabFTW 側の変更前後）も出力",
                                     "With --json, include the bodies compared (last sync or eLabFTW, local, and before/after remote changes)"))
    diff_parser.add_argument("files", nargs="*",
        help=tr("表示するファイル・ディレクトリ・glob（push と同じ指定。省略時は全文書）",
                "Files, directories or globs to compare, as for push (default: all documents)"))
    diff_parser.add_argument("--regex", action="append",
        help=tr("表示するファイル名に部分一致する正規表現（複数指定可）", "Match filenames to compare by regular expression (repeatable)"))
    sub.add_parser("update", help=tr("ツールを最新版に更新", "Update the CLI to the latest version"))

    pull_parser = sub.add_parser("pull",
        help=tr("eLabFTW からエンティティを取得してローカルに保存",
                "Retrieve entries from eLabFTW and save them locally"), parents=[sub_common])
    pull_parser.add_argument("--id", type=int, action="append", default=None,
        help=tr("取得するエンティティ ID（複数指定可）", "Entry ID to retrieve (repeatable)"))
    pull_parser.add_argument("--entity", default=None, choices=["items", "experiments", "resources"],
                             help=tr("エンティティ種別（resources は items のエイリアス）", "Entry type (resources is an alias for items)"))
    pull_parser.add_argument("--dir", default=None,
        help=tr("保存先ディレクトリ（未指定時は自動振り分け）", "Destination directory (default: automatic routing)"))
    pull_parser.add_argument("--auto", action="store_true",
        help=tr("曖昧な振り分けもスコア最大で自動決定", "Select the highest-scoring target if routing is ambiguous"))
    pull_parser.add_argument("files", nargs="*",
                             help=tr("取り込む追跡中の文書・ディレクトリ・glob（push と同じ指定。省略時は全文書。--id・--dir とは併用不可）",
                                     "Tracked documents, directories or globs to pull, as for push (default: all documents). Cannot be used with --id or --dir."))
    pull_parser.add_argument("--regex", action="append",
        help=tr("取り込むファイル名に部分一致する正規表現（複数指定可）", "Match filenames to pull by regular expression (repeatable)"))
    pull_parser.add_argument("--json", action="store_true",
        help=tr("取り込んだ文書のパス・結果・競合の有無を JSON で出力", "Print paths, results and conflict indicators as JSON"))
    pull_parser.add_argument("--expect-article-url",
        help=tr("検索結果の URL と取得先を照合し、追跡済みなら既存ファイルのパスを返す",
                "Check the destination against the search result URL and return the local path if already tracked"))
    pull_parser.add_argument("--expect-path",
        help=tr("確認した Markdown の保存先と照合する", "Check the Markdown destination against the reviewed path"))
    pull_parser.add_argument("--incoming-only", action="store_true",
        help=tr("取得待ちの文書だけを取り込み、競合は個別の解決に残す", "Pull only incoming changes and leave conflicts for individual resolution"))
    pull_parser.add_argument("--expect-id", type=int, metavar="ID",
        help=tr("指定した1文書の紐付けがこの記事 ID と異なる場合は、取り込まず終了コード 2",
                "Exit with code 2 without pulling if the selected document is not linked to this entry ID"))
    pull_parser.add_argument("--expect-server", metavar="URL",
        help=tr("--expect-id と併用。確認時の接続先（認証情報を除いた URL）と照合する",
                "With --expect-id, check the server URL against the reviewed URL without credentials"))
    pull_parser.add_argument("--expect-entity", choices=["items", "experiments", "resources"],
                             help=tr("--expect-id と併用。確認時の記事の種別と照合する",
                                     "With --expect-id, check the entry type against the reviewed type"))

    log_parser = sub.add_parser("log", help=tr("同期ログを表示", "Show the sync log"), parents=[sub_common])
    log_parser.add_argument("--limit", "-l", type=int, default=20,
        help=tr("表示件数（デフォルト: 20）", "Maximum number of results (default: 20)"))

    clone_parser = sub.add_parser("clone",
        help=tr("eLabFTW からプロジェクトを構築", "Create a local project from eLabFTW entries"), parents=[sub_common])
    clone_parser.add_argument("--url", required=True, help=tr("eLabFTW の URL", "eLabFTW URL"))
    clone_parser.add_argument("--id", type=int, action="append", required=True,
        help=tr("取得するエンティティ ID（複数指定可）", "Entry ID to retrieve (repeatable)"))
    clone_parser.add_argument("--dir", default=None, help=tr("プロジェクトディレクトリ名", "Project directory name"))
    clone_parser.add_argument("--entity", default="items", choices=["items", "experiments", "resources"],
        help=tr("エンティティ種別", "Entry type"))
    clone_parser.add_argument("--no-verify", action="store_true",
        help=tr("SSL 検証を無効化", "Disable TLS certificate verification"))

    tag_parser = sub.add_parser("tag", help=tr("タグを管理", "Manage tags"), parents=[sub_common])
    tag_sub = tag_parser.add_subparsers(dest="tag_action")
    tag_list_p = tag_sub.add_parser("list", help=tr("タグ一覧を表示", "List tags"))
    tag_list_p.add_argument("--id", type=int, default=None, help=tr("エンティティ ID", "Entry ID"))
    tag_list_p.add_argument("--entity", default=None, choices=["items", "experiments", "resources"], help="items / experiments / resources")
    tag_add_p = tag_sub.add_parser("add", help=tr("タグを追加", "Add a tag"))
    tag_add_p.add_argument("tag_name", help=tr("追加するタグ名", "Tag name to add"))
    tag_add_p.add_argument("--id", type=int, default=None, help=tr("エンティティ ID", "Entry ID"))
    tag_add_p.add_argument("--entity", default=None, choices=["items", "experiments", "resources"], help="items / experiments / resources")
    tag_rm_p = tag_sub.add_parser("remove", help=tr("タグを外す", "Remove a tag"))
    tag_rm_p.add_argument("tag_name", help=tr("外すタグ名", "Tag name to remove"))
    tag_rm_p.add_argument("--id", type=int, default=None, help=tr("エンティティ ID", "Entry ID"))
    tag_rm_p.add_argument("--entity", default=None, choices=["items", "experiments", "resources"], help="items / experiments / resources")

    relate_parser = sub.add_parser("relate",
        help=tr("実験ノート・リソース間のリンクを管理", "Manage links between experiments and resources"), parents=[sub_common])
    relate_sub = relate_parser.add_subparsers(dest="relate_action", required=True)
    relate_list_p = relate_sub.add_parser("list", help=tr("リンク一覧を表示", "List links"))
    relate_add_p = relate_sub.add_parser("add", help=tr("リンクを追加（複数指定可）", "Add one or more links"))
    relate_rm_p = relate_sub.add_parser("remove",
        help=tr("リンクを外す（リンク先は削除しない）", "Remove links without deleting their destinations"))
    for p in (relate_add_p, relate_rm_p):
        p.add_argument("target_ids", nargs="+", metavar=tr("リンク先", "DESTINATION"),
                       help=tr("リンク先の ID（--to が必要）、または同期済みの文書のパス・ディレクトリ・glob（種別は自動判定）",
                               "Destination ID (requires --to) or a synced document path, directory or glob (type inferred)"))
        p.add_argument("--to", default=None, choices=["items", "experiments", "resources"],
                       help=tr("ID で指定したリンク先の種別", "Destination entry type when using IDs"))
    for p in (relate_list_p, relate_add_p, relate_rm_p):
        # シェルが glob を展開した複数のパスも受け取る（--from a.md b.md）
        p.add_argument("--from", dest="from_docs", action="extend", nargs="+", metavar=tr("パス", "PATH"),
                       help=tr("リンク元の文書（パス・ディレクトリ・glob、複数指定可）。リンク先より後に書く",
                               "Source documents (paths, directories or globs). Specify these after the destinations."))
        p.add_argument("--id", type=int, default=None,
            help=tr("リンク元エンティティ ID（省略時は同期済みの全文書）", "Source entry ID (default: all synced documents)"))
        p.add_argument("--entity", default=None, choices=["items", "experiments", "resources"],
            help=tr("リンク元の種別", "Source entry type"))

    meta_parser = sub.add_parser("metadata", help=tr("メタデータを管理", "Manage metadata"), parents=[sub_common])
    meta_sub = meta_parser.add_subparsers(dest="meta_action")
    meta_get_p = meta_sub.add_parser("get", help=tr("メタデータを表示", "Show metadata"))
    meta_get_p.add_argument("--id", type=int, help=tr("対象の記事 ID", "Target entry ID"))
    meta_set_p = meta_sub.add_parser("set", help=tr("メタデータを設定", "Set metadata"))
    meta_set_p.add_argument("--edit-stdin", action="store_true",
        help=tr("標準入力 JSON の key・value で編集。既存キーは previous_token が必須、新規キーは省略",
                "Read key and value from JSON on stdin. Include previous_token for existing keys and omit it for new keys."))
    meta_set_p.add_argument("keyvalues", nargs="*", help=tr("key=value ペア", "key=value pairs"))
    meta_set_p.add_argument("--id", type=int, default=None, help=tr("エンティティ ID", "Entry ID"))

    estatus_parser = sub.add_parser("entity-status",
        help=tr("エンティティのステータスを管理", "Manage entry status"), parents=[sub_common])
    sub.add_parser("whoami", help=tr("現在のユーザー情報を表示", "Show the current user and team"))

    cat_parser = sub.add_parser("category", help=tr("カテゴリを管理", "Manage categories"), parents=[sub_common])
    cat_sub = cat_parser.add_subparsers(dest="cat_action")
    cat_list_p = cat_sub.add_parser("list", help=tr("カテゴリ一覧を表示", "List categories"))
    cat_list_p.add_argument("--entity", default=None, choices=["items", "experiments", "resources"], help="items / experiments / resources")
    cat_show_p = cat_sub.add_parser("show", help=tr("現在のカテゴリを表示", "Show the current category"))
    cat_show_p.add_argument("--id", type=int, required=True, help=tr("エンティティ ID", "Entry ID"))
    cat_show_p.add_argument("--entity", required=True, choices=["items", "experiments", "resources"], help="items / experiments / resources")
    cat_set_p = cat_sub.add_parser("set", help=tr("カテゴリを設定", "Set the category"))
    cat_set_p.add_argument("category_value", help=tr("カテゴリ ID または名前", "Category ID or name"))
    cat_set_p.add_argument("--id", type=int, required=True, help=tr("エンティティ ID", "Entry ID"))
    cat_set_p.add_argument("--entity", required=True, choices=["items", "experiments", "resources"], help="items / experiments / resources")

    new_parser = sub.add_parser("new",
        help=tr("テンプレートから新規ドキュメントを作成", "Create a document from a template"), parents=[sub_common])
    new_parser.add_argument("--list-targets", action="store_true",
        help=tr("文書の作成先を JSON で一覧表示", "List document destinations as JSON"))
    new_parser.add_argument("--list", dest="list_templates", action="store_true", help=tr("テンプレート一覧を表示", "List templates"))
    new_parser.add_argument("--template-id", type=int, default=None, help=tr("テンプレート ID", "Template ID"))
    new_parser.add_argument("--title", default=None,
        help=tr("ファイルのタイトル（省略時はテンプレート名）", "Document title (default: template name)"))
    new_parser.add_argument("--output", "-o", default=None, help=tr("出力ファイルパス", "Output file path"))

    for article_parser in (tag_parser, relate_parser, meta_parser):
        article_parser.add_argument("--expect-article-url",
            help=tr("選択済みの記事 URL と現在の送信先を照合", "Check the current destination against the selected entry URL"))
    for json_parser in (tag_parser, relate_parser, meta_parser, new_parser):
        json_parser.add_argument("--json", action="store_true", help=tr("結果を JSON で表示", "Print results as JSON"))

    list_parser = sub.add_parser("list",
        help=tr("リモートのリソース/実験ノート一覧を表示", "List remote resources or experiments"), parents=[sub_common])
    list_parser.add_argument("--entity", dest="entity_type", default="items", choices=["items", "experiments", "resources"],
        help=tr("エンティティ種別", "Entry type"))
    list_parser.add_argument("--limit", type=int, default=20,
        help=tr("表示件数（デフォルト: 20）", "Maximum number of results (default: 20)"))

    search_parser = sub.add_parser("search",
        help=tr("リソース/実験ノートを検索（作成者・日付・タグ・カテゴリで絞り込み）",
                "Search resources and experiments by author, date, tag or category"), parents=[sub_common])
    search_parser.add_argument("keyword", nargs="*",
        help=tr("タイトル・本文・eLabID に含まれる語（省略可）", "Search terms in the title, body or eLabID (optional)"))
    search_parser.add_argument("--entity", dest="entity_type", default="all",
                               choices=["all", "items", "experiments", "resources"],
                                   help=tr("検索する種別（デフォルト: all）", "Entry type to search (default: all)"))
    search_parser.add_argument("--author", default=None,
        help=tr("作成者（名前の部分一致・me・ユーザー ID）", "Author (partial name, me or user ID)"))
    search_parser.add_argument("--since", default=None, metavar="YYYY-MM-DD",
        help=tr("記事の日付がこの日以降", "Include entries dated on or after this day"))
    search_parser.add_argument("--until", default=None, metavar="YYYY-MM-DD",
        help=tr("記事の日付がこの日以前", "Include entries dated on or before this day"))
    search_parser.add_argument("--updated-since", default=None, metavar="YYYY-MM-DD",
        help=tr("最終更新日がこの日以降", "Include entries last updated on or after this day"))
    search_parser.add_argument("--updated-until", default=None, metavar="YYYY-MM-DD",
        help=tr("最終更新日がこの日以前", "Include entries last updated on or before this day"))
    search_parser.add_argument("--tag", action="append", default=None,
        help=tr("タグ（複数指定ですべてを含む記事）", "Require this tag (repeat to require all specified tags)"))
    search_parser.add_argument("--category", default=None, help=tr("カテゴリ名（完全一致）または ID", "Exact category name or ID"))
    search_parser.add_argument("--status", default=None, help=tr("ステータス名（完全一致）または ID", "Exact status name or ID"))
    search_parser.add_argument("--scope", default=None, choices=["mine", "team", "all"],
                               help=tr("範囲（mine: 自分 / team: 現在のチーム / all: 読めるすべて。省略時は eLabFTW の設定）",
                                       "Search your entries (mine), the current team (team) or all accessible entries (all). Defaults to your eLabFTW settings."))
    search_parser.add_argument("--order", default=None, choices=["date", "lastchange", "title", "id", "cat", "status",
                                                                  "user", "rating", "customid", "comment"],
                                                                      help=tr("並び順", "Sort field"))
    search_parser.add_argument("--sort", default=None, choices=["asc", "desc"],
        help=tr("昇順 / 降順（デフォルト: desc）", "Ascending or descending order (default: desc)"))
    search_parser.add_argument("--limit", type=int, default=20,
        help=tr("表示件数（デフォルト: 20）", "Maximum number of results (default: 20)"))
    search_parser.add_argument("--offset", type=int, default=0, help=tr("先頭から飛ばす件数", "Number of initial results to skip"))
    search_parser.add_argument("--json", action="store_true",
        help=tr("JSON で出力（AI エージェント・スクリプト向け）", "Print JSON for scripts or AI agents"))
    search_parser.add_argument("--body", action="store_true", help=tr("本文（Markdown）も出力", "Include the Markdown body"))

    link_parser = sub.add_parser("link",
        help=tr("既存リモートエンティティとローカルを紐付け", "Link a local document to an existing remote entry"), parents=[sub_common])
    link_parser.add_argument("entity_id", type=int, nargs="?", help=tr("リモートエンティティ ID", "Remote entry ID"))
    link_parser.add_argument("--file", default=None,
        help=tr("紐付けるローカルファイル名（each モード時）", "Local filename to link in each mode"))

    link_parser.add_argument("--new", action="store_true",
        help=tr("対応するリモート記事が存在しないと確認後、新規追跡を再開",
                "Resume tracking as a new entry only after confirming that no matching remote entry exists"))

    rm_parser = sub.add_parser("rm",
        help=tr("文書を保持して追跡解除し、今後の同期から除外",
                "Stop tracking documents and exclude them from future syncs while keeping local files"), parents=[sub_common])
    rm_parser.add_argument("files", nargs="*",
        help=tr("解除するファイル・ディレクトリ・glob（カレントディレクトリ基準、複数指定可）",
                "Files, directories or globs to untrack, relative to the current directory"))
    rm_parser.add_argument("--regex", action="append",
        help=tr("ファイル名に部分一致する正規表現（複数指定可）", "Match filenames by regular expression (repeatable)"))
    rm_parser.add_argument("--id", type=int, action="append",
        help=tr("解除するリモート ID（複数指定可）", "Remote ID to untrack (repeatable)"))
    rm_parser.add_argument("--entity", choices=["items", "experiments", "resources"],
        help=tr("ID のエンティティ種別", "Entry type for the specified IDs"))
    rm_parser.add_argument("--local", action="store_true",
        help=tr("対象のローカル Markdown ファイルも削除する", "Also delete the selected local Markdown files"))

    sub.add_parser("verify",
        help=tr("ローカルとリモートの整合性チェック", "Check consistency between local documents and remote entries"), parents=[sub_common])

    profile_parser = sub.add_parser("profile", help=tr("接続プロファイルを管理", "Manage connection profiles"), parents=[sub_common])
    profile_sub = profile_parser.add_subparsers(dest="profile_action")
    profile_sub.add_parser("list", help=tr("プロファイル一覧を表示", "List profiles"))
    profile_add_p = profile_sub.add_parser("add", help=tr("プロファイルを追加", "Add a profile"))
    profile_add_p.add_argument("profile_name", help=tr("プロファイル名", "Profile name"))
    profile_add_p.add_argument("--url", required=True, help=tr("eLabFTW の URL", "eLabFTW URL"))
    profile_add_p.add_argument("--api-key", default=None, help=tr("API キー", "API key"))
    profile_add_p.add_argument("--api-key-env", default=None,
                               help=tr("API キーを読む環境変数の名前（キーを設定ファイルに書かない。--api-key とは同時に指定できない）",
                                       "Read the API key from this environment variable instead of storing the key in the configuration file. Cannot be used with --api-key."))
    profile_add_p.add_argument("--no-verify", action="store_true",
        help=tr("SSL 検証を無効化", "Disable TLS certificate verification"))
    profile_rm_p = profile_sub.add_parser("remove", help=tr("プロファイルを削除", "Remove a profile"))
    profile_rm_p.add_argument("profile_name", help=tr("削除するプロファイル名", "Name of the profile to remove"))

    estatus_sub = estatus_parser.add_subparsers(dest="status_action")
    estatus_sub.add_parser("show", help=tr("現在のステータスを表示", "Show the current status"))
    estatus_set_p = estatus_sub.add_parser("set", help=tr("ステータスを変更", "Change the status"))
    estatus_set_p.add_argument("status_id", help=tr("ステータス ID", "Status ID"))
    estatus_set_p.add_argument("--id", type=int, default=None,
        help=tr("対象エンティティ ID（省略時は全同期済みエンティティ）", "Target entry ID (default: all synced entries)"))

    backup_parser = sub.add_parser("backup", help=tr("バックアップ一覧", "List backups"), parents=[sub_common])
    backup_parser.add_argument("backup_action", choices=["list"])
    restore_parser = sub.add_parser("restore", help=tr("ローカルバックアップを復元", "Restore a local backup"), parents=[sub_common])
    restore_parser.add_argument("backup_id")
    mv_parser = sub.add_parser("mv",
        help=tr("文書と紐付けを移動", "Move a document and keep its entry association"), parents=[sub_common])
    mv_parser.add_argument("old")
    mv_parser.add_argument("new")
    mv_parser.add_argument("--expect-id", type=int, metavar="ID",
        help=tr("移動元の紐付けがこの記事 ID と異なる場合は、移動せず終了コード 2",
                "Exit with code 2 without moving if the source is not linked to this entry ID"))
    mv_parser.add_argument("--expect-server", metavar="URL",
        help=tr("--expect-id と併用。確認時の接続先（認証情報を除いた URL）と照合する",
                "With --expect-id, check the server URL against the reviewed URL without credentials"))
    mv_parser.add_argument("--expect-entity", choices=["items", "experiments", "resources"],
                             help=tr("--expect-id と併用。確認時の記事の種別と照合する",
                                     "With --expect-id, check the entry type against the reviewed type"))

    return parser


HELP_EPILOG_EN = """\
Examples:
  esync                          Push local changes to eLabFTW
  esync push docs/a.md           Push one document (also accepts directories, globs and --regex)
  esync pull                     Pull changes from eLabFTW
  esync pull --id 42 --entity items
                                 Retrieve resource #42
  esync diff                     Show local and remote changes
  esync status                   Check sync status
  esync search sample --author me --tag T --since 2026-01-01 --json
                                 Search by keyword, author, tag and date
  esync tag list                 List remote tags
  esync tag add "reviewed"       Add a tag
  esync tag remove "reviewed"    Remove a tag
  esync metadata get             Show metadata
  esync metadata set k=v         Set metadata
  esync entity-status show       Show entry status
  esync entity-status set 1      Change entry status
  esync category list            List categories
  esync category show --id 42 --entity items
                                 Show the current category
  esync category set "Protocol" --id 42 --entity items
                                 Set the category
  esync whoami                   Show the current user and team
  esync new --list               List templates
  esync new --template-id 1      Create a local file from a template
  esync init                     Create a configuration file interactively
  esync update                   Update to the latest version
"""


def main():
    # Help exits during parsing, so select the language before building the full parser.
    # Match the top-level parser's abbreviations, but leave arguments after the
    # command alone (e.g. `log --l 5` means --limit, not --lang).
    language_parser, _ = _common_parsers()
    language_parser.add_argument("command_and_args", nargs=argparse.REMAINDER)
    language, _ = language_parser.parse_known_args()
    with use_language(language.lang):
        _run_cli()


def _run_cli():
    args = build_parser().parse_args()
    commands = {
        None: cmd_sync, "push": cmd_sync, "status": cmd_status, "init": cmd_init,
        "pull": cmd_pull, "diff": cmd_diff, "update": cmd_update, "log": cmd_log,
        "clone": cmd_clone, "tag": cmd_tag, "relate": cmd_relate, "metadata": cmd_metadata,
        "entity-status": cmd_entity_status, "category": cmd_category,
        "whoami": cmd_whoami, "new": cmd_new, "list": cmd_list, "search": cmd_search,
        "link": cmd_link, "rm": cmd_rm, "verify": cmd_verify, "profile": cmd_profile,
        "mv": cmd_mv, "backup": cmd_backup, "restore": cmd_restore,
    }
    try:
        handler = commands[args.command]
        no_dry_run = args.command == "init" or (
            args.command == "profile" and args.profile_action in ("add", "remove"))
        create_document = args.command == "new" and not (args.list_templates or args.list_targets)
        other_write = no_dry_run or create_document or (
            args.command == "tag" and args.tag_action in ("add", "remove")) or (
            args.command == "relate" and args.relate_action in ("add", "remove")) or (
            args.command == "metadata" and args.meta_action == "set") or (
            args.command == "entity-status" and args.status_action == "set") or (
            args.command == "category" and args.cat_action == "set")
        if other_write:
            if no_dry_run and getattr(args, "dry_run", False):
                raise ValueError(tr("このコマンドは --dry-run に対応していません（変更は行いません）",
                                    "This command does not support --dry-run. No changes were made."))
            handler = project_command(handler)
        result = handler(args)
    except ValueError as exc:
        print(tr("設定・引数エラー: {}", "Configuration or argument error: {}").format(exc), file=sys.stderr)
        raise SystemExit(2)
    except Exception as exc:
        print(tr("エラー: {}", "Error: {}").format(error_text(exc)), file=sys.stderr)
        raise SystemExit(1)
    finally:
        # eLabFTW 側の成否に関わらず通知する（通知しない条件は update_check.py 参照）
        update_check.notify_if_update_available(_installed_version(), args.command)
    if isinstance(result, int) and result:
        raise SystemExit(result)
