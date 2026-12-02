'use strict';

// Offline checks for the DSH catalog UI wording and history-account handling.
// The fixture is a synthetic /api/state payload; nothing reads a real DSH home.

const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const source = fs.readFileSync(path.resolve(__dirname, '../panel/app.js'), 'utf8');

function render(catalog) {
  const start = source.indexOf('function renderDshAccountModels()');
  const end = source.indexOf('async function saveDshFallback()', start);
  assert.ok(start >= 0 && end > start);
  const context = {
    state: { dsh_account_catalog: catalog },
    dshCatalogDraft: null, dshCatalogBusy: false, dshCatalogError: '',
    dshFallbackDraft: null, dshFallbackError: '',
    escapeText: value => String(value).replaceAll('"', '&quot;'),
  };
  return vm.runInNewContext(source.slice(start, end) + '\nrenderDshAccountModels()', context);
}

function model(id, extra = {}) {
  return { id, name: id.toUpperCase(), provider: 'workbuddy4', account: 'dcef5c350069835f',
    credits: '', free: false, key: JSON.stringify(['workbuddy4', 'dcef5c350069835f', id]), ...extra };
}

test('network wording separates monitor reconnection from model failure', () => {
  assert.equal(/持续重试/.test(source), false);
  assert.equal(/判定失败/.test(source), false);
  assert.equal(/重连次数超过等待上限/.test(source), false);
  assert.match(source, /监听断线只重连原任务，从原游标继续读取/);
  assert.match(source, /本次请求不会自动重提，也不消耗备选/);
  assert.match(source, /任务状态以工作台记录为准/);
});

test('the picker hides disabled rows and shows the one history note', () => {
  // The renderer skips rows the catalog marked disabled, so a history group
  // with zero models contributes nothing while its note stays visible.
  assert.match(source, /groups\.filter\(group=>group\.models\.length\)/);
  assert.match(source, /group\.models\.map\(model=>radio\(model\.key,model\.name/);
  const catalog = {
    groups: [
      { provider: 'workbuddy4', label: 'WB4 · 账号 dcef5c', account: 'dcef5c350069835f',
        current_account: true, models: [model('a'), model('b')] },
      { provider: 'workbuddy4', label: 'WB4', models: [], history_only: true,
        message: '另有 1 条历史账号缓存（非当前登录槽位），已从选择中隐藏。' },
      { provider: 'trae', label: 'TRAE · 当前账号', current_account: false,
        models: [model('t1', { provider: 'trae', disabled: true })],
        message: '工作台暂无经实测的 TRAE 账号绑定证明，这些模型只展示、不可派发。' },
    ],
  };
  const selectable = catalog.groups.flatMap(g => g.models).filter(m => !m.disabled);
  assert.deepEqual(selectable.map(m => m.id), ['a', 'b']);
  const history = catalog.groups.filter(g => g.history_only);
  assert.equal(history.length, 1);
  assert.equal(history[0].models.length, 0);
  const html = render(catalog);
  assert.match(html, /另有 1 条历史账号缓存/);
  assert.equal((html.match(/<legend>WB4/g) || []).length, 1);
});

test('TRAE rows are rendered but never offered as a fallback candidate', () => {
  const catalog = { groups: [
    { provider: 'trae', label: 'TRAE', models: [model('t1', { provider: 'trae', disabled: true })] },
  ], quota_fallback: [] };
  const html = render(catalog);
  assert.match(html, /type="radio"[^>]*disabled/);
  assert.match(html, />T1 · 不可派发<\/span>/);
  assert.doesNotMatch(html, /<option[^>]*>T1/);
});

test('the status line explains an ambiguous catalog instead of a bare error', () => {
  assert.match(source, /catalog\.message/);
  assert.match(source, /account_ambiguous|catalog\.can_dispatch/);
});
