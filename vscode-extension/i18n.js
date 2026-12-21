// The extension manifest and runtime share the same VS Code message catalogs.
const en = require('./package.nls.json');
const ja = require('./package.nls.ja.json');

/** @typedef {keyof typeof en} Key */

/**
 * State codes and field names in CLI JSON are independent of the UI locale. Keep those values as
 * lookup keys and translate only for display. Unknown values pass through.
 * @param {string} locale
 */
function forLanguage(locale) {
    const language = /^ja(?:[-_]|$)/i.test(locale) ? 'ja' : 'en';
    const catalog = language === 'ja' ? ja : en;
    /**
     * Replace placeholders in one pass. File names, titles, etc. may contain
     * literal dollar signs, braces, or text that happens to match a UI label.
     * @param {Key} key
     * @param {...(string | number)} args
     */
    function t(key, ...args) {
        return (catalog[key] ?? en[key]).replace(/\{(\d+)\}/g, (_, index) => String(args[index]));
    }

    // The protocol values are fixed even if a translator changes a label.
    /** @param {Record<string, Key>} keys */
    function labels(keys) {
        const map = new Map(Object.entries(keys));
        return (/** @type {string} */ value) => {
            const key = map.get(value);
            return key ? t(key) : value;
        };
    }
    const stateLabel = labels({
        '競合': 'state.conflict', '競合マーカーあり': 'state.markers',
        'リモート削除': 'state.remoteDeleted', 'ローカル削除': 'state.localDeleted',
        '作成結果不明': 'state.unknownResult', '同期未完了': 'state.incomplete',
        '確認失敗': 'state.error', '基準情報なし': 'state.baseline',
        '取得待ち': 'state.pull', '送信待ち': 'state.push', 'リネーム予定': 'state.rename',
        '未追跡': 'state.untracked', '最新': 'state.current', '再開不可': 'state.cannotResume',
        'ローカルにファイルなし': 'state.missing',
    });
    const remoteLabel = labels({
        '本文': 'remote.body', 'タイトル': 'remote.title', '本文形式': 'remote.format',
        'カテゴリ': 'remote.category', 'タグ': 'remote.tags', '添付': 'remote.uploads',
    });
    const entityLabel = labels({ items: 'entity.items', experiments: 'entity.experiments' });

    /** @param {string} [value] */
    function baseLabelFor(value) {
        if (!value || value === '前回の同期') return t('diff.last');
        return value === '新規作成' ? t('diff.new') : value;
    }
    return { language, t, stateLabel, remoteLabel, baseLabelFor, entityLabel };
}

module.exports = { forLanguage };
