import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

const source = readFileSync(new URL('../ui/plugins-page.js', import.meta.url), 'utf8');

// Draws the plugin page from one reply of /api/plugins and keeps what it painted.
async function draw(plugins, available, problems = [], start = async () => ({}), extra = {}) {
  const view = { listeners: {}, addEventListener(type, fn) { this.listeners[type] = fn; } };
  const manuals = [], posts = [], reloads = [], toasts = [], dialogs = [];
  let html = '';
  const context = { window: { sessionStorage: { getItem: () => '', removeItem() {} } }, document: { getElementById: () => view }, setTimeout: () => 0, clearTimeout };
  runInNewContext(source, context);
  const page = context.window.createPluginsPage({
    esc: (x) => String(x), showToast: (x) => toasts.push(x), notice: (x) => x, dialog: (...args) => dialogs.push(args), closeDialog() {},
    apiPost: async (path, body) => { posts.push([path, body]); return path === '/api/plugins/start' ? start() : (extra.replies || {})[path] || {}; },
    apiGet: async () => ({ plugins, problems, install: { available, managed: {}, problems: [], busy: null, last: extra.last || null, unfinished: '' } }),
    paint: (_el, value) => { html = value; }, page: () => 'plugins', renderTopbar() {}, failure: () => '', reload: () => reloads.push(1), typing: () => Boolean(extra.typing),
    installManager: (id) => manuals.push(id), stoppedLines: (p) => ['判断依据：' + p.reason, p.watch, '启动记录：' + p.log],
  });
  page.init();
  await page.load();
  return { html: () => html, view, manuals, page, posts, reloads, toasts, dialogs };
}

const card = (id, name, state = 'ok') => ({ id, name, state, stateText: state === 'missing' ? '没装' : '已启用', reason: '', version: '1.0.0' });

test('a manager that would fill empty pages comes first, once, and names them', async () => {
  const s = await draw([card('other', '别的卡')],
    [{ id: 'm1', name: '某某管家', description: '说明', planned: true, fills: ['one', 'two'], pages: ['第一页', '第二页'] }]);
  const html = s.html();
  assert.equal(html.split('某某管家').length, 2);
  assert.match(html, /可以安装[\s\S]*某某管家[\s\S]*装上会多出这几页：第一页、第二页[\s\S]*还没有下载地址，拿到安装包后用「从文件安装」[\s\S]*安装说明[\s\S]*别的卡/);
  assert.match(html, /<details class="plugin-advanced"><summary[^>]*>高级选项<\/summary>[\s\S]*添加来源/);
  s.view.listeners.click({ target: { closest: (x) => (x === '[data-plugin-guide]' ? { getAttribute: () => 'm1' } : null) } });
  assert.deepEqual(s.manuals, ['m1']);
});

test('with nothing missing the installed ones come first, adding a source folded away', async () => {
  const s = await draw([card('one', '甲卡'), { ...card('two', '乙卡'), reason: '「添加 Agent」现在用的是插件「甲」的' }], []);
  assert.match(s.html(), /停用插件不会关闭对应程序。[\s\S]*甲卡[\s\S]*乙卡[\s\S]*现在用的是插件「甲」的[\s\S]*可以安装[\s\S]*data-plugin-pick[\s\S]*暂无可安装的插件[\s\S]*高级选项[\s\S]*添加来源/);
  assert.doesNotMatch(s.html(), /plugin-advanced" open/);
  assert.match(s.html(), /<time>v1\.0\.0<\/time>/);
  assert.doesNotMatch(s.html(), /外部插件/);
  const noVer = await draw([{ ...card('one', '无版本'), version: '' }], []);
  assert.doesNotMatch(noVer.html(), /<time>/);
});

test('nothing installed at all: only what can be installed, no card', async () => {
  const s = await draw([], [{ id: 'm1', name: '某某管家', description: '', planned: true, fills: ['one'], pages: ['第一页'] }]);
  assert.match(s.html(), /可以安装[\s\S]*某某管家/);
  assert.doesNotMatch(s.html(), /停用插件不会关闭对应程序。/);
});

test('a stopped plugin says why, what is being done and where the log is, and its button stays usable', async () => {
  const off = { ...card('off', '停着的', 'stopped'), stateText: '没启动', reason: '连不上端口', watch: '中控台不再自动试', log: 'off.log', canStart: true };
  for (const start of [async () => ({ message: '已发出启动命令' }), async () => { throw new Error('正在换文件'); }]) {
    const s = await draw([off], [], ['config.json 用不了'], start);
    assert.match(s.html(), /config\.json 用不了[\s\S]*判断依据：连不上端口[\s\S]*中控台不再自动试[\s\S]*启动记录：off\.log[\s\S]*data-plugin-start/);
    const button = { disabled: false, getAttribute: () => '0' };
    await s.view.listeners.click({ target: { closest: (x) => (x === '[data-plugin-start]' ? button : null) } });
    assert.equal(button.disabled, false);
  }
});

const press = (s, selector, button = { disabled: false, getAttribute: () => '' }) =>
  s.view.listeners.click({ target: { closest: (x) => (x === selector ? button : null) } });

test('a chosen package file goes through the same confirmation; cancelling asks nothing', async () => {
  const plan = { id: 'm1', action: 'update', token: 't', title: '更新「某某」', lines: ['一行'], deletes: [], keeps: [], canDeleteData: false };
  const s = await draw([], [], [], undefined, { replies: { '/api/plugins/pick': { file: 'C:/x.zip' }, '/api/plugins/plan': plan } });
  await press(s, '[data-plugin-pick]');
  assert.deepEqual(JSON.parse(JSON.stringify(s.posts)), [['/api/plugins/pick', {}], ['/api/plugins/plan', { file: 'C:/x.zip' }]]);
  assert.equal(s.dialogs[0][0], '更新「某某」');
  assert.equal(s.dialogs[0][2].label, '确认更新');
  await s.dialogs[0][2].run();
  assert.deepEqual(JSON.parse(JSON.stringify(s.posts.at(-1))),
    ['/api/plugins/apply', { id: 'm1', action: 'update', token: 't', deleteData: false, file: 'C:/x.zip' }]);
  const none = await draw([], [], [], undefined, { replies: { '/api/plugins/pick': { file: '' } } });
  await press(none, '[data-plugin-pick]');
  assert.equal(none.posts.length, 1);
});

test('what an install command says to do next stays on the page', async () => {
  const s = await draw([], [], [], undefined, { last: { seq: 1, ok: true, message: '「某某」装好了', next: ['下一步：运行向导'] } });
  assert.match(s.html(), /「某某」装好了。下一步：运行向导/);
});

test('what a failed command printed stands below the message, and nothing when it printed nothing', async () => {
  const last = { seq: 1, ok: false, message: '没安装成', next: [], output: ['缺 a.json', '  先建它'] };
  const s = await draw([], [], [], undefined, { last });
  assert.match(s.html(), /没安装成[\s\S]*命令输出：[\s\S]*<pre[^>]*>缺 a\.json\n  先建它<\/pre>/);
  assert.doesNotMatch((await draw([], [], [], undefined, { last: { ...last, output: [] } })).html(), /<pre/);
});

test('a change made from the command line reloads the page, but not under the hands of somebody typing', async () => {
  const idle = await draw([], []);
  idle.page.changed('装好了');
  assert.deepEqual([idle.reloads.length, idle.toasts], [1, []]);
  const typing = await draw([], [], [], undefined, { typing: true });
  typing.page.changed('装好了');
  assert.deepEqual([typing.reloads.length, typing.toasts], [0, ['装好了']]);
});
