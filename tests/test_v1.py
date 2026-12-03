"""Safety scenarios using a stateful remote, rather than fixed API responses."""
import copy
import html as _html
import json
import os
import re
import sys
from argparse import Namespace
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests
import yaml

from elab_doc_sync.cli import cmd_pull, cmd_link, cmd_mv, cmd_status, main, run_push
from elab_doc_sync.config import TargetConfig, load_config
from elab_doc_sync.safety import snapshot, restore, atomic_write, project_lock, local_transaction, RECOVERY, BACKUPS
from elab_doc_sync.sync import EachDocsSyncer, ConflictError


@pytest.fixture
def project(tmp_path):
    (tmp_path / "docs").mkdir()
    cfg = tmp_path / '.elab-sync.yaml'
    cfg.write_text(yaml.safe_dump({
        'elabftw': {'url': 'https://example.test', 'api_key': 'SECRET'},
        'targets': [{'title': 'T', 'docs_dir': 'docs', 'id_file': '.ids/default.id', 'body_format': 'md'}],
    }))
    remote = {}
    client = MagicMock()
    client.base_url = 'https://example.test'
    def create(**kw):
        eid = max(remote, default=0) + 1
        remote[eid] = {'id': eid, 'body': '', 'title': '', 'content_type': 2}
        return eid
    def get(eid):
        if eid not in remote:
            response = requests.Response()
            response.status_code = 404
            raise requests.HTTPError(response=response)
        return copy.deepcopy(remote[eid])
    client.create_item.side_effect = create
    client.get_item.side_effect = get
    client.update_item.side_effect = lambda eid, **kw: remote[eid].update(kw)
    client.list_uploads.return_value = []
    client.get_tags.side_effect = lambda entity, eid: copy.deepcopy(remote[eid].get("tags") or [])
    client.add_tag.side_effect = lambda entity, eid, tag: remote[eid].setdefault("tags", []).append(tag)
    client.resolve_category_id.side_effect = lambda entity, category, current=None: int(category)
    client.patch_entity.side_effect = lambda entity, eid, **kw: remote[eid].update(kw)
    target = load_config(cfg).targets[0]
    syncer = EachDocsSyncer(client, target, tmp_path)
    def args(**kw):
        data = dict(config=str(cfg), target=None, dry_run=False, force=False, id=None, entity=None, dir=None, auto=False)
        data.update(kw)
        return Namespace(**data)
    return tmp_path, client, remote, syncer, args


def push_note(project, body='original'):
    root, client, remote, syncer, args = project
    (root / 'docs/a.md').write_text(body)
    assert syncer.sync() == 1
    return root, client, remote, syncer, args


@pytest.mark.parametrize('local,remote_change,expected', [
    (False, False, '最新'), (True, False, '送信待ち'),
    (False, True, '取得待ち'), (True, True, '競合'),
])
def test_three_way_status_and_pull(project, local, remote_change, expected):
    root, client, remote, syncer, args = push_note(project)
    if local:
        (root / 'docs/a.md').write_text('local')
    if remote_change:
        remote[1]['body'] = 'remote'
    assert syncer.inspect('a.md', 1)['state'] == expected
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        code = cmd_pull(args())
    assert code == int(local and remote_change)
    merged = '<<<<<<< ローカル\nlocal\n=======\nremote\n>>>>>>> eLabFTW #1'
    assert (root / 'docs/a.md').read_text(encoding='utf-8').strip() == (
        merged if local and remote_change else 'local' if local else 'remote' if remote_change else 'original')
    if not local and remote_change:
        assert syncer.inspect('a.md', 1)['state'] == '最新'


def test_remote_rename_keeps_local_edits(project):
    root, client, remote, syncer, args = push_note(project)
    remote[1]['title'] = 'renamed'
    (root / 'docs/a.md').write_text('unsent')
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        assert cmd_pull(args()) == 0
    assert not (root / 'docs/a.md').exists()
    assert (root / 'docs/renamed.md').read_text(encoding='utf-8').strip() == 'unsent'
    assert syncer.inspect('renamed.md', 1)['state'] == '送信待ち'
    assert syncer.sync() == 1
    assert remote[1]['body'] == 'unsent' and remote[1]['title'] == 'renamed'


def test_remote_title_only_change_pulls_safely(project):
    root, client, remote, syncer, args = push_note(project)
    remote[1]['title'] = 'renamed'
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        assert cmd_pull(args()) == 0
    assert (root / 'docs/renamed.md').read_text(encoding='utf-8').strip() == 'original'
    assert syncer._load_mapping() == {'renamed.md': 1}
    assert syncer.inspect('renamed.md', 1)['state'] == '最新'


@pytest.mark.parametrize('status', [401, 403, 404, 429, 500, None])
def test_network_failure_never_creates_replacement(project, status):
    root, client, remote, syncer, args = push_note(project)
    (root / 'docs/a.md').write_text('local')
    response = requests.Response()
    response.status_code = status or 500
    client.get_item.side_effect = requests.HTTPError(response=response) if status else requests.Timeout()
    assert syncer.sync(force=True) == 0
    assert syncer.failures == 1
    assert client.create_item.call_count == 1
    assert syncer._load_mapping() == {'a.md': 1}


def test_unknown_create_result_blocks_retry(project):
    root, client, remote, syncer, args = project
    (root / 'docs/a.md').write_text('local')
    client.create_item.side_effect = requests.Timeout('response lost')
    with pytest.raises(requests.Timeout):
        syncer.sync()
    with pytest.raises(ConflictError, match='作成結果が不明'):
        syncer.sync()
    assert client.create_item.call_count == 1


def test_patch_failure_retains_id_and_retries_without_post(project):
    root, client, remote, syncer, args = project
    (root / 'docs/a.md').write_text('local')
    update = client.update_item.side_effect
    client.update_item.side_effect = requests.Timeout('PATCH failed')
    assert syncer.sync() == 0
    assert syncer._load_mapping() == {'a.md': 1}
    assert not syncer._hash_path('a.md').exists()
    client.update_item.side_effect = update
    # A failed request before application leaves the original empty entity.
    assert syncer.sync() == 1
    assert client.create_item.call_count == 1


def test_post_patch_response_loss_is_resumable(project):
    root, client, remote, syncer, args = project
    (root / 'docs/a.md').write_text('local')
    update = client.update_item.side_effect
    def apply_then_fail(eid, **kw):
        update(eid, **kw)
        raise requests.Timeout('response lost')
    client.update_item.side_effect = apply_then_fail
    assert syncer.sync() == 0
    client.update_item.side_effect = update
    assert syncer.sync() == 1
    assert client.create_item.call_count == 1


def test_failed_metadata_is_not_marked_complete(project):
    root, client, remote, syncer, args = project
    (root / 'docs/a.md').write_text('local')
    syncer.target.tags = ['tag']
    client.add_tag.side_effect = requests.Timeout()
    assert syncer.sync() == 0
    assert syncer.failures == 1
    assert syncer._pending()
    assert not syncer._state('a.md')
    client.add_tag.side_effect = lambda entity, eid, tag: remote[eid].setdefault("tags", []).append(tag)
    assert syncer.sync() == 1
    assert client.create_item.call_count == 1


def test_force_pull_backup_restore_and_undo_restore(project):
    root, client, remote, syncer, args = push_note(project, 'unsent original')
    (root / 'docs/a.md').write_text('local edits')
    remote[1]['body'] = 'remote edits'
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        assert cmd_pull(args(force=True)) == 0
    manifest = next((root / BACKUPS).glob('*/manifest.json'))
    backup_id = manifest.parent.name
    restore(root, backup_id, dry_run=True)
    assert (root / 'docs/a.md').read_text(encoding='utf-8').strip() == 'remote edits'
    restore(root, backup_id)
    assert (root / 'docs/a.md').read_text(encoding='utf-8') == 'local edits'
    undo = [p for p in (root / BACKUPS).glob('*/manifest.json') if p != manifest][0]
    restore(root, undo.parent.name)
    assert (root / 'docs/a.md').read_text(encoding='utf-8').strip() == 'remote edits'


def test_force_push_saves_remote_without_secrets(project):
    root, client, remote, syncer, args = push_note(project)
    remote[1]['body'] = 'remote edits'
    assert syncer.sync(force=True) == 1
    manifest = next((root / BACKUPS).glob('*/manifest.json'))
    saved = json.loads(manifest.read_text(encoding="utf-8"))
    assert saved['remote']['body'] == 'remote edits'
    assert 'SECRET' not in manifest.read_text(encoding="utf-8")
    restore(root, manifest.parent.name)
    exported = json.loads((root / BACKUPS / f'{manifest.parent.name}-remote.json').read_text(encoding="utf-8"))
    assert exported['body'] == 'remote edits'
    assert remote[1]['body'] == 'original'


def test_backup_failure_prevents_pull_changes(project):
    root, client, remote, syncer, args = push_note(project)
    remote[1]['body'] = 'remote'
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client), patch('elab_doc_sync.safety.snapshot', side_effect=OSError('disk full')):
        assert cmd_pull(args()) == 1
    assert (root / 'docs/a.md').read_text(encoding='utf-8') == 'original'
    assert not (root / RECOVERY).exists()


def test_interrupted_transaction_is_recoverable(tmp_path):
    note = tmp_path / 'note.md'
    note.write_text('before')
    with pytest.raises(RuntimeError):
        with local_transaction(tmp_path, [note], 'failure'):
            note.write_text('partial')
            raise RuntimeError()
    pending = json.loads((tmp_path / RECOVERY).read_text(encoding='utf-8'))
    restore(tmp_path, pending['backup'])
    assert note.read_text(encoding='utf-8') == 'before'
    assert not (tmp_path / RECOVERY).exists()


def test_atomic_write_keeps_existing_on_replace_error(tmp_path):
    note = tmp_path / 'note.md'
    note.write_text('before')
    with patch('elab_doc_sync.safety.os.replace', side_effect=OSError('failed')):
        with pytest.raises(OSError):
            atomic_write(note, 'after')
    assert note.read_text(encoding='utf-8') == 'before'
    assert list(tmp_path.iterdir()) == [note]


def _transient_error(winerror):
    exc = PermissionError(13, 'denied')
    exc.winerror = winerror
    return exc


@pytest.mark.parametrize('winerror', [5, 32])
def test_atomic_write_retries_transient_windows_replace_error(tmp_path, monkeypatch, winerror):
    from elab_doc_sync import safety
    note = tmp_path / 'note.md'
    note.write_text('before')
    real = os.replace
    calls = []

    def flaky(src, dst):
        calls.append(src)
        if len(calls) <= 2:
            raise _transient_error(winerror)
        real(src, dst)

    monkeypatch.setattr(safety, '_WINDOWS', True)
    monkeypatch.setattr(safety.time, 'sleep', lambda _s: None)
    monkeypatch.setattr(safety.os, 'replace', flaky)
    atomic_write(note, 'after')
    assert len(calls) == 3
    assert note.read_text(encoding='utf-8') == 'after'
    assert list(tmp_path.iterdir()) == [note]


def test_atomic_write_gives_up_on_persistent_windows_replace_error(tmp_path, monkeypatch):
    from elab_doc_sync import safety
    note = tmp_path / 'note.md'
    note.write_text('before')
    calls = []

    def always(src, dst):
        calls.append(src)
        raise _transient_error(5)

    monkeypatch.setattr(safety, '_WINDOWS', True)
    monkeypatch.setattr(safety.time, 'sleep', lambda _s: None)
    monkeypatch.setattr(safety.os, 'replace', always)
    with pytest.raises(PermissionError):
        atomic_write(note, 'after')
    assert len(calls) == len(safety._REPLACE_RETRY_DELAYS) + 1
    assert note.read_text(encoding='utf-8') == 'before'
    assert list(tmp_path.iterdir()) == [note]


def test_atomic_write_does_not_retry_other_errors(tmp_path, monkeypatch):
    from elab_doc_sync import safety
    note = tmp_path / 'note.md'
    calls = []

    def other(src, dst):
        calls.append(src)
        raise _transient_error(1314)

    monkeypatch.setattr(safety, '_WINDOWS', True)
    monkeypatch.setattr(safety.os, 'replace', other)
    with pytest.raises(PermissionError):
        atomic_write(note, 'after')
    assert len(calls) == 1
    monkeypatch.setattr(safety, '_WINDOWS', False)
    calls.clear()
    monkeypatch.setattr(safety.os, 'replace', lambda s, d: calls.append(s) or (_ for _ in ()).throw(_transient_error(5)))
    with pytest.raises(PermissionError):
        atomic_write(note, 'after')
    assert len(calls) == 1
    assert list(tmp_path.iterdir()) == []


def test_concurrent_writer_is_rejected(tmp_path):
    with project_lock(tmp_path):
        with pytest.raises(RuntimeError, match='別のesync'):
            with project_lock(tmp_path):
                pytest.fail('second writer entered')
    with project_lock(tmp_path):
        pass


def test_readonly_status_and_pull_dry_run(project):
    root, client, remote, syncer, args = push_note(project)
    remote[1]['body'] = 'remote'
    def tree():
        return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob('*') if p.is_file()}
    before = tree()
    client.reset_mock()
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        assert cmd_status(args()) == 0
        assert cmd_pull(args(dry_run=True)) == 0
    assert tree() == before
    client.download_upload.assert_not_called()
    client.update_item.assert_not_called()


@pytest.mark.parametrize('title', ['../escape', '/absolute', '..\\escape', 'sub/note'])
def test_pull_rejects_unsafe_remote_title(project, title):
    root, client, remote, syncer, args = push_note(project)
    remote[1]['title'] = title
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        assert cmd_pull(args(force=True)) == 1
    assert (root / 'docs/a.md').read_text(encoding='utf-8') == 'original'
    assert not (root / BACKUPS).exists()


def test_markdown_math_roundtrip(project):
    body = '# Test\n\n$a_b$ and **bold**\n\n$$x < y$$\n\n`<literal>`'
    root, client, remote, syncer, args = push_note(project, body)
    assert remote[1]['content_type'] == 2
    assert remote[1]['body'] == body
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        assert cmd_pull(args(force=True)) == 0
    assert (root / 'docs/a.md').read_text(encoding='utf-8').strip() == body
    assert syncer.sync() == 0


def test_mv_and_relink_preserve_entity(project):
    root, client, remote, syncer, args = push_note(project)
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        cmd_mv(args(old=str(root / 'docs/a.md'), new=str(root / 'docs/b.md')))
    assert remote[1]['title'] == 'a'
    assert syncer.sync() == 1
    assert remote[1]['title'] == 'b'
    syncer.untrack({'b.md'}, syncer._load_mapping())
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        cmd_link(args(entity_id=1, file='b.md'))
    assert not syncer._load_excluded()
    (root / 'docs/c.md').write_text('new document')
    assert syncer.sync() == 1
    assert syncer._load_mapping() == {'b.md': 1, 'c.md': 2}
    assert remote[1]['body'] == 'original'


def test_merge_rejected_before_network(project):
    root, client, remote, syncer, args = project
    cfg = root / '.elab-sync.yaml'
    raw = yaml.safe_load(cfg.read_text(encoding='utf-8'))
    raw['targets'][0]['mode'] = 'merge'
    cfg.write_text(yaml.safe_dump(raw))
    with pytest.raises(SystemExit) as exc:
        load_config(cfg)
    assert exc.value.code == 2
    assert client.mock_calls == []


@pytest.mark.parametrize("csv_name", ["report.csv", "report (1).csv"])
def test_image_attachment_and_document_link_roundtrip(project, csv_name):
    import hashlib
    root, client, remote, syncer, args = project
    uploads = {}
    data_by_upload = {}
    def upload(entity, eid, path):
        source = Path(path)
        content = source.read_bytes()
        uid = len(data_by_upload) + 1
        data_by_upload[uid] = content
        record = {'id': uid, 'real_name': source.name, 'long_name': f'blob{uid}',
                  'storage': '1', 'filesize': len(content), 'hash': hashlib.sha256(content).hexdigest()}
        uploads.setdefault(eid, []).append(record)
        from elab_doc_sync.client import upload_url
        return {'id': uid, 'url': upload_url(client.base_url, record)}
    client.upload_file.side_effect = upload
    client.list_uploads.side_effect = lambda entity, eid: copy.deepcopy(uploads.get(eid, []))
    client.download_upload.side_effect = lambda **kw: data_by_upload[kw['upload_id']]
    (root / 'docs/picture.png').write_bytes(b'old image')
    (root / 'attachments').mkdir()
    (root / 'attachments' / csv_name).write_bytes(b'old csv')
    syncer.target.attachments_dir = 'attachments'
    config_path = root / '.elab-sync.yaml'
    cfg = yaml.safe_load(config_path.read_text(encoding='utf-8'))
    cfg['targets'][0]['attachments_dir'] = 'attachments'
    config_path.write_text(yaml.safe_dump(cfg))
    (root / 'docs/a.md').write_text(f'![image](picture.png)\n\n[other](./b.md#section)\n\n[CSV](<../attachments/{csv_name}>)')
    (root / 'docs/b.md').write_text('# section')
    assert syncer.sync() == 2
    assert 'id=2#section' in remote[1]['body']
    assert 'app/download.php' in remote[1]['body']
    image_record = next(u for u in uploads[1] if u['real_name'] == 'picture.png')
    image_record['hash'] = hashlib.sha256(b'new image').hexdigest()
    data_by_upload[image_record['id']] = b'new image'
    assert syncer.inspect('a.md', 1)['state'] == '取得待ち'
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        assert cmd_pull(args(id=[1], entity='items')) == 0
    assert (root / 'docs/images/items_1_picture.png').read_bytes() == b'new image'
    assert (root / 'attachments' / csv_name).read_bytes() == b'old csv'
    assert '[other](./b.md#section)' in (root / 'docs/a.md').read_text(encoding='utf-8')
    assert syncer.sync() == 0
    assert f"../attachments/{csv_name}" in (root / "docs/a.md").read_text()
    (root / 'attachments' / csv_name).write_bytes(b"edited csv")
    assert syncer.inspect("a.md", 1)["state"] == "送信待ち"
    client.delete_upload.side_effect = lambda entity, eid, uid: uploads[eid].remove(next(u for u in uploads[eid] if u["id"] == uid))
    assert syncer.sync() == 1
    assert data_by_upload[uploads[1][-1]["id"]] == b"edited csv"


def test_push_selected_target_with_no_links_leaves_shared_attachments_alone(project, capsys, monkeypatch):
    root, client, remote, syncer, args = project
    monkeypatch.chdir(root)
    config = root / ".elab-sync.yaml"
    cfg = yaml.safe_load(config.read_text())
    first = cfg["targets"][0]
    first["attachments_dir"] = "attachments"
    cfg["targets"].append({**first, "title": "B", "docs_dir": "other", "id_file": ".other/b.id"})
    config.write_text(yaml.safe_dump(cfg))
    (root / "attachments").mkdir()
    (root / "attachments/results.csv").write_bytes(b"data")
    (root / "attachments/private.7z").write_bytes(b"archive")
    (root / "docs/a.md").write_text("[data](../attachments/results.csv)")
    (root / "other").mkdir()
    (root / "other/b.md").write_text("No attachments.")
    with patch("elab_doc_sync.cli.ELabFTWClient", return_value=client):
        options = dict(files=["other/b.md"], force=True, prune_attachments=False)
        assert run_push(args(**options, dry_run=True)).exit_code == 0
        assert "添付: 2件" not in capsys.readouterr().out
        assert run_push(args(**options)).exit_code == 0
    assert list(remote) == [1] and remote[1]["title"] == "b"
    client.upload_file.assert_not_called()
    client.delete_upload.assert_not_called()


@pytest.mark.parametrize("content", [b"result", b""])
def test_force_only_uploads_the_linked_attachment(project, content):
    root, client, remote, syncer, _ = project
    uploads = _stateful_uploads(client)
    syncer.target.attachments_dir = "assets"
    (root / "assets").mkdir()
    csv = root / "assets/result.csv"
    csv.write_bytes(content)
    archive = root / "assets/private.7z"
    archive.write_bytes(b"private")
    (root / "docs/a.md").write_text("[data](../assets/result.csv)")
    (root / "docs/b.md").write_text("Example: `[archive](../assets/private.7z)`")
    assert syncer.sync(force=True) == 2
    assert [(eid, u["real_name"]) for eid, entries in uploads.items() for u in entries] == [(1, "result.csv")]
    assert syncer.sync(force=True) == 2
    assert client.upload_file.call_count == 1
    client.delete_upload.assert_not_called()
    archive.write_bytes(b"unrelated edit")
    assert syncer.inspect("a.md", 1)["state"] == syncer.inspect("b.md", 2)["state"] == "最新"
    csv.write_bytes(b"edited")
    assert [(r["file_links"], r["changed"]) for r in syncer.dry_run()] == [(1, True), (0, False)]


def test_pull_preserves_an_unlinked_attachment_edited_since_last_sync(project):
    from hashlib import sha256
    root, client, remote, syncer, args = project
    cfg = root / ".elab-sync.yaml"
    data = yaml.safe_load(cfg.read_text())
    data["targets"][0]["attachments_dir"] = "assets"
    cfg.write_text(yaml.safe_dump(data))
    syncer.target.attachments_dir = "assets"
    uploads = _stateful_uploads(client)
    (root / "assets").mkdir()
    path = root / "assets/results.csv"
    path.write_bytes(b"remote")
    (root / "docs/a.md").write_text("body")
    assert syncer.sync() == 1
    uploads[1] = [{"id": 100, "real_name": path.name, "filesize": 6, "hash": sha256(b"remote").hexdigest()}]
    syncer._save_baseline("a.md", "body", remote[1], uploads[1])
    path.write_bytes(b"edited")
    remote[1]["body"] = "another edit"
    with patch("elab_doc_sync.cli.ELabFTWClient", return_value=client):
        assert cmd_pull(args()) == 1
    assert path.read_bytes() == b"edited"
    client.download_upload.assert_not_called()


@pytest.mark.parametrize("local_content,success", [(b"old", True), (b"locally changed", False)])
def test_pull_merge_handles_each_linked_file_separately(project, local_content, success):
    from hashlib import sha256
    root, client, remote, syncer, args = project
    cfg = root / ".elab-sync.yaml"
    config = yaml.safe_load(cfg.read_text())
    config["targets"][0]["attachments_dir"] = "assets"
    cfg.write_text(yaml.safe_dump(config))
    syncer.target.attachments_dir = "assets"
    uploads = _stateful_uploads(client)
    (root / "assets").mkdir()
    pdf = root / "assets/protocol.pdf"
    pdf.write_bytes(b"old")
    note = root / "docs/a.md"
    note.write_text("[file](../assets/protocol.pdf)")
    assert syncer.sync() == 1
    note.write_text(note.read_text() + "\nlocal note")
    pdf.write_bytes(local_content)
    uploads[1][0].update(hash=sha256(b"new").hexdigest(), long_name="newblob")
    remote[1]["body"] = remote[1]["body"].replace("blob100", "newblob")
    client.download_upload.return_value = b"new"
    with patch("elab_doc_sync.cli.ELabFTWClient", return_value=client):
        assert cmd_pull(args()) == (0 if success else 1)
    assert pdf.read_bytes() == (b"new" if success else local_content)
    if success:
        assert syncer.sync() == 1 and client.upload_file.call_count == 1


@pytest.mark.parametrize("image", [False, True])
def test_pull_retains_edit_made_while_downloading_attachment(project, image):
    root, client, remote, syncer, args = project
    cfg = root / ".elab-sync.yaml"
    config = yaml.safe_load(cfg.read_text())
    config["targets"][0]["attachments_dir"] = "assets"
    cfg.write_text(yaml.safe_dump(config))
    syncer.target.attachments_dir = "assets"
    uploads = _stateful_uploads(client)
    (root / "assets").mkdir()
    path = root / ("docs/data.png" if image else "assets/data.csv")
    path.write_bytes(b"initial")
    (root / "docs/a.md").write_text("![data](data.png)" if image else "[data](../assets/data.csv)")
    assert syncer.sync() == 1
    if image:
        path = root / "docs/images/items_1_data.png"
        path.parent.mkdir()
        path.write_bytes(b"initial")
    uploads[1][0].update(hash="a" * 64, filesize=9)
    def download(**kwargs):
        path.write_bytes(b"just edited")
        return b"new bytes"
    client.download_upload.side_effect = download
    with patch("elab_doc_sync.cli.ELabFTWClient", return_value=client):
        assert cmd_pull(args()) == 1
    assert path.read_bytes() == b"just edited"
    assert (root / RECOVERY).exists()


@pytest.mark.parametrize("name,syntax", [("protocol.pdf", "[file]"), ("plot.png", "![plot]")])
def test_merge_stops_if_the_document_can_resend_an_old_asset(project, name, syntax):
    from hashlib import sha256
    root, client, remote, syncer, args = project
    cfg = root / ".elab-sync.yaml"
    config = yaml.safe_load(cfg.read_text())
    config["targets"][0]["attachments_dir"] = "assets"
    cfg.write_text(yaml.safe_dump(config))
    syncer.target.attachments_dir = "assets"
    uploads = _stateful_uploads(client)
    (root / "docs" / name).write_bytes(b"old")
    note = root / "docs/a.md"
    note.write_text(f"{syntax}({name})")
    assert syncer.sync() == 1
    note.write_text(note.read_text() + "\nlocal edit")
    uploads[1][0].update(hash=sha256(b"new").hexdigest(), long_name="newblob")
    remote[1]["body"] = remote[1]["body"].replace("blob100", "newblob")
    with patch("elab_doc_sync.cli.ELabFTWClient", return_value=client):
        assert cmd_pull(args()) == 1
    assert syncer.inspect("a.md", 1)["state"] == "競合"
    assert (root / "docs" / name).read_bytes() == b"old"
    assert not (root / RECOVERY).exists()


def test_pull_uses_downloaded_digests_after_another_file_is_edited(project):
    from hashlib import sha256
    root, client, remote, syncer, args = project
    cfg = root / ".elab-sync.yaml"
    config = yaml.safe_load(cfg.read_text())
    config["targets"][0]["attachments_dir"] = "assets"
    cfg.write_text(yaml.safe_dump(config))
    syncer.target.attachments_dir = "assets"
    uploads = _stateful_uploads(client)
    (root / "assets").mkdir()
    a, b = (root / "assets" / name for name in ("a.csv", "b.csv"))
    a.write_bytes(b"a")
    b.write_bytes(b"b")
    (root / "docs/note.md").write_text("[a](../assets/a.csv) [b](../assets/b.csv)")
    assert syncer.sync() == 1
    b_record = next(u for u in uploads[1] if u["real_name"] == b.name)
    b_record.update(hash=sha256(b"new").hexdigest(), filesize=3)
    def download(**kwargs):
        a.write_bytes(b"local edit")
        return b"new"
    client.download_upload.side_effect = download
    with patch("elab_doc_sync.cli.ELabFTWClient", return_value=client):
        assert cmd_pull(args()) == 0
    assert a.read_bytes() == b"local edit" and b.read_bytes() == b"new"
    assert syncer.inspect("note.md", 1)["state"] == "送信待ち"


def test_merge_refuses_to_guess_previous_image_id_from_duplicate_names(project):
    from hashlib import sha256
    root, client, remote, syncer, args = project
    uploads = _stateful_uploads(client)
    (root / "docs/image.png").write_bytes(b"first")
    note = root / "docs/a.md"
    note.write_text("![figure](image.png)")
    assert syncer.sync() == 1
    second = dict(uploads[1][0], id=101, long_name="blob101", hash=sha256(b"second").hexdigest(), filesize=6)
    uploads[1].append(second)
    client.download_upload.return_value = b"first"
    with patch("elab_doc_sync.cli.ELabFTWClient", return_value=client):
        assert cmd_pull(args(force=True)) == 0
        image = root / "docs/images/items_1_image.png"
        image.write_bytes(b"local edit")
        remote[1]["body"] = remote[1]["body"].replace("blob100", "blob101")
        assert cmd_pull(args()) == 1
    assert image.read_bytes() == b"local edit" and not (root / RECOVERY).exists()
    client.delete_upload.assert_not_called()


def test_push_does_not_delete_an_unreferenced_same_name_upload(project):
    from hashlib import sha256
    root, client, remote, syncer, _ = project
    uploads = _stateful_uploads(client)
    asset = root / "docs/data.csv"
    asset.write_bytes(b"old")
    (root / "docs/a.md").write_text("[data](data.csv)")
    assert syncer.sync() == 1
    other = dict(uploads[1][0], id=777, long_name="independent", hash=sha256(b"unrelated").hexdigest())
    uploads[1].append(other)
    asset.write_bytes(b"new")
    assert syncer.sync(force=True) == 1
    assert other in uploads[1]
    assert len(uploads[1]) == 2
    client.delete_upload.assert_called_once_with("items", 1, 100)


def test_local_asset_edit_is_not_overwritten_by_remote_change(project):
    root, client, remote, syncer, args = project
    images = root / "docs/images"
    images.mkdir()
    image = images / "items_1_picture.png"
    image.write_bytes(b"original image")
    doc = root / "docs/a.md"
    doc.write_text("base\n\n![image](images/items_1_picture.png)")
    _stateful_uploads(client)
    assert syncer.sync() == 1
    image.write_bytes(b"local image")
    doc.write_text(doc.read_text().replace("base", "local"))
    remote[1]["body"] = remote[1]["body"].replace("base", "remote")
    assert syncer.inspect("a.md", 1)["state"] == "競合"
    with patch("elab_doc_sync.cli.ELabFTWClient", return_value=client):
        assert cmd_pull(args()) == 1
    assert image.read_bytes() == b"local image"
    client.download_upload.assert_not_called()


def test_restore_cannot_silently_forget_created_entity(project):
    root, client, remote, syncer, args = project
    (root / 'docs/a.md').write_text('local')
    backup_id = snapshot(root, syncer.backup_paths(), 'before first push')
    assert syncer.sync() == 1
    restore(root, backup_id)
    with pytest.raises(ConflictError, match='作成記録'):
        syncer.sync()
    assert client.create_item.call_count == 1
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        cmd_link(args(entity_id=1, file='a.md'))
    assert syncer.sync() == 0


def test_unknown_post_can_be_resolved_as_new(project):
    root, client, remote, syncer, args = project
    (root / 'docs/a.md').write_text('local')
    create = client.create_item.side_effect
    client.create_item.side_effect = requests.Timeout()
    with pytest.raises(requests.Timeout):
        syncer.sync()
    client.create_item.side_effect = create
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        cmd_link(args(entity_id=None, file='a.md', new=True))
    assert syncer.sync() == 1
    assert len(remote) == 1


def test_successful_entity_is_not_repeated_after_another_fails(project):
    root, client, remote, syncer, args = project
    (root / 'docs/a.md').write_text('a')
    (root / 'docs/b.md').write_text('b')
    update = client.update_item.side_effect
    def fail_second(eid, **kw):
        if eid == 2:
            raise requests.Timeout()
        update(eid, **kw)
    client.update_item.side_effect = fail_second
    assert syncer.sync() == 1
    assert syncer.failures == 1
    client.update_item.side_effect = update
    client.update_item.reset_mock()
    assert syncer.sync() == 1
    assert [c.args[0] for c in client.update_item.call_args_list] == [2]
    assert client.create_item.call_count == 2


def test_damaged_backup_is_rejected_before_any_write(tmp_path):
    note = tmp_path / 'a.md'
    note.write_text('before')
    backup_id = snapshot(tmp_path, [note], 'test')
    note.write_text('after')
    manifest = json.loads((tmp_path / BACKUPS / backup_id / 'manifest.json').read_text(encoding='utf-8'))
    blob = manifest['files']['a.md']['sha256']
    (tmp_path / BACKUPS / backup_id / blob).write_bytes(b'corrupted')
    with pytest.raises(ValueError, match='破損'):
        restore(tmp_path, backup_id)
    assert note.read_text(encoding='utf-8') == 'after'


def test_symlink_replaced_after_backup_is_not_followed(tmp_path):
    note = tmp_path / 'a.md'
    outside = tmp_path / 'outside.md'
    note.write_text('before')
    outside.write_text('must preserve')
    backup_id = snapshot(tmp_path, [note], 'test')
    note.unlink()
    try:
        note.symlink_to(outside)
    except OSError:
        pytest.skip('symlink creation unavailable')
    with pytest.raises(ValueError, match='シンボリックリンク'):
        restore(tmp_path, backup_id)
    assert outside.read_text(encoding='utf-8') == 'must preserve'


def test_profile_change_blocks_force_push(project):
    root, client, remote, syncer, args = push_note(project)
    client.base_url = 'https://other.test'
    assert syncer.sync(force=True) == 0
    assert syncer.failures == 1
    assert client.update_item.call_count == 1


def test_pull_same_id_on_two_profiles_requires_target(project):
    root, client, remote, syncer, args = push_note(project)
    cfg_path = root / '.elab-sync.yaml'
    cfg = yaml.safe_load(cfg_path.read_text(encoding='utf-8'))
    cfg['profiles'] = {'other': {'url': 'https://other.test', 'api_key': 'OTHER-SECRET'}}
    cfg['targets'].append({'title': 'Other', 'docs_dir': 'other', 'id_file': '.other/default.id', 'profile': 'other'})
    cfg_path.write_text(yaml.safe_dump(cfg))
    (root / '.other').mkdir()
    (root / '.other/mapping.json').write_text('{"other.md": 1}')
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        with pytest.raises(ValueError, match='複数接続先'):
            cmd_pull(args(id=[1], entity='items'))
        assert cmd_pull(args(id=[1], entity='items', target='T')) == 0


def test_cli_exit_code_signals_conflict(project):
    import sys
    root, client, remote, syncer, args = push_note(project)
    (root / 'docs/a.md').write_text('local')
    remote[1]['body'] = 'remote'
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client), patch.object(sys, 'argv', ['esync', 'push', '-c', str(root / '.elab-sync.yaml')]):
        with pytest.raises(SystemExit) as exc:
            main()
    assert exc.value.code == 1
    assert remote[1]['body'] == 'remote'


def test_legacy_hash_migration_keeps_baseline(project):
    root, client, remote, syncer, args = project
    (root / 'docs/a.md').write_text('local')
    remote[1] = {'id': 1, 'body': 'local', 'title': 'a', 'content_type': 2}
    legacy = root / '.elab-sync-ids'
    legacy.mkdir()
    (legacy / 'mapping.json').write_text('{"a.md": 1}')
    syncer._save_hash('a.md', 'local')
    syncer._save_remote_hash('a.md', 'local')
    assert syncer._load_mapping(migrate=False) == {'a.md': 1}
    assert not syncer.mapping_file.exists()
    assert syncer.inspect('a.md', 1)['state'] == '最新'
    assert syncer.sync() == 0
    assert syncer.mapping_file.exists()
    assert client.create_item.call_count == 0


def test_nested_document_asset_change_is_detected(project):
    root, client, remote, syncer, args = project
    syncer.target.pattern = '**/*.md'
    (root / 'docs/sub').mkdir()
    (root / 'docs/sub/a.md').write_text('![picture](photo.png)')
    (root / 'docs/sub/photo.png').write_bytes(b'original')
    _stateful_uploads(client)
    assert syncer.sync() == 1
    (root / 'docs/sub/photo.png').write_bytes(b'edited')
    assert syncer.inspect('a.md', 1)['state'] == '送信待ち'
    assert syncer.sync() == 1


def test_body_format_change_is_sent_without_force(project):
    root, client, remote, syncer, args = push_note(project, '# Title')
    syncer.target.body_format = 'html'
    assert syncer.inspect('a.md', 1)['state'] == '送信待ち'
    assert syncer.sync() == 1
    assert remote[1]['content_type'] == 1
    assert '<h1' in remote[1]['body']
    assert syncer.inspect('a.md', 1)['state'] == '最新'


@pytest.mark.parametrize('remote_field,changed_value', [('category', 99), ('tags', ['other-user'])])
def test_resume_stops_after_remote_metadata_change(project, remote_field, changed_value):
    root, client, remote, syncer, args = push_note(project)
    (root / 'docs/a.md').write_text('local edit')
    update = client.update_item.side_effect
    def apply_then_fail(eid, **kw):
        update(eid, **kw)
        raise requests.Timeout('response lost')
    client.update_item.side_effect = apply_then_fail
    assert syncer.sync() == 0
    remote[1][remote_field] = changed_value
    client.update_item.side_effect = update
    client.update_item.reset_mock()
    assert syncer.sync() == 0
    assert syncer.failures == 1
    client.update_item.assert_not_called()
    assert remote[1][remote_field] == changed_value


def test_resume_stops_after_remote_attachment_change(project):
    root, client, remote, syncer, args = push_note(project)
    (root / 'docs/a.md').write_text('local edit')
    update = client.update_item.side_effect
    client.update_item.side_effect = requests.Timeout()
    assert syncer.sync() == 0
    client.list_uploads.return_value = [{'id': 77, 'real_name': 'external.csv', 'hash': 'changed'}]
    client.update_item.side_effect = update
    client.update_item.reset_mock()
    assert syncer.sync() == 0
    client.update_item.assert_not_called()


@pytest.mark.parametrize('syntax', ['![image]({})', '[video]({})', '[file]({})'])
def test_outside_asset_reference_never_uploads(project, syntax):
    from elab_doc_sync.sync import _rewrite_images, _rewrite_videos, _rewrite_file_links
    root, client, remote, syncer, args = project
    suffix = '.png' if 'image' in syntax else '.mp4' if 'video' in syntax else '.txt'
    outside = root.parent / ('outside' + suffix)
    outside.write_bytes(b'private bytes')
    handler = _rewrite_images if 'image' in syntax else _rewrite_videos if 'video' in syntax else _rewrite_file_links
    try:
        with pytest.raises(ValueError, match='プロジェクト外'):
            handler(syntax.format('../../' + outside.name), 'items', 1, client, root / 'docs', root, strict=True)
        client.upload_file.assert_not_called()
    finally:
        outside.unlink()


def test_hidden_project_configuration_never_uploads(project):
    from elab_doc_sync.sync import _rewrite_file_links
    root, client, remote, syncer, args = project
    with pytest.raises(ValueError, match='隠しファイル'):
        _rewrite_file_links('[config](../.elab-sync.yaml)', 'items', 1, client, root / 'docs', root, strict=True)
    client.upload_file.assert_not_called()


def test_clone_preview_does_not_create_project(project, monkeypatch):
    from elab_doc_sync.cli import cmd_clone
    root, client, remote, syncer, args = push_note(project)
    monkeypatch.setenv('ELABFTW_API_KEY', 'test-key')
    clone_root = root / 'clone'
    before = client.download_upload.call_count
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        assert cmd_clone(args(url=client.base_url, id=[1], entity='items', dir=str(clone_root), no_verify=False, dry_run=True)) == 0
    assert not clone_root.exists()
    assert client.download_upload.call_count == before


def test_unresolved_local_operation_cannot_be_replaced(tmp_path):
    note = tmp_path / 'a.md'
    note.write_text('before')
    with pytest.raises(RuntimeError):
        with local_transaction(tmp_path, [note], 'first'):
            note.write_text('partial')
            raise RuntimeError('interrupted')
    pending = (tmp_path / RECOVERY).read_bytes()
    with pytest.raises(RuntimeError, match='未完了'):
        with local_transaction(tmp_path, [note], 'second'):
            pytest.fail('must not start')
    assert (tmp_path / RECOVERY).read_bytes() == pending


def test_external_attachment_directory_is_rejected_before_post(project):
    root, client, remote, syncer, args = project
    outside = root.parent / 'external-attachments'
    outside.mkdir(exist_ok=True)
    note = outside / 'private.csv'
    note.write_bytes(b'private')
    syncer.target.attachments_dir = str(outside)
    (root / 'docs/a.md').write_text('note')
    try:
        with pytest.raises(ValueError, match='プロジェクト外'):
            syncer.sync()
        client.create_item.assert_not_called()
        client.upload_file.assert_not_called()
    finally:
        note.unlink()
        outside.rmdir()


def test_concurrent_category_change_after_our_patch_is_not_adopted(project):
    root, client, remote, syncer, args = push_note(project)
    syncer.target.category = 10
    def override_category(entity, eid, **fields):
        remote[eid].update(fields)
        remote[eid]['category'] = 99
    client.patch_entity.side_effect = override_category
    assert syncer.sync() == 0
    assert syncer.failures == 1
    assert remote[1]['category'] == 99
    assert syncer.inspect('a.md', 1)['state'] == '競合'
    assert syncer._pending()


def test_concurrent_tag_change_after_our_add_is_not_adopted(project):
    root, client, remote, syncer, args = push_note(project)
    syncer.target.tags = ['ours']
    def add_then_other_user(entity, eid, tag):
        remote[eid]['tags'] = [tag, 'third-party']
    client.add_tag.side_effect = add_then_other_user
    assert syncer.sync() == 0
    assert syncer.failures == 1
    assert syncer.inspect('a.md', 1)['state'] == '競合'
    assert syncer._pending()


def test_expected_category_and_tag_changes_complete(project):
    root, client, remote, syncer, args = push_note(project)
    syncer.target.category = 10
    syncer.target.tags = ['ours']
    assert syncer.sync() == 1
    assert remote[1]['category'] == 10
    assert remote[1]['tags'] == ['ours']
    assert syncer.inspect('a.md', 1)['state'] == '最新'


def test_force_push_with_unlisted_current_category_succeeds(project):
    # カテゴリ一覧に出ない（権限なし）カテゴリが既に付いている文書でも --force push が通る
    from elab_doc_sync.client import ELabFTWClient
    root, client, remote, syncer, args = push_note(project)
    remote[1].update(category=64, category_title='SPECIFICATION')
    syncer.target.category = 'SPECIFICATION'
    client.list_categories.return_value = [{'id': 65, 'title': 'OTHER'}]
    client.resolve_category_id.side_effect = lambda entity, category, current=None: \
        ELabFTWClient.resolve_category_id(client, entity, category, current=current)
    (root / 'docs/a.md').write_text('changed')
    assert syncer.sync(force=True) == 1
    assert syncer.failures == 0
    assert not syncer._pending()
    assert remote[1]['category'] == 64
    assert not any(c.kwargs.get('category') for c in client.patch_entity.call_args_list)


def _real_category_resolution(client, listed):
    from elab_doc_sync.client import ELabFTWClient
    client.list_categories.return_value = listed
    client.resolve_category_id.side_effect = lambda entity, category, current=None: \
        ELabFTWClient.resolve_category_id(client, entity, category, current=current)


def test_unresolvable_category_skips_before_body_update(project, capsys):
    root, client, remote, syncer, args = push_note(project)
    syncer.target.category = 'SPECIFICATION'
    _real_category_resolution(client, [{'id': 65, 'title': 'OTHER'}])
    (root / 'docs/a.md').write_text('changed')
    (root / 'docs/b.md').write_text('new')
    assert syncer.sync(force=True) == 0
    out = capsys.readouterr().out
    assert '数字で指定' in out and 'eLabFTW は変更していません' in out
    assert syncer.failures == 2
    assert remote[1]['body'] == 'original'
    assert len(remote) == 1 and client.create_item.call_count == 1
    assert not syncer._pending()
    assert client.list_categories.call_count == 1


def _patch_with_category_titles(client, remote, titles):
    def patch_entity(entity, eid, **kw):
        remote[eid].update(kw)
        if 'category' in kw:
            remote[eid]['category_title'] = titles[kw['category']]
    client.patch_entity.side_effect = patch_entity


def test_unlisted_category_resolved_from_another_document_of_target(project):
    # 一覧 API に出ないカテゴリでも、同じターゲットの別文書が持っていればその ID を使う
    root, client, remote, syncer, args = project
    _patch_with_category_titles(client, remote, {64: 'SPECIFICATION'})
    syncer.target.category = 64
    (root / 'docs/a.md').write_text('original')
    assert syncer.sync() == 1
    syncer.target.category = 'SPECIFICATION'
    _real_category_resolution(client, [{'id': 65, 'title': 'OTHER'}])
    (root / 'docs/b.md').write_text('new')
    assert syncer.sync() == 2
    assert syncer.failures == 0
    assert remote[2]['category'] == 64
    client.list_categories.assert_not_called()


def test_ambiguous_category_title_across_documents_uses_list_api(project, capsys):
    root, client, remote, syncer, args = project
    _patch_with_category_titles(client, remote, {64: 'SPEC', 70: 'SPEC'})
    syncer.target.category = 64
    (root / 'docs/a.md').write_text('first')
    assert syncer.sync() == 1
    syncer.target.category = 70
    (root / 'docs/b.md').write_text('second')
    assert syncer.sync() == 2
    # 他のユーザーが a を同名の別カテゴリに戻し、それを同期済みとして取り込んだ状態
    remote[1].update(category=64, category_title='SPEC')
    syncer._save_baseline('a.md', 'first', client.get_item(1), [])
    syncer.target.category = 'SPEC'
    _real_category_resolution(client, [])
    (root / 'docs/c.md').write_text('new')
    assert syncer.sync() == 0
    assert syncer.failures == 3
    assert client.list_categories.call_count == 1
    assert '[c] カテゴリ未解決のためスキップ' in capsys.readouterr().out
    assert 3 not in remote


def test_unchanged_metadata_documents_sync_when_category_unresolvable(project):
    # 前回はカテゴリ名を解決できた（一覧に出ていた）が、今回は一覧に出ない場合
    root, client, remote, syncer, args = project
    syncer.target.category = 'SPECIFICATION'
    _real_category_resolution(client, [{'id': 64, 'title': 'SPECIFICATION'}])
    (root / 'docs/a.md').write_text('original')
    assert syncer.sync() == 1
    client.list_categories.reset_mock()
    client.list_categories.return_value = []
    (root / 'docs/a.md').write_text('changed')
    assert syncer.sync() == 1
    assert remote[1]['body'] == 'changed'
    client.list_categories.assert_not_called()
    # 新規文書が混ざると解決を試み、新規文書だけスキップする
    (root / 'docs/a.md').write_text('changed again')
    (root / 'docs/b.md').write_text('new')
    assert syncer.sync() == 1
    assert syncer.failures == 1
    assert remote[1]['body'] == 'changed again'
    assert 2 not in remote and 'b.md' not in syncer._load_mapping()
    assert client.list_categories.call_count == 1


def test_category_change_at_final_read_is_not_adopted(project):
    root, client, remote, syncer, args = push_note(project)
    syncer.target.category = 10
    calls_after_patch = 0
    get = client.get_item.side_effect
    def get_with_late_change(eid):
        nonlocal calls_after_patch
        if remote[eid].get('category') == 10:
            calls_after_patch += 1
            if calls_after_patch == 2:
                remote[eid]['category'] = 99
        return get(eid)
    client.get_item.side_effect = get_with_late_change
    assert syncer.sync() == 0
    assert remote[1]['category'] == 99
    assert syncer._pending()


@pytest.mark.parametrize('old_tags', [None, 'a|b', [{'id': 1, 'tag': 'a'}, {'id': 2, 'tag': 'b'}]])
def test_old_state_metadata_is_normalized_without_writing(project, old_tags):
    root, client, remote, syncer, args = push_note(project)
    remote[1]['category'] = 10
    remote[1]['tags'] = [] if old_tags is None else ['a', 'b']
    path = syncer.hash_dir / 'a.md.state.json'
    state = json.loads(path.read_text(encoding='utf-8'))
    state['remote']['category'] = '10'
    state['remote']['tags'] = old_tags
    path.write_text(json.dumps(state))
    before = path.read_bytes()
    assert syncer.inspect('a.md', 1)['state'] == '最新'
    assert path.read_bytes() == before
    (root / 'docs/a.md').write_text('local edit')
    assert syncer.inspect('a.md', 1)['state'] == '送信待ち'
    assert syncer.sync() == 1
    assert remote[1]['body'] == 'local edit'


@pytest.mark.parametrize('old_tags', [None, 'a|b'])
def test_old_pending_guard_resumes_without_false_conflict(project, old_tags):
    root, client, remote, syncer, args = push_note(project)
    remote[1]['category'] = 10
    remote[1]['tags'] = [] if old_tags is None else ['a', 'b']
    syncer._save_baseline('a.md', 'original', client.get_item(1), [])
    (root / 'docs/a.md').write_text('local edit')
    update = client.update_item.side_effect
    client.update_item.side_effect = requests.Timeout()
    assert syncer.sync() == 0
    path = syncer.hash_dir / 'pending.json'
    pending = json.loads(path.read_text(encoding='utf-8'))
    pending['a.md']['guard']['category'] = '10'
    pending['a.md']['guard']['tags'] = old_tags
    path.write_text(json.dumps(pending))
    client.update_item.side_effect = update
    assert syncer.sync() == 1
    assert client.create_item.call_count == 1
    assert not syncer._pending()


@pytest.mark.parametrize("tags", [None, "", [], [None]])
def test_untagged_article_pull_then_push(project, tags):
    root, client, remote, syncer, args = project
    remote[42] = {"id": 42, "title": "untagged", "body": "remote body", "content_type": 2, "tags": tags}
    # Exercise ID-based dispatch with multiple targets and no tag match.
    cfg = root / '.elab-sync.yaml'
    raw = yaml.safe_load(cfg.read_text(encoding='utf-8'))
    raw['targets'].append({'title': 'Other', 'docs_dir': 'other', 'tags': ['other']})
    cfg.write_text(yaml.safe_dump(raw))
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        assert cmd_pull(args(id=[42], entity='items', auto=True)) == 0
    note = root / 'docs/untagged.md'
    assert note.read_text(encoding='utf-8').strip() == 'remote body'
    note.write_text('local edit')
    assert syncer.sync() == 1
    assert remote[42]['body'] == 'local edit'
    assert syncer.inspect('untagged.md', 42)['state'] == '最新'


def test_push_adds_first_tag_when_tags_endpoint_returns_null(project):
    root, client, remote, syncer, args = project
    (root / 'docs/a.md').write_text('body')
    syncer.target.tags = ['first']
    client.get_tags.side_effect = lambda entity, eid: None
    assert syncer.sync() == 1
    client.add_tag.assert_called_once_with('items', 1, 'first')
    assert syncer.inspect('a.md', 1)['state'] == '最新'


# ── v1.0.2: eLabFTW の本文書き換え・変更理由の表示・古い版の添付 ──


def _rewrite_quotes_on_save(remote):
    """eLabFTW が保存時に行頭の > を &gt; にする挙動を模す。"""
    def update(eid, **kw):
        if 'body' in kw:
            kw['body'] = kw['body'].replace('> ', '&gt; ')
        remote[eid].update(kw)
    return update


def test_interrupted_sync_resumes_when_elabftw_rewrote_body(project):
    root, client, remote, syncer, args = push_note(project)
    client.update_item.side_effect = _rewrite_quotes_on_save(remote)
    syncer.target.category = 10
    client.patch_entity.side_effect = RuntimeError('category PATCH failed')
    (root / 'docs/a.md').write_text('> **注意:** quoted', encoding='utf-8')
    assert syncer.sync() == 0
    assert syncer._pending()['a.md']['stored']['body'] == '&gt; **注意:** quoted'
    client.patch_entity.side_effect = lambda entity, eid, **kw: remote[eid].update(kw)
    assert syncer.sync() == 1
    assert not syncer._pending()
    assert remote[1]['category'] == 10
    assert syncer.inspect('a.md', 1)['state'] == '最新'


def test_pull_unescapes_markdown_stored_by_elabftw(project):
    root, client, remote, syncer, args = push_note(project)
    remote[1]['body'] = ('&gt; **注意:** quoted\n\n```sql\nWHERE n &gt;= 1\n```\n\n'
                         '```mermaid\nA --&gt; B\n```\n\n`cmd 2&gt;/dev/null &amp;&amp; next`')
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        assert cmd_pull(args()) == 0
    assert (root / 'docs/a.md').read_text(encoding='utf-8').strip() == (
        '> **注意:** quoted\n\n```sql\nWHERE n >= 1\n```\n\n'
        '```mermaid\nA --> B\n```\n\n`cmd 2>/dev/null && next`')
    assert syncer.inspect('a.md', 1)['state'] == '最新'


def test_push_reports_angle_brackets_dropped_by_elabftw(project, capsys):
    root, client, remote, syncer, args = project
    def update(eid, **kw):
        if 'body' in kw:
            kw['body'] = re.sub(r'<[^<>\n]*>', '', kw['body']).replace('>', '&gt;')
        remote[eid].update(kw)
    client.update_item.side_effect = update
    (root / 'docs/a.md').write_text('| ids | array<string> |\n\nA --> B\n\npip install /wheels/<pkg>.whl',
                                    encoding='utf-8')
    with patch("elab_doc_sync.cli.ELabFTWClient", return_value=client):
        result = run_push(args(prune_attachments=False), echo=print)
    assert result.data["updated"] == result.data["failed"] == 1
    assert any("本文の <…> を削除" in line for line in result.warnings)
    out = capsys.readouterr().out
    assert 'eLabFTW が本文の <…> を削除しました: <string>, <pkg>' in out
    assert '-->' not in out.split('削除しました')[1]
    assert syncer.inspect('a.md', 1)['state'] == '送信待ち'


def test_pull_after_dropped_angle_brackets_keeps_local_original(project):
    root, client, remote, syncer, args = project
    def update(eid, **kw):
        if 'body' in kw:
            kw['body'] = re.sub(r'<[^<>\n]*>', '', kw['body'])
        remote[eid].update(kw)
    client.update_item.side_effect = update
    (root / 'docs/a.md').write_text('ids: array<string>\n\nmemo', encoding='utf-8')
    syncer.sync()
    remote[1]['body'] = 'ids: array\n\nmemo edited'
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        assert cmd_pull(args()) == 0
    assert (root / 'docs/a.md').read_text(encoding='utf-8').strip() == 'ids: array<string>\n\nmemo edited'


def test_literal_entity_in_local_survives_merge(project):
    root, client, remote, syncer, args = project
    client.update_item.side_effect = lambda eid, **kw: remote[eid].update(
        {**kw, 'body': _html.escape(kw['body'], quote=False)} if 'body' in kw else kw)
    (root / 'docs/a.md').write_text('literal: &gt;\n\nmemo', encoding='utf-8')
    assert syncer.sync() == 1
    assert syncer.inspect('a.md', 1)['state'] == '最新'
    (root / 'docs/a.md').write_text('literal: >\n\nmemo', encoding='utf-8')
    remote[1]['body'] = _html.escape('literal: &lt;\n\nmemo', quote=False)
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        assert cmd_pull(args()) == 1
    assert '<<<<<<<' in (root / 'docs/a.md').read_text(encoding='utf-8')


def test_base_format_follows_remote_after_body_format_change(project):
    root, client, remote, syncer, args = project
    client.update_item.side_effect = lambda eid, **kw: remote[eid].update(
        {**kw, 'body': _html.escape(kw['body'], quote=False)} if 'body' in kw else kw)
    (root / 'docs/a.md').write_text('literal: >\n\nmemo', encoding='utf-8')
    assert syncer.sync() == 1
    cfg = root / '.elab-sync.yaml'
    raw = yaml.safe_load(cfg.read_text())
    raw['targets'][0]['body_format'] = 'html'
    cfg.write_text(yaml.safe_dump(raw))
    (root / 'docs/a.md').write_text('literal: &gt;\n\nmemo', encoding='utf-8')
    remote[1]['body'] = _html.escape('literal: >\n\nmemo edited', quote=False)
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        assert cmd_pull(args()) == 0
    assert (root / 'docs/a.md').read_text(encoding='utf-8').strip() == 'literal: &gt;\n\nmemo edited'


def test_escaped_base_from_older_version_merges_cleanly(project):
    root, client, remote, syncer, args = project
    client.update_item.side_effect = _rewrite_quotes_on_save(remote)
    (root / 'docs/a.md').write_text('> quoted\n\nlocal', encoding='utf-8')
    assert syncer.sync() == 1
    (syncer.hash_dir / 'a.md.base').write_text('&gt; quoted\n\nlocal', encoding='utf-8')
    (root / 'docs/a.md').write_text('> quoted\n\nlocal edited', encoding='utf-8')
    remote[1]['body'] = '&gt; quoted remote\n\nlocal'
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        assert cmd_pull(args()) == 0
    assert (root / 'docs/a.md').read_text(encoding='utf-8').strip() == '> quoted remote\n\nlocal edited'


def test_push_does_not_warn_when_only_escaped(project, capsys):
    root, client, remote, syncer, args = project
    client.update_item.side_effect = _rewrite_quotes_on_save(remote)
    (root / 'docs/a.md').write_text('> quoted <br>', encoding='utf-8')
    assert syncer.sync() == 1
    assert syncer.failures == 0
    assert '削除しました' not in capsys.readouterr().out


def test_blocked_resume_names_the_changed_fields(project, capsys):
    root, client, remote, syncer, args = push_note(project)
    syncer.target.category = 10
    client.patch_entity.side_effect = RuntimeError('category PATCH failed')
    (root / 'docs/a.md').write_text('changed')
    assert syncer.sync() == 0
    remote[1]['body'] = 'third party'
    remote[1]['tags'] = ['other']
    capsys.readouterr()
    assert syncer.sync() == 0
    out = capsys.readouterr().out
    assert '自動では再開しません' in out
    assert 'esync push --force docs/a.md' in out and 'esync pull --id 1 --entity items --force' in out
    assert '前回の同期記録と異なる項目: 本文, タグ' in out


def test_status_and_diff_show_remote_metadata_changes(project, capsys):
    from elab_doc_sync.cli import cmd_diff
    root, client, remote, syncer, args = push_note(project)
    remote[1]['body'] = 'original\nremote line'
    remote[1]['tags'] = ['added']
    remote[1]['category'] = 7
    client.list_uploads.return_value = [{'id': 5, 'real_name': 'x.png', 'long_name': 'blob5', 'hash': 'h'}]
    capsys.readouterr()
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        cmd_status(args())
        status_out = capsys.readouterr().out
        cmd_diff(args())
        diff_out = capsys.readouterr().out
    assert '取得待ち' in status_out
    assert 'eLabFTW 側の変更: 本文, カテゴリ, タグ, 添付' in status_out
    assert 'eLabFTW 側の変更（前回の同期 → 現在の eLabFTW）' in diff_out
    assert 'カテゴリ: なし → #7' in diff_out
    assert 'タグ: +added' in diff_out
    assert '添付追加: x.png (#5)' in diff_out
    assert '+remote line' in diff_out


def _stateful_uploads(client):
    import hashlib
    uploads = {}
    def upload(entity, eid, path):
        source = Path(path)
        content = source.read_bytes()
        uid = sum(len(v) for v in uploads.values()) + 100
        uploads.setdefault(eid, []).append({'id': uid, 'real_name': source.name, 'long_name': f'blob{uid}', 'storage': '1',
                                            'filesize': len(content), 'hash': hashlib.sha256(content).hexdigest()})
        return {'id': uid, 'created': True, 'url': f'https://example.test/app/download.php?f=blob{uid}&name={source.name}&storage=1'}
    def delete(entity, eid, uid):
        uploads[eid] = [u for u in uploads[eid] if u['id'] != uid]
    client.upload_file.side_effect = upload
    client.delete_upload.side_effect = delete
    client.list_uploads.side_effect = lambda entity, eid: copy.deepcopy(uploads.get(eid, []))
    return uploads


def test_replaced_image_old_version_is_deleted_after_successful_push(project):
    root, client, remote, syncer, args = project
    uploads = _stateful_uploads(client)
    (root / 'docs/picture.png').write_bytes(b'old image')
    (root / 'docs/a.md').write_text('![image](picture.png)')
    assert syncer.sync() == 1
    old_id = uploads[1][0]['id']
    (root / 'docs/picture.png').write_bytes(b'new image, longer')
    assert syncer.sync() == 1
    assert [u['real_name'] for u in uploads[1]] == ['picture.png']
    assert uploads[1][0]['id'] != old_id
    assert f"blob{uploads[1][0]['id']}" in remote[1]['body']
    assert syncer.inspect('a.md', 1)['state'] == '最新'


def test_failed_push_keeps_old_image_version(project):
    root, client, remote, syncer, args = project
    uploads = _stateful_uploads(client)
    (root / 'docs/picture.png').write_bytes(b'old image')
    (root / 'docs/a.md').write_text('![image](picture.png)')
    assert syncer.sync() == 1
    (root / 'docs/picture.png').write_bytes(b'new image, longer')
    syncer.target.category = 10
    client.patch_entity.side_effect = RuntimeError('category PATCH failed')
    assert syncer.sync() == 0
    assert len(uploads[1]) == 2
    client.delete_upload.assert_not_called()


def test_old_version_referenced_by_upload_id_is_kept(project):
    root, client, remote, syncer, args = project
    uploads = _stateful_uploads(client)
    (root / 'docs/picture.png').write_bytes(b'old image')
    (root / 'docs/a.md').write_text('![image](picture.png)')
    assert syncer.sync() == 1
    old_id = uploads[1][0]['id']
    (root / 'docs/picture.png').write_bytes(b'new image, longer')
    (root / 'docs/a.md').write_text(f'![image](picture.png)\n\n[旧版](https://example.test/api/v2/items/1/uploads/{old_id})', encoding='utf-8')
    assert syncer.sync() == 1
    assert old_id in [u['id'] for u in uploads[1]]
    client.delete_upload.assert_not_called()


def test_network_failure_after_deleting_old_version_can_resume(project):
    root, client, remote, syncer, args = project
    uploads = _stateful_uploads(client)
    (root / 'docs/picture.png').write_bytes(b'old image')
    (root / 'docs/a.md').write_text('![image](picture.png)')
    assert syncer.sync() == 1
    (root / 'docs/picture.png').write_bytes(b'new image, longer')
    get = client.get_item.side_effect
    failed = []
    def get_failing_once_after_delete(eid):
        if client.delete_upload.called and not failed:
            failed.append(True)
            raise requests.ConnectionError('lost')
        return get(eid)
    client.get_item.side_effect = get_failing_once_after_delete
    assert syncer.sync() == 0
    assert syncer._pending()['a.md']['deleting']
    assert len(uploads[1]) == 1
    client.get_item.side_effect = get
    assert syncer.sync() == 1
    assert not syncer._pending()
    assert [u['real_name'] for u in uploads[1]] == ['picture.png']
    assert syncer.inspect('a.md', 1)['state'] == '最新'


def test_change_to_pending_deletion_candidate_blocks_resume(project, capsys):
    root, client, remote, syncer, args = project
    uploads = _stateful_uploads(client)
    (root / 'docs/picture.png').write_bytes(b'old image')
    (root / 'docs/a.md').write_text('![image](picture.png)')
    assert syncer.sync() == 1
    (root / 'docs/picture.png').write_bytes(b'new image, longer')
    client.delete_upload.side_effect = requests.ConnectionError('lost')
    get = client.get_item.side_effect
    failed = []
    def get_failing_once_after_delete(eid):
        if client.delete_upload.called and not failed:
            failed.append(True)
            raise requests.ConnectionError('lost')
        return get(eid)
    client.get_item.side_effect = get_failing_once_after_delete
    assert syncer.sync() == 0
    client.get_item.side_effect = get
    candidate = syncer._pending()['a.md']['deleting'][0]
    next(u for u in uploads[1] if u['id'] == candidate)['hash'] = 'changed by someone'
    capsys.readouterr()
    assert syncer.sync() == 0
    out = capsys.readouterr().out
    assert '自動では再開しません' in out
    assert 'esync push --force docs/a.md' in out and 'esync pull --id 1 --entity items --force' in out
    assert '添付' in out


# ── v1.0.3: 別PCでの pull とターゲットをまたぐ文書間リンク ──

def _two_target_project(root):
    """docs/ と reports/ の2ターゲット構成にする。"""
    cfg = root / '.elab-sync.yaml'
    raw = yaml.safe_load(cfg.read_text(encoding='utf-8'))
    raw['targets'].append({'title': 'R', 'docs_dir': 'reports', 'id_file': '.ids/reports/default.id', 'body_format': 'md'})
    cfg.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding='utf-8')
    (root / 'reports').mkdir()
    return cfg


def test_push_resolves_encoded_link_to_other_target(project):
    from elab_doc_sync.cli import cmd_sync
    root, client, remote, syncer, args = project
    _two_target_project(root)
    (root / 'docs/仕様.md').write_text('spec', encoding='utf-8')
    # エディタがファイル名を URL エンコードしたリンク
    (root / 'reports/週報.md').write_text('[仕様](../docs/%E4%BB%95%E6%A7%98.md#intro)', encoding='utf-8')
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        assert cmd_sync(args(prune_attachments=False)) == 0
    spec_id = next(eid for eid, r in remote.items() if r['title'] == '仕様')
    report = next(r for r in remote.values() if r['title'] == '週報')
    assert report['body'] == f'[仕様](https://example.test/database.php?mode=view&id={spec_id}#intro)'


def test_pull_on_another_pc_restores_links_in_any_order(project):
    root, client, remote, syncer, args = project
    _two_target_project(root)
    remote[10] = {'id': 10, 'title': '仕様', 'body': 'spec', 'content_type': 2}
    remote[11] = {'id': 11, 'title': '週報', 'content_type': 2,
                  'body': '[仕様](https://example.test/database.php?mode=view&id=10#intro)'}
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        # リンク元を先に取得すると、リンク先はまだ追跡されていない
        assert cmd_pull(args(id=[11], entity='items', target='R')) == 0
        report = root / 'reports/週報.md'
        assert 'id=10' in report.read_text(encoding='utf-8')
        assert cmd_pull(args(id=[10], entity='items', target='T')) == 0
    assert report.read_text(encoding='utf-8').strip() == '[仕様](../docs/仕様.md#intro)'
    reports = EachDocsSyncer(client, load_config(root / '.elab-sync.yaml').targets[1], root)
    assert reports.inspect('週報.md', 11)['state'] == '最新'
    # 次の push は同じ URL に戻るので、送信不要のまま
    reports.link_syncers = [syncer, reports]
    assert reports.sync() == 0


def test_relink_after_pull_keeps_local_edits(project):
    root, client, remote, syncer, args = project
    _two_target_project(root)
    remote[10] = {'id': 10, 'title': '仕様', 'body': 'spec', 'content_type': 2}
    remote[11] = {'id': 11, 'title': '週報', 'content_type': 2,
                  'body': '[仕様](https://example.test/database.php?mode=view&id=10)'}
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        assert cmd_pull(args(id=[11], entity='items', target='R')) == 0
        report = root / 'reports/週報.md'
        edited = report.read_text(encoding='utf-8') + '追記\n'
        report.write_text(edited, encoding='utf-8')
        assert cmd_pull(args(id=[10], entity='items', target='T')) == 0
    assert report.read_text(encoding='utf-8') == edited


def test_link_targets_skip_mappings_recorded_on_another_server(project):
    root, client, remote, syncer, args = project
    (root / 'docs/a.md').write_text('a', encoding='utf-8')
    syncer._save_mapping({'a.md': 42})
    syncer._save_baseline('a.md', 'a', {'body': 'a'}, [])
    client.base_url = 'https://new.example.test'
    assert syncer.link_targets().path_for('items', 42) is None


def test_relink_backs_up_only_changed_documents(project):
    root, client, remote, syncer, args = project
    _two_target_project(root)
    (root / 'docs/unrelated.md').write_text('x', encoding='utf-8')
    remote[10] = {'id': 10, 'title': '仕様', 'body': 'spec', 'content_type': 2}
    for eid, title in ((11, 'r1'), (12, 'r2')):
        remote[eid] = {'id': eid, 'title': title, 'content_type': 2,
                       'body': '[仕様](https://example.test/database.php?mode=view&id=10)'}
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        assert cmd_pull(args(id=[11, 12], entity='items', target='R')) == 0
        before = set((root / BACKUPS).iterdir())
        assert cmd_pull(args(id=[10], entity='items', target='T')) == 0
    new = set((root / BACKUPS).iterdir()) - before
    manifests = [json.loads((d / 'manifest.json').read_text(encoding='utf-8')) for d in new if d.is_dir()]
    relink = [m for m in manifests if m['reason'] == 'pull:文書間リンクの更新']
    assert len(relink) == 1
    roots = {r['path'] for r in relink[0]['roots']}
    assert {'reports/r1.md', 'reports/r2.md'} <= roots
    assert not any(r.startswith('docs') for r in roots)


def test_pull_does_not_resolve_links_with_stale_server_mapping(project):
    root, client, remote, syncer, args = project
    (root / 'docs/a.md').write_text('a', encoding='utf-8')
    syncer._save_mapping({'a.md': 42})
    syncer._save_baseline('a.md', 'a', {'body': 'a'}, [])
    cfg = root / '.elab-sync.yaml'
    raw = yaml.safe_load(cfg.read_text(encoding='utf-8'))
    raw['elabftw']['url'] = 'https://new.example.test'
    cfg.write_text(yaml.safe_dump(raw), encoding='utf-8')
    client.base_url = 'https://new.example.test'
    remote[43] = {'id': 43, 'title': 'b', 'content_type': 2,
                  'body': '[a](https://new.example.test/database.php?mode=view&id=42)'}
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        cmd_pull(args(id=[43], entity='items'))
    assert 'id=42' in (root / 'docs/b.md').read_text(encoding='utf-8')


def test_link_targets_resolve_file_name_only_when_unique(tmp_path):
    from elab_doc_sync.sync import LinkTargets, _rewrite_local_links
    links = LinkTargets('https://example.test')
    links.add('items', 1, tmp_path / 'a/same.md')
    links.add('items', 2, tmp_path / 'b/same.md')
    links.add('experiments', 3, tmp_path / 'c/exp.md')
    links.add('items', 4, tmp_path / 'd/exp.md')
    source = tmp_path / 'r/report.md'
    # 同名の文書が複数あれば変換しない
    assert _rewrite_local_links('[x](same.md)', 'items', 'https://example.test', {'same.md': 9},
                                source=source, links=links) == '[x](same.md)'
    # 同じ entity を優先する
    assert _rewrite_local_links('[x](exp.md)', 'experiments', 'https://example.test', {},
                                source=source, links=links) == '[x](https://example.test/experiments.php?mode=view&id=3)'


def test_push_does_not_resolve_links_with_stale_server_mapping(project):
    root, client, remote, syncer, args = project
    (root / 'docs/a.md').write_text('a', encoding='utf-8')
    syncer._save_mapping({'a.md': 42})
    syncer._save_baseline('a.md', 'a', {'body': 'a'}, [])
    client.base_url = 'https://new.example.test'
    (root / 'docs/b.md').write_text('[a](./a.md)', encoding='utf-8')
    syncer.sync()
    b = next(r for r in remote.values() if r['title'] == 'b')
    assert b['body'] == '[a](./a.md)'


# ── pull 時の 3-way マージ ──


def _pull(client, args, **kw):
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        return cmd_pull(args(**kw))


def test_pull_merges_non_overlapping_edits(project):
    root, client, remote, syncer, args = push_note(project, 'one\ntwo\nthree')
    (root / 'docs/a.md').write_text('ONE\ntwo\nthree')
    remote[1]['body'] = 'one\ntwo\nTHREE'
    assert _pull(client, args) == 0
    assert (root / 'docs/a.md').read_text(encoding='utf-8').strip() == 'ONE\ntwo\nTHREE'
    assert syncer.inspect('a.md', 1)['state'] == '送信待ち'
    assert syncer.sync() == 1
    assert remote[1]['body'] == 'ONE\ntwo\nTHREE'
    assert syncer.inspect('a.md', 1)['state'] == '最新'


def test_conflict_markers_block_push_and_pull_until_resolved(project, capsys):
    root, client, remote, syncer, args = push_note(project, 'one\ntwo')
    (root / 'docs/a.md').write_text('one\nlocal')
    remote[1]['body'] = 'one\nremote'
    assert _pull(client, args) == 1
    text = (root / 'docs/a.md').read_text(encoding='utf-8')
    assert text.strip() == 'one\n<<<<<<< ローカル\nlocal\n=======\nremote\n>>>>>>> eLabFTW #1'
    assert '競合マーカーが残っている文書: 1 件' in capsys.readouterr().out
    assert syncer.inspect('a.md', 1)['state'] == '競合マーカーあり'
    assert syncer.sync(force=True) == 0 and syncer.failures == 1
    assert remote[1]['body'] == 'one\nremote'
    remote[1]['body'] = 'one\nremote again'
    assert _pull(client, args) == 1
    assert (root / 'docs/a.md').read_text(encoding='utf-8') == text
    (root / 'docs/a.md').write_text('one\nlocal and remote')
    assert syncer.sync(force=True) == 1
    assert remote[1]['body'] == 'one\nlocal and remote'


def test_force_pull_replaces_file_with_conflict_markers(project):
    root, client, remote, syncer, args = push_note(project, 'one')
    (root / 'docs/a.md').write_text('local')
    remote[1]['body'] = 'remote'
    assert _pull(client, args) == 1
    assert syncer.inspect('a.md', 1)['state'] == '競合マーカーあり'
    assert _pull(client, args, force=True) == 0
    assert (root / 'docs/a.md').read_text(encoding='utf-8').strip() == 'remote'
    assert syncer.inspect('a.md', 1)['state'] == '最新'


def test_merge_with_remote_rename_does_not_revert_remote_category(project):
    root, client, remote, syncer, args = project
    cfg = root / '.elab-sync.yaml'
    data = yaml.safe_load(cfg.read_text(encoding='utf-8'))
    data['targets'][0]['category'] = 10
    cfg.write_text(yaml.safe_dump(data))
    syncer.target.category = 10
    (root / 'docs/a.md').write_text('one')
    assert syncer.sync() == 1
    remote[1].update(title='renamed', category=20)
    (root / 'docs/a.md').write_text('local')
    assert _pull(client, args) == 0
    assert syncer.sync() == 1
    assert remote[1]['body'] == 'local'
    assert remote[1]['category'] == 20


def test_status_reports_conflict_markers(project, capsys):
    root, client, remote, syncer, args = push_note(project, 'one')
    (root / 'docs/a.md').write_text('local')
    remote[1]['body'] = 'remote'
    _pull(client, args)
    capsys.readouterr()
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        assert cmd_status(args()) == 1
    assert '競合マーカーあり' in capsys.readouterr().out


def test_documented_git_markers_are_not_conflicts(project):
    root, client, remote, syncer, args = push_note(project)
    (root / 'docs/a.md').write_text('```\n<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> branch\n```')
    assert syncer.inspect('a.md', 1)['state'] == '送信待ち'
    assert syncer.sync() == 1


def test_pull_without_recorded_base_marks_every_difference(project):
    root, client, remote, syncer, args = push_note(project, 'one\ntwo')
    (syncer.hash_dir / 'a.md.base').unlink()
    (root / 'docs/a.md').write_text('ONE\ntwo')
    remote[1]['body'] = 'one\ntwo\nthree'
    assert _pull(client, args) == 1
    text = (root / 'docs/a.md').read_text(encoding='utf-8')
    assert text.count('<<<<<<< ローカル') == 2


def test_pull_merge_dry_run_changes_nothing(project, capsys):
    root, client, remote, syncer, args = push_note(project, 'one')
    (root / 'docs/a.md').write_text('local')
    remote[1]['body'] = 'remote'
    assert _pull(client, args, dry_run=True) == 0
    assert 'ローカル編集とマージ予定' in capsys.readouterr().out
    assert (root / 'docs/a.md').read_text(encoding='utf-8') == 'local'
    assert syncer.inspect('a.md', 1)['state'] == '競合'


def test_merge_keeps_pending_metadata_changes(project):
    root, client, remote, syncer, args = push_note(project, 'one\ntwo')
    cfg = root / '.elab-sync.yaml'
    data = yaml.safe_load(cfg.read_text(encoding='utf-8'))
    data['targets'][0]['tags'] = ['ours']
    cfg.write_text(yaml.safe_dump(data))
    syncer.target.tags = ['ours']
    remote[1]['body'] = 'one\ntwo\nthree'
    assert syncer.inspect('a.md', 1)['state'] == '競合'
    assert _pull(client, args) == 0
    assert (root / 'docs/a.md').read_text(encoding='utf-8').strip() == 'one\ntwo\nthree'
    assert syncer.inspect('a.md', 1)['state'] == '送信待ち'
    assert syncer.sync() == 1
    assert remote[1]['tags'] == ['ours']


def test_merge_keeps_locally_edited_image_referenced_by_local_path(project):
    root, client, remote, syncer, args = project
    uploads = _stateful_uploads(client)
    (root / 'docs/picture.png').write_bytes(b'old image')
    (root / 'docs/a.md').write_text('![image](picture.png)\ntext')
    assert syncer.sync() == 1
    (root / 'docs/picture.png').write_bytes(b'new image, longer')
    remote[1]['body'] += '\nremote line'
    client.download_upload.return_value = b'old image'
    assert _pull(client, args) == 0
    assert (root / 'docs/a.md').read_text(encoding='utf-8').strip() == '![image](picture.png)\ntext\nremote line'
    assert (root / 'docs/picture.png').read_bytes() == b'new image, longer'
    assert syncer.sync() == 1
    assert len(uploads[1]) == 1 and uploads[1][0]['filesize'] == len(b'new image, longer')


def test_merge_does_not_overwrite_pulled_image_edited_locally(project):
    root, client, remote, syncer, args = project
    uploads = _stateful_uploads(client)
    (root / 'docs/picture.png').write_bytes(b'remote image')
    (root / 'docs/a.md').write_text('![image](picture.png)\ntext')
    assert syncer.sync() == 1
    client.download_upload.return_value = b'remote image'
    remote[1]['body'] += '\nfirst remote line'
    (root / 'docs/a.md').unlink()
    assert _pull(client, args, force=True) == 0
    pulled = root / 'docs/images' / next(p.name for p in (root / 'docs/images').iterdir())
    pulled.write_bytes(b'edited locally')
    remote[1]['body'] += '\nsecond remote line'
    assert syncer.inspect('a.md', 1)['state'] == '競合'
    assert _pull(client, args) == 0
    assert pulled.read_bytes() == b'edited locally'
    assert (root / 'docs/a.md').read_text(encoding='utf-8').strip().endswith('second remote line')


# ── diff: 前回の同期からの変更を文書ごとに表示 ──


def _diff(client, args, *argv):
    from elab_doc_sync.cli import cmd_diff
    data = {}
    if argv:
        data['files'] = [a for a in argv if not a.startswith('--regex=')]
        data['regex'] = [a.split('=', 1)[1] for a in argv if a.startswith('--regex=')] or None
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        return cmd_diff(args(**data))


def test_diff_ignores_elabftw_rewrites_since_last_sync(project, capsys):
    # eLabFTW が保存時に箇条書きの記号を書き換えても、前回の同期と比べるため差分に出ない
    root, client, remote, syncer, args = project
    client.update_item.side_effect = lambda eid, **kw: remote[eid].update(
        {**kw, **({'body': kw['body'].replace('* ', '- ')} if 'body' in kw else {})})
    (root / 'docs/a.md').write_text('* item')
    assert syncer.sync() == 1
    assert remote[1]['body'] == '- item'
    capsys.readouterr()
    assert _diff(client, args) == 0
    out = capsys.readouterr().out
    assert '━━ docs/a.md（items #1）━━' in out
    assert '状態: 最新' in out and '差分なし' in out
    assert '-* item' not in out


def test_diff_separates_local_and_remote_changes(project, capsys):
    root, client, remote, syncer, args = push_note(project, 'one\ntwo')
    (root / 'docs/a.md').write_text('ONE\ntwo')
    remote[1]['body'] = 'one\ntwo\nthree'
    capsys.readouterr()
    _diff(client, args)
    out = capsys.readouterr().out
    local_part, remote_part = out.split('eLabFTW 側の変更')
    assert 'ローカルの変更' in local_part and '+ONE' in local_part and '+three' not in local_part
    assert '+three' in remote_part and '+ONE' not in remote_part
    assert '状態: 競合' in out


def test_diff_selects_documents_like_push(project, capsys):
    root, client, remote, syncer, args = push_note(project, 'one')
    (root / 'docs/b.md').write_text('two')
    assert syncer.sync() == 1
    (root / 'docs/c.md').write_text('new')
    capsys.readouterr()
    _diff(client, args, str(root / 'docs/b.md'), str(root / 'docs/c.md'))
    out = capsys.readouterr().out
    assert 'docs/b.md' in out and 'docs/a.md' not in out
    assert '━━ docs/c.md（未追跡）━━' in out
    capsys.readouterr()
    assert _diff(client, args, '--regex=^a') == 0
    out = capsys.readouterr().out
    assert 'docs/a.md' in out and 'docs/b.md' not in out
    assert _diff(client, args, str(root / 'docs/missing.md')) == 2


def test_diff_without_synced_record_compares_directly(project, capsys):
    root, client, remote, syncer, args = push_note(project, 'one')
    (syncer.hash_dir / 'a.md.synced').unlink()
    remote[1]['body'] = '- one'
    capsys.readouterr()
    _diff(client, args)
    out = capsys.readouterr().out
    assert '前回同期時の本文が未記録のため直接比較' in out


def test_diff_reports_unsent_setting_change_without_body_diff(project, capsys):
    root, client, remote, syncer, args = push_note(project, 'one')
    cfg = root / '.elab-sync.yaml'
    data = yaml.safe_load(cfg.read_text(encoding='utf-8'))
    data['targets'][0]['tags'] = ['new-tag']
    cfg.write_text(yaml.safe_dump(data))
    capsys.readouterr()
    _diff(client, args)
    out = capsys.readouterr().out
    assert '状態: 送信待ち' in out
    assert '本文の差分なし（画像・添付ファイル、または設定' in out
    assert 'すべて最新です' not in out


# ── 状態ごとの次の操作 ──


def test_status_shows_next_action_per_state(project, capsys):
    root, client, remote, syncer, args = push_note(project, 'one')
    (root / 'docs/b.md').write_text('two')
    assert syncer.sync() == 1
    (root / 'docs/a.md').write_text('local')
    remote[1]['body'] = 'remote'
    del remote[2]
    (root / 'docs/c.md').write_text('new')
    capsys.readouterr()
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        cmd_status(args())
    out = capsys.readouterr().out
    assert '[a.md] 競合' in out and '→ 両方の変更をマージ: esync pull' in out
    assert '[b.md] リモート削除' in out and '→ 追跡をやめる（ローカルの文書は残る）: esync rm docs/b.md' in out
    assert '[c.md] 未追跡' in out and '→ eLabFTW に新規作成: esync push docs/c.md' in out


def test_push_explains_deleted_remote_and_how_to_stop_tracking(project, capsys):
    root, client, remote, syncer, args = push_note(project, 'one')
    del remote[1]
    (root / 'docs/a.md').write_text('local')
    capsys.readouterr()
    assert syncer.sync() == 0
    out = capsys.readouterr().out
    assert 'eLabFTW で記事が削除されています' in out
    assert 'esync rm docs/a.md' in out and 'esync link --new --file a.md' in out


def test_suggested_commands_resolve_deleted_remote(project):
    # 案内どおり rm → link --new → push で作り直せる
    root, client, remote, syncer, args = push_note(project, 'one')
    del remote[1]
    with patch.object(sys, 'argv', ['esync', 'rm', str(root / 'docs/a.md'), '--config', str(root / '.elab-sync.yaml')]):
        main()
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        assert cmd_link(args(file='a.md', entity_id=None, new=True)) == 0
    assert syncer.sync() == 1
    assert client.create_item.call_count == 2
    assert remote[syncer._load_mapping()['a.md']]['body'] == 'one'


def test_next_actions_quote_paths_and_name_the_target(project):
    root, client, remote, syncer, args = project
    (root / 'docs/sub').mkdir()
    (root / 'docs/sub/a; echo x.md').write_text('one')
    syncer.target.pattern = '**/*.md'
    syncer.link_syncers = [syncer, MagicMock()]
    from elab_doc_sync.sync import _shell_quote
    actions = '\n'.join(syncer.next_actions('リモート削除', 'a; echo x.md', 1))
    assert f"esync rm {_shell_quote('docs/sub/a; echo x.md')}" in actions
    assert f"esync link --new --file {_shell_quote('sub/a; echo x.md')} --target T" in actions
    assert f"esync push {_shell_quote('docs/sub/a; echo x.md')}" in actions


PS_QUOTES = "'\u2018\u2019\u201a\u201b"


def _powershell_unquote(text):
    """PowerShell の単一引用符の規則で 1 引数を読む。

    ' と ‘ ’ ‚ ‛ はどれも引用符で、引用内では 2 つ続くと 1 文字、1 つなら引用の終わり。
    """
    if text[0] not in PS_QUOTES:
        assert all(c.isascii() and (c.isalnum() or c in '_@%+=:,./\\-') for c in text)
        return text
    out, i = [], 1
    while True:
        c = text[i]
        if c in PS_QUOTES:
            if i + 1 < len(text) and text[i + 1] in PS_QUOTES:
                out.append(text[i + 1])
                i += 2
                continue
            assert i == len(text) - 1, f'引用が途中で閉じる: {text!r}'
            return ''.join(out)
        out.append(c)
        i += 1


@pytest.mark.parametrize('value', [
    'docs/a.md', 'docs/a b.md', 'docs/a; echo x.md', "docs/it's.md",
    'docs/$(Write-Output UNEXPECTED).md', 'docs/$HOME.md', 'docs/`whoami`.md', 'docs/a&b|c.md',
    'docs/a\u2019; Write-Output UNEXPECTED; #.md', 'docs/\u2018x\u2019\u201a\u201b.md', 'docs/日本語.md',
])
def test_shell_quote_keeps_arguments_literal(value):
    import shlex
    from elab_doc_sync.sync import _shell_quote
    assert shlex.split(_shell_quote(value, windows=False)) == [value]
    assert _powershell_unquote(_shell_quote(value, windows=True)) == value


@pytest.mark.parametrize('value', [
    'docs/a b.md', "docs/it's.md", 'docs/$(Write-Output UNEXPECTED).md',
    'docs/a\u2019; Write-Output UNEXPECTED; #.md', 'docs/\u2018x\u2019\u201a\u201b.md',
])
def test_shell_quote_with_real_powershell(value):
    import shutil
    import subprocess
    from elab_doc_sync.sync import _shell_quote
    shell = shutil.which('pwsh') or shutil.which('powershell')
    if not shell:
        pytest.skip('PowerShell がない')
    script = ('[Console]::OutputEncoding = [Text.Encoding]::UTF8; '
              f'& {{ param($a) [Console]::Out.Write($a) }} {_shell_quote(value, windows=True)}')
    out = subprocess.run([shell, '-NoProfile', '-NonInteractive', '-Command', script],
                         capture_output=True, timeout=60).stdout.decode('utf-8')
    assert out == value


def test_suggested_recreation_works_with_several_targets(project, capsys):
    root, client, remote, syncer, args = project
    cfg = root / '.elab-sync.yaml'
    data = yaml.safe_load(cfg.read_text(encoding='utf-8'))
    data['targets'].append({'title': 'U', 'docs_dir': 'other', 'id_file': '.ids2/default.id', 'body_format': 'md'})
    cfg.write_text(yaml.safe_dump(data))
    (root / 'other').mkdir()
    (root / 'other/o.md').write_text('other')
    (root / 'docs/a.md').write_text('one')
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client), patch.object(sys, 'argv', ['esync', 'push', '--config', str(cfg)]):
        main()
    del remote[1]
    capsys.readouterr()
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        cmd_status(args())
    hint = next(l for l in capsys.readouterr().out.splitlines() if '作り直す' in l)
    steps = [step.strip().split()[1:] for step in hint.split(': ', 1)[1].split('→')]
    assert [s[0] for s in steps] == ['rm', 'link', 'push']
    for step in steps:
        argv = [a if not a.startswith('docs/') else str(root / a) for a in step]
        with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client), \
             patch.object(sys, 'argv', ['esync', *argv, '--config', str(cfg)]):
            try:
                main()
            except SystemExit as exc:
                assert not exc.code
    assert client.create_item.call_count == 3


def test_push_adds_configured_links_and_resends_after_config_change(project):
    root, client, remote, syncer, args = project
    links = {}
    client.list_links.side_effect = lambda entity, eid, t: [{"entityid": i} for i in links.get((eid, t), [])]
    client.add_link.side_effect = lambda entity, eid, t, tid: links.setdefault((eid, t), []).append(tid)
    root, client, remote, syncer, args = push_note(project)
    client.add_link.assert_not_called()
    # 設定にリンクを追加すると、本文が未変更でも送信待ちになり、push でリンクだけ追加される
    syncer.target.links = {"experiments": [12], "items": [1, 5]}
    assert syncer.inspect('a.md', 1)['state'] == '送信待ち'
    assert syncer.sync() == 1
    assert links == {(1, "experiments"): [12], (1, "items"): [5]}
    assert syncer.inspect('a.md', 1)['state'] == '最新'
    # Web 画面で張った別のリンクは消さない
    links[(1, "items")].append(77)
    syncer.target.links = {"experiments": [12, 13], "items": [5]}
    assert syncer.sync() == 1
    assert links == {(1, "experiments"): [12, 13], (1, "items"): [5, 77]}
    client.remove_link.assert_not_called()


def test_push_link_failure_keeps_document_pending(project):
    root, client, remote, syncer, args = push_note(project)
    syncer.target.links = {"experiments": [99]}
    client.list_links.return_value = []
    client.add_link.side_effect = requests.HTTPError("404")
    assert syncer.sync() == 0
    assert syncer.failures == 1
    client.add_link.side_effect = None
    assert syncer.sync() == 1
    assert syncer.inspect('a.md', 1)['state'] == '最新'


def _fake_links(client):
    links = {}
    client.list_links.side_effect = lambda entity, eid, t: [{"entityid": i} for i in links.get((eid, t), [])]
    client.add_link.side_effect = lambda entity, eid, t, tid: links.setdefault((eid, t), []).append(tid)
    return links


def test_pulled_document_gets_configured_links_on_next_push(project):
    root, client, remote, syncer, args = project
    links = _fake_links(client)
    remote[42] = {'id': 42, 'body': 'remote body', 'title': 'note', 'content_type': 2}
    raw = yaml.safe_load((root / '.elab-sync.yaml').read_text())
    raw['targets'][0]['links'] = {'experiments': [12]}
    (root / '.elab-sync.yaml').write_text(yaml.safe_dump(raw))
    syncer.target.links = {'experiments': [12]}
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        assert cmd_pull(args(id=[42], entity='items', auto=True)) == 0
    client.add_link.assert_not_called()  # pull は eLabFTW に書き込まない
    assert syncer.inspect('note.md', 42)['state'] == '送信待ち'
    assert syncer.sync() == 1
    assert links == {(42, 'experiments'): [12]}
    assert syncer.inspect('note.md', 42)['state'] == '最新'
    # 張り終えた後は、リモートの変更を pull しても送信待ちに戻らない
    remote[42]['body'] = 'changed remotely'
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        assert cmd_pull(args()) == 0
    assert (root / 'docs/note.md').read_text().strip() == 'changed remotely'
    assert syncer.inspect('note.md', 42)['state'] == '最新'
    # 設定から ID を外しても送信待ちにならず、リンクも外さない
    syncer.target.links = {}
    assert syncer.inspect('note.md', 42)['state'] == '最新'
    client.remove_link.assert_not_called()


@pytest.mark.parametrize('fail_first', [False, True])
def test_links_only_change_does_not_reapply_tags_or_category(project, fail_first):
    root, client, remote, syncer, args = project
    links = _fake_links(client)
    raw = yaml.safe_load((root / '.elab-sync.yaml').read_text())
    raw['targets'][0].update(tags=['t'], category=5)
    (root / '.elab-sync.yaml').write_text(yaml.safe_dump(raw))
    syncer.target.tags, syncer.target.category = ['t'], 5
    push_note(project)
    # eLabFTW 側でタグを外しカテゴリを変え、pull で受け入れる
    remote[1]['tags'] = []
    remote[1]['category'] = 9
    with patch('elab_doc_sync.cli.ELabFTWClient', return_value=client):
        assert cmd_pull(args()) == 0
    client.add_tag.reset_mock()
    client.patch_entity.reset_mock()
    syncer.target.links = {'items': [7]}
    assert syncer.inspect('a.md', 1)['state'] == '送信待ち'
    if fail_first:
        # リンク追加が失敗した後の再試行（未完了記録からの再開）でも、タグ・カテゴリは再適用しない
        add = client.add_link.side_effect
        client.add_link.side_effect = requests.HTTPError("404")
        assert syncer.sync() == 0
        client.add_link.side_effect = add
        client.add_link.reset_mock()
    assert syncer.sync() == 1
    client.add_link.assert_called_once_with('items', 1, 'items', 7)
    assert links == {(1, 'items'): [7]}
    client.add_tag.assert_not_called()
    client.patch_entity.assert_not_called()
    assert remote[1]['category'] == 9 and remote[1]['tags'] == []


def test_run_push_hides_key_in_document_warning(project):
    root, client, remote, syncer, args = project
    client.api_key = "private-test-key"
    client.update_item.side_effect = ValueError("header contains private-test-key")
    (root / "docs/a.md").write_text("body", encoding="utf-8")
    with patch("elab_doc_sync.cli.ELabFTWClient", return_value=client):
        result = run_push(args(prune_attachments=False))
    assert result.exit_code == 1 and any("***" in line for line in result.warnings)
    assert "private-test-key" not in json.dumps(result.to_dict())


@pytest.mark.parametrize("keep_previous", [True, False])
def test_prune_preserves_body_uploads_on_create_and_update(project, keep_previous):
    root, client, remote, syncer, args = project
    uploads = _stateful_uploads(client)
    client.download_upload.return_value = b"pdf"
    (root / "assets").mkdir()
    cfg = root / ".elab-sync.yaml"
    data = yaml.safe_load(cfg.read_text())
    data["targets"][0]["attachments_dir"] = "assets"
    cfg.write_text(yaml.safe_dump(data))
    (root / "docs/a.md").write_text("[file](protocol.pdf)")
    (root / "docs/protocol.pdf").write_bytes(b"pdf")
    with patch("elab_doc_sync.cli.ELabFTWClient", return_value=client):
        assert run_push(args(prune_attachments=True)).exit_code == 0
        [pdf] = uploads[1]
        assert pdf["long_name"] in remote[1]["body"]
        uploads[1].append({"id": 200, "real_name": "remove.csv", "long_name": "old-data"})
        (root / "docs/items_1_protocol.pdf").write_bytes(b"new PDF")
        body = "![file](items_1_protocol.pdf) [external](https://other.test/remove.csv) [csv](https://other.test/some%20path/uploads/200)"
        if keep_previous:
            body += " [previous](https://%45XAMPLE.test:443/uploads/%31%30%30)"
        (root / "docs/a.md").write_text(body)
        preview = run_push(args(prune_attachments=True, dry_run=True, force=True))
        doc = preview.data["targets"][0]["documents"][0]
        assert doc["prune_candidates"] == [{"id": 200, "name": "remove.csv"}]
        assert run_push(args(prune_attachments=True, force=True)).exit_code == 0
    assert {u["real_name"] for u in uploads[1]} == {"protocol.pdf"}
    assert (pdf in uploads[1]) == keep_previous
    assert uploads[1][-1]["long_name"] in remote[1]["body"]


@pytest.mark.parametrize("invalid_link", [True, False])
def test_prune_preview_keeps_results_across_errors(project, invalid_link):
    root, client, remote, syncer, args = project
    cfg = root / ".elab-sync.yaml"
    data = yaml.safe_load(cfg.read_text())
    data["targets"][0]["attachments_dir"] = "assets"
    cfg.write_text(yaml.safe_dump(data))
    (root / "assets").mkdir()
    (root / ".ids").mkdir()
    names = {"a.md": 1, "b.md": 2, "c.md": 3}
    (root / ".ids/mapping.json").write_text(json.dumps(names))
    for name in names:
        (root / "docs" / name).write_text("body")
    broken = ValueError("unavailable")
    if invalid_link:
        (root / "docs/b.md").write_text("example: https://[hostname]/")
        broken = [{"id": 12, "real_name": "b.csv"}]
    client.list_uploads.side_effect = [[{"id": 11, "real_name": "x.csv"}], broken, []]
    with patch("elab_doc_sync.cli.ELabFTWClient", return_value=client):
        result = run_push(args(prune_attachments=True, dry_run=True))
    assert result.exit_code == 1
    a, b, c = result.data["targets"][0]["documents"]
    assert a["prune_candidates"][0]["id"] == 11
    assert "error" in b and "prune_candidates" not in b and c["prune_candidates"] == []
    client.delete_upload.assert_not_called()


@pytest.mark.parametrize("failure", ["delete", "remote_edit", "rename", "rename_before_delete"])
def test_prune_records_progress_and_protects_concurrent_edits(project, failure):
    root, client, remote, syncer, args = push_note(project)
    uploads = _stateful_uploads(client)
    cfg = root / ".elab-sync.yaml"
    config = yaml.safe_load(cfg.read_text())
    config["targets"][0]["attachments_dir"] = "assets"
    cfg.write_text(yaml.safe_dump(config))
    assets = root / "assets"
    assets.mkdir()
    uploads[1] = [{"id": i, "real_name": f"old{i}.csv", "long_name": f"stored{i}"} for i in (201, 202)]
    if failure in {"delete", "rename_before_delete"}:
        delete = client.delete_upload.side_effect
        def fail_second(entity, eid, uid):
            if uid == 202 and failure == "delete":
                raise RuntimeError("temporary failure")
            delete(entity, eid, uid)
            if failure == "rename_before_delete" and uid == 201:
                uploads[eid][0]["real_name"] = "retained.pdf"
        client.delete_upload.side_effect = fail_second
    else:
        (assets / "new.txt").write_bytes(b"payload")
        (root / "docs/a.md").write_text("[payload](../assets/new.txt)")
        upload = client.upload_file.side_effect
        def concurrent_change(entity, eid, path):
            result = upload(entity, eid, path)
            if failure == "rename":
                uploads[eid][-1]["real_name"] = "renamed.txt"
            else:
                remote[eid]["body"] = "[file](https://example.test/uploads/201)"
            return result
        client.upload_file.side_effect = concurrent_change
    with patch("elab_doc_sync.cli.ELabFTWClient", return_value=client):
        assert run_push(args(prune_attachments=True, force=True)).exit_code == 1
        if failure == "delete":
            assert [u["id"] for u in uploads[1]] == [202]
            client.delete_upload.side_effect = delete
            assert run_push(args(prune_attachments=True)).exit_code == 0
            assert uploads[1] == []
        elif failure == "rename_before_delete":
            assert [(u["id"], u["real_name"]) for u in uploads[1]] == [(202, "retained.pdf")]
        else:
            client.delete_upload.assert_not_called()
            assert {201, 202} <= {u["id"] for u in uploads[1]}

@pytest.mark.parametrize("concurrent_edit", ["rename_old", "delete_new"])
def test_preserve_stale_upload_while_replacement_is_uploaded(project, concurrent_edit):
    root, client, remote, syncer, args = project
    uploads = _stateful_uploads(client)
    (root / "docs/a.md").write_text("![file](picture.png)")
    image = root / "docs/picture.png"
    image.write_bytes(b"old")
    assert syncer.sync() == 1
    image.write_bytes(b"replacement")
    upload = client.upload_file.side_effect
    def concurrent_rename(entity, eid, path):
        result = upload(entity, eid, path)
        if concurrent_edit == "rename_old":
            uploads[eid][0]["real_name"] = "retained.png"
        else:
            uploads[eid].pop()
        return result
    client.upload_file.side_effect = concurrent_rename
    assert syncer.sync() == 0 and syncer.failures == 1
    assert uploads[1][0]["id"] == 100 and "blob100" in remote[1]["body"]
    client.delete_upload.assert_not_called()

def test_prune_protects_idna2008_origin():
    from elab_doc_sync.sync import _prune_candidates
    records = [{"id": 201, "real_name": "old.csv"}]
    assert not _prune_candidates(records, set(), "*", "[old](https://fa%C3%9F.test/uploads/201)",
                                 "https://xn--fa-hia.test")


def test_repeated_basename_keeps_both_new_uploads(project):
    root, client, remote, syncer, args = project
    uploads = _stateful_uploads(client)
    for folder, body in [("before", b"first"), ("after", b"second")]:
        path = root / "docs" / folder
        path.mkdir()
        (path / "plot.png").write_bytes(body)
    (root / "docs/a.md").write_text("![a](before/plot.png) ![b](after/plot.png) ![a](before/plot.png)")
    assert syncer.sync() == 1
    assert [u["id"] for u in uploads[1]] == [100, 101]
    assert remote[1]["body"].count("blob100") == 2 and "blob101" in remote[1]["body"]


def test_body_edit_during_upload_hash_check_survives(project):
    from hashlib import sha256
    root, client, remote, syncer, args = project
    uploads = _stateful_uploads(client)
    (root / "docs/a.md").write_text("![image](photo.png)")
    photo = root / "docs/photo.png"
    photo.write_bytes(b"first")
    assert syncer.sync() == 1
    photo.write_bytes(b"replacement")
    upload = client.upload_file.side_effect
    def upload_without_hash(entity, eid, path):
        result = upload(entity, eid, path)
        uploads[eid][-1].pop("hash")
        return result
    def check_digest(**kwargs):
        remote[1]["body"] = "concurrent edit"
        return sha256(b"replacement").hexdigest()
    client.upload_file.side_effect = upload_without_hash
    client.upload_digest.side_effect = check_digest
    assert syncer.sync() == 0 and syncer.failures == 1
    assert remote[1]["body"] == "concurrent edit"
    assert uploads[1][0]["id"] == 100
    client.delete_upload.assert_not_called()


@pytest.mark.parametrize("url,protected", [
    ("https://example.test。/uploads/201", True),
    (r"https://example.test\api/v2/items/1/uploads/201", True),
    ("https://my_server.example/uploads/201", False),
])
def test_prune_understands_equivalent_and_external_origins(url, protected):
    from elab_doc_sync.sync import _prune_candidates
    entries = [{"id": 201, "real_name": "old.csv"}]
    candidates = _prune_candidates(entries, set(), "*", f"[note]({url})", "https://example.test")
    assert candidates == ([] if protected else entries)

def test_new_article_edit_during_upload_survives(project):
    root, client, remote, syncer, args = project
    _stateful_uploads(client)
    (root / "docs/note.md").write_text("![img](photo.png)")
    (root / "docs/photo.png").write_bytes(b"photo")
    upload = client.upload_file.side_effect
    def edited_upload(entity, eid, path):
        remote[eid]["body"] = "new remote edit"
        return upload(entity, eid, path)
    client.upload_file.side_effect = edited_upload
    assert syncer.sync() == 0 and syncer.failures == 1
    assert remote[1]["body"] == "new remote edit"


def test_prune_without_candidates_allows_invalid_url_example(project):
    root, client, remote, syncer, args = project
    (root / "docs/note.md").write_text("example: https://[hostname]/")
    assert syncer.sync(prune_attachments=True) == 1
    assert "[hostname]" in remote[1]["body"]


@pytest.mark.parametrize("rollback", [False, True])
def test_directory_upload_verification_resumes_after_read_error(project, rollback):
    from hashlib import sha256
    root, client, remote, syncer, args = project
    syncer.target.attachments_dir = "assets"
    folder = root / "assets"
    folder.mkdir()
    (folder / "notes.txt").write_bytes(b"notes")
    (root / "docs/a.md").write_text("document")
    uploads = _stateful_uploads(client)
    assert syncer.sync() == 1
    state = syncer._state("a.md")
    guard = {key: state["remote"][key] for key in ("category", "tags", "uploads")}
    fields = {key: remote[1][key] for key in ("body", "title", "content_type")}
    result = client.upload_file("items", 1, str(folder / "notes.txt"))
    uploads[1][-1].pop("hash")
    receipt = {"id": result["id"], "name": "notes.txt", "size": 5, "sha256": sha256(b"notes").hexdigest()}
    syncer._save_pending({"a.md": {"eid": 1, "expected": fields, "stored": fields,
                                   "before": {"body": ""}, "guard": guard, "verifying_upload": receipt}})
    client.upload_digest.side_effect = RuntimeError("connection lost")
    assert syncer.sync() == 0 and syncer.failures == 1
    client.upload_digest.side_effect = None
    client.upload_digest.return_value = sha256(b"notes").hexdigest()
    if rollback:
        remote[1]["body"] = syncer._pending()["a.md"]["before"]["body"]
        assert syncer.sync() == 0 and syncer._pending()
        assert remote[1]["body"] != "document"
    else:
        assert syncer.sync() == 1 and syncer._pending() == {}
    assert client.upload_file.call_count == 1


def test_push_keeps_local_attachment_edit_pending(project):
    root, client, remote, syncer, args = project
    syncer.target.attachments_dir = "assets"
    path = root / "assets/file.csv"
    path.parent.mkdir()
    path.write_bytes(b"one")
    (root / "docs/note.md").write_text("[file](../assets/file.csv)")
    _stateful_uploads(client)
    upload = client.upload_file.side_effect

    def edit_after_upload(*args):
        receipt = upload(*args)
        path.write_bytes(b"two")
        return receipt

    client.upload_file.side_effect = edit_after_upload
    assert syncer.sync() == 1
    assert syncer.inspect("note.md", 1)["state"] == "送信待ち"
    client.upload_file.side_effect = upload
    assert syncer.sync() == 1
    assert syncer.inspect("note.md", 1)["state"] == "最新"


def test_asset_baseline_matches_version_uploaded_after_preflight(project):
    root, client, remote, syncer, args = project
    syncer.target.attachments_dir = "assets"
    path = root / "assets/data.csv"
    path.parent.mkdir()
    path.write_bytes(b"one")
    (root / "docs/a.md").write_text("[data](../assets/data.csv)")
    _stateful_uploads(client)
    update = client.update_item.side_effect

    def edit_before_upload(*args, **kwargs):
        update(*args, **kwargs)
        path.write_bytes(b"two")

    client.update_item.side_effect = edit_before_upload
    assert syncer.sync() == 1
    assert syncer.inspect("a.md", 1)["state"] == "送信待ち"
    path.write_bytes(b"one")
    assert syncer.inspect("a.md", 1)["state"] == "最新"


def test_delayed_body_upload_listing_resumes_without_repost(project):
    from hashlib import sha256
    root, client, remote, syncer, args = project
    path = root / "docs/plot.png"
    path.write_bytes(b"image")
    (root / "docs/a.md").write_text("![plot](plot.png)")
    _stateful_uploads(client)
    upload = client.upload_file.side_effect

    def delayed(entity, eid, filename):
        result = upload(entity, eid, filename)
        return {"url": None, "receipt": {"id": result["id"], "name": path.name, "size": 5,
                                         "sha256": sha256(b"image").hexdigest()}}

    client.upload_file.side_effect = delayed
    assert syncer.sync() == 0
    assert syncer._pending()["a.md"]["body_receipts"][0]["id"] == 100
    assert not remote[1]["body"]
    assert syncer.sync() == 1
    assert "blob100" in remote[1]["body"]
    assert client.upload_file.call_count == 1


@pytest.mark.parametrize("replacement", [b"new", b""])
def test_resume_prefers_confirmed_linked_csv(project, replacement):
    from hashlib import sha256
    root, client, remote, syncer, args = project
    path = root / "docs/data.csv"
    path.write_bytes(b"old")
    (root / "docs/a.md").write_text("[data](data.csv)")
    uploads = _stateful_uploads(client)
    assert syncer.sync() == 1
    path.write_bytes(replacement)
    upload = client.upload_file.side_effect

    def delayed(entity, eid, filename):
        result = upload(entity, eid, filename)
        return {"url": None, "receipt": {"id": result["id"], "name": path.name,
                                         "size": len(replacement), "sha256": sha256(replacement).hexdigest()}}

    client.upload_file.side_effect = delayed
    assert syncer.sync() == 0
    received = uploads[1][-1]
    blob = received.pop("long_name")
    assert syncer.sync() == 0 and client.upload_file.call_count == 2
    assert syncer._pending()["a.md"]["body_receipts"][0]["id"] == 101
    received["long_name"] = blob
    received["storage"] = 0
    from hashlib import md5
    received["hash"] = md5(replacement).hexdigest()
    client.upload_digest.return_value = sha256(replacement).hexdigest()
    assert syncer.sync() == 1
    assert "blob101" in remote[1]["body"]
    assert client.upload_file.call_count == 2


def test_missing_storage_before_patch_preserves_receipt_on_retry(project):
    root, client, remote, syncer, args = project
    (root / "docs/data.csv").write_bytes(b"new")
    (root / "docs/a.md").write_text("[data](data.csv)")
    uploads = _stateful_uploads(client)
    read_list = client.list_uploads.side_effect

    def lose_url(entity, eid):
        pending = syncer._pending().get("a.md", {})
        if pending.get("expected") and uploads.get(eid):
            uploads[eid][0].pop("storage", None)
        return read_list(entity, eid)

    client.list_uploads.side_effect = lose_url
    assert syncer.sync() == 0
    assert not remote[1]["body"]
    assert syncer.sync() == 0
    client.list_uploads.side_effect = read_list
    uploads[1][0]["storage"] = "1"
    assert syncer.sync() == 1
    assert client.upload_file.call_count == 1


@pytest.mark.parametrize("drop", ["stored_link", "storage"])
def test_attachment_changed_after_patch_keeps_older_version(project, drop):
    root, client, remote, syncer, args = project
    path = root / "docs/plot.png"
    path.write_bytes(b"old")
    (root / "docs/a.md").write_text("![plot](plot.png)")
    uploads = _stateful_uploads(client)
    assert syncer.sync() == 1
    path.write_bytes(b"new")
    update = client.update_item.side_effect

    def altered(*args, **kwargs):
        result = update(*args, **kwargs)
        if drop == "stored_link":
            remote[1]["body"] = "link removed"
        else:
            uploads[1][-1].pop("storage")
        return result

    client.update_item.side_effect = altered
    assert syncer.sync() == 0
    client.delete_upload.assert_not_called()
    assert syncer._pending()["a.md"]


@pytest.mark.parametrize("example", ["`![plot](plot.png)`", "```md\n![plot](plot.png)\n```", "```md\n![plot\ncaption](plot.png)\n```",
                                     "`[label](`\n\n```md\n![plot](plot.png)\n```",
                                     "```\nexample\n```\n    ![plot](plot.png)"])
def test_push_leaves_literal_attachment_examples_untouched(project, example):
    root, client, remote, syncer, _ = project
    path = root / "docs/plot.png"
    path.write_bytes(b"old")
    note = root / "docs/a.md"
    note.write_text("![plot](plot.png)")
    uploads = _stateful_uploads(client)
    assert syncer.sync() == 1
    original = copy.deepcopy(uploads[1])
    path.write_bytes(b"new")
    note.write_text(example)
    assert syncer.dry_run()[0]["images"] == 0
    assert syncer.sync() == 1
    assert client.upload_file.call_count == 1
    assert uploads[1] == original
    assert remote[1]["body"] == example


def test_escaped_video_markup_can_be_verified_after_save(project):
    root, client, remote, syncer, _ = project
    _stateful_uploads(client)
    (root / "docs/clip.mp4").write_bytes(b"video")
    (root / "docs/a.md").write_text("[clip](clip.mp4)")
    def save_escaped(eid, **fields):
        fields["body"] = _html.escape(fields["body"])
        remote[eid].update(fields)

    client.update_item.side_effect = save_escaped
    assert syncer.sync() == 1
    assert "&lt;video" in remote[1]["body"]
    assert "blob100" in remote[1]["body"]


def test_retry_keeps_upload_receipts_per_document(project):
    root, client, remote, syncer, _ = project
    uploads = _stateful_uploads(client)
    for name in ("a", "b"):
        (root / f"docs/{name}.png").write_bytes(name.encode())
        (root / f"docs/{name}.md").write_text(f"![{name}]({name}.png)")
    update = client.update_item.side_effect
    client.update_item.side_effect = RuntimeError("PATCH interrupted")
    for _ in range(2):
        assert syncer.sync() == 0
        for name, pending in syncer._pending().items():
            ids = {r["id"] for r in pending["body_receipts"]}
            assert ids == {u["id"] for u in uploads[pending["eid"]]}
    client.update_item.side_effect = update
    assert syncer.sync() == 2
    assert client.upload_file.call_count == 2


def test_retry_preserves_independently_uploaded_file_after_reuse(project):
    root, client, remote, syncer, _ = project
    uploads = _stateful_uploads(client)
    note = root / "docs/a.md"
    note.write_text("initial")
    assert syncer.sync() == 1
    path = root / "docs/plot.png"
    path.write_bytes(b"manual attachment")
    client.upload_file("items", 1, str(path))
    note.write_text("![plot](plot.png)")
    update = client.update_item.side_effect
    client.update_item.side_effect = RuntimeError("PATCH interrupted")
    assert syncer.sync(force=True) == 0
    assert syncer._pending()["a.md"]["body_receipts"][0]["id"] == 100
    client.update_item.side_effect = update
    path.write_bytes(b"new content")
    assert syncer.sync() == 1
    assert [u["id"] for u in uploads[1]] == [100, 101]
    client.delete_upload.assert_not_called()


def test_resume_after_body_was_saved_still_cleans_up_replaced_upload(project):
    root, client, remote, syncer, _ = project
    uploads = _stateful_uploads(client)
    (root / "docs/a.md").write_text("![plot](plot.png)")
    path = root / "docs/plot.png"
    path.write_bytes(b"old")
    assert syncer.sync() == 1
    path.write_bytes(b"new")
    update = client.update_item.side_effect

    def lose_response(eid, **fields):
        update(eid, **fields)
        raise ConnectionError("lost PATCH response")

    client.update_item.side_effect = lose_response
    assert syncer.sync() == 0
    client.update_item.side_effect = update
    assert syncer.sync() == 1
    assert [u["id"] for u in uploads[1]] == [101]


def test_resume_after_old_receipt_has_been_deleted(project):
    root, client, remote, syncer, _ = project
    uploads = _stateful_uploads(client)
    (root / "docs/a.md").write_text("![plot](plot.png)")
    path = root / "docs/plot.png"
    path.write_bytes(b"old")
    update = client.update_item.side_effect
    client.update_item.side_effect = RuntimeError("PATCH interrupted")
    assert syncer.sync() == 0
    client.update_item.side_effect = update
    path.write_bytes(b"new")
    read_list = client.list_uploads.side_effect

    def interrupted(entity, eid):
        if [u["id"] for u in uploads.get(eid, [])] == [101]:
            raise ConnectionError("lost after delete")
        return read_list(entity, eid)

    client.list_uploads.side_effect = interrupted
    assert syncer.sync() == 0
    client.list_uploads.side_effect = read_list
    assert syncer.sync() == 1
    assert client.upload_file.call_count == 2
    assert [u["id"] for u in uploads[1]] == [101]

def test_literal_remote_image_is_preserved_when_pulled(project):
    root, client, remote, syncer, args = project
    _stateful_uploads(client)
    (root / "docs/plot.png").write_bytes(b"old")
    note = root / "docs/a.md"
    note.write_text("![plot](plot.png)")
    assert syncer.sync() == 1
    example = "`" + remote[1]["body"] + "`"
    note.write_text(example)
    assert syncer.sync() == 1
    remote[1]["body"] += "\n\nremote edit"
    with patch("elab_doc_sync.cli.ELabFTWClient", return_value=client):
        assert cmd_pull(args()) == 0
    assert note.read_text().strip() == example + "\n\nremote edit"
    client.download_upload.assert_not_called()


def test_escaped_example_does_not_replace_missing_saved_link(project):
    root, client, remote, syncer, _ = project
    uploads = _stateful_uploads(client)
    path = root / "docs/plot.png"
    path.write_bytes(b"old")
    note = root / "docs/a.md"
    note.write_text("![plot](plot.png)")
    assert syncer.sync() == 1
    path.write_bytes(b"new")
    url = "https://example.test/app/download.php?f=blob101&name=plot.png&storage=1"
    example = _html.escape(f'<img src="{url}">')
    note.write_text("![plot](plot.png)\n\n" + example)
    client.update_item.side_effect = lambda eid, **fields: remote[eid].update({**fields, "body": example})
    assert syncer.sync() == 0
    assert len(uploads[1]) == 2
    client.delete_upload.assert_not_called()

def test_unmatched_backticks_in_separate_paragraphs_leave_image_active(project):
    root, client, remote, syncer, _ = project
    _stateful_uploads(client)
    (root / "docs/plot.png").write_bytes(b"plot")
    note = root / "docs/a.md"
    note.write_text("lone `\n\n![plot](plot.png)\n\nlast `")
    assert syncer.dry_run()[0]["images"] == 1
    assert syncer.sync() == 1
    assert "blob100" in remote[1]["body"]


def test_article_link_after_incomplete_image_example_never_uploads_markdown(project):
    root, client, remote, syncer, _ = project
    (root / "docs/other.md").write_text("linked note")
    (root / "docs/a.md").write_text("`![`\n\n[related](other.md)")
    assert syncer.dry_run()[0]["images"] == 0
    assert syncer.sync() == 2
    mapping = syncer._load_mapping()
    assert remote[mapping["a.md"]]["body"].endswith(f"database.php?mode=view&id={mapping['other.md']})")
    client.upload_file.assert_not_called()


@pytest.mark.parametrize("image", [False, True])
def test_attachment_with_bracket_in_code_label_is_uploaded(project, image):
    root, client, remote, syncer, _ = project
    _stateful_uploads(client)
    filename = "plot.png" if image else "result.csv"
    (root / f"docs/{filename}").write_bytes(b"content")
    label = ("!" if image else "") + "[result `x[i]`]"
    (root / "docs/a.md").write_text(f"{label}({filename})")
    assert syncer.sync() == 1
    client.upload_file.assert_called_once()
    assert label in remote[1]["body"] and "blob100" in remote[1]["body"]


@pytest.mark.parametrize(("body", "filename"), [
    ("[material][ref](data.csv)\n\n[ref]: https://example.org", "data.csv"),
    ('[help](https://example.org "example: ![plot](plot.png)")', "plot.png"),
])
def test_only_rendered_attachment_destinations_can_send_a_file(project, body, filename):
    root, client, remote, syncer, _ = project
    (root / "docs" / filename).write_bytes(b"file")
    (root / "docs/a.md").write_text(body)
    preview = syncer.dry_run()[0]
    assert preview["images"] == preview["file_links"] == 0
    assert syncer.sync() == 1
    assert remote[1]["body"] == body
    client.upload_file.assert_not_called()


def test_parenthesized_attachment_sends_only_the_rendered_filename(project):
    root, client, remote, syncer, _ = project
    uploads = _stateful_uploads(client)
    upload = client.upload_file.side_effect
    from elab_doc_sync.client import upload_url
    def send(entity, eid, path):
        result = upload(entity, eid, path)
        result["url"] = upload_url(client.base_url, uploads[eid][-1])
        return result
    client.upload_file.side_effect = send
    (root / "docs/run(1).csv").write_bytes(b"right file")
    (root / "docs/run(1").write_bytes(b"wrong file")
    (root / "docs/a.md").write_text("[result](run(1).csv)")
    assert syncer.sync() == 1
    assert [u["real_name"] for u in uploads[1]] == ["run(1).csv"]
    assert "blob100" in remote[1]["body"]


@pytest.mark.parametrize("image", [False, True])
def test_escaped_square_brackets_in_attachment_label(project, image):
    root, client, remote, syncer, _ = project
    _stateful_uploads(client)
    filename = "plot.png" if image else "result.csv"
    label = ("!" if image else "") + r"[value \[A\]]"
    (root / ("docs/" + filename)).write_bytes(b"value")
    (root / "docs/a.md").write_text(f"{label}({filename})")
    assert syncer.sync() == 1
    client.upload_file.assert_called_once()
    assert label in remote[1]["body"] and "blob100" in remote[1]["body"]


@pytest.mark.parametrize("title", ["", ' "measurement conditions"'])
def test_rewrite_changes_only_the_file_destination(project, title):
    from elab_doc_sync.client import upload_url
    root, client, remote, syncer, _ = project
    uploads = _stateful_uploads(client)
    upload = client.upload_file.side_effect
    def send(entity, eid, path):
        result = upload(entity, eid, path)
        result["url"] = upload_url(client.base_url, uploads[eid][-1])
        return result
    client.upload_file.side_effect = send
    filename = "O'Brien.csv"
    (root / "docs" / filename).write_bytes(b"values")
    original = f"[report]({filename}{title})\n\nSupplement ('keep this')"
    (root / "docs/a.md").write_text(original)
    assert syncer.sync() == 1
    assert remote[1]["body"] == original.replace(filename, upload_url(client.base_url, uploads[1][0]))


def test_empty_destination_is_not_an_attachment(project):
    root, client, remote, syncer, _ = project
    body = "empty [link]() and ![image]()"
    (root / "docs/a.md").write_text(body)
    preview = syncer.dry_run()[0]
    assert preview["images"] == preview["file_links"] == 0
    assert syncer.sync() == 1 and remote[1]["body"] == body
    client.upload_file.assert_not_called()


def test_previous_image_first_asset_digest_is_retained(project):
    import hashlib
    root, _, _, syncer, _ = project
    body = "[values](data.csv)\n\n![plot](plot.png)"
    for filename in ("data.csv", "plot.png"):
        (root / "docs" / filename).write_bytes(filename.encode())
    parts = [f"{n}:{hashlib.sha256(n.encode()).hexdigest()}" for n in ("plot.png", "data.csv")]
    assert syncer._compute_assets_hash(body, "a.md") == hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def test_prune_keeps_link_with_whitespace_in_title(project):
    root, client, remote, syncer, _ = project
    uploads = _stateful_uploads(client)
    (root / "attachments").mkdir()
    syncer.target.attachments_dir = "attachments"
    note = root / "docs/a.md"
    (root / "docs/data.csv").write_bytes(b"data")
    note.write_text('[report](data.csv "conditions")')
    assert syncer.sync() == 1
    original_id = uploads[1][0]["id"]
    note.write_text('[report](data.csv " conditions ")')
    preview = syncer.dry_run(prune_attachments=True)[0]
    assert preview["file_links"] == 1 and preview["prune_candidates"] == []
    assert syncer.sync(prune_attachments=True) == 1
    assert [u["id"] for u in uploads[1]] == [original_id]
    assert remote[1]["body"].endswith(' " conditions ")')
    client.delete_upload.assert_not_called()


def test_prune_keeps_rendered_reference_style_attachment():
    from elab_doc_sync.sync import _prune_candidates
    uploads = [{"id": 10, "real_name": "data.csv"}]
    assert _prune_candidates(uploads, set(), "*", "[report][data]\n\n[data]: data.csv",
                             "https://example.test") == []


@pytest.mark.parametrize("body", [
    r"[doc](https://example.test/app/download.php?f=blob\-100&name=data.csv&storage=1)",
    '<a href="data.csv ">document</a>',
])
def test_prune_keeps_the_attachment_referenced_by_the_rendered_url(project, body):
    root, client, remote, syncer, _ = project
    uploads = _stateful_uploads(client)
    syncer.target.attachments_dir = "assets"
    (root / "assets").mkdir()
    asset = root / "assets/data.csv"
    asset.write_bytes(b"data")
    note = root / "docs/a.md"
    note.write_text("document")
    assert syncer.sync() == 1
    client.upload_file("items", 1, str(asset))
    syncer._save_baseline(note.name, note.read_text(), remote[1], uploads[1])
    asset.unlink()
    uploads[1][0]["long_name"] = "blob-100"
    note.write_text(body)
    assert syncer.dry_run(prune_attachments=True)[0]["prune_candidates"] == []
    assert syncer.sync(force=True, prune_attachments=True) == 1
    assert [u["id"] for u in uploads[1]] == [100]
    client.delete_upload.assert_not_called()


def test_preview_keeps_other_documents_when_one_link_cannot_be_mapped(project):
    root, client, remote, syncer, _ = project
    (root / "docs/a.md").write_text('> [x](data.csv\n> "conditions")')
    (root / "docs/b.md").write_text("plain note")
    first, second = syncer.dry_run(prune_attachments=True)
    assert "error" in first and second["filename"] == "b.md" and "error" not in second


def test_new_article_id_does_not_expand_prune_preview(project):
    root, client, remote, syncer, _ = project
    uploads = _stateful_uploads(client)
    syncer.target.attachments_dir = "assets"
    (root / "assets").mkdir()
    asset = root / "assets/b.md"
    asset.write_text("previous attachment")
    note = root / "docs/a.md"
    note.write_text("article")
    assert syncer.sync() == 1
    client.upload_file("items", 1, str(asset))
    syncer._save_baseline(note.name, note.read_text(), remote[1], uploads[1])
    previous = uploads[1][0]["id"]
    asset.unlink()
    (root / "docs/b.md").write_text("new article")
    note.write_text("[article](b.md)")
    assert syncer.dry_run(prune_attachments=True)[0]["prune_candidates"] == []
    assert syncer.sync(prune_attachments=True) == 2
    assert [u["id"] for u in uploads[1]] == [previous]


@pytest.mark.parametrize("body", [
    "[download](https://example.test/api/v2/items/1/uploads/./100)",
    "[download](https://example.test/api/v2/items/1/uploads/dir%2Fsub/%2e%2e/100)",
    r'<a href="folder\data.csv">document</a>',
])
def test_prune_resolves_browser_path_segments(body):
    from elab_doc_sync.sync import _prune_candidates
    uploads = [{"id": 100, "long_name": "blob100", "real_name": "data.csv"}]
    assert not _prune_candidates(uploads, set(), "*", body, "https://example.test")


def test_earlier_target_cannot_expand_later_targets_prune_preview(project):
    root, client, remote, syncer, args = project
    uploads = _stateful_uploads(client)
    syncer.target.attachments_dir = "assets"
    (root / "assets").mkdir()
    asset = root / "assets/b.md"
    asset.write_text("attachment")
    note = root / "docs/a.md"
    note.write_text("article")
    assert syncer.sync() == 1
    client.upload_file("items", 1, str(asset))
    syncer._save_baseline(note.name, note.read_text(), remote[1], uploads[1])
    previous = uploads[1][0]["id"]
    asset.unlink()
    cfg = root / ".elab-sync.yaml"
    data = yaml.safe_load(cfg.read_text())
    data["targets"][0]["attachments_dir"] = "assets"
    data["targets"].insert(0, dict(docs_dir="other", id_file=".other/default.id", title="Other", body_format="md"))
    cfg.write_text(yaml.safe_dump(data))
    (root / "other").mkdir()
    (root / "other/b.md").write_text("new article")
    note.write_text("[article](../other/b.md)")
    with patch("elab_doc_sync.cli.ELabFTWClient", return_value=client):
        preview = run_push(args(prune_attachments=True, dry_run=True))
        assert preview.data["targets"][1]["documents"][0]["prune_candidates"] == []
        result = run_push(args(prune_attachments=True))
    assert result.exit_code == 0 and result.data["updated"] == 2
    assert [u["id"] for u in uploads[1]] == [previous]


def test_prune_error_does_not_block_other_documents(project):
    root, client, remote, syncer, args = push_note(project)
    (root / "assets").mkdir()
    syncer.target.attachments_dir = "assets"
    uploads = _stateful_uploads(client)
    uploads[1] = [{"id": 100, "real_name": "old.csv"}]
    (root / "docs/a.md").write_text("example: https://[hostname]/")
    (root / "docs/b.md").write_text("healthy")
    assert syncer.sync(force=True, prune_attachments=True) == 1
    assert syncer.failures == 1 and remote[2]["body"] == "healthy"
    client.delete_upload.assert_not_called()
