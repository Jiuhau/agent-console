import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

const read = (name) => readFileSync(new URL('../ui/' + name, import.meta.url), 'utf8');

// Just enough of a page for the shell: elements remember their classes, markup and listeners.
function fakePage() {
  const elements = {};
  const element = (id = '') => {
    const classes = new Set();
    const found = {};
    const el = {
      id, innerHTML: '', textContent: '', style: {}, attributes: {}, listeners: {}, children: [],
      classList: {
        add: (c) => classes.add(c), remove: (c) => classes.delete(c), contains: (c) => classes.has(c),
        toggle: (c, on) => { (on ?? !classes.has(c)) ? classes.add(c) : classes.delete(c); },
      },
      addEventListener(type, fn) { (this.listeners[type] ??= []).push(fn); },
      setAttribute(name, value) { this.attributes[name] = value; },
      getAttribute(name) { return this.attributes[name] ?? null; },
      removeAttribute(name) { delete this.attributes[name]; },
      insertAdjacentHTML(_where, html) { this.innerHTML = html + this.innerHTML; },
      querySelector(selector) {
        if (selector.startsWith('[data-plugin-error')) return this.innerHTML.includes(selector.slice(1, -1)) ? {} : null;
        return (found[selector] ??= element());
      },
      querySelectorAll: () => [],
      appendChild(child) { this.children.push(child); elements[child.id] = child; },
      contains: () => false,
      focus() {},
      insertBefore(child) { elements[child.id] = child; child.parentNode = this; },
      remove() { delete elements[this.id]; },
      nextSibling: null, firstChild: null,
    };
    return el;
  };
  const document = {
    addEventListener() {}, createElement: () => element(), documentElement: element(), activeElement: null,
    getElementById: (id) => (id.startsWith('state-') || id.startsWith('shell') ? elements[id] ?? null : (elements[id] ??= element(id))),
  };
  for (const id of ['topbarActions', 'pagePill']) (elements[id] = element(id)).parentNode = element();
  return { elements, document };
}

const page = (id, order) => ({ id, title: id + '页', icon: '<svg ></svg>', order });
const plugin = (id, order, extra = {}) => ({ id, name: id + '插件', pages: order ? [page(id, order)] : [], extends: [], replaces: {}, provides: {},
  state: 'ok', reason: '', canStart: false, hasData: true, scripts: [id + '.js'], styles: [], ...extra });

function shell(plugins, factories, addAgent = {}, guide) {
  const { elements, document } = fakePage();
  elements.pluginData = { textContent: JSON.stringify({ plugins, guide }) };
  const errors = [];
  const posts = [];
  const replies = {};
  const context = {
    URLSearchParams, setTimeout, clearTimeout, console: { error: (e) => errors.push(String(e)) },
    window: { addEventListener() {}, location: { search: '' }, createAddAgent: () => addAgent, createPluginsPage: () => ({ load() {}, topbar: () => ({ title: '插件管理', pill: null, actions: '' }), install: (id) => posts.push(['install', id]), pick: async () => { posts.push(['pick']); } }) },
    document,
    fetch: async (url, options = {}) => { posts.push([url, options.body]); return { ok: true, json: async () => structuredClone(replies[url] ?? {}) }; },
  };
  runInNewContext(read('plugin-host.js'), context);
  for (const [id, factory] of Object.entries(factories)) context.window.Console.register(id, factory);
  runInNewContext(read('todo.js'), context);
  runInNewContext(read('guide.js'), context);
  runInNewContext(read('app.js').replace('  boot();', `
    Object.assign(globalThis, { activateAll, switchPage, renderSidebar, applyStatePayload, applyFront, failures, instances, els, submitModal, canAddAgent, canOpenTask, openTask, pollPlugins, todo, renderAgentIcon, connectEvents });
    activateAll();
    guide.init();`), context);
  return { c: context, elements, errors, posts, replies };
}

const simple = (log, id) => (host) => ({
  pages: { [id]: {
    enter: () => log.push(id + ':enter'), topbar: () => host.topbar.set({ actions: id + ' buttons' }),
    nav: () => ({ badge: 3 }),
  } },
  onState: () => log.push(id + ':state'),
});

test('a plugin that throws is reported on its own page and the others keep working', () => {
  const log = [];
  const boom = () => { throw new Error('炸了'); };
  const s = shell([plugin('good', 10), plugin('bad', 20), plugin('boom', 30), plugin('silent', 40), plugin('extra', 0, { extends: ['good'] })], {
    good: (host) => ({ pages: { good: { ...simple(log, 'good')(host).pages.good,
      topbar: () => host.topbar.set({ actions: 'good ' + host.extensions.join('button') }) } },
      onState: () => log.push('good:state') }),
    bad: boom,
    boom: () => ({ pages: { boom: { nav: boom, topbar: boom, enter: boom } }, onState: boom }),
    extra: (host) => { host.extend('good', { button: boom }); return {}; },
  });
  s.c.applyStatePayload({ todoCount: 2 });
  s.c.switchPage('boom', false);
  s.c.switchPage('good', false);
  assert.deepEqual(log, ['good:state', 'good:enter']);
  assert.equal(s.elements.pageTitle.textContent, 'good页');
  assert.equal(s.elements.topbarActions.innerHTML, 'good ');
  assert.match(s.elements['view-boom'].innerHTML, /「boom插件」出错了：炸了/);
  assert.match(s.elements['view-bad'].innerHTML, /「bad插件」出错了/);
  assert.match(s.elements['view-silent'].innerHTML, /页面脚本没有登记/);
  assert.match(s.elements['view-good'].innerHTML, /「extra插件」出错了/);
  assert.match(s.elements.navList.innerHTML, /data-nav="good"[\s\S]*data-nav="bad"/);
});

test('not installed means no page at all', () => {
  const s = shell([plugin('good', 10)], { good: simple([], 'good'), ghost: () => assert.fail('not installed, never started') });
  s.c.renderSidebar();
  assert.doesNotMatch(s.elements.navList.innerHTML, /ghost/);
});

test('installed but stopped or incompatible: the reason, a start button, nothing loaded', () => {
  const s = shell([plugin('good', 10),
    plugin('off', 20, { state: 'stopped', reason: '没启动（连不上它的本机端口）', canStart: true }),
    plugin('old', 30, { state: 'incompatible', reason: '它用的接口版本是 9', canStart: true, scripts: [] })],
  { good: simple([], 'good'), off: () => assert.fail('a stopped plugin must not run'), old: () => assert.fail('never loaded') });
  s.c.switchPage('off', false);
  const off = s.elements['state-off'];
  assert.match(off.innerHTML, /「off插件」的接口没在跑[\s\S]*判断依据：没启动（连不上它的本机端口[\s\S]*data-plugin-run/);
  assert.equal(off.classList.contains('active'), true);
  assert.equal(s.elements.pagePillText.textContent, '没启动');
  off.listeners.click[0]({ target: { closest: () => ({}) } });
  assert.deepEqual(s.posts.at(-1), ['/api/plugins/start', '{"id":"off"}']);
  s.c.switchPage('old', false);
  assert.match(s.elements['state-old'].innerHTML, /版本不兼容[\s\S]*接口版本是 9/);
  assert.doesNotMatch(s.elements['state-old'].innerHTML, /data-plugin-run/);
  assert.equal(off.classList.contains('active'), false);
});

const manager = (extra = {}) => ({ id: 'm1', name: '某某管家', homepage: '', package: false,
  guide: { needs: ['系统甲'], steps: [{ text: '第一步', commands: ['run a', 'run b'] }] }, ...extra });
// 没装的管家占着它那一页，说明来自安装来源清单。
const gone = () => ({ ...plugin('m1', 0, { state: 'missing', name: '某某管家', scripts: [], hasData: false }), pages: [{ ...page('gone', 20), missing: '装上后，这里会显示某某。' }] });
const press = (el, selector) => el.listeners.click[0]({ target: { closest: (s) => (s === selector ? {} : null) } });

test('the page of a manager that is not installed names it and opens its install instructions, without red', () => {
  const s = shell([plugin('good', 10), gone()], { good: simple([], 'good') }, {},
    { visible: false, steps: [], managers: [manager()] });
  s.c.switchPage('gone', false);
  const pane = s.elements['state-gone'];
  assert.match(pane.innerHTML, /还没装某某管家[\s\S]*装上后，这里会显示某某。[\s\S]*data-plugin-get[^>]*>安装某某管家</);
  assert.doesNotMatch(pane.innerHTML, /data-plugin-run/);
  assert.equal(s.elements.pagePillText.textContent, '没装');
  assert.equal(s.elements.pagePill.className, 'page-pill');
  press(pane, '[data-plugin-get]');
  assert.equal(s.elements.modalTitle.textContent, '安装说明 · 某某管家');
  assert.match(s.elements.modalContent.innerHTML, /还没有下载地址，用从文件安装[\s\S]*data-guide-file[^>]*>从文件安装[\s\S]*系统甲[\s\S]*第一步[\s\S]*run a\nrun b/);
  assert.doesNotMatch(s.elements.modalContent.innerHTML, /data-guide-home/);
  press(s.elements.modalContent, '[data-guide-file]');
  assert.deepEqual(s.posts.at(-1), ['pick']);
});

test('a manager with a published package installs in one click, a home page gets a button', () => {
  const published = shell([plugin('good', 10), gone()], { good: simple([], 'good') }, {},
    { visible: false, steps: [], managers: [manager({ package: true })] });
  published.c.switchPage('gone', false);
  press(published.elements['state-gone'], '[data-plugin-get]');
  assert.deepEqual(published.posts.at(-1), ['install', 'm1']);

  const home = shell([plugin('good', 10), gone()], { good: simple([], 'good') }, {},
    { visible: false, steps: [], managers: [manager({ homepage: 'https://example.com/m' })] });
  home.c.switchPage('gone', false);
  press(home.elements['state-gone'], '[data-plugin-get]');
  assert.match(home.elements.modalContent.innerHTML, /data-guide-home[^>]*>打开下载页/);
  assert.doesNotMatch(home.elements.modalContent.innerHTML, /还没有下载地址/);
});

const install = (id, state, extra = {}) => ({ kind: 'install', id, state, text: id + ' 能做的事', optional: false, ...extra });
const signIn = (state) => ({ kind: 'signIn', id: 'm1', title: '登录 AI 账号', text: '至少登录一个', after: 1, state });
const welcome = (steps) => ({ visible: true, steps, plugins: 'a', managers: [manager({ id: 'm1', name: 'Abc 管家' }), manager({ id: 'm2', name: '乙管家' })] });

test('the guide is the first screen and the first entry, with the steps the list gives as they stand', () => {
  const s = shell([plugin('good', 10)], { good: simple([], 'good') }, {},
    welcome([install('m1', 'todo'), signIn('waiting'), install('m2', 'todo', { optional: true })]));
  s.c.renderSidebar();
  s.c.switchPage('guide', false);
  assert.match(s.elements.navList.innerHTML, /^<button type="button" class="nav-item" data-nav="guide">[\s\S]*开始使用[\s\S]*data-nav="good"/);
  assert.equal(s.elements.pageTitle.textContent, '开始使用');
  const html = s.elements['view-guide'].innerHTML;
  assert.match(html, /还差几步就能用/);
  assert.match(html, /<strong>安装 Abc 管家<\/strong>：m1 能做的事[\s\S]*未完成[\s\S]*data-guide-install="m1"/);
  assert.match(html, /<strong>登录 AI 账号<\/strong>：至少登录一个[\s\S]*等第 1 步/);
  assert.match(html, /<strong>安装乙管家<\/strong>（可选）：m2 能做的事[\s\S]*data-guide-install="m2"[\s\S]*data-guide-skip="m2"[\s\S]*data-guide-close/);
  assert.equal(html.match(/data-guide-skip/g).length, 1);
});

test('steps tick themselves, unknown says so, skipping and closing go to the console', () => {
  const s = shell([plugin('good', 10)], { good: simple([], 'good') }, {},
    welcome([install('m1', 'done'), signIn('unknown'), install('m2', 'skipped', { optional: true })]));
  s.c.switchPage('guide', false);
  const view = s.elements['view-guide'];
  assert.match(view.innerHTML, /guide-step done[^>]*><span class="step-num">✓[\s\S]*已完成[\s\S]*还没查到[\s\S]*已跳过/);
  assert.doesNotMatch(view.innerHTML, /data-guide-skip/);
  press(view, '[data-guide-close]');
  assert.deepEqual(s.posts.at(-1), ['/api/guide', '{"action":"close"}']);
  const skip = shell([], {}, {}, welcome([install('m2', 'todo', { optional: true })]));
  skip.c.switchPage('guide', false);
  skip.elements['view-guide'].listeners.click[0]({ target: { closest: (x) => (x === '[data-guide-skip]' ? { getAttribute: () => 'm2' } : null) } });
  assert.deepEqual(skip.posts.at(-1), ['/api/guide', '{"action":"skip","id":"m2"}']);
});

test('without the guide there is no entry and the first page is as before', () => {
  const s = shell([plugin('good', 10)], { good: simple([], 'good') }, {}, { visible: false, steps: [], managers: [] });
  s.c.renderSidebar();
  assert.doesNotMatch(s.elements.navList.innerHTML, /开始使用/);
  s.c.switchPage('guide', false);
  assert.equal(s.elements.pageTitle.textContent, 'good页');
});

const click = (el, selector) => el.listeners.click[0]({ target: { closest: (s) => (s === selector ? {} : null) } });
const quiet = (id) => () => ({ pages: { [id]: { topbar: () => {} } } });
// 两个夹具：lamps 的页有扩展位 lamps，costs 往里摆东西。
const lamps = (extra = {}) => plugin('lamps', 10, { pages: [{ ...page('lamps', 10), slot: 'lamps' }], ...extra });
const costs = (extra = {}) => plugin('costs', 0, { extends: ['lamps'], ...extra });
const costsPage = (log = [], more = {}) => (host) => {
  const spot = host.extend('lamps', {
    topbarButtons: () => '<button id="costsBtn">核对账单</button>',
    panel: () => '<div>账单到期</div>',
    topbarClick: (e) => { if (!e.target.closest('#costsBtn')) return false; log.push('check'); return true; },
    ...more,
  });
  log.spot = spot;
  return {};
};
const placesButtons = (host) => ({ pages: { lamps: { topbar: () => host.topbar.set({ actions: host.extensions.join('topbarButtons') }) } } });

test('a page that knows nothing of the others still gets what they add, and add agent where it is declared', () => {
  const log = [];
  const s = shell([lamps({ provides: { addAgent: { page: 'lamps' } } }), costs(), plugin('other', 30)],
    { lamps: quiet('lamps'), costs: costsPage(log), other: quiet('other') }, { open: () => log.push('add') });
  s.c.switchPage('lamps', false);
  const bar = s.elements.shellActions;
  assert.match(bar.innerHTML, /<div class="plugin-part" data-plugin="costs">[\s\S]*核对账单[\s\S]*添加 Agent/);
  assert.match(s.elements.shellExtensions.innerHTML, /data-plugin="costs">[\s\S]*账单到期/);
  click(bar, '#topAddAgentBtn');
  click(bar, '#costsBtn');
  assert.deepEqual([...log], ['add', 'check']);
  s.c.switchPage('other', false);
  assert.equal(s.elements.shellActions, undefined);
  assert.equal(s.elements.shellExtensions, undefined);
});

test('add agent without a page of its own puts no button anywhere', () => {
  const s = shell([lamps({ provides: { addAgent: {} } })], { lamps: quiet('lamps') });
  s.c.switchPage('lamps', false);
  assert.equal(s.elements.shellActions, undefined);
  assert.equal(s.c.canAddAgent(), true);
});

test('what the page places itself is not doubled, the rest is still placed for it', () => {
  const s = shell([lamps(), costs()], { lamps: placesButtons, costs: costsPage([], { render: () => '<p>账单卡片</p>' }) });
  s.c.switchPage('lamps', false);
  assert.match(s.elements.topbarActions.innerHTML, /data-plugin="costs">[\s\S]*核对账单/);
  assert.equal(s.elements.shellActions, undefined);
  assert.match(s.elements.shellExtensions.innerHTML, /账单卡片/);
  assert.doesNotMatch(s.elements.shellExtensions.innerHTML, /账单到期/);  // 简版只给完全不管扩展的页
});

test('a page without a slot gets nothing, whatever it is called', () => {
  const s = shell([plugin('lamps', 10), costs()], { lamps: quiet('lamps'), costs: costsPage() });
  s.c.switchPage('lamps', false);
  assert.equal(s.elements.shellActions, undefined);
  assert.equal(s.elements.shellExtensions, undefined);
});

test('cards added to a page load with it and get its clicks', () => {
  const log = [];
  const s = shell([lamps(), costs()], { lamps: quiet('lamps'), costs: (host) => {
    host.extend('lamps', { render: (context) => '<div class="card">' + (context.busy || '闲') + '</div>', load: (context) => { log.push('load'); context.render(); },
      click: () => { log.push('click'); return true; } });
    return {};
  } });
  s.c.switchPage('lamps', false);
  assert.match(s.elements.shellExtensions.innerHTML, /data-plugin="costs"><div class="card">闲/);
  click(s.elements.shellExtensions, '.card');
  assert.deepEqual(log, ['load', 'click']);
});

test('a small label in the top bar is gone on any other page without anyone hiding it', () => {
  let now = { text: '正在核对…', title: '后台在核对', tone: 'busy' };
  const log = [];
  const s = shell([lamps(), costs(), plugin('other', 30)], { lamps: placesButtons, costs: costsPage(log, { pill: () => now }), other: quiet('other') });
  s.c.switchPage('lamps', false);
  assert.match(s.elements.shellPills.innerHTML, /class="page-pill busy" data-plugin="costs" title="后台在核对"[\s\S]*正在核对…/);
  s.c.switchPage('other', false);
  assert.equal(s.elements.shellPills, undefined);
  s.c.switchPage('lamps', false);
  now = null;
  log.spot.redraw();
  assert.equal(s.elements.shellPills, undefined);
});

test('the page takes data from those who add to it, hears when it changed, and knows when some are not up yet', async () => {
  const seen = [];
  const log = [];
  let rows = { a1: { plan: 'Pro' } };
  let lampsHost;
  const s = shell([lamps(), costs({ state: 'stopped', coming: true })], {
    lamps: (host) => { lampsHost = host; return { pages: { lamps: { topbar: () => {}, extensionsChanged: () => seen.push(host.extensions.all('costsOf')) } } }; },
    costs: costsPage(log, { costsOf: () => rows }),
  });
  const plain = (x) => JSON.parse(JSON.stringify(x));
  assert.deepEqual([plain(lampsHost.extensions.all('costsOf')), lampsHost.extensions.waiting()], [[], true]);
  s.replies['/api/plugins'] = { plugins: [{ id: 'costs', state: 'ok', reason: '' }] };
  await s.c.pollPlugins();
  assert.deepEqual([plain(lampsHost.extensions.all('costsOf')), lampsHost.extensions.waiting()], [[{ a1: { plan: 'Pro' } }], false]);
  rows = { a1: { plan: 'Max' } };
  log.spot.redraw();
  assert.deepEqual(plain(seen.at(-1)), [{ a1: { plan: 'Max' } }]);
  rows = null;  // 没有就是没有，不留空位
  assert.deepEqual(plain(lampsHost.extensions.all('costsOf')), []);
  assert.deepEqual(plain(lampsHost.slot('lamps').all('nothing')), []);
});

test('two slots of one plugin are kept apart, both reachable by name', () => {
  let host;
  shell([plugin('two', 10, { pages: [{ ...page('left', 10), slot: 'left' }, { ...page('right', 20), slot: 'right' }] }),
    plugin('extra', 0, { extends: ['left', 'right'] })], {
    two: (h) => { host = h; return { pages: { left: { topbar: () => {} }, right: { topbar: () => {} } } }; },
    extra: (h) => { h.extend('left', { render: () => '左' }); h.extend('right', { render: () => '右' }); return {}; },
  });
  assert.match(host.slot('left').join('render'), />左</);
  assert.doesNotMatch(host.slot('left').join('render'), />右</);
  assert.match(host.extensions.join('render'), />左<[\s\S]*>右</);
});

test('add agent and jump to task follow whoever declares them, and hide without anyone', () => {
  const api = (jumps) => (host) => ({ pages: { desk: { topbar: () => {} } }, api: { openTask: (id) => jumps.push([id, host.isActive()]) } });
  // 有这个办法却没声明，就当没有：不按标识或接口猜。
  const none = shell([plugin('good', 10), plugin('desk', 20)], { good: quiet('good'), desk: api([]) });
  assert.deepEqual([none.c.canAddAgent(), none.c.canOpenTask()], [false, false]);

  const jumps = [];
  const s = shell([plugin('good', 10), plugin('desk', 30, { provides: { openTask: { page: 'desk' }, addAgent: {} } })], { good: quiet('good'), desk: api(jumps) });
  assert.deepEqual([s.c.canAddAgent(), s.c.canOpenTask(), s.c.canOpenTask({ ready: true })], [true, true, true]);
  s.c.openTask('t1');
  assert.deepEqual(jumps, [['t1', false]]);

  // 没在跑：至少翻到它那一页，页上写着为什么；问「现在能不能跳」时说不能。
  const off = shell([plugin('good', 10), plugin('desk', 30, { state: 'stopped', reason: '没启动', provides: { openTask: { page: 'desk' } } })], { good: quiet('good') });
  assert.deepEqual([off.c.canOpenTask(), off.c.canOpenTask({ ready: true })], [true, false]);
  off.c.openTask('t1');
  assert.equal(off.elements['state-desk'].classList.contains('active'), true);
});

test('stopped, a page keeps what others add to it and its add agent button', () => {
  const s = shell([lamps({ state: 'stopped', reason: '没启动', provides: { addAgent: { page: 'lamps' } } }), costs()],
    { lamps: () => assert.fail('a stopped plugin must not run'), costs: costsPage() });
  s.c.switchPage('lamps', false);
  assert.match(s.elements.shellActions.innerHTML, /核对账单[\s\S]*添加 Agent/);
  assert.match(s.elements.shellExtensions.innerHTML, /账单到期/);
});

// ---------- host 的公开能力 ----------
function hosts(plugins, more = {}) {
  const got = {};
  const s = shell(plugins, Object.fromEntries(plugins.map((p) => [p.id, (host) => {
    got[p.id] = host;
    return { pages: Object.fromEntries(p.pages.map((x) => [x.id, { topbar: () => {} }])), ...more[p.id] };
  }])));
  return { ...s, host: got };
}

test('topbar.set changes only what it is given, and only while one of its own pages shows', () => {
  const s = hosts([plugin('mine', 10), plugin('other', 20)]);
  s.c.switchPage('mine', false);
  assert.equal(s.host.mine.topbar.set({ title: '新名字', pill: { text: '刚刚', tone: 'live' }, actions: '<b>x</b>' }), true);
  const now = () => [s.elements.pageTitle.textContent, s.elements.pagePillText.textContent, s.elements.pagePill.className, s.elements.topbarActions.innerHTML];
  assert.deepEqual(now(), ['新名字', '刚刚', 'page-pill live', '<b>x</b>']);
  s.host.mine.topbar.set({ pill: null });
  assert.equal(s.elements.pagePill.style.display, 'none');
  s.host.mine.topbar.set({ pill: { text: '又有了' } });
  assert.deepEqual([s.elements.pagePill.style.display, s.elements.pagePill.className, s.elements.pageTitle.textContent], ['', 'page-pill', '新名字']);
  s.c.switchPage('other', false);
  const before = now();
  assert.equal(s.host.mine.topbar.set({ title: '抢' }), false);
  assert.deepEqual(now(), before);
});

test('isActive: one of its pages, or the one named, and not while a notice covers it', async () => {
  const s = hosts([plugin('mine', 10, { pages: [page('one', 10), page('two', 20)] }), plugin('other', 30)]);
  s.c.switchPage('one', false);
  assert.deepEqual([s.host.mine.isActive(), s.host.mine.isActive('one'), s.host.mine.isActive('two'), s.host.other.isActive()], [true, true, false, false]);
  s.replies['/api/plugins'] = { plugins: [{ id: 'mine', state: 'stopped', reason: 'x' }] };
  await s.c.pollPlugins();
  assert.equal(s.host.mine.isActive(), false);
});

test('scroller is the scrolling area; what a page draws is marked as its plugin', () => {
  const s = hosts([plugin('mine', 10), plugin('other', 20)]);
  assert.equal(s.host.mine.scroller(), s.elements.contentScroll);
  s.c.switchPage('mine', false);
  assert.equal(s.elements.topbarActions.attributes['data-plugin'], 'mine');
  s.c.switchPage('plugins', false);
  assert.equal(s.elements.topbarActions.attributes['data-plugin'], undefined);
});

test('accounts are there for everyone, as copies, and a change is told once', () => {
  const told = [];
  const s = hosts([plugin('mine', 10)], { mine: { onAccounts: (rows) => told.push(rows.map((r) => r.id).join()) } });
  assert.equal(s.host.mine.accounts().length, 0);
  const a = { id: 'a', client: 'claude', vendor: '甲', label: '甲 · 一', command: 'c1' };
  s.c.applyStatePayload({ accounts: [a] });
  s.host.mine.accounts()[0].label = '改坏';
  assert.equal(s.host.mine.accounts()[0].label, '甲 · 一');
  s.c.applyStatePayload({ accounts: [{ ...a }] });
  s.c.applyStatePayload({ accounts: [a, { ...a, id: 'b' }] });
  assert.deepEqual(told, ['a,b']);
});

test('a dialog is marked as its plugin and hands back its content, its error line and a way to close it', async () => {
  const s = hosts([plugin('mine', 10)]);
  const { dialog } = s.host.mine;
  let given;
  const first = dialog('标题', '<p>内容</p>', { label: '做', run: async (d) => { given = d; throw new Error('没成'); } });
  assert.equal(s.elements.modalContent.attributes['data-plugin'], 'mine');
  assert.deepEqual([first.content, first.isOpen()], [s.elements.modalContent, true]);
  first.error('填一下');
  assert.equal(s.elements.modalError.textContent, '填一下');
  await s.c.submitModal({ preventDefault() {} });
  assert.deepEqual([given, s.elements.modalError.textContent, first.isOpen()], [first, '没成', true]);
  const second = dialog('另一个', '');
  first.error('不该出现');
  assert.deepEqual([first.isOpen(), first.close(), second.isOpen(), s.elements.modalError.textContent], [false, false, true, '']);
  assert.equal(second.close(), true);
  assert.equal(second.isOpen(), false);
});

test('a failure that comes back after its dialog is gone does not land in the next one', async () => {
  const s = hosts([plugin('mine', 10)]);
  for (const after of [() => s.host.mine.dialog('后开的', ''), () => s.host.mine.closeDialog()]) {
    let failNow;
    s.elements.toast.textContent = '';
    s.host.mine.dialog('先开的', '', { label: '做', run: () => new Promise((_, no) => { failNow = () => no(new Error('先开的没做成')); }) });
    const done = s.c.submitModal({ preventDefault() {} });
    after();
    failNow();
    await done;
    assert.deepEqual([s.elements.modalError.textContent, s.elements.toast.textContent], ['', '先开的没做成']);
  }
});

test('a dialog of the console itself belongs to no plugin', () => {
  const s = shell([gone()], {}, {}, { visible: false, steps: [], managers: [manager()] });
  s.elements.modalContent = s.c.document.getElementById('modalContent');
  s.elements.modalContent.setAttribute('data-plugin', 'left-over');
  s.c.switchPage('gone', false);
  press(s.elements['state-gone'], '[data-plugin-get]');
  assert.equal(s.elements.modalContent.attributes['data-plugin'], undefined);
});

test('a to-do card is marked as the plugin that reported it, one of the console is not', () => {
  const s = hosts([plugin('mine', 10)]);
  s.host.mine.todo.kind('ask', { label: () => '问', body: () => '<i>x</i>' });
  assert.match(s.c.todo.card({ id: 'mine:1', kind: 'ask', source: 'mine', title: 't' }), /<article class="todo-card" data-plugin="mine">/);
  assert.match(s.c.todo.card({ id: 'console:x', kind: 'plugin', source: 'console', title: 't', text: '' }), /<article class="todo-card">/);
});

test('answering a to-do from elsewhere finds the card kind of its own plugin', async () => {
  const s = hosts([plugin('mine', 10), plugin('other', 20)]);
  for (const id of ['other', 'mine']) s.host[id].todo.kind('ask', { label: () => '', body: () => '', request: () => ({ path: '/from/' + id, body: {}, done: '' }) });
  const card = { querySelector: () => ({}), querySelectorAll: () => [] };
  await s.host.mine.todo.perform({ getAttribute: () => 'yes', closest: () => card }, { id: '1', kind: 'ask' });
  assert.ok(s.posts.some(([url]) => url === '/from/mine'));
  assert.ok(!s.posts.some(([url]) => url === '/from/other'));
});

// 旧说明只写了 replaces、没有新声明：别的插件仍按旧名字找得到它。
test('an older manifest is still found under the names it used to have', () => {
  const s = shell([plugin('butler', 10, { pages: [page('status', 10), page('map', 20)], replaces: { quota: 'status', workbench: 'map' } }),
    plugin('costs', 0, { extends: ['quota'] })], {
    butler: (host) => ({ pages: { status: { topbar: () => host.topbar.set({ actions: host.extensions.join('topbarButtons') }) }, map: {} }, api: { openTask: () => 'x' } }),
    costs: (host) => { host.extend('quota', { topbarButtons: () => '<button>核对</button>' }); return { api: { seen: () => host.use('workbench').openTask() } }; },
  });
  s.c.switchPage('status', false);
  assert.match(s.elements.topbarActions.innerHTML, /核对/);
  assert.equal(s.c.instances.costs.api.seen(), 'x');
  assert.deepEqual([s.errors, { ...s.c.failures }], [[], {}]);
});

// 还没换的旧脚本直接改外壳的元素：现在没有这些了，只坏它自己那一页，别的照常。
test('a script that reaches into the console fails on its own page only, and says so', () => {
  const s = shell([plugin('good', 10), plugin('old', 20)], { good: quiet('good'), old: (host) => ({ pages: { old: { topbar: () => { host.els.pagePillText.textContent = 'x'; } } } }) });
  s.c.switchPage('old', false);
  assert.match(s.elements['view-old'].innerHTML, /「old插件」出错了/);
  s.c.switchPage('good', false);
  assert.equal(s.elements.pageTitle.textContent, 'good页');
  assert.deepEqual(Object.keys(s.c.failures), ['old']);
});

test('a page that sets no label does not keep the one of the page before', () => {
  const s = shell([plugin('one', 10), plugin('two', 20)], { one: (host) => ({ pages: { one: { topbar: () => host.topbar.set({ pill: { text: '很长的一句' } }) } } }), two: quiet('two') });
  s.c.switchPage('one', false);
  assert.deepEqual([s.elements.pagePill.style.display, s.elements.pagePill.title], ['', '很长的一句']);
  s.c.switchPage('two', false);
  assert.equal(s.elements.pagePill.style.display, 'none');
});

test('dots a plugin asked for show without its page being open', () => {
  const s = shell([plugin('butler', 10, { pages: [page('status', 10), page('map', 20), page('dispatch', 30)] })], { butler: () => ({ pages: { map: { nav: () => ({ badge: 2 }) } } }) });
  const shown = {};
  s.elements.navList.children.push({});
  s.elements.navList.querySelector = (selector) => {
    const id = selector.slice('[data-nav="'.length, -2);
    const alert = { style: {} }, badge = { style: {} };
    shown[id] = { alert, badge };
    return { classList: { toggle() {} }, setAttribute() {}, removeAttribute() {},
      querySelector: (part) => (part === '[data-nav-alert]' ? alert : badge) };
  };
  s.c.applyStatePayload({ pluginAlerts: { dispatch: { alert: true, badge: 4 }, map: { alert: true } } });
  assert.deepEqual([shown.dispatch.alert.style.display, shown.dispatch.badge.textContent], ['', '4']);
  assert.deepEqual([shown.map.alert.style.display, shown.map.badge.textContent, shown.status.alert.style.display], ['', '2', 'none']);
});

const settle = () => new Promise((done) => setTimeout(done, 5));
const down = (extra = {}) => ({ state: 'stopped', reason: '没启动（连不上它的本机端口）', canStart: true, watch: '刚停下。', log: 'x/.install/logs/off.log', ...extra });

// 按一下「启动」，返回那个按钮：重画跳过它时，它停在什么样就是什么样。
async function pressStart(s, id) {
  const button = { disabled: false };
  s.elements['state-' + id].listeners.click[0]({ target: { closest: (x) => (x === '[data-plugin-run]' ? button : null) } });
  assert.equal(button.disabled, true);  // 命令还没发完，别连点
  await settle();
  return button;
}

test('a dot is red only where the page declares it', () => {
  const s = shell([plugin('one', 10, { pages: [{ ...page('one', 10), alertTone: 'danger' }, { ...page('two', 20), alertTone: 'warn' }, page('three', 30)] })], { one: quiet('one') });
  s.c.renderSidebar();
  const dots = [...s.elements.navList.innerHTML.matchAll(/class="(nav-alert-dot[^"]*)" data-nav-alert="(\w+)"/g)].map((m) => [m[2], m[1]]);
  assert.deepEqual(dots, [['one', 'nav-alert-dot danger'], ['two', 'nav-alert-dot'], ['three', 'nav-alert-dot']]);
});

test('a page can have its alerts asked for again at once, and nothing breaks when it has none', async () => {
  const s = hosts([plugin('mine', 10)]);
  await s.host.mine.recheckAlerts();
  assert.deepEqual(s.posts.at(-1), ['/api/plugins/alerts', '{"id":"mine"}']);
  s.c.fetch = async () => { throw new Error('断了'); };
  await s.host.mine.recheckAlerts();
  assert.deepEqual(s.errors, []);
});

test('topbar.set does not tell the pages of one plugin apart: isActive with the page does', () => {
  const s = hosts([plugin('mine', 10, { pages: [page('one', 10), page('two', 20)] })]);
  s.c.switchPage('one', false);
  s.host.mine.topbar.set({ pill: { text: '第一页' } });
  assert.equal(s.host.mine.topbar.set({}), true);
  if (s.host.mine.isActive('two')) s.host.mine.topbar.set({ pill: { text: '第二页' } });
  assert.equal(s.elements.pagePillText.textContent, '第一页');
});

test('the start button can be pressed again: it did not come up, stopped again, or for the same reason', async () => {
  const s = shell([plugin('off', 10, down())], { off: quiet('off') });
  const row = (extra) => { s.replies['/api/plugins'] = { plugins: [{ id: 'off', ...down(extra) }] }; };
  s.c.switchPage('off', false);
  const pane = s.elements['state-off'];
  assert.match(pane.innerHTML, /「off插件」的接口没在跑[\s\S]*判断依据：没启动（连不上[\s\S]*刚停下。[\s\S]*启动记录：x[\s\S]*off\.log[\s\S]*data-plugin-run/);

  row();  // 没起来，原因和说明一个字没变
  const painted = pane.innerHTML;
  assert.equal((await pressStart(s, 'off')).disabled, false);
  assert.equal(pane.innerHTML, painted);

  row({ watch: '正在自动启动它（第 2 次）' });  // 换了说法也跟着变
  await s.c.pollPlugins();
  assert.match(pane.innerHTML, /第 2 次/);
  assert.equal((await pressStart(s, 'off')).disabled, false);

  s.replies['/api/plugins'] = { plugins: [{ id: 'off', state: 'ok', reason: '' }] };  // 起来了
  await s.c.pollPlugins();
  assert.equal(s.elements['view-off'].classList.contains('active'), true);
  row();  // 又停了，原因和第一次一样
  await s.c.pollPlugins();
  assert.equal(pane.classList.contains('active'), true);
  assert.equal((await pressStart(s, 'off')).disabled, false);
});

test('only the words changing does not enter the page of another plugin again', async () => {
  const log = [];
  const s = shell([plugin('good', 10), plugin('off', 20, down())], { good: simple(log, 'good'), off: quiet('off') });
  s.c.switchPage('good', false);
  s.replies['/api/plugins'] = { plugins: [{ id: 'off', ...down({ watch: '又试了一次' }) }] };
  await s.c.pollPlugins();
  assert.deepEqual(log, ['good:enter']);
});

test('waiting ends when the console gives up starting the plugin, and the page hears of it', async () => {
  const seen = [];
  let host;
  const s = shell([lamps(), costs(down({ coming: true }))], {
    lamps: (h) => { host = h; return { pages: { lamps: { topbar: () => {}, extensionsChanged: () => seen.push(host.extensions.waiting()) } } }; },
    costs: costsPage([], { costsOf: () => ({}) }),
  });
  const poll = (row) => { s.replies['/api/plugins'] = { plugins: [{ id: 'costs', ...row }] }; return s.c.pollPlugins(); };
  assert.equal(host.extensions.waiting(), true);
  await poll(down({ coming: true, watch: '又试了一次' }));
  assert.deepEqual([host.extensions.waiting(), seen], [true, []]);  // 还在试，不用重画
  await poll(down({ coming: false }));
  assert.deepEqual([host.extensions.waiting(), seen], [false, [false]]);
  await poll(down({ coming: true }));  // 用户点了「启动」
  assert.deepEqual(seen, [false, true]);
  await poll({ state: 'ok', reason: '' });  // 起来了，它自己没催也重画
  assert.deepEqual([seen, JSON.stringify(host.extensions.all('costsOf'))], [[false, true, false], '[{}]']);
  await poll(down({ coming: true }));  // 起来过再停的，上次的内容还在，不算在等
  assert.deepEqual([host.extensions.waiting(), seen.length], [false, 3]);
});

test('a plugin that broke, was switched off or taken away is not waited for any longer', async () => {
  for (const [name, rows] of Object.entries({
    'its manifest broke': [{ id: 'costs', state: 'invalid', reason: '说明有错' }],
    'another version': [{ id: 'costs', state: 'incompatible', reason: '版本不兼容' }],
    'switched off': [{ id: 'costs', state: 'disabled', reason: '' }],
    'its folder is gone': [],
  })) {
    const seen = [];
    let host;
    const s = shell([lamps(), costs(down({ coming: true }))], {
      lamps: (h) => { host = h; return { pages: { lamps: { topbar: () => {}, extensionsChanged: () => seen.push(host.extensions.waiting()) } } }; },
      costs: costsPage(),
    });
    const poll = (list) => { s.replies['/api/plugins'] = { plugins: [{ id: 'lamps', state: 'ok', reason: '' }, ...list] }; return s.c.pollPlugins(); };
    await poll(rows);
    await poll(rows);
    assert.deepEqual([host.extensions.waiting(), seen], [false, [false]], name);  // 只通知一次
    await poll([{ id: 'costs', ...down({ coming: true }) }]);  // 改好了，又在启动
    assert.deepEqual(seen, [false, true], name);
    // 另一个文件夹用了同一个标识，那一行是坏的，在用的这个照样等
    await poll([{ id: 'costs', ...down({ coming: true }) }, { id: 'costs', state: 'invalid', reason: '重复' }]);
    assert.equal(host.extensions.waiting(), true, name);
  }
});

test('a plugin nobody is starting is not waited for', () => {
  let host;
  shell([lamps(), costs(down())], { lamps: (h) => { host = h; return { pages: { lamps: {} } }; }, costs: costsPage() });
  assert.equal(host.extensions.waiting(), false);
});

test('what others add is there while the page that places it is stopped, and not doubled after it is back', async () => {
  const s = shell([lamps(), costs()], { lamps: placesButtons, costs: costsPage() });
  s.c.switchPage('lamps', false);
  assert.equal(s.elements.shellActions, undefined);  // 它自己摆了
  s.replies['/api/plugins'] = { plugins: [{ id: 'lamps', ...down() }] };
  await s.c.pollPlugins();
  assert.match(s.elements.shellActions.innerHTML, /核对账单/);
  assert.match(s.elements.shellExtensions.innerHTML, /账单到期/);
  s.replies['/api/plugins'] = { plugins: [{ id: 'lamps', state: 'ok', reason: '' }] };
  await s.c.pollPlugins();
  assert.match(s.elements.topbarActions.innerHTML, /核对账单/);
  assert.equal(s.elements.shellActions, undefined);
});

test('nothing installed at all: the pages of the listed managers in order, the guide first', () => {
  const missing = (id, name, pages) => plugin(id, 0, { name, state: 'missing', scripts: [], hasData: false, pages });
  const s = shell([missing('m2', '乙管家', [{ ...page('late', 40), missing: '会显示乙。' }]),
    missing('m1', 'Abc 管家', [{ ...page('one', 10), missing: '会显示甲。' }, { ...page('two', 20), missing: '会显示丙。' }])], {}, {}, welcome([install('m1', 'todo')]));
  s.c.renderSidebar();
  assert.deepEqual(s.elements.navList.innerHTML.match(/data-nav="[^"]+"/g), ['data-nav="guide"', 'data-nav="one"', 'data-nav="two"', 'data-nav="late"']);
  s.c.switchPage('late', false);
  assert.match(s.elements['state-late'].innerHTML, /还没装乙管家[\s\S]*会显示乙。[\s\S]*安装乙管家/);
  s.c.switchPage('one', false);
  assert.match(s.elements['state-one'].innerHTML, /还没装 Abc 管家[\s\S]*会显示甲。/);
  assert.equal(s.elements.pageTitle.textContent, 'one页');
});

test('what the console itself needs the user for has its own cards', () => {
  const s = shell([plugin('good', 10)], { good: quiet('good') });
  const card = s.c.todo.card({ id: 'console:down:off', kind: 'down', source: 'console', plugin: 'off', title: '「off」的接口没在跑', text: '找不到<它>', log: 'x.log' });
  assert.match(card, /接口没在跑[\s\S]*找不到&lt;它&gt;[\s\S]*启动记录：x\.log[\s\S]*data-todo="start"[\s\S]*启动/);
  assert.match(s.c.todo.card({ id: 'console:settings', kind: 'settings', source: 'console', title: 't', text: '改名放在 y' }), /改名放在 y[\s\S]*知道了/);
});

test('waking up applies the latest state and refreshes only the active page', () => {
  const log = [];
  const factory = id => () => ({ pages: { [id]: { refresh: () => log.push(id) } } });
  const s = shell([plugin('one', 1), plugin('two', 2)], { one: factory('one'), two: factory('two') });
  const events = {};
  s.c.EventSource = class {
    addEventListener(name, handler) { events[name] = handler; }
  };
  s.c.connectEvents();
  s.c.switchPage('two', false);
  events.resume({ data: JSON.stringify({ front: false, todoCount: 4 }) });
  assert.equal(s.c.document.documentElement.classList.contains('not-in-front'), true);
  assert.deepEqual(log, ['two']);
});

test('out of the front the whole page stops animating, back in front it moves again, and data keeps coming', () => {
  const log = [];
  const s = shell([plugin('good', 10)], { good: simple(log, 'good') });
  const root = s.c.document.documentElement;
  assert.equal(root.classList.contains('not-in-front'), false);
  s.c.applyStatePayload({ front: false, todoCount: 0 });
  assert.equal(root.classList.contains('not-in-front'), true);
  assert.deepEqual(log, ['good:state']);  // 停的只是动画：刷新照样送到插件手里
  s.c.applyFront(true);
  assert.equal(root.classList.contains('not-in-front'), false);
  s.c.applyFront(false);
  assert.equal(root.classList.contains('not-in-front'), true);
});

test('renderAgentIcon uses brand png for pi, falls back to diamond for unknown tools, and app-files icons exist', () => {
  const s = shell([plugin('good', 10)], { good: quiet('good') });
  assert.match(s.c.renderAgentIcon({ tool: 'pi', name: 'Pi' }), /<img src="\/assets\/pi\.png" alt="Pi">/);
  assert.match(s.c.renderAgentIcon({ tool: 'unknown-ai', name: 'Unknown' }), /<svg[^>]*><polygon points="12 2 22 12 12 22 2 12 12 2"\/><\/svg>/);
  const manifest = readFileSync(new URL('../scripts/app-files.txt', import.meta.url), 'utf8').split(/\r?\n/);
  const icons = manifest.filter((line) => /^assets\/[^/]+\.png$/.test(line.trim()));
  assert.ok(icons.includes('assets/pi.png'));
  for (const rel of icons) {
    assert.equal(existsSync(new URL('../' + rel.trim(), import.meta.url)), true, `${rel} should exist`);
  }
});
