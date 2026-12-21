// 「開いている文書」の記事操作。展開したグループだけを eLabFTW に問い合わせる。
const vscode = require('vscode');
const { t, entityLabel } = require('./i18n').forLanguage(vscode.env.language);
const path = require('node:path');

const groups = { tag: t('entry.tags'), relate: t('entry.links'), metadata: t('entry.metadata') };

function articleGroups(folder, doc) {
    return Object.entries(groups).map(([kind, label]) => Object.assign(
        new vscode.TreeItem(label, vscode.TreeItemCollapsibleState.Collapsed),
        { kind, folder, doc, contextValue: 'esync.group.' + kind }));
}

function articleUri(doc) {
    const url = new URL(doc.url);
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) {
        throw new Error(t('entry.invalidUrl'));
    }
    return vscode.Uri.parse(url.href);
}

async function openBeside(doc) {
    const uri = articleUri(doc);
    const command = 'workbench.action.browser.open';
    let message = t('entry.browserUnavailable');
    if ((await vscode.commands.getCommands(true)).includes(command)) {
        try {
            await vscode.commands.executeCommand(command, { url: new URL(doc.url).href, openToSide: true });
            return;
        } catch (error) {
            message = t('entry.browserError', error.message);
        }
    }
    const external = t('entry.openExternal');
    if (await vscode.window.showInformationMessage(message, external) === external) {
        await vscode.env.openExternal(uri);
    }
}

/** @param {() => vscode.WorkspaceFolder[]} projects */
function articleActions(run, projects, refresh, output, dialogs) {
    async function json(folder, args, writing = false, input = undefined) {
        const result = await run(folder, args, writing ? { timeout: 0, input } : {});
        if (result.code !== 0) throw new Error(result.stderr.trim() || t('entry.requestFailed'));
        return JSON.parse(result.stdout);
    }
    async function article(row, action, options = [], writing = false, input = undefined) {
        const { doc, folder, kind } = row;
        if (!doc.selector || !Number.isSafeInteger(doc.entity_id) || doc.entity_id <= 0) {
            throw new Error(t('entry.unknown'));
        }
        const args = [kind, '--json', '--target=' + doc.selector, '--expect-article-url=' + doc.url,
            action, '--id=' + doc.entity_id];
        if (kind !== 'metadata') args.push('--entity=' + doc.entity);
        return json(folder, [...args, ...options], writing, input);
    }
    async function children(row) {
        try {
            const { kind } = row;
            const data = await article(row, kind === 'metadata' ? 'get' : 'list');
            const leaf = (label, value, description = '') => Object.assign(new vscode.TreeItem(label),
                { folder: row.folder, doc: row.doc, kind, value, description, contextValue: 'esync.entry.' + kind });
            let rows;
            if (kind === 'tag') rows = data.entities[0].tags.map(tag => leaf(tag, tag));
            else if (kind === 'relate') {
                rows = Object.entries(data.sources[0].links).flatMap(([type, links]) => links.map(link =>
                    leaf(entityLabel(type) + ' #' + link.id, { type, id: link.id }, link.title)));
            } else {
                if (!Array.isArray(data.entities[0].fields)) throw new Error(t('entry.version'));
                rows = data.entities[0].fields.map(({ key, text, token }) =>
                    Object.assign(leaf(key, key, text), { previousToken: token }));
            }
            return rows.length ? rows : [new vscode.TreeItem(t('entry.empty', groups[kind]))];
        } catch (error) {
            return [new vscode.TreeItem(error.message)];
        }
    }
    async function edit(row, remove = false) {
        const { kind, doc } = row;
        let action = remove ? 'remove' : 'add';
        let options, summary, input;
        if (kind === 'tag') {
            const tag = remove ? row.value : await vscode.window.showInputBox({ prompt: t('entry.tagName') });
            if (!tag?.trim()) return;
            options = ['--', tag];
            summary = remove ? t('entry.removeTag', tag) : t('entry.addTag', tag);
        } else if (kind === 'relate') {
            let dest = row.value;
            if (!remove) {
                const choice = await vscode.window.showQuickPick(['items', 'experiments'].map(type => ({
                    label: entityLabel(type), type,
                })), { placeHolder: t('entry.linkType') });
                const type = choice?.type;
                if (!type) return;
                const id = await vscode.window.showInputBox({ prompt: t('entry.linkId'),
                    validateInput: v => /^[1-9]\d*$/.test(v) && Number.isSafeInteger(Number(v)) ? undefined : t('entry.positive') });
                if (!id) return;
                dest = { type, id };
            }
            options = ['--to=' + dest.type, '--', String(dest.id)];
            summary = remove ? t('entry.removeLink', entityLabel(dest.type), dest.id)
                : t('entry.addLink', entityLabel(dest.type), dest.id);
        } else {
            const key = row.value ?? await vscode.window.showInputBox({ prompt: t('entry.key'),
                validateInput: v => v.trim() && !v.includes('=') ? undefined : t('entry.keyError') });
            if (!key) return;
            const value = await vscode.window.showInputBox({ prompt: t('entry.value', key), value: row.description || '' });
            if (value === undefined) return;
            input = JSON.stringify({ key, value, previous_token: row.previousToken });
            options = ['--edit-stdin'];
            action = 'set';
            summary = t('entry.setMetadata', key);
        }
        if (!await dialogs.confirm(t('entry.confirm', doc.target, doc.url, summary), t('entry.confirmButton'))) return;
        await article(row, action, options, true, input);
        refresh();
    }
    /** @returns {Promise<vscode.WorkspaceFolder | undefined>} */
    async function project() {
        const folders = projects();
        if (!folders.length) throw new Error(t('project.open'));
        if (folders.length === 1) return folders[0];
        const choice = await vscode.window.showQuickPick(folders.map(folder => ({
            label: folder.name, description: folder.uri.fsPath, folder })), { placeHolder: t('project.choose') });
        return choice?.folder;
    }
    async function openMarkdown(folder, doc, targets) {
        if (doc.local_path) {
            const local = vscode.Uri.file(path.resolve(folder.uri.fsPath, doc.local_path));
            try {
                const stat = await vscode.workspace.fs.stat(local);
                if (stat.type & vscode.FileType.File) {
                    await vscode.window.showTextDocument(local);
                    return;
                }
            } catch (error) {
                if (error.code !== 'FileNotFound') throw error;
            }
        }
        const choices = targets.filter(candidate => candidate.entity === doc.entity && candidate.selector).map(candidate => ({
            label: candidate.target, description: candidate.docs_dir, selector: candidate.selector,
        }));
        if (!targets.some(candidate => candidate.selector)) throw new Error(t('entry.unknownConnection'));
        const target = !choices.length ? targets.find(candidate => candidate.selector) : choices.length === 1 ? choices[0]
            : await vscode.window.showQuickPick(choices, { placeHolder: t('entry.chooseFolder') });
        if (!target) return;
        const args = ['pull', '--json', '--target=' + target.selector, '--entity=' + doc.entity,
            '--id=' + doc.id, '--expect-article-url=' + doc.url];
        const resultDoc = data => {
            const result = data.documents.find(d => d.entity === doc.entity && d.entity_id === doc.id);
            if (!result?.path || result.error) throw new Error(result?.error || t('entry.noDestination'));
            return result;
        };
        const plan = resultDoc(await json(folder, [...args, '--dry-run']));
        const file = vscode.Uri.file(path.resolve(folder.uri.fsPath, plan.path));
        if (plan.result !== 'existing') {
            if (plan.result !== 'would_pull') throw new Error(t('entry.blocked'));
            const notice = choices.length ? '' : t('entry.addTarget');
            if (!await dialogs.confirm(t('entry.pull', entityLabel(doc.entity), doc.id, doc.title, plan.path, notice), t('pull.confirmButton'))) return;
            if (vscode.workspace.textDocuments.some(d => d.isDirty && d.uri.toString() === file.toString())) {
                throw new Error(t('doc.unsaved', plan.path));
            }
            try {
                const result = resultDoc(await json(folder, [...args, '--expect-path=' + plan.path], true));
                if (!['existing', 'pulled'].includes(result.result)) throw new Error(t('entry.pullFailed'));
                await vscode.window.showTextDocument(vscode.Uri.file(path.resolve(folder.uri.fsPath, result.path)));
            } finally {
                refresh();
            }
        } else {
            await vscode.window.showTextDocument(file);
        }
    }
    async function search() {
        const folder = await project();
        if (!folder) return;
        const { targets } = await json(folder, ['new', '--json', '--list-targets']);
        const connections = new Map();
        for (const target of targets) {
            const profile = target.profile ?? target.selector;
            if (target.selector && !connections.has(profile)) connections.set(profile, target.selector);
        }
        if (!connections.size && targets.length) throw new Error(t('search.unknownTarget'));
        const profiles = [...connections.keys()];
        const profile = profiles.length > 1
            ? await vscode.window.showQuickPick(profiles, { placeHolder: t('search.connection') }) : profiles[0];
        if (profiles.length && profile === undefined) return;
        const keyword = await vscode.window.showInputBox({ prompt: t('search.prompt') });
        if (keyword === undefined) return;
        const args = ['search', '--json', '--scope', 'all', '--entity', 'all', '--order', 'lastchange', '--sort', 'desc', '--limit', '20'];
        if (profile !== undefined) args.push('--target=' + connections.get(profile));
        let offset = 0;
        while (true) {
            const page = await json(folder, [...args, '--offset', String(offset), '--', ...(keyword.trim() ? [keyword.trim()] : [])]);
            const limitMessage = t('search.limit');
            if (!page.results.length) {
                await vscode.window.showInformationMessage(page.truncated ? limitMessage : t('search.empty'));
                return;
            }
            /** @type {(vscode.QuickPickItem & { doc?: any })[]} */
            const items = page.results.map(doc => ({
                label: doc.title || t('entry.untitled'), description: entityLabel(doc.entity) + ' #' + doc.id,
                detail: t('search.updated', doc.modified_at || t('search.unknownDate')), doc,
            }));
            if (Number.isSafeInteger(page.next_offset) && page.next_offset > offset) items.push({ label: t('search.next') });
            const choice = await vscode.window.showQuickPick(items, {
                placeHolder: page.truncated ? limitMessage : t('search.choose'),
            });
            if (!choice) return;
            if (choice.doc) {
                const markdown = choice.doc.local_path ? t('search.openMarkdown') : t('search.pull');
                const beside = t('search.beside');
                const action = await vscode.window.showQuickPick([beside, markdown], { placeHolder: choice.label });
                if (action === beside) return openBeside(choice.doc);
                if (action === markdown) return openMarkdown(folder, choice.doc,
                    targets.filter(candidate => (candidate.profile ?? candidate.selector) === profile));
                return;
            }
            offset = page.next_offset;
        }
    }
    async function newDocument() {
        const folder = await project();
        if (!folder) return;
        const { targets } = await json(folder, ['new', '--json', '--list-targets']);
        const choices = targets.filter(candidate => candidate.selector).map(candidate => ({
            label: candidate.target, description: candidate.docs_dir, selector: candidate.selector, pattern: candidate.pattern,
        }));
        if (!choices.length) throw new Error(t('new.unknownTarget'));
        /** @type {any} */
        const target = await vscode.window.showQuickPick(choices, { placeHolder: t('new.target') });
        if (!target) return;
        const args = ['new', '--json', '--target=' + target.selector];
        const { templates } = await json(folder, [...args, '--list']);
        if (!templates.length) throw new Error(t('new.empty'));
        /** @type {any} */
        const template = await vscode.window.showQuickPick(templates.map(candidate => ({
            label: candidate.title || t('entry.untitled'), description: '#' + candidate.id, id: candidate.id,
        })),
            { placeHolder: t('new.template') });
        if (!template) return;
        const title = await vscode.window.showInputBox({ prompt: t('new.title'), value: template.label });
        if (!title?.trim()) return;
        const create = [...args, '--template-id=' + template.id, '--title=' + title];
        if (target.pattern && !['*.md', '**/*.md'].includes(target.pattern)) {
            const filename = await vscode.window.showInputBox({ prompt: t('new.file', target.description, target.pattern) });
            if (!filename?.trim()) return;
            create.push('--output=' + path.resolve(folder.uri.fsPath, target.description, filename));
        }
        const result = await json(folder, create, true);
        await vscode.window.showTextDocument(vscode.Uri.file(path.resolve(folder.uri.fsPath, result.path)));
        refresh();
    }
    async function log() {
        const folder = await project();
        if (!folder) return;
        const result = await run(folder, ['log']);
        if (result.code !== 0) throw new Error(result.stderr.trim() || t('log.error'));
        output.appendLine('── ' + folder.name + ' ──\n' + result.stdout.trimEnd());
        output.show(true);
    }
    return { children, edit, newDocument, search, log, project };
}
module.exports = { articleActions, articleGroups, articleUri, openBeside };
