// 同期一覧で選んだ文書だけを、確認時の送信先と方向で順に処理する。
const vscode = require('vscode');
const { t, stateLabel, entityLabel } = require('./i18n').forLanguage(vscode.env.language);
const path = require('node:path');

const { sendStates, assetActions } = require('./status');

async function batchSync(folder, run, loadDiff, confirm, refresh, output) {
    if (!folder) return;
    async function json(args, write = false) {
        const result = await run(folder, args, write ? { timeout: 0 } : {});
        const partialStatus = args[0] === 'status' && result.code === 1 && result.stdout.trim();
        if (result.code && !partialStatus) throw new Error(result.stderr.trim() || t('batch.error'));
        return JSON.parse(result.stdout);
    }
    function clean(file) {
        if (vscode.workspace.textDocuments.some(d => d.uri.toString() === file.toString() && d.isDirty)) {
            throw new Error(t('doc.unsaved', path.basename(file.fsPath)));
        }
    }
    const { documents, recovery_pending } = await json(['status', '--json']);
    if (recovery_pending) throw new Error(t('sync.recovery'));
    /** @type {(vscode.QuickPickItem & { doc: any, pull: boolean })[]} */
    const choices = documents.filter(doc => doc.path && doc.selector && !doc.error &&
        (sendStates.includes(doc.state) || doc.state === '取得待ち')).map(doc => {
        const pull = doc.state === '取得待ち';
        return { label: (pull ? '$(cloud-download) ' : '$(cloud-upload) ') + doc.path,
            description: (pull ? t('batch.pull') : t('batch.push')) + ' · ' + doc.target, detail: stateLabel(doc.state) + ' · ' + entityLabel(doc.entity)
                + (doc.entity_id == null ? '' : ' #' + doc.entity_id), doc, pull };
    });
    if (!choices.length) {
        await vscode.window.showInformationMessage(t('batch.empty'));
        return;
    }
    const selected = await vscode.window.showQuickPick(choices, { canPickMany: true,
        placeHolder: t('batch.choose') });
    if (!selected?.length) return;
    const plans = [];
    for (const { doc, pull } of selected) {
        const file = vscode.Uri.file(path.resolve(folder.uri.fsPath, doc.path));
        clean(file);
        const target = '--target=' + doc.selector;
        const { documents: diff } = await loadDiff(folder, file, [target]);
        const [review] = diff;
        // 未追跡の文書は、diff で既存記事の改名と判明することがある。
        const rename = doc.state === '未追跡' && review?.state === 'リネーム予定';
        if (diff.length !== 1 || review.error || review.selector !== doc.selector || review.entity !== doc.entity
                || (!rename && (review.state !== doc.state || review.entity_id !== doc.entity_id)) || !review.preview_token) {
            throw new Error(t('batch.statusChanged', doc.path));
        }
        const args = pull ? ['pull', '--json', '--incoming-only', target, '--expect-id=' + review.entity_id,
            '--expect-entity=' + review.entity, '--expect-server=' + review.server] : ['push', target, '--expect-preview', review.preview_token];
        let dest = doc.path;
        if (pull) {
            const preview = await json([...args, '--dry-run', '--', file.fsPath]);
            const incoming = preview.documents.find(d => d.entity_id === review.entity_id && d.result === 'would_pull');
            if (!incoming?.path) throw new Error(t('batch.planChanged', doc.path));
            dest = incoming.path;
            args.push('--expect-path=' + dest);
        }
        const article = review.server + ' / ' + doc.selector + ' / ' + entityLabel(doc.entity)
            + (review.entity_id == null ? t('entry.new') : ' #' + review.entity_id);
        const label = pull ? t('batch.incoming', article, dest) : t('batch.outgoing', doc.path, article);
        const assets = pull ? [] : (review.asset_changes || []);
        const missing = assets.find(a => a.action === 'missing');
        if (missing) throw new Error(t('batch.missing', doc.path, missing.path));
        const detail = [label, ...assets.map(a => t('batch.assets', assetActions[a.action] || a.action, a.path))].join('\n');
        plans.push({ detail, pull, file, dest: vscode.Uri.file(path.resolve(folder.uri.fsPath, dest)), args, label, review, target });
    }
    const pulls = plans.filter(p => p.pull).length;
    const counts = t('batch.counts', plans.length - pulls, pulls);
    if (!await confirm(counts + '\n\n' + plans.map(p => p.detail).join('\n'), t('batch.confirm'))) return;
    let completed = 0;
    try {
        for (const plan of plans) {
            const latest = await loadDiff(folder, plan.file, [plan.target]);
            clean(plan.file);
            clean(plan.dest);
            if (latest.documents.length !== 1 || JSON.stringify(latest.documents[0]) !== JSON.stringify(plan.review)) {
                throw new Error(t('batch.changed'));
            }
            const args = [...plan.args, '--', plan.file.fsPath];
            if (plan.pull) {
                const data = await json(args, true);
                if (data.documents.length !== 1 || data.documents[0].result !== 'pulled' || data.documents[0].conflict) {
                    throw new Error(t('batch.check'));
                }
            } else {
                const result = await run(folder, args, { timeout: 0 });
                if (result.stdout.trim()) output.appendLine(result.stdout.trimEnd());
                if (result.code) throw new Error(result.stderr.trim() || t('batch.pushError'));
            }
            output.appendLine(t('batch.done', plan.label));
            completed++;
        }
        vscode.window.showInformationMessage(t('batch.summary', counts));
    } catch (error) {
        const message = t('batch.stopped', completed, plans.length, plans[completed].label, error.message);
        output.appendLine(message);
        throw new Error(message);
    } finally {
        refresh();
    }
}

module.exports = { batchSync };
