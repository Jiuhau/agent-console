// 待处理页（外壳）：各插件上报的事汇总在这里，每种事怎么显示由上报它的插件登记。
// 上报内容一律当文字转义后上页面，不当标记。
'use strict';

window.createTodoPage = function (app) {
  const { esc, formatFullTime, showToast, apiGet, apiPost, copyText, paint, paintList, notice } = app;
  const $ = function (id) { return document.getElementById(id); };
  const state = { items: [], loaded: false, failed: false, error: '', count: 0 };
  const kinds = {};
  const byName = {};
  const clicks = [];

  // 插件不带页面脚本也能上报：按标题、说明和可复制的命令显示。
  const GENERIC = {
    label: function (item) { return esc(item.label || '要你处理'); },
    body: function (item) {
      const buttons = (item.command ? button('copy', item, '复制命令') : '') +
        (item.task && app.canOpenTask && app.canOpenTask() ? button('task', item, '查看任务') : '');
      return '<p>' + esc(item.text) + '</p>' + (item.command ? '<p><code>' + esc(item.command) + '</code></p>' : '') +
        (buttons ? '<div class="btn-row">' + buttons + '</div>' : '');
    }
  };

  // spec: { label(item), body(item), request(action, item, card, error) -> { path, body, done } | null }
  function kind(owner, name, spec) {
    kinds[owner + '/' + name] = spec;
    if (!byName[name]) byName[name] = spec;
  }

  function specOf(item) {
    const found = item.source ? kinds[item.source + '/' + item.kind] : byName[item.kind];
    // 插件自带样式的条目，页面脚本没起来时也要看得见
    return found || (item.kind === 'plugin' || item.own ? GENERIC : null);
  }

  function button(action, item, label, extra) {
    return '<button type="button" class="btn btn-sm ' + (extra || 'btn-secondary') + '" data-todo="' + action + '" data-id="' + esc(item.id) + '" data-key="' + action + '">' + label + '</button>';
  }

  function card(item) {
    const spec = specOf(item);
    if (!spec) return '';
    return '<article class="todo-card"' + (item.source && item.source !== 'console' ? ' data-plugin="' + esc(item.source) + '"' : '') + '><div class="card-line"><span class="status-pill attention"><span class="dot"></span>' + spec.label(item) + '</span>' +
      (item.at ? '<time>' + esc(formatFullTime(item.at)) + '</time>' : '') + '</div>' +
      '<h2 class="inspector-title">' + esc(item.title) + '</h2>' + spec.body(item) + '<div class="form-error" role="alert"></div></article>';
  }

  // 一个插件的卡片画不出来，只少它这一张，别的照常。
  function safeCard(item) {
    try {
      return card(item);
    } catch (err) {
      console.error(err);
      return '<article class="todo-card"><h2 class="inspector-title">' + esc(item.title) + '</h2><p class="bad">这一条显示不出来。</p></article>';
    }
  }

  function render() {
    const view = $('view-todo');
    if (!view.querySelector('#todoList')) view.innerHTML = '<div id="todoTop"></div><div id="todoList"></div>';
    paint($('todoTop'), (state.error ? notice(state.error, '', true) : '') +
      (!state.items.length && !state.error ? '<div class="empty-state"><h3>' + (state.loaded ? '没有要你处理的事' : '正在读取…') + '</h3></div>' : ''));
    paintList($('todoList'), state.items.map(function (item) { return { key: item.id, html: safeCard(item) }; }));
  }

  async function load() {
    try {
      const data = await apiGet('/api/pending');
      if (data.ok) {
        state.items = data.items;
        setCount(data.items.length);
      }
      state.failed = !data.ok;
      state.error = data.message || '';
    } catch (_) {
      state.failed = true;
      state.error = '读取失败，稍后自动再试。';
    }
    state.loaded = true;
    render();
    if (app.page() === 'todo') app.renderTopbar();
  }

  function setCount(count) {
    if (state.count === count) return;
    state.count = count;
    app.renderSidebar();
  }

  function topbar() {
    return {
      title: '待处理',
      pill: { tone: state.failed ? 'stale' : !state.loaded ? 'loading' : '',
        text: state.failed ? '读取失败' : !state.loaded ? '正在读取…' : state.items.length ? state.items.length + ' 件事要你处理' : '都处理完了' },
      actions: '<button type="button" class="btn btn-secondary" id="topRefreshTodoBtn" title="重新读取 (F5)"><span>刷新</span></button>'
    };
  }

  // done 只在任务详情的弹窗里作答时给：做成了就关弹窗。
  async function perform(btn, given, done) {
    const item = given || state.items.find(function (x) { return x.id === btn.getAttribute('data-id'); });
    const action = btn.getAttribute('data-todo');
    if (!item) return;
    if (action === 'task') {
      app.openTask(item.task);
      return;
    }
    if (action === 'copy') {
      copyText(item.command, '已复制 ' + item.command);
      return;
    }
    const spec = specOf(item);
    const cardEl = btn.closest('.todo-card');
    const error = cardEl.querySelector('.form-error');
    error.textContent = '';
    const request = spec && spec.request && spec.request(action, item, cardEl, error);
    if (!request) return;
    const buttons = cardEl.querySelectorAll('button');
    buttons.forEach(function (b) { b.disabled = true; });
    try {
      await apiPost(request.path, request.body);
      showToast(request.done);
      if (done) done();
      load();
    } catch (err) {
      error.textContent = err.message || '操作失败';
    } finally {
      buttons.forEach(function (b) { b.disabled = false; });
    }
  }

  function click(e) {
    const own = e.target.closest('[data-todo]');
    if (own) {
      perform(own);
      return;
    }
    clicks.some(function (handler) { return handler(e); });
  }

  function init() {
    $('view-todo').addEventListener('click', click);
    setInterval(function () {
      if (!document.hidden && app.page() === 'todo') load();
    }, 30000);
  }

  return {
    state: state, init: init, load: load, render: render, topbar: topbar, setCount: setCount, kind: kind, button: button, card: card,
    perform: perform, onClick: function (handler) { clicks.push(handler); }
  };
};
