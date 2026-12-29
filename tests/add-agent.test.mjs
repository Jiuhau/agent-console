import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

test('the dialog preselects the AI with the most left and blocks the ones that cannot run', () => {
  const context = { window: {} };
  runInNewContext(readFileSync(new URL('../ui/add-agent.js', import.meta.url), 'utf8'), context);
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
  const { form } = context.window.createAddAgent({ esc, renderAgentIcon: () => '' });
  const a = (id, left, x) => ({ id, client: 'claude', vendor: 'V', label: id, command: id, canOpen: true, canDispatch: true, dispatch: 'auto', available: true, blocked: '', quota: [{ label: '5 小时', left: 99 }, { label: '本周', left }], ...x });
  const html = form([a('low', 1), a('best', 69), a('empty', 100, { available: false, blocked: '<b>本周额度用完' }), a('off', 20, { dispatch: 'off', available: false, blocked: '已停用' }), a('scheduled', 30, { mode: 'off', available: false }), a('tool', 100, { canOpen: false, canDispatch: false })]);
  assert.match(html, /value="best" selected/);
  assert.equal(html.match(/ selected>/g).length, 1);
  assert.match(html, /5 小时剩 99% · 本周剩 69%/);
  assert.match(html, /value="empty" disabled/);
  assert.match(html, /value="off">/);
  assert.match(html, /value="scheduled">/);
  assert.match(html, /派活停用/);
  assert.doesNotMatch(html, /value="tool"|<b>/);
});

test('the account a question is about is chosen at first, unless it cannot run', () => {
  const context = { window: {} };
  runInNewContext(readFileSync(new URL('../ui/add-agent.js', import.meta.url), 'utf8'), context);
  const { form } = context.window.createAddAgent({ esc: String, renderAgentIcon: () => '' });
  const a = (id, left, available = true) => ({ id, client: 'claude', vendor: 'V', label: id, command: id, canOpen: true, canDispatch: true, dispatch: 'auto', available, blocked: '', quota: [{ label: '本周', left }] });
  const picked = (list) => /value="([^"]+)" selected/.exec(form(list, { preferred: 'own', label: '', example: '', hint: '' }))[1];
  assert.equal(picked([a('own', 1), a('rich', 99)]), 'own');
  assert.equal(picked([a('own', 1, false), a('rich', 99)]), 'rich');
});

// The dialog as the page would have it: the script asks for the form's fields when 「开始」 is pressed.
async function asking(use, accounts, hint) {
  const posts = [], dialogs = [], toasts = [];
  const fields = { account: 'a1', text: '晚上再跑' };
  const element = { addEventListener() {}, focus() {} };
  const context = { window: {}, document: { getElementById: () => element }, FormData: class { get(name) { return fields[name]; } } };
  runInNewContext(readFileSync(new URL('../ui/add-agent.js', import.meta.url), 'utf8'), context);
  const add = context.window.createAddAgent({ esc: String, renderAgentIcon: () => '', showToast: (x) => toasts.push(x), closeDialog() {}, hint: () => hint,
    apiGet: async () => accounts, apiPost: async (path, body) => posts.push([path, body]), dialog: (title, html, submit) => dialogs.push({ title, html, submit }) });
  await use(add);
  return { posts, dialogs, toasts, plain: (x) => JSON.parse(JSON.stringify(x)) };
}
const one = { ok: true, accounts: [{ id: 'a1', client: 'claude', vendor: 'V', label: 'V', command: '', canOpen: true, available: true, quota: [] }] };

test('add agent shows the hint its provider declared, or a general one', async () => {
  assert.match((await asking((add) => add.open(), one, '会开一个某某窗口')).dialogs[0].html, /form-hint">会开一个某某窗口</);
  assert.match((await asking((add) => add.open(), one, '')).dialogs[0].html, /form-hint">将在新窗口执行，如需登录也在该窗口操作。<\/p>/);
  const none = await asking((add) => add.open(), { ok: false, error: '没有插件提供「添加 Agent」' });
  assert.deepEqual([none.dialogs.length, none.toasts[0]], [0, '没有插件提供「添加 Agent」']);
});

test('a plugin asks its own question, and what it adds goes along', async () => {
  const s = await asking((add) => add.ask({ title: '定时间 · 甲', label: '什么时候', example: '晚上', hint: '说明', now: '白天', preferred: 'a1', draft: 'a1', body: { about: 'x' } }), one);
  assert.equal(s.dialogs[0].title, '定时间 · 甲');
  assert.match(s.dialogs[0].html, /现在[\s\S]*白天[\s\S]*什么时候[\s\S]*比如：晚上[\s\S]*说明/);
  await s.dialogs[0].submit.run();
  assert.deepEqual(s.plain(s.posts), [['/api/agents/open', { about: 'x', account: 'a1', text: '晚上再跑' }]]);
});
