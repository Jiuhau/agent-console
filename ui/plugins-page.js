// 插件管理页（外壳）：已装插件的版本和状态、启用停用；按安装来源清单一键安装、更新、卸载。
// 每个动作都先向后端要一份「会做什么」，用户点确认才开始；做的过程和结果由后端记着，页面只是照着画。
'use strict';

window.createPluginsPage = function (app) {
  const { esc, showToast, apiGet, apiPost, paint, notice, dialog, closeDialog } = app;
  const TONE = { ok: 'running', stopped: 'attention', disabled: 'idle', incompatible: 'danger', invalid: 'danger' };
  const VERBS = { install: '安装', update: '更新', uninstall: '卸载' };
  const DONE_KEY = 'pluginDone';
  const state = { items: null, install: null, problems: [], error: '', seen: null, stale: false, timer: null, advanced: false, reloadHere: false };
  const view = function () { return document.getElementById('view-plugins'); };

  function busy() { return Boolean(state.install && state.install.busy); }

  function button(label, attributes, primary) {
    return '<button type="button" class="btn btn-sm ' + (primary ? 'btn-primary' : 'btn-secondary') + '" ' + attributes + (busy() ? ' disabled' : '') + '>' + esc(label) + '</button>';
  }

  function actionButton(action, id, label, primary) {
    return button(label, 'data-plugin-act="' + action + '" data-id="' + esc(id) + '" data-key="' + action + '-' + esc(id) + '"', primary);
  }

  function card(p, index) {
    const failed = app.failure(p.id);
    const tone = failed ? 'danger' : TONE[p.state] || 'idle';
    const text = failed ? '出错' : p.stateText;
    const lines = failed ? [failed] : p.state === 'stopped' ? app.stoppedLines(p) : [p.reason];
    const managed = state.install && state.install.managed[p.id];
    const actions = (p.canStart ? '<button type="button" class="btn btn-sm btn-primary" data-plugin-start="' + index + '" data-key="start">启动</button>' : '') +
      (p.canToggle ? '<button type="button" class="btn btn-sm btn-secondary" data-plugin-toggle="' + index + '" data-key="toggle">' + (p.enabled ? '停用' : '启用') + '</button>' : '') +
      (managed && managed.updateTo ? actionButton('update', p.id, '更新到 v' + managed.updateTo, true) : '') +
      (managed && managed.canUninstall ? actionButton('uninstall', p.id, '卸载') : '');
    return '<article class="todo-card"><div class="card-line"><span class="status-pill ' + tone + '"><span class="dot"></span>' + esc(text) + '</span>' +
        '<time>' + esc((p.version ? 'v' + p.version + ' · ' : '') + '外部插件') + '</time></div>' +
      '<h2 class="inspector-title">' + esc(p.name) + '</h2>' +
      lines.filter(Boolean).map(function (line) { return '<p>' + esc(line) + '</p>'; }).join('') +
      (actions ? '<div class="btn-row">' + actions + '</div>' : '') + '</article>';
  }

  function pickButton(primary) {
    return button('从文件安装', 'data-plugin-pick data-key="pick"', primary);
  }

  function offer(s) {
    const adds = (s.fills || []).length ? '<p>装上会多出这几页：' + esc(s.pages.join('、')) + '</p>' : '';
    if (s.planned) {
      return '<article class="todo-card"><div class="card-line"><span class="status-pill idle"><span class="dot"></span>没装</span></div>' +
        '<h2 class="inspector-title">' + esc(s.name) + '</h2><p>' + esc(s.description) + '</p>' + adds +
        '<p>还没有下载地址，拿到安装包后用「从文件安装」。</p>' +
        '<div class="btn-row">' + button('安装说明', 'data-plugin-guide="' + esc(s.id) + '" data-key="guide-' + esc(s.id) + '"', true) + '</div></article>';
    }
    return '<article class="todo-card"><div class="card-line"><span class="status-pill idle"><span class="dot"></span>' + (s.installed ? '已装' : '没装') + '</span>' +
        '<time>' + esc('v' + s.version + (s.own ? ' · 自己加的' : '')) + '</time></div>' +
      '<h2 class="inspector-title">' + esc(s.name) + '</h2>' +
      (s.description ? '<p>' + esc(s.description) + '</p>' : '') + adds +
      '<p class="plugin-source">' + esc(s.url) + '</p>' +
      '<div class="btn-row">' + (s.installed ? '' : actionButton('install', s.id, '安装', true)) +
        (s.own ? button('移除来源', 'data-plugin-forget="' + esc(s.id) + '" data-key="forget-' + esc(s.id) + '"') : '') + '</div></article>';
  }

  function installSection() {
    const info = state.install;
    if (!info) return '';
    return '<div class="plugin-sources-head"><h2 class="inspector-title">可以安装</h2>' + pickButton(info.available.length > 0) + '</div>' +
      (info.available.length ? info.available.map(offer).join('')
        : '<p class="page-note">安装来源清单里没有别的可装了。拿到安装包（zip）的，用「从文件安装」选它。</p>');
  }

  function advanced() {
    if (!state.install) return '';
    return '<details class="plugin-advanced"' + (state.advanced ? ' open' : '') + '><summary data-key="advanced">高级选项</summary>' +
      button('添加来源', 'data-plugin-add data-key="add"') + '</details>';
  }

  // 有页空着等管家时，能装的放最上面。
  function body() {
    const offers = state.install ? state.install.available : [];
    const waiting = offers.some(function (s) { return (s.fills || []).length; });
    const listed = state.items.map(card).join('');
    const cards = listed && '<p class="page-note">停用只是不在中控台里加载，不会停掉对应的程序。</p>' + listed;
    return (waiting ? installSection() + cards : cards + installSection()) + advanced();
  }

  // 插件自己的命令没做成时最后打印的几行，原样给人看。
  function printed(lines) {
    return lines.length ? '<div class="plugin-printed"><p class="page-note">它的命令最后打印的：</p><pre tabindex="0">' + esc(lines.join('\n')) + '</pre></div>' : '';
  }

  function notices() {
    const info = state.install;
    if (!info) return '';
    const now = info.busy;
    return (now ? notice('正在' + (VERBS[now.action] || '处理') + '「' + now.name + '」：' + now.stage + '…', '', false) : '') +
      (info.unfinished ? notice(info.unfinished, button('恢复', 'data-plugin-recover data-key="recover"'), true) : '') +
      (!now && info.last && !info.last.ok ? notice(info.last.message, '', true) + printed(info.last.output || []) : '') +
      (!now && info.last && info.last.ok && (info.last.next || []).length ? notice(info.last.message + '。' + info.last.next.join('；'), '', false) : '') +
      info.problems.map(function (text) { return notice(text, '', false); }).join('');
  }

  function render() {
    paint(view(), (state.error ? notice(state.error, '', true) : '') + state.problems.map(function (text) { return notice(text, '', true); }).join('') + notices() +
      (state.items ? body() : (state.error ? '' : '<div class="empty-state"><h3>正在读取插件…</h3></div>')));
  }

  // 装完、卸完要重新载入页面才换得上新的脚本；人不在这一页就先记着，免得冲掉他正在填的东西。
  function reload(message) {
    try { window.sessionStorage.setItem(DONE_KEY, message); } catch (_) {}
    app.reload();
  }

  function finished() {
    const info = state.install;
    const last = info && info.last;
    const seq = last ? last.seq : 0;
    if (state.seen === null || info.busy) {
      if (state.seen === null) state.seen = info.busy ? seq : Math.max(seq, 0);
      return;
    }
    if (seq <= state.seen) return;
    state.seen = seq;
    if (app.page() === 'plugins' || state.reloadHere) reload(last.message);
    else {
      state.stale = true;
      showToast(last.message);
    }
  }

  // 命令行或别的程序经中控台装、卸了插件。正在填东西就不打断，等他翻到这一页再换。
  function changed(message) {
    if (app.typing()) {
      state.stale = true;
      showToast(message);
    } else reload(message);
  }

  async function load() {
    clearTimeout(state.timer);
    try {
      const data = await apiGet('/api/plugins');
      state.items = data.plugins;
      state.install = data.install || null;
      state.problems = data.problems || [];
      state.error = '';
      if (state.install) finished();
    } catch (_) {
      state.error = '读取插件失败，请稍后重试。';
    }
    if (state.stale && app.page() === 'plugins') {
      reload('');
      return;
    }
    render();
    if (app.page() === 'plugins') app.renderTopbar();
    if (busy()) state.timer = setTimeout(load, 1000);
    // 有接口没在跑时隔一会儿再看，起来了或又试了一次，卡片跟着变。
    else if (app.page() === 'plugins' && (state.items || []).some(function (p) { return p.state === 'stopped'; })) state.timer = setTimeout(load, 5000);
  }

  function topbar() {
    return { title: '插件管理', pill: null,
      actions: '<button type="button" class="btn btn-secondary" id="topReloadPluginsBtn" title="重新扫描插件目录 (F5)"><span>刷新</span></button>' };
  }

  function list(title, items) {
    return items.length ? '<p class="form-label">' + title + '</p><ul>' + items.map(function (x) { return '<li>' + esc(x) + '</li>'; }).join('') + '</ul>' : '';
  }

  // file 是选好的安装包：装还是换成它那一版由后端看，id 和 action 跟着回来。
  async function ask(action, id, file) {
    const plan = await apiPost('/api/plugins/plan', file ? { file: file } : { id: id, action: action });
    if (file) {
      action = plan.action;
      id = plan.id;
    }
    const html = '<div class="plugin-plan">' + plan.lines.map(function (line) { return '<p>' + esc(line) + '</p>'; }).join('') +
      list('会删掉', plan.deletes) + list(action === 'uninstall' ? '会保留' : '会带过去的数据', plan.keeps) +
      (plan.canDeleteData && plan.keeps.length ? '<p><label><input type="checkbox" id="pluginDeleteData"> 保留的数据也一起删掉（删了找不回来）</label></p>' : '') +
      '</div>';
    dialog(plan.title, html, {
      label: '确认' + VERBS[action],
      run: async function () {
        const box = document.getElementById('pluginDeleteData');
        await apiPost('/api/plugins/apply', { id: id, action: action, token: plan.token, deleteData: Boolean(box && box.checked), file: file || '' });
        closeDialog();
        await load();
      }
    });
  }

  function addSource() {
    const field = function (name, label, example) {
      return '<label class="form-label" for="source-' + name + '">' + label + '</label>' +
        '<input class="form-control" id="source-' + name + '" name="' + name + '" autocomplete="off" placeholder="' + esc(example) + '">';
    };
    dialog('添加安装来源', field('id', '标识（和安装包里的一致）', 'my-plugin') + field('name', '名称', '我的插件') + field('version', '版本', '1.0.0') +
      field('url', '下载地址（https 网址或本机文件）', 'https://…/package.zip') + field('sha256', '安装包的 SHA-256', '64 位十六进制') +
      field('description', '说明（可不填）', ''), {
      label: '添加',
      run: async function () {
        const body = {};
        new FormData(document.getElementById('modalForm')).forEach(function (value, key) { body[key] = String(value); });
        await apiPost('/api/plugins/sources/add', body);
        closeDialog();
        await load();
      }
    });
  }

  // 网页拿不到文件在哪，由中控台的窗口来问。选了就走和一键安装一样的确认。
  async function pick() {
    const chosen = await apiPost('/api/plugins/pick', {});
    if (!chosen.file) return;
    await load();
    state.reloadHere = true;
    await ask('', '', chosen.file);
  }

  // 从别的页（开始使用、缺管家的页）装一个有安装包的管家：走同一套确认，装完就地重新载入。
  async function install(id) {
    await load();
    state.reloadHere = true;
    try {
      await ask('install', id);
    } catch (err) {
      showToast(err.message || '没做成');
    }
  }

  async function click(e) {
    const toggle = e.target.closest('[data-plugin-toggle]');
    const start = e.target.closest('[data-plugin-start]');
    const act = e.target.closest('[data-plugin-act]');
    const forget = e.target.closest('[data-plugin-forget]');
    const recover = e.target.closest('[data-plugin-recover]');
    const picking = e.target.closest('[data-plugin-pick]');
    if (e.target.closest('[data-plugin-add]')) {
      addSource();
      return;
    }
    if (e.target.closest('summary')) {
      state.advanced = !state.advanced;
      return;
    }
    const manual = e.target.closest('[data-plugin-guide]');
    if (manual) {
      app.installManager(manual.getAttribute('data-plugin-guide'));
      return;
    }
    const pressed = toggle || start || act || forget || recover || picking;
    if (!pressed || !state.items) return;
    const item = (toggle || start) && state.items[Number(pressed.getAttribute(toggle ? 'data-plugin-toggle' : 'data-plugin-start'))];
    pressed.disabled = true;
    try {
      if (toggle) {
        await apiPost('/api/plugins/enable', { id: item.id, enabled: !item.enabled });
        app.reload();
      } else if (start) {
        const answer = await apiPost('/api/plugins/start', { id: item.id });
        pressed.disabled = false;  // 重画时内容没变就不动它，所以在这里放开
        showToast(answer.message || '已发出启动命令');
        await load();
      } else if (act) {
        state.reloadHere = false;
        await ask(act.getAttribute('data-plugin-act'), act.getAttribute('data-id'));
        pressed.disabled = false;
      } else if (picking) {
        await pick();
        pressed.disabled = false;
      } else if (forget) {
        await apiPost('/api/plugins/sources/remove', { id: forget.getAttribute('data-plugin-forget') });
        await load();
      } else {
        await apiPost('/api/plugins/recover', {});
        await load();
      }
    } catch (err) {
      pressed.disabled = false;
      showToast(err.message || '没做成');
    }
  }

  function init() {
    view().addEventListener('click', click);
    let done = '';
    try {
      done = window.sessionStorage.getItem(DONE_KEY) || '';
      window.sessionStorage.removeItem(DONE_KEY);
    } catch (_) {}
    if (done) showToast(done);
  }

  return { load: load, topbar: topbar, init: init, install: install, pick: pick, changed: changed };
};
