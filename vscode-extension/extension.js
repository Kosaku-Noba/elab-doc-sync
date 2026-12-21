const vscode = require('vscode');
const { t, stateLabel, baseLabelFor, entityLabel } = require('./i18n').forLanguage(vscode.env.language);
const fs = require('node:fs/promises');
const path = require('node:path');
const { createHash } = require('node:crypto');
const { StatusProvider, CurrentDocumentProvider, statusBarView, fileDecoration } = require('./status');
const { batchSync } = require('./batch');
const { articleActions, articleUri, openBeside } = require('./articles');
const { createRunner, checkVersion } = require('./cli');

const configName = '.elab-sync.yaml';
// 差分タブの右側（確認した送信内容）。push はこのタブから行う。
const previewScheme = 'esync-preview';
// 差分タブの左側や eLabFTW 側の本文。読み取り専用。
const snapshotScheme = 'esync-snapshot';
const reviewScheme = 'esync-review';
const output = vscode.window.createOutputChannel('esync');
const settings = () => vscode.workspace.getConfiguration('esync');
const run = createRunner(() => settings().get('executable', 'esync'), line => output.appendLine(line),
    () => Math.max(0, settings().get('timeoutSeconds', 120)) * 1000);

async function fingerprint(file) {
    return createHash('sha256').update(await fs.readFile(file.fsPath)).digest('hex');
}

async function loadDiff(folder, file, options, token) {
    const result = await run(folder, ['diff', '--json', '--bodies', ...options, '--', file.fsPath], { token });
    if (result.code !== 0 && !(result.code === 1 && result.stdout.trim())) {
        throw new Error(result.stderr.trim() || t('diff.error'));
    }
    return { documents: JSON.parse(result.stdout).documents, warnings: result.stderr.trim() };
}

function targetLabel(doc) {
    return doc.selector && doc.selector !== doc.target ? doc.target + ' (' + doc.selector + ')' : doc.target;
}

async function activate(context) {
    const events = new vscode.EventEmitter();
    const currentEvents = new vscode.EventEmitter();
    const previews = new Map();
    /** @type {Map<string, string>} */
    const snapshots = new Map();
    // 差分タブの左側から、その差分タブの右側（確認した内容）を引く。左側にフォーカスがあっても push できるようにする。
    /** @type {Map<string, string>} */
    const owners = new Map();
    const pushing = new Set();
    let projects = [];
    let scan = 0;
    let sequence = 0;
    const status = new StatusProvider(() => projects, run, events, currentEvents);
    const currentDocument = new CurrentDocumentProvider(status, () => {
        const doc = vscode.window.activeTextEditor?.document;
        if (!doc) return;
        const key = doc.uri.toString();
        const entry = previews.get(key) || previews.get(owners.get(key));
        if (entry?.remote && [entry.remote.left, entry.remote.right].some(uri => uri.toString() === key)) {
            return { file: entry.file, folder: entry.folder };
        }
        if (entry) return { file: entry.file, folder: entry.folder, preview: entry };
        if (doc.uri.scheme === 'file' && doc.languageId === 'markdown') return { file: doc.uri };
    }, currentEvents, loadDiff, row => articles.children(row));
    let checkedExecutable;

    function refresh() {
        status.invalidate();
        events.fire();
        currentEvents.fire();
    }

    async function discover() {
        const current = ++scan;
        const folders = vscode.workspace.workspaceFolders || [];
        const found = await Promise.all(folders.map(async folder => {
            try {
                if ((await fs.stat(path.join(folder.uri.fsPath, configName))).isFile()) return folder;
            } catch (error) {
                if (error.code !== 'ENOENT') output.appendLine(error.message);
            }
        }));
        if (current !== scan) return;
        projects = found.filter(Boolean);
        await vscode.commands.executeCommand('setContext', 'esync.hasProjects', projects.length > 0);
        refresh();
        checkCli();
    }

    // 古い CLI では差分や push が途中で失敗するので、使い始める前に一度だけ知らせる。
    async function checkCli() {
        const executable = settings().get('executable', 'esync');
        if (!projects.length || executable === checkedExecutable) return;
        checkedExecutable = executable;
        let problem;
        try {
            problem = await checkVersion(run, projects[0]);
        } catch (error) {
            problem = error.message;
        }
        if (!problem || executable !== settings().get('executable', 'esync')) return;
        const open = t('settings.open');
        if (await vscode.window.showWarningMessage(problem, open) === open) {
            await vscode.commands.executeCommand('workbench.action.openSettings', 'esync.executable');
        }
    }

    async function preview(uri, row, token) {
        const file = uri || vscode.window.activeTextEditor?.document.uri;
        if (file?.scheme !== 'file' || !projects.length) {
            throw new Error(t('project.markdown'));
        }
        const owner = vscode.workspace.getWorkspaceFolder(file);
        const projectUri = row ? row.folder.uri : owner?.uri;
        let folder = projects.find(p => p.uri.toString() === projectUri?.toString());
        if (row && !folder) throw new Error(t('project.changed'));
        if (!folder) {
            // docs_dir はワークスペース外のディレクトリも指定できる。
            if (projects.length === 1) folder = projects[0];
            else {
                const choice = await vscode.window.showQuickPick(
                    projects.map(p => ({ label: p.name, description: p.uri.fsPath, folder: p })),
                    { placeHolder: t('project.select') }, token,
                );
                if (!choice || token?.isCancellationRequested) return;
                folder = choice.folder;
            }
        }
        const doc = await vscode.workspace.openTextDocument(file);
        if (doc.isDirty) {
            const save = t('diff.save');
            if (await vscode.window.showInformationMessage(t('diff.savePrompt'), save) !== save) return;
            if (!await doc.save()) throw new Error(t('doc.saveError'));
        }
        const hash = await fingerprint(file);
        const config = vscode.Uri.joinPath(folder.uri, configName);
        const configHash = await fingerprint(config);
        const diffResult = await loadDiff(folder, file, [], token);
        const warnings = diffResult.warnings;
        const documents = row ? diffResult.documents.filter(doc =>
            doc.target === row.doc.target && doc.entity === row.doc.entity) : diffResult.documents;
        if (row && !documents.length) throw new Error(t('target.changed'));
        let selected = documents[0];
        if (documents.length > 1) {
            /** @type {(vscode.QuickPickItem & { doc: any })[]} */
            const items = documents.map(doc => ({
                label: targetLabel(doc), description: doc.server + ' / ' + entityLabel(doc.entity), doc,
            }));
            const choice = await vscode.window.showQuickPick(items,
                { placeHolder: t('target.review') }, token);
            if (!choice || token?.isCancellationRequested) return;
            selected = choice.doc;
        }
        if (!selected) throw new Error(t('doc.empty'));
        if (selected.error) throw new Error(selected.error);
        if (diffResult.documents.length > 1 && !selected.selector) throw new Error(t('target.ambiguous'));
        if (!selected.preview_token || selected.local_body == null) {
            throw new Error(t('cli.update'));
        }
        const options = selected.selector ? ['--target=' + selected.selector] : [];
        if (token?.isCancellationRequested) return;
        const id = String(++sequence);
        const snapshot = (/** @type {string} */ side, /** @type {string} */ text) => {
            const uri = vscode.Uri.from({ scheme: snapshotScheme, path: file.path, query: id + '-' + side });
            snapshots.set(uri.toString(), text);
            return uri;
        };
        // 右側は保存した文書そのものではなく、確認時点の内容。push はこの内容と一致する場合だけ送信する。
        const reviewOnly = ['取得待ち', '競合', '競合マーカーあり'].includes(selected.state);
        const incoming = selected.state === '取得待ち' && selected.remote_body != null;
        const previewUri = vscode.Uri.from({ scheme: reviewOnly ? reviewScheme : previewScheme, path: file.path, query: id });
        const baseLabel = baseLabelFor(incoming ? undefined : selected.base_label);
        const baseText = (incoming ? selected.remote_base_body : selected.base_body) ?? '';
        const text = incoming ? selected.remote_body : selected.local_body;
        const left = snapshot('base', baseText);
        const remote = selected.remote_body == null || incoming ? undefined
            : { left: snapshot('remote-base', selected.remote_base_body ?? ''), right: snapshot('remote', selected.remote_body) };
        const entry = { uri: previewUri.toString(), folder, file, hash, config, configHash, options, selected,
            warnings, text, baseLabel, reviewOnly, snapshots: [left, remote?.left, remote?.right].filter(Boolean), remote };
        previews.set(entry.uri, entry);
        for (const uri of entry.snapshots) owners.set(uri.toString(), entry.uri);
        const destination = selected.entity_id == null ? t('diff.new') : '#' + selected.entity_id;
        const rightLabel = incoming ? t('diff.remote') : reviewOnly ? t('diff.saved') : t('diff.outgoing');
        const title = t('diff.title', path.basename(file.fsPath), baseLabel, rightLabel, targetLabel(selected), destination);
        try {
            await vscode.commands.executeCommand('vscode.diff', left, previewUri, title, { preview: true });
        } catch (error) {
            forget(entry);
            throw error;
        }
        if (baseText === text) {
            if (!reviewOnly && selected.asset_changes?.length) {
                vscode.window.showInformationMessage(t('diff.assetCount', selected.asset_changes.length));
                return;
            }
            vscode.window.showInformationMessage(!reviewOnly && selected.local_changed
                ? t('diff.otherChanges')
                : t('diff.unchanged'));
        }
    }

    // ステータスバーに表示した送信先から差分を開く。複数あれば選ぶ。
    async function previewMatches({ file, matches }, token) {
        if (!matches.length) return preview(file, undefined, token);
        let match = matches[0];
        if (matches.length > 1) {
            const choice = await vscode.window.showQuickPick(matches.map(m => ({
                label: m.doc.target, match: m,
                description: m.folder.name + ' / ' + entityLabel(m.doc.entity) + ' — ' + stateLabel(m.doc.state) + (m.stale ? t('status.stale') : ''),
            })), { placeHolder: t('target.review') }, token);
            if (!choice || token?.isCancellationRequested) return;
            match = choice.match;
        }
        return preview(file, match, token);
    }

    function forget(entry) {
        previews.delete(entry.uri);
        for (const uri of entry.snapshots) {
            snapshots.delete(uri.toString());
            owners.delete(uri.toString());
        }
    }

    // 書き換えを伴う操作の確認。テストでは差し替える。
    const dialogs = {
        confirm: async (/** @type {string} */ message, /** @type {string} */ button) =>
            await vscode.window.showWarningMessage(message, { modal: true }, button) === button,
    };

    const articles = articleActions(run, () => projects, refresh, output, dialogs);

    // 行・URI・開いている文書から、操作する文書とその送信先を決める。
    async function documentTarget(arg) {
        if (arg?.doc && arg.folder) {
            const folder = projects.find(p => p.uri.toString() === arg.folder.uri.toString());
            if (!folder) throw new Error(t('project.changed'));
            return { folder, file: arg.resourceUri, doc: arg.doc };
        }
        const file = arg instanceof vscode.Uri ? arg : vscode.window.activeTextEditor?.document.uri;
        if (file?.scheme !== 'file') throw new Error(t('doc.openPrompt'));
        const { matches, waiting } = await status.documentsFor(file, undefined, loadDiff);
        if (!matches.length) {
            throw new Error(waiting ? t('status.wait') : t('doc.outside'));
        }
        let match = matches[0];
        if (matches.length > 1) {
            const choice = await vscode.window.showQuickPick(matches.map(m => ({
                label: m.doc.selector || m.doc.target, match: m,
                description: m.folder.name + ' / ' + entityLabel(m.doc.entity) + (m.doc.entity_id == null ? '' : ' #' + m.doc.entity_id)
                    + ' — ' + stateLabel(m.doc.state),
            })), { placeHolder: t('target.choose') });
            if (!choice) return;
            match = choice.match;
        }
        return { folder: match.folder, file, doc: match.doc };
    }

    // CLI がファイルを書き換えるので、未保存の編集は先に保存してもらう。
    async function ensureSaved(file) {
        const doc = await vscode.workspace.openTextDocument(file);
        if (!doc.isDirty) return true;
        const save = t('doc.save');
        if (await vscode.window.showInformationMessage(t('doc.savePrompt'), save) !== save) return false;
        if (!await doc.save()) throw new Error(t('doc.saveError'));
        return true;
    }

    async function pullJson(folder, options, file, runOptions) {
        const result = await run(folder, ['pull', '--json', ...options, '--', file.fsPath], runOptions);
        // 終了コード 1 は競合マーカーや文書ごとの失敗（JSON に入る）。2 は引数や文書の指定の誤り。
        if (result.code === 2 || !result.stdout.trim()) {
            throw new Error(result.stderr.trim() || t('pull.error'));
        }
        const data = JSON.parse(result.stdout);
        const failed = data.documents.find(doc => doc.error);
        if (failed) throw new Error(failed.error);
        return data;
    }

    /**
     * 書き換えの前に、差分と同じ判定で送信先を1つに決める。表示名の target は複数のターゲットに一致しうるので、
     * 差分が返す一意な selector を使う。改名した文書は、旧名の紐付けを esync mv で移してよいか確かめる。
     */
    async function prepareWrite(arg) {
        const target = await documentTarget(arg);
        if (!target || !await ensureSaved(target.file)) return;
        const { folder, file, doc } = target;
        const name = path.basename(file.fsPath);
        // 選んだ行のターゲットに絞る（一意な selector があればそれを使う）。ほかのターゲットでの追跡解除などに妨げられない。
        const scope = doc.selector || doc.target;
        const diff = await loadDiff(folder, file, scope ? ['--target=' + scope] : []);
        const matches = diff.documents.filter(d => d.target === doc.target && d.entity === doc.entity);
        if (!matches.length) throw new Error(t('target.changed'));
        if (diff.documents.length > 1 && matches.some(d => !d.selector)) {
            throw new Error(t('target.ambiguous'));
        }
        let current = matches[0];
        if (matches.length > 1) {
            // 同じ表示名のターゲットが複数ある。記事 ID と selector を示して1つ選んでもらう。
            /** @type {(vscode.QuickPickItem & { doc: any })[]} */
            const items = matches.map(d => ({
                label: d.selector, description: d.server + ' / ' + entityLabel(d.entity) + (d.entity_id == null ? '' : ' #' + d.entity_id), doc: d,
            }));
            const choice = await vscode.window.showQuickPick(items, { placeHolder: t('target.choose') });
            if (!choice) return;
            current = choice.doc;
        }
        if (current.error) throw new Error(current.error);
        if (current.entity_id == null) throw new Error(t('doc.unlinked', name));
        // 確認した記事（接続先・種別・ID）を CLI に渡し、書き込む直前に紐付けが変わっていないかを照合させる。
        const options = [...(current.selector ? ['--target=' + current.selector] : []), '--expect-id=' + current.entity_id,
            '--expect-server=' + current.server, '--expect-entity=' + current.entity];
        // 確認ダイアログに出す記事の表記。別サーバーに同じ番号の記事があっても見分けられるようにする。
        const article = t('entry.reference', current.entity_id, current.server, entityLabel(current.entity));
        if (current.renamed_from) {
            // 改名した文書は旧名で紐付いている。紐付けを先に移すと、記事 ID の照合と pull の取り込み先が改名後のファイルになる。
            if (!await dialogs.confirm(t('doc.move', name, current.renamed_from, article), t('doc.moveButton'))) return;
            const from = path.join(path.dirname(file.fsPath), current.renamed_from);
            const moved = await run(folder, ['mv', ...options, '--', from, file.fsPath], { timeout: 0 });
            if (moved.stdout.trim()) output.appendLine(moved.stdout.trimEnd());
            if (moved.code !== 0) throw new Error(t('doc.moveError'));
            refresh();
        }
        return { folder, file, name, options, entityId: current.entity_id, article };
    }

    async function pull(arg) {
        const target = await prepareWrite(arg);
        if (!target) return;
        const { folder, file, name, options, entityId, article } = target;
        const planned = await pullJson(folder, ['--dry-run', ...options], file);
        const incoming = planned.documents.find(d => d.result === 'would_pull' && d.entity_id === entityId);
        if (!incoming) {
            vscode.window.showInformationMessage(t('pull.noChanges', name));
            return;
        }
        if (!await dialogs.confirm(t('pull.confirm', name, article), t('pull.confirmButton'))) return;
        await finishPull(folder, file, await pullJson(folder, options, file, { timeout: 0 }));
    }

    async function finishPull(folder, file, data) {
        refresh();
        const name = path.basename(file.fsPath);
        const doc = data.documents[0];
        const pulled = doc?.path ? vscode.Uri.file(path.resolve(folder.uri.fsPath, doc.path)) : file;
        // pull はファイル名を eLabFTW のタイトルに合わせる。改名した文書は元の名前に戻ることがある。
        if (pulled.fsPath !== file.fsPath) {
            await vscode.window.showTextDocument(pulled);
            vscode.window.showInformationMessage(t('pull.rename', name, path.basename(pulled.fsPath)));
        }
        if (doc?.conflict) {
            await vscode.window.showTextDocument(pulled);
            vscode.window.showWarningMessage(t('pull.markers', name));
        } else if (doc?.result === 'pulled') {
            vscode.window.showInformationMessage(t('pull.done', name));
        } else {
            vscode.window.showInformationMessage(t('pull.noChanges', name));
        }
    }

    async function adoptLocal(arg) {
        const target = await prepareWrite(arg);
        if (!target) return;
        const { folder, file, name, options, article } = target;
        if (!await dialogs.confirm(t('force.local', article, name),
        t('force.localButton'))) return;
        try {
            const result = await run(folder, ['push', '--force', ...options, '--', file.fsPath], { timeout: 0 });
            if (result.stdout.trim()) output.appendLine(result.stdout.trimEnd());
            if (result.code !== 0) {
                output.show(true);
                throw new Error(t('force.error'));
            }
            vscode.window.showInformationMessage(t('force.done', name));
        } finally {
            refresh();
        }
    }

    async function adoptRemote(arg) {
        const target = await prepareWrite(arg);
        if (!target) return;
        const { folder, file, name, options, article } = target;
        if (!await dialogs.confirm(t('force.remote', name, article), t('force.remoteButton'))) return;
        await finishPull(folder, file, await pullJson(folder, ['--force', ...options], file, { timeout: 0 }));
    }

    async function showBackups() {
        for (const folder of projects) {
            const result = await run(folder, ['backup', 'list']);
            output.appendLine('── ' + folder.name + ' ──');
            output.appendLine((result.stdout || result.stderr).trimEnd());
        }
        output.show(true);
    }

    async function showRemoteChanges(uri) {
        const entry = previews.get(uri);
        if (!entry?.remote) throw new Error(t('diff.reopen'));
        // プレビュー用のタブで開くと差分タブと置き換わり、確認中の内容が破棄されるので、別のタブで開く。
        await vscode.commands.executeCommand('vscode.diff', entry.remote.left, entry.remote.right,
            t('diff.remoteTitle', path.basename(entry.file.fsPath)), { preview: false });
    }

    async function push(uri) {
        const key = (uri || vscode.window.activeTextEditor?.document.uri)?.toString();
        const entry = previews.get(key) || previews.get(owners.get(key));
        if (!entry) throw new Error(t('push.reopen'));
        if (entry.submitted) throw new Error(t('push.submitted'));
        if (entry.reviewOnly) throw new Error(t('push.blocked'));
        const { folder, file, hash, config, configHash, options, selected } = entry;
        const project = folder.uri.toString();
        if (pushing.has(project)) throw new Error(t('push.busy'));
        pushing.add(project);
        try {
            const doc = await vscode.workspace.openTextDocument(file);
            if (doc.isDirty || await fingerprint(file) !== hash) {
                throw new Error(t('push.modified'));
            }
            const current = await loadDiff(folder, file, options);
            if (current.documents.length !== 1 || JSON.stringify(current.documents[0]) !== JSON.stringify(selected)
                    || await fingerprint(config) !== configHash || doc.isDirty || await fingerprint(file) !== hash) {
                throw new Error(t('push.changed'));
            }
            // 送信を途中で止めると記事が中途半端に更新されるので、push は時間で打ち切らない。
            const result = await run(folder, ['push', '--expect-preview', selected.preview_token, ...options, '--', file.fsPath],
                { timeout: 0 });
            // stderr は run が出力に書く。
            if (result.stdout.trim()) output.appendLine(result.stdout.trimEnd());
            if (result.code !== 0) {
                output.show(true);
                throw new Error(t('push.error'));
            }
            entry.submitted = true;
            vscode.window.showInformationMessage(path.basename(file.fsPath) + ' — ' + (result.stdout.trim().split('\n').pop() || t('push.done')));
        } finally {
            pushing.delete(project);
            refresh();
        }
    }

    function command(name, title, action, cancellable = false) {
        return vscode.commands.registerCommand(name, async uri => {
            const location = cancellable ? vscode.ProgressLocation.Notification : vscode.ProgressLocation.Window;
            try {
                await vscode.window.withProgress({ location, title, cancellable }, (_, token) => action(uri, token));
            } catch (error) {
                if (!(error instanceof vscode.CancellationError)) vscode.window.showErrorMessage(error.message);
            }
        });
    }

    // 開いている Markdown の同期状態。クリックで差分を開く。
    const statusBar = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 50);
    statusBar.name = 'esync';
    let statusUpdate = 0;
    async function updateStatusBar() {
        const current = ++statusUpdate;
        const doc = vscode.window.activeTextEditor?.document;
        const found = projects.length && doc?.uri.scheme === 'file' && doc.languageId === 'markdown'
            ? await status.documentsFor(doc.uri, undefined) : undefined;
        const view = found && statusBarView(found.matches, found.errors);
        if (current !== statusUpdate) return;
        if (!view) {
            statusBar.hide();
            return;
        }
        statusBar.text = view.text;
        statusBar.tooltip = view.tooltip;
        // 表示した送信先の差分を開く。ファイルが属するフォルダーではなく、同期設定のあるプロジェクトを使う。
        statusBar.command = { command: 'esync.previewFromStatusBar', title: t('status.review'),
            arguments: [{ file: doc.uri, matches: found.matches }] };
        statusBar.show();
    }

    // Explorer のバッジ。取得済みの同期状態だけを使い、表示のために eLabFTW へ問い合わせない。
    const decorations = {
        changed: new vscode.EventEmitter(),
        get onDidChangeFileDecorations() { return this.changed.event; },
        provideFileDecoration: uri => uri.scheme === 'file' ? fileDecoration(status.statesOf(uri)) : undefined,
    };

    const watcher = vscode.workspace.createFileSystemWatcher('**/' + configName);
    context.subscriptions.push(
        events, currentEvents, output, watcher,
        vscode.window.registerTreeDataProvider('esync.status', status),
        vscode.window.registerTreeDataProvider('esync.current', currentDocument),
        vscode.window.onDidChangeActiveTextEditor(() => currentEvents.fire()),
        vscode.workspace.onDidSaveTextDocument(doc => {
            if (doc.languageId === 'markdown') refresh();
        }),
        vscode.workspace.onDidChangeConfiguration(event => {
            if (event.affectsConfiguration('esync.executable')) {
                refresh();
                checkCli();
            }
        }),
        ...[previewScheme, reviewScheme].map(scheme => vscode.workspace.registerTextDocumentContentProvider(scheme, {
            provideTextDocumentContent: uri => previews.get(uri.toString())?.text,
        })),
        vscode.workspace.registerTextDocumentContentProvider(snapshotScheme, {
            provideTextDocumentContent: uri => snapshots.get(uri.toString()),
        }),
        // 差分タブを閉じたら、その左側と eLabFTW 側の本文も破棄する。
        vscode.workspace.onDidCloseTextDocument(doc => {
            const entry = previews.get(doc.uri.toString());
            if (entry) forget(entry);
        }),
        vscode.workspace.onDidChangeWorkspaceFolders(discover),
        watcher.onDidCreate(discover), watcher.onDidDelete(discover), watcher.onDidChange(discover),
        vscode.commands.registerCommand('esync.refresh', refresh),
        command('esync.previewFromPanel', t('progress.diff'), (row, token) => preview(row.resourceUri, row, token), true),
        command('esync.preview', t('progress.diff'), (uri, token) => preview(uri, undefined, token), true),
        command('esync.push', t('progress.push'), push),
        command('esync.showRemoteChanges', t('progress.remote'), showRemoteChanges),
        command('esync.previewFromStatusBar', t('progress.diff'), previewMatches, true),
        command('esync.pull', t('progress.pull'), pull),
        command('esync.adoptLocal', t('progress.force'), adoptLocal),
        command('esync.adoptRemote', t('progress.force'), adoptRemote),
        command('esync.batchSync', t('progress.batch'), async () =>
            batchSync(await articles.project(), run, loadDiff, dialogs.confirm, refresh, output)),
        command('esync.searchArticles', t('progress.search'), articles.search),
        command('esync.openArticleBeside', t('search.beside'), row => openBeside(row.doc)),
        command('esync.openArticle', t('progress.open'), row => vscode.env.openExternal(articleUri(row.doc))),
        command('esync.editArticle', t('progress.edit'), row => articles.edit(row)),
        command('esync.removeArticleEntry', t('progress.edit'), row => articles.edit(row, true)),
        command('esync.newDocument', t('progress.create'), articles.newDocument),
        command('esync.log', t('command.log'), articles.log),
        command('esync.showBackups', t('progress.backup'), showBackups),
        statusBar,
        vscode.window.registerFileDecorationProvider(decorations),
        events.event(() => decorations.changed.fire(undefined)),
        // 改名した文書の記事 ID が照会で分かったら、バッジも更新する。
        currentEvents.event(() => decorations.changed.fire(undefined)),
        decorations.changed,
        currentEvents.event(updateStatusBar),
    );
    await discover();
    // テスト用。拡張ホストのテストから内部の状態を確かめる。
    return { preview, statusBar, snapshots, previews, decorations, dialogs };
}

module.exports = { activate };
