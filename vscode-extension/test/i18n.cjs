// Standalone localization checks. They also run before extension-host tests.
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const root = process.env.ESYNC_TEST_EXTENSION_PATH || path.resolve(__dirname, '..');
const { forLanguage } = require(path.join(root, 'i18n.js'));
const readJson = name => JSON.parse(fs.readFileSync(path.join(root, name), 'utf8'));
const en = readJson('package.nls.json');
const ja = readJson('package.nls.ja.json');
const keys = Object.keys(en).sort();
assert.deepEqual(Object.keys(ja).sort(), keys);
for (const key of keys) {
    const slots = value => (value.match(/\{\d+\}/g) || []).sort();
    assert.deepEqual(slots(ja[key]), slots(en[key]), key);
    assert.ok(ja[key].trim() && en[key].trim(), key);
    assert.doesNotMatch(en[key], /[ぁ-んァ-ヶ一-龠]/, key);
}
for (const [, key] of JSON.stringify(readJson('package.json')).matchAll(/"%([^%"]+)%"/g)) {
    assert.ok(en[key] && ja[key], 'Missing manifest string ' + key);
}
const testTitle = '記録 {0} $& $1';
for (const [locale, expected] of [['en-US', 'en'], ['fr', 'en'], ['ja-JP', 'ja'], ['ja', 'ja']]) {
    const { language, t, stateLabel, remoteLabel, baseLabelFor } = forLanguage(locale);
    assert.equal(language, expected);
    const japanese = language === 'ja';
    assert.equal(stateLabel('競合'), japanese ? '競合' : 'Conflict');
    assert.equal(stateLabel('送信待ち'), japanese ? '送信待ち' : 'Pending push');
    assert.equal(remoteLabel('添付'), japanese ? '添付' : 'Attachments');
    assert.equal(baseLabelFor('前回の同期'), japanese ? '前回の同期' : 'Last sync');
    assert.equal(stateLabel('future_state'), 'future_state');
    assert.equal(remoteLabel('タイトル: 日報 → 週報'), 'タイトル: 日報 → 週報');
    assert.equal(stateLabel('constructor'), 'constructor');
    assert.equal(baseLabelFor('eLabFTW'), 'eLabFTW');
    assert.equal(t('entry.confirm', testTitle, 'URL', 'ACTION'),
        japanese ? testTitle + ' の URL でACTIONします。' : 'ACTION in ' + testTitle + ' (URL)?');
    const warning = t('force.remote', testTitle, '#42');
    assert.ok(warning.includes(testTitle) && warning.includes('#42') && warning.includes('esync restore'));
    assert.match(warning, japanese ? /ローカルの変更/ : /discards local changes/);
}
console.log('PASS: VS Code catalogs, locale fallback, CLI state labels, and placeholders');
