// 中控台外壳：导航、顶栏、主题、弹窗、快捷键、待处理和插件管理。各个页面由插件提供。
// 插件出错只影响它自己那一页，外壳和别的插件照常。
(function () {
  'use strict';

  const TOKEN = new URLSearchParams(window.location.search).get('token') || '';
  const STATE_WORDS = { stopped: '未启动', incompatible: '版本不兼容', missing: '未安装' };
  const POLL_PLUGINS_MS = 5000;

  // 后端写进页面的插件清单：有哪些页、谁扩展谁、谁提供什么、现在能不能用。还没装的管家也在里面，占着它那几页。
  let DATA = { plugins: [] };
  try { DATA = JSON.parse(document.getElementById('pluginData').textContent) || DATA; } catch (_) {}

  const PAGES = [];
  DATA.plugins.forEach(function (meta) {
    (meta.pages || []).forEach(function (page) { PAGES.push(Object.assign({ plugin: meta.id }, page)); });
  });
  PAGES.sort(function (a, b) { return a.order - b.order; });
  // 待处理和插件管理不在左侧导航里，入口是顶栏的铃铛和左上角的标题，但它们仍是正常的页。
  // 「开始使用」只在后端说要出现时才有，出现时排在导航第一项。
  const WELCOME = Boolean(DATA.guide && DATA.guide.visible);
  const PAGE_IDS = PAGES.map(function (page) { return page.id; }).concat(['todo', 'plugins'], WELCOME ? ['guide'] : []);
  const FIRST_PAGE = WELCOME ? 'guide' : PAGES.length ? PAGES[0].id : 'plugins';
  const GUIDE_ICON = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 21V4"/><path d="M4 4h12l-2 4 2 4H4"/></svg>';

  const state = { page: FIRST_PAGE, theme: 'dark', version: '', shared: {}, toastTimer: null, readySent: false };
  const metas = {};
  DATA.plugins.forEach(function (meta) { metas[meta.id] = meta; });
  const instances = {};
  const extensions = {};
  const failures = {};

  const els = {
    appVersion: document.getElementById('appVersion'),
    brandHeader: document.getElementById('brandHeader'),
    navList: document.getElementById('navList'),
    themeToggleBtn: document.getElementById('themeToggleBtn'),
    themeToggleIcon: document.getElementById('themeToggleIcon'),
    themeToggleLabel: document.getElementById('themeToggleLabel'),
    pageTitle: document.getElementById('pageTitle'),
    pagePill: document.getElementById('pagePill'),
    pagePillText: document.getElementById('pagePillText'),
    topbarActions: document.getElementById('topbarActions'),
    todoBellBtn: document.getElementById('todoBellBtn'),
    todoBellBadge: document.getElementById('todoBellBadge'),
    contentScroll: document.getElementById('contentScroll'),
    toast: document.getElementById('toast'),
    backdrop: document.getElementById('modalBackdrop'),
    form: document.getElementById('modalForm'),
    modalTitle: document.getElementById('modalTitle'),
    modalClose: document.getElementById('modalClose'),
    modalContent: document.getElementById('modalContent'),
    modalError: document.getElementById('modalError'),
    modalActions: document.getElementById('modalActions')
  };


  // ==================== Helpers ====================
  function esc(val) {
    return String(val == null ? '' : val)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function highlightText(rawText, query) {
    const text = String(rawText == null ? '' : rawText);
    const q = (query || '').trim();
    if (!q) return esc(text);
    const lowerText = text.toLowerCase();
    const lowerQ = q.toLowerCase();
    let idx = lowerText.indexOf(lowerQ);
    if (idx === -1) return esc(text);
    let out = '';
    let pos = 0;
    while (idx !== -1) {
      out += esc(text.slice(pos, idx));
      out += '<mark class="hl">' + esc(text.slice(idx, idx + q.length)) + '</mark>';
      pos = idx + q.length;
      idx = lowerText.indexOf(lowerQ, pos);
    }
    out += esc(text.slice(pos));
    return out;
  }

  function pad2(n) { return n < 10 ? '0' + n : String(n); }

  function formatClock(ms) {
    if (!Number.isFinite(ms)) return '未知时间';
    const d = new Date(ms);
    if (isNaN(d.getTime())) return '未知时间';
    const now = new Date();
    const sameDay = d.getFullYear() === now.getFullYear() &&
      d.getMonth() === now.getMonth() &&
      d.getDate() === now.getDate();
    const hms = pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
    return sameDay ? hms : (d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' + hms;
  }

  function formatFullTime(ms) {
    if (!Number.isFinite(ms)) return '未知';
    const d = new Date(ms);
    if (isNaN(d.getTime())) return '未知';
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' +
      pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }

  function formatDuration(ms) {
    if (!Number.isFinite(ms) || ms < 0) return '';
    const sec = Math.floor(ms / 1000);
    if (sec < 60) return sec + '秒';
    const min = Math.floor(sec / 60);
    if (min < 60) return min + '分钟';
    const hr = Math.floor(min / 60);
    const remMin = min % 60;
    if (hr < 24) return hr + '小时' + (remMin ? remMin + '分' : '');
    const day = Math.floor(hr / 24);
    return day + '天' + (hr % 24 ? (hr % 24) + '小时' : '');
  }

  function formatAge(diffMs) {
    if (!Number.isFinite(diffMs)) return '';
    if (diffMs < 0) {
      const ahead = Math.floor(Math.abs(diffMs) / 1000);
      return ahead < 5 ? '刚刚' : '超前 ' + formatDuration(Math.abs(diffMs));
    }
    const sec = Math.floor(diffMs / 1000);
    if (sec < 5) return '刚刚';
    if (sec < 60) return sec + '秒前';
    const min = Math.floor(sec / 60);
    if (min < 60) return min + '分钟前';
    const hr = Math.floor(min / 60);
    const remMin = min % 60;
    if (hr < 24) return hr + '小时' + (remMin ? remMin + '分' : '') + '前';
    return Math.floor(hr / 24) + '天前';
  }

  function showToast(msg) {
    els.toast.textContent = msg;
    els.toast.classList.add('show');
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(function () {
      els.toast.classList.remove('show');
    }, 1900);
  }

  async function apiGet(path) {
    const res = await fetch(path, {
      cache: 'no-store',
      headers: { 'X-Console-Token': TOKEN }
    });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    return res.json();
  }

  async function apiPost(path, body) {
    const res = await fetch(path, {
      method: 'POST',
      cache: 'no-store',
      headers: {
        'Content-Type': 'application/json',
        'X-Console-Token': TOKEN
      },
      body: JSON.stringify(body || {})
    });
    const data = await res.json().catch(function () { return {}; });
    if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
    return data;
  }

  async function copyText(text, done) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        showToast(done);
        return;
      }
    } catch (_) {}
    try {
      await apiPost('/api/copy', { text: text });
      showToast(done);
    } catch (_) {
      showToast('复制失败，请手动选中复制');
    }
  }

  function renderAgentIcon(agent) {
    const brands = { codex: true, claude: true, agy: true, kimi: true, pi: true };
    if (brands[agent.tool]) {
      return '<div class="agent-icon-box"><img src="/assets/' + esc(agent.tool) + '.png" alt="' + esc(agent.name) + '"></div>';
    }
    return '<div class="agent-icon-box"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" style="color:var(--text-muted)"><polygon points="12 2 22 12 12 22 2 12 12 2"/></svg></div>';
  }

  // ---------- painting without flicker ----------
  // Same content is left alone; otherwise scroll position and keyboard focus are put back.
  function paint(el, html) {
    if (!el || el.__html === html) return;
    const active = document.activeElement;
    const focused = active && el.contains && el.contains(active) ? active.getAttribute('data-key') : null;
    const scroll = Array.from(el.querySelectorAll ? el.querySelectorAll('[data-scroll]') : []).map(function (x) {
      return [x.getAttribute('data-scroll'), x.scrollTop];
    });
    el.innerHTML = html;
    el.__html = html;
    scroll.forEach(function (s) {
      const x = el.querySelector('[data-scroll="' + s[0] + '"]');
      if (x) x.scrollTop = s[1];
    });
    if (focused) {
      const target = Array.from(el.querySelectorAll('[data-key]')).find(function (x) { return x.getAttribute('data-key') === focused; });
      if (target) target.focus({ preventScroll: true });
    }
  }

  // One element per key, so an answer being typed survives its neighbours changing.
  function paintList(el, rows) {
    const old = new Map(Array.from(el.children).map(function (x) { return [x.__key, x]; }));
    rows.forEach(function (row, index) {
      let node = old.get(row.key);
      if (!node) {
        node = document.createElement('div');
        node.__key = row.key;
      }
      old.delete(row.key);
      paint(node, row.html);
      if (el.children[index] !== node) el.insertBefore(node, el.children[index] || null);
    });
    old.forEach(function (node) { node.remove(); });
  }

  function notice(text, extra, bad) {
    return '<div class="alert-box visible' + (bad ? '' : ' warn') + '" role="' + (bad ? 'alert' : 'status') + '"><span>' + esc(text) + '</span>' + (extra || '') + '</div>';
  }

  // 哪一块是哪个插件的。插件的样式只在带自己标识的地方起作用（见 panel_styles.py）。
  function mark(el, owner) {
    if (owner) el.setAttribute('data-plugin', owner);
    else el.removeAttribute('data-plugin');
  }

  // 窗口不在最前面（最小化、收进托盘也算）时，页面里循环播放的动画停住：没人看的时候它们照样让显卡每一帧重画，
  // 很费处理器。停住的元素回到本来的样子（圆点仍然看得见），回到最前面时照原样接着动。数据刷新不受影响。
  function applyFront(front) {
    document.documentElement.classList.toggle('not-in-front', front === false);
  }

  // ==================== Theme ====================
  function applyThemeVisual(theme) {
    const t = theme === 'light' ? 'light' : 'dark';
    state.theme = t;
    document.documentElement.setAttribute('data-theme', t);
    els.themeToggleLabel.textContent = t === 'dark' ? '切换浅色模式' : '切换深色模式';
    els.themeToggleIcon.innerHTML = t === 'dark'
      ? '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="5"/><line x1="12" y1="1" x2="12" y2="3"/><line x1="12" y1="21" x2="12" y2="23"/><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"/><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"/><line x1="1" y1="12" x2="3" y2="12"/><line x1="21" y1="12" x2="23" y2="12"/><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"/><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"/></svg>'
      : '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>';
  }

  async function toggleTheme() {
    const next = state.theme === 'dark' ? 'light' : 'dark';
    applyThemeVisual(next);
    try {
      await apiPost('/api/theme', { theme: next });
    } catch (_) {
      showToast('主题保存失败');
    }
  }

  // ==================== Dialog ====================
  let dialogSubmit = null;
  let dialogNow = null;

  function closeModal() {
    if (!els.backdrop.classList.contains('open')) return false;
    dialogSubmit = null;
    els.backdrop.classList.remove('open');
    els.backdrop.setAttribute('aria-hidden', 'true');
    return true;
  }

  // With `submit` the dialog asks for confirmation, without it it only reports.
  // The answer stays good for this one dialog: once it is closed or replaced, close() and error() do nothing.
  function openModal(title, html, submit, owner) {
    const dialog = {
      content: els.modalContent,
      isOpen: function () { return dialogNow === dialog && els.backdrop.classList.contains('open'); },
      error: function (text) { if (dialog.isOpen()) els.modalError.textContent = text || ''; },
      close: function () { return dialog.isOpen() && closeModal(); }
    };
    dialogNow = dialog;
    dialogSubmit = submit ? function () { return submit.run(dialog); } : null;
    mark(els.modalContent, owner);
    els.modalTitle.textContent = title;
    els.modalContent.innerHTML = html;
    els.modalError.textContent = '';
    els.modalActions.innerHTML = '<button type="button" class="btn btn-secondary" data-modal-close>' + (submit ? '取消' : '知道了') + '</button>' +
      (submit ? '<button type="submit" class="btn btn-primary"' + (submit.busy ? ' data-busy="' + esc(submit.busy) + '"' : '') + '>' + esc(submit.label) + '</button>' : '');
    els.backdrop.classList.add('open');
    els.backdrop.setAttribute('aria-hidden', 'false');
    setTimeout(function () {
      (els.modalContent.querySelector('input, select, textarea') || els.modalActions.querySelector('[data-modal-close]'))?.focus();
    }, 20);
    return dialog;
  }

  async function submitModal(e) {
    e.preventDefault();
    const submit = dialogSubmit;
    const dialog = dialogNow;
    const button = els.modalActions.querySelector('[type="submit"]');
    if (!submit || !button || button.disabled) return;
    const label = button.textContent;
    button.disabled = true;
    button.textContent = button.getAttribute('data-busy') || label;
    els.modalError.textContent = '';
    try {
      await submit();
    } catch (err) {
      // 等结果时这个弹窗可能已经关了、换成了别的：原因不能写到别人那里，也不能没了。
      if (dialog.isOpen()) dialog.error(err.message || '操作失败');
      else showToast(err.message || '操作失败');
    } finally {
      button.disabled = false;
      button.textContent = label;
    }
  }

  // ==================== Plugins ====================
  const addAgent = window.createAddAgent({
    esc: esc, apiGet: apiGet, apiPost: apiPost, showToast: showToast, renderAgentIcon: renderAgentIcon,
    dialog: function (title, html, submit) { openModal(title, html, submit); }, closeDialog: function () { closeModal(); },
    hint: function () { const meta = provider('addAgent'); return (meta && meta.provides.addAgent.hint) || ''; }
  });

  const todo = window.createTodoPage({
    esc: esc, formatFullTime: formatFullTime, showToast: showToast, apiGet: apiGet, apiPost: apiPost, copyText: copyText,
    paint: paint, paintList: paintList, notice: notice, page: function () { return state.page; },
    openTask: function (id) { openTask(id); }, canOpenTask: function () { return canOpenTask(); },
    renderSidebar: function () { renderSidebar(); }, renderTopbar: function () { renderTopbar(); }
  });

  const pluginsPage = window.createPluginsPage({
    esc: esc, showToast: showToast, apiGet: apiGet, apiPost: apiPost, paint: paint, notice: notice,
    dialog: openModal, closeDialog: closeModal,
    page: function () { return state.page; }, renderTopbar: function () { renderTopbar(); },
    stoppedLines: stoppedLines,
    failure: function (id) { return failures[id] || ''; }, reload: function () { window.location.reload(); },
    installManager: function (id) { guide.install(id); },
    // 有弹窗开着，或哪个看得见的输入框里有字、有光标。
    typing: function () {
      if (els.backdrop.classList.contains('open')) return true;
      return Array.from(document.querySelectorAll('input, textarea, [contenteditable="true"]')).some(function (el) {
        return el.offsetParent !== null && !/^(checkbox|radio|button)$/.test(el.type || '') && (el === document.activeElement || Boolean(el.value));
      });
    }
  });

  // 外壳自己要用户看的事：哪个插件的接口起不来，哪个设置文件写错了。
  todo.kind('console', 'down', {
    label: function () { return '接口未运行'; },
    body: function (item) {
      return '<p>' + esc(item.text) + '</p><p>' + esc('启动记录：' + item.log) + '</p><div class="btn-row">' + todo.button('start', item, '启动', 'btn-primary') + '</div>';
    },
    request: function (_action, item) { return { path: '/api/plugins/start', body: { id: item.plugin }, done: '已发出启动命令' }; }
  });
  todo.kind('console', 'settings', {
    label: function () { return '设置文件'; },
    body: function (item) { return '<p>' + esc(item.text) + '</p><div class="btn-row">' + todo.button('seen', item, '知道了') + '</div>'; },
    request: function () { return { path: '/api/settings/seen', body: {}, done: '已确认此提醒' }; }
  });

  const guide = window.createGuidePage({
    esc: esc, apiGet: apiGet, apiPost: apiPost, paint: paint, showToast: showToast, copyText: copyText, dialog: openModal,
    dialogContent: els.modalContent, page: function () { return state.page; }, reload: function () { window.location.reload(); },
    dialogOpen: function () { return els.backdrop.classList.contains('open'); },
    installPackage: function (id) { pluginsPage.install(id); },
    installFile: function () { return pluginsPage.pick(); },
    removeNav: function () {
      const btn = els.navList.querySelector('[data-nav="guide"]');
      if (btn && btn.remove) btn.remove();
    }
  }, DATA.guide);

  function pageOf(id) { return PAGES.find(function (page) { return page.id === id; }); }
  function pane(id) { return document.getElementById('view-' + id); }

  // 按名字找插件：它的标识、它的页声明的扩展位、它还认的旧名字（replaces）。
  function metaFor(name) {
    const page = slotPage(name);
    return metas[name] || (page && metas[page.plugin]) || DATA.plugins.find(function (meta) { return meta.replaces && meta.replaces[name]; });
  }
  function slotPage(name) { return PAGES.find(function (page) { return page.slot === name; }); }
  // 声明了这项能力的插件。几个都声明时后端只留一个。
  function provider(name) { return DATA.plugins.find(function (meta) { return meta.provides && meta.provides[name]; }); }
  function use(id) {
    const meta = metaFor(id);
    return meta && instances[meta.id] ? instances[meta.id].api : null;
  }

  function fail(id, err) {
    console.error(err);
    failures[id] = (err && err.message) || String(err);
    showFailure(id);
  }

  // 出错的提示放在这个插件自己的页上；扩展别人页面的，放在它扩展的那一页。
  function showFailure(id) {
    const meta = metas[id];
    if (!meta) return;
    const owners = [meta].concat((meta.extends || []).map(metaFor).filter(Boolean));
    const page = owners.reduce(function (found, m) { return found || (m.pages || [])[0]; }, null);
    const view = page && pane(page.id);
    if (!view || !view.insertAdjacentHTML || view.querySelector('[data-plugin-error="' + id + '"]')) return;
    view.insertAdjacentHTML('afterbegin', '<div class="alert-box visible plugin-error" role="alert" data-plugin-error="' + esc(id) + '"><span>' +
      esc('「' + meta.name + '」运行出错：' + failures[id] + '。其他页面不受影响。') + '</span></div>');
  }

  // 所有进插件的调用都走这里。
  function guard(id, fn, args, self) {
    if (typeof fn !== 'function') return undefined;
    try {
      const out = fn.apply(self || null, args || []);
      if (out && typeof out.then === 'function') return out.then(null, function (err) { fail(id, err); });
      return out;
    } catch (err) {
      fail(id, err);
      return undefined;
    }
  }

  function run(page, hook, arg) {
    const instance = page && instances[page.plugin];
    const hooks = instance && instance.pages && instance.pages[page.id];
    if (!hooks || metas[page.plugin].state !== 'ok') return undefined;
    return guard(page.plugin, hooks[hook], [arg]);
  }

  function each(hook, arg) {
    DATA.plugins.forEach(function (meta) {
      const instance = instances[meta.id];
      if (instance) guard(meta.id, instance[hook], [arg]);
    });
  }

  // 别的插件往一个扩展位里放的东西，连同是谁放的。
  function extensionsOf(name, method, args) {
    return (extensions[name] || []).map(function (x) { return { owner: x.owner, value: guard(x.owner, x.ext[method], args, x.ext) }; });
  }
  function markup(parts) {
    return parts.map(function (part) {
      return part.value ? '<div class="plugin-part" data-plugin="' + esc(part.owner) + '">' + part.value + '</div>' : '';
    }).join('');
  }

  // 「添加 Agent」和跳到任务：谁声明了就由谁提供，都没有就没有这个入口。
  function canAddAgent() { return Boolean(provider('addAgent')); }

  function taskOpener() {
    const meta = provider('openTask');
    const instance = meta && meta.state === 'ok' && instances[meta.id];
    return instance && instance.api && instance.api.openTask ? { meta: meta, api: instance.api } : null;
  }

  function canOpenTask(options) {
    return options && options.ready ? Boolean(taskOpener()) : Boolean(provider('openTask'));
  }

  // 提供它的插件没在跑，就翻到它那一页，页上写着为什么。
  function openTask(id) {
    const opener = taskOpener();
    if (opener) guard(opener.meta.id, opener.api.openTask, [id], opener.api);
    else if (canOpenTask()) switchPage(provider('openTask').provides.openTask.page, true);
  }

  // ---------- 扩展位 ----------
  // 有扩展位的页自己调 host.extensions 摆放；它没摆的那几样，和它停着的时候，由外壳摆在顶栏和页面上方。
  const placed = {};  // 扩展位 → 那一页自己摆过哪几样
  let hostedBusy = '';

  function hosted() {
    const page = pageOf(state.page);
    const meta = page && metas[page.plugin];
    if (!meta || meta.state === 'missing' || meta.state === 'incompatible') return null;
    const adds = provider('addAgent');
    const button = Boolean(adds) && adds.provides.addAgent.page === page.id;
    if (!page.slot && !button) return null;
    return { slot: page.slot || '', button: button, placed: (meta.state === 'ok' && placed[page.slot]) || new Set() };
  }

  function claim(name, method) {
    placed[name] = placed[name] || new Set();
    if (placed[name].has(method)) return;
    placed[name].add(method);
    renderHosted();
  }

  // 内容是空的就不留空壳。
  function hostedElement(elementId, className, html, parent, before, onClick) {
    let el = document.getElementById(elementId);
    if (!html) {
      if (el) el.remove();
      return;
    }
    if (!el) {
      el = document.createElement('div');
      el.id = elementId;
      el.className = className;
      if (onClick) el.addEventListener('click', onClick);
      parent.insertBefore(el, before);
    }
    paint(el, html);
  }

  function hostedContext() {
    return {
      busy: hostedBusy,
      render: renderHosted,
      run: async function (name, fn) {
        hostedBusy = name;
        renderHosted();
        try { await fn(); } finally { hostedBusy = ''; renderHosted(); }
      }
    };
  }

  function renderHosted() {
    const now = hosted();
    const show = function (method, args) { return now && now.slot && !now.placed.has(method) ? markup(extensionsOf(now.slot, method, args || [])) : ''; };
    const buttons = show('topbarButtons') + (now && now.button && !now.placed.has('topbarButtons')
      ? '<button type="button" class="btn btn-primary" id="topAddAgentBtn"><span>添加 Agent</span></button>' : '');
    const panels = show('render', [hostedContext()]) + (now && !now.placed.size ? show('panel') : '');
    hostedElement('shellActions', 'topbar-actions', buttons, els.topbarActions.parentNode, els.topbarActions.nextSibling, function (e) {
      const here = hosted();
      if (e.target.closest('#topAddAgentBtn')) addAgent.open();
      else if (here) extensionsOf(here.slot, 'topbarClick', [e]);
    });
    hostedElement('shellExtensions', 'shell-extensions', panels, els.contentScroll, els.contentScroll.firstChild, function (e) {
      const here = hosted();
      if (here) extensionsOf(here.slot, 'click', [e, hostedContext()]);
    });
    // 小标签总是外壳摆：换到别的页自然就没了，不用谁去藏。
    const pills = !now || !now.slot ? '' : extensionsOf(now.slot, 'pill', []).map(function (part) {
      const pill = part.value;
      return pill && pill.text ? '<div class="page-pill' + (pill.tone ? ' ' + esc(pill.tone) : '') + '" data-plugin="' + esc(part.owner) + '" title="' + esc(pill.title || pill.text) + '">' +
        '<span class="pill-dot"></span><span>' + esc(pill.text) + '</span></div>' : '';
    }).join('');
    hostedElement('shellPills', 'plugin-part', pills, els.pagePill.parentNode, els.pagePill.nextSibling);
  }

  function loadHosted() {
    const now = hosted();
    if (now && now.slot && !now.placed.has('load')) extensionsOf(now.slot, 'load', [hostedContext()]);
  }

  // 装了、这次打开后还没起来过，而且中控台还在启动它：它的内容还会来。放弃启动以后就不算了。
  function awaited(meta) {
    return meta.state === 'stopped' && Boolean(meta.coming) && !instances[meta.id];
  }

  // 一个或几个扩展位的摆放办法，给有扩展位的那个插件用。
  function slotTools(names) {
    const all = function (method, args) {
      return names.reduce(function (out, name) { claim(name, method); return out.concat(extensionsOf(name, method, args)); }, []);
    };
    return {
      join: function (method, arg) { return markup(all(method, [arg])); },
      each: function (method, arg) { all(method, [arg]); },
      some: function (method, a, b) { return all(method, [a, b]).some(function (part) { return part.value === true; }); },
      all: function (method, arg) {
        return all(method, [arg]).map(function (part) { return part.value; }).filter(function (value) { return value !== undefined && value !== null; });
      },
      waiting: function () {
        return DATA.plugins.some(function (meta) {
          return awaited(meta) && (meta.extends || []).some(function (name) { return names.indexOf(name) >= 0; });
        });
      }
    };
  }

  // 放进去的东西变了：顶栏和外壳摆的重画，有扩展位的那一页自己摆的由它的 extensionsChanged 重画。
  function redraw(name) {
    const page = slotPage(name);
    if (page && page.id === state.page) renderTopbar();
    run(page, 'extensionsChanged');
  }

  // 插件脚本能用到的全部外壳能力。
  function hostFor(meta) {
    const id = meta.id;
    const slots = (meta.pages || []).map(function (page) { return page.slot; }).filter(Boolean);
    const names = Array.from(new Set([id].concat(slots, Object.keys(meta.replaces || {}))));
    // 现在显示的是不是本插件的页（可以指明哪一页）；被「没启动」盖住时不算。
    const isActive = function (page) {
      const now = pageOf(state.page);
      return Boolean(now) && now.plugin === id && meta.state === 'ok' && (!page || now.id === page);
    };
    return {
      esc: esc, highlightText: highlightText, formatClock: formatClock, formatFullTime: formatFullTime, formatDuration: formatDuration,
      formatAge: formatAge, showToast: showToast, apiGet: apiGet, apiPost: apiPost, copyText: copyText, renderAgentIcon: renderAgentIcon,
      paint: paint, paintList: paintList, notice: notice, view: pane,
      page: function () { return state.page; }, isActive: isActive,
      hasPage: function (page) { return Boolean(pageOf(page)); },
      switchPage: function (page, syncBackend) { switchPage(page, syncBackend); },
      renderSidebar: function () { renderSidebar(); },
      renderTopbar: function () { renderTopbar(); },
      topbar: { set: function (spec) { return isActive() && (setTopbar(spec), true); } },
      scroller: function () { return els.contentScroll; },
      accounts: function () { return (state.shared.accounts || []).map(function (a) { return Object.assign({}, a); }); },
      dialog: function (title, html, submit) { return openModal(title, html, submit, id); }, closeDialog: closeModal,
      addAgent: addAgent, use: use, canAddAgent: canAddAgent, canOpenTask: canOpenTask, openTask: openTask,
      extend: function (name, ext) {
        (extensions[name] = extensions[name] || []).push({ owner: id, ext: ext });
        return { redraw: function () { redraw(name); } };
      },
      extensions: slotTools(names),
      slot: function (name) { return slotTools([name]); },
      todo: {
        kind: function (name, spec) { todo.kind(id, name, spec); },
        load: todo.load, render: todo.render, button: todo.button, onClick: todo.onClick,
        perform: function (button, item, done) { return todo.perform(button, item && Object.assign({ source: id }, item), done); }
      },
      recheckAlerts: function () { return apiPost('/api/plugins/alerts', { id: id }).then(function () {}, function () {}); },
      data: {
        get: function (path) { return apiGet('/api/plugins/' + id + '/data/' + path); },
        post: function (path, body) { return apiPost('/api/plugins/' + id + '/data/' + path, body); }
      }
    };
  }

  function activate(meta) {
    if (instances[meta.id] || meta.state !== 'ok') return false;
    const registry = window.Console;
    if (registry.errors[meta.id]) fail(meta.id, new Error(registry.errors[meta.id]));
    const factory = registry.factories[meta.id];
    if (!factory) {
      if ((meta.scripts || []).length && !failures[meta.id]) fail(meta.id, new Error('页面脚本未注册'));
      return false;
    }
    const instance = guard(meta.id, factory, [hostFor(meta)]);
    if (!instance) return false;
    instances[meta.id] = instance;
    return true;
  }

  function activateAll() {
    DATA.plugins.forEach(activate);
    each('init');
  }

  // 接口没在跑时要说清的几件事：凭什么这么说、中控台在做什么、记录在哪。
  function stoppedLines(row) {
    return [row.reason && '判断依据：' + row.reason, row.watch, row.log && '启动记录：' + row.log].filter(Boolean);
  }

  // 装了但用不了的页：写明原因，能启动的给启动按钮。没装管家不算故障，按钮直接打开它的安装说明。
  function statePane(page) {
    const meta = metas[page.plugin];
    let panel = document.getElementById('state-' + page.id);
    if (!panel) {
      panel = document.createElement('section');
      panel.className = 'view-pane';
      panel.id = 'state-' + page.id;
      panel.setAttribute('data-view', page.id);
      panel.addEventListener('click', function (e) {
        const button = e.target.closest('[data-plugin-run]');
        if (!button) {
          if (!e.target.closest('[data-plugin-get]')) return;
          guide.install(page.plugin);
          return;
        }
        button.disabled = true;
        apiPost('/api/plugins/start', { id: page.plugin }).then(function (answer) {
          showToast(answer.message || '已发出启动命令');
        }, function (err) {
          showToast(err.message || '启动失败');
        }).then(function () {
          // 重画时内容没变就不动这个按钮，所以在这里放开，不等重画。
          button.disabled = false;
          pollPlugins();
          setTimeout(pollPlugins, 2000);
        });
      });
      els.contentScroll.appendChild(panel);
    }
    const missing = meta.state === 'missing';
    const title = missing ? esc(guide.named('未安装', meta.name)) : '「' + esc(meta.name) + '」' + (meta.state === 'stopped' ? '接口未运行' : STATE_WORDS[meta.state] || '暂不可用');
    const lines = missing ? [page.missing] : meta.state === 'stopped' ? stoppedLines(meta) : [meta.reason];
    paint(panel, '<div class="empty-state"><h3>' + title + '</h3>' + lines.map(function (line) { return '<p>' + esc(line) + '</p>'; }).join('') +
      (missing ? '<button type="button" class="btn btn-primary" data-plugin-get data-key="get">' + esc(guide.named('安装', meta.name)) + '</button>' : '') +
      (meta.canStart && meta.state === 'stopped' ? '<button type="button" class="btn btn-primary" data-plugin-run data-key="run">启动</button>' : '') + '</div>');
    return panel;
  }

  function show(target) {
    state.page = target;
    const page = pageOf(target);
    const unusable = Boolean(page) && metas[page.plugin].state !== 'ok';
    const active = unusable ? statePane(page) : pane(target);
    PAGE_IDS.forEach(function (id) {
      [pane(id), document.getElementById('state-' + id)].forEach(function (el) {
        if (el && el.classList) el.classList.toggle('active', el === active);
      });
    });
    els.contentScroll.classList.toggle('fixed', Boolean(page) && page.layout === 'fixed' && !unusable);
  }

  function enter(target) {
    if (target === 'todo') todo.load();
    else if (target === 'plugins') pluginsPage.load();
    else if (target === 'guide') { guide.render(); guide.load(); }
    else run(pageOf(target), 'enter');
  }

  function switchPage(page, syncBackend) {
    const target = PAGE_IDS.indexOf(page) >= 0 ? page : FIRST_PAGE;
    if (state.page !== target) run(pageOf(state.page), 'leave');
    show(target);
    els.contentScroll.scrollTop = 0;
    renderSidebar();
    renderTopbar();
    enter(target);
    loadHosted();
    if (syncBackend !== false) {
      apiPost('/api/page', { page: target }).catch(function () {});
    }
  }

  // ==================== Sidebar & topbar ====================
  function initSidebar() {
    let html = WELCOME && guide.visible() ? '<button type="button" class="nav-item" data-nav="guide">' +
      '<span class="nav-icon">' + GUIDE_ICON + '</span><span class="nav-label">开始使用</span></button>' : '';
    for (const page of PAGES) {
      html += '<button type="button" class="nav-item" data-nav="' + page.id + '">' +
        '<span class="nav-icon">' + (page.icon || '') + '</span>' +
        '<span class="nav-label" title="' + esc(page.title) + '">' + esc(page.title) + '</span>' +
        '<span class="nav-alert-dot' + (page.alertTone === 'danger' ? ' danger' : '') + '" data-nav-alert="' + page.id + '" title="' + esc(page.alert || '有待接管或待核实窗口') + '" style="display:none"></span>' +
        '<span class="nav-badge" data-nav-badge="' + page.id + '" style="display:none"></span>' +
      '</button>';
    }
    els.navList.innerHTML = html;
  }

  function renderSidebar() {
    if (!els.navList.children.length) initSidebar();
    const welcome = WELCOME ? els.navList.querySelector('[data-nav="guide"]') : null;
    if (welcome) welcome.classList.toggle('active', state.page === 'guide');
    for (const page of PAGES) {
      const btn = els.navList.querySelector('[data-nav="' + page.id + '"]');
      if (!btn) continue;
      const active = state.page === page.id;
      btn.classList.toggle('active', active);
      if (active) btn.setAttribute('aria-current', 'page');
      else btn.removeAttribute('aria-current');

      const info = Object.assign({}, run(page, 'nav'), (state.shared.pluginAlerts || {})[page.id]);
      const alertEl = btn.querySelector('[data-nav-alert]');
      if (alertEl) alertEl.style.display = info.alert ? '' : 'none';
      const badgeEl = btn.querySelector('[data-nav-badge]');
      if (badgeEl) {
        if (info.badge !== undefined && info.badge !== null) {
          badgeEl.textContent = String(info.badge);
          badgeEl.style.display = '';
        } else {
          badgeEl.style.display = 'none';
        }
      }
    }
    renderTodoBell();
  }

  // 待处理平时是空的，所以只在顶栏留一个铃铛：有事才亮并显示件数。
  function renderTodoBell() {
    if (!els.todoBellBtn) return;
    const count = todo.state.count || 0;
    els.todoBellBtn.classList.toggle('has-todo', count > 0);
    els.todoBellBtn.classList.toggle('active', state.page === 'todo');
    els.todoBellBtn.title = count > 0 ? count + ' 项待处理' : '暂无待处理事项';
    if (els.todoBellBadge) {
      els.todoBellBadge.textContent = count > 99 ? '99+' : String(count);
      els.todoBellBadge.style.display = count > 0 ? '' : 'none';
    }
  }

  function renderTopbar() {
    drawTopbar();
    renderHosted();
  }

  // 顶栏现在归谁画，谁就用这一个口子：没给的项不动，pill 给 null 是不显示。
  function setTopbar(spec) {
    if (typeof spec.title === 'string') els.pageTitle.textContent = spec.title;
    if (spec.pill === null) els.pagePill.style.display = 'none';
    else if (spec.pill) {
      els.pagePill.className = 'page-pill' + (spec.pill.tone ? ' ' + spec.pill.tone : '');
      els.pagePillText.textContent = spec.pill.text;
      els.pagePill.title = spec.pill.text;  // 太长会截成省略号，悬停时看得到完整的
      els.pagePill.style.display = '';
    }
    if (typeof spec.actions === 'string') els.topbarActions.innerHTML = spec.actions;
  }

  function drawTopbar() {
    const own = { todo: todo, plugins: pluginsPage, guide: guide }[state.page];
    mark(els.topbarActions, own ? '' : (pageOf(state.page) || {}).plugin);
    if (own) {
      setTopbar(own.topbar());
      return;
    }
    const page = pageOf(state.page);
    if (!page) return;
    const meta = metas[page.plugin];
    // 从空的开始，页面不给的就没有，不会留着上一页的。
    setTopbar({ title: page.title, pill: null, actions: '' });
    if (meta.state !== 'ok' || !instances[page.plugin]) {
      // 没装管家不是故障，不用红色。
      setTopbar({ pill: { text: STATE_WORDS[meta.state] || '出错', tone: meta.state === 'missing' ? '' : 'stale' } });
      return;
    }
    run(page, 'topbar');
  }

  // ==================== State & events ====================
  function applyStatePayload(payload) {
    if (!payload) return;
    if (payload.version) {
      state.version = payload.version;
      els.appVersion.textContent = 'v' + payload.version;
    }
    if (payload.theme) {
      applyThemeVisual(payload.theme);
    }
    if ('front' in payload) applyFront(payload.front);
    const before = state.shared.accounts;
    state.shared = payload;
    todo.setCount(Number(payload.todoCount) || 0);
    if (before && JSON.stringify(before) !== JSON.stringify(payload.accounts)) each('onAccounts', payload.accounts);
    each('onState', payload);
    renderSidebar();
    each('afterState');
    renderHosted();
  }

  async function pollPlugins() {
    let rows;
    try {
      rows = (await apiGet('/api/plugins')).plugins;
    } catch (_) {
      return;
    }
    if (!Array.isArray(rows)) return;
    let changed = false;
    const settled = new Set();  // 这些扩展位等的插件起来了、不用再等了，或者又要等了
    rows.forEach(function (row) {
      const meta = metas[row.id];
      // 版本不兼容要重新扫描目录才会变，这里只看启动没启动。
      if (!meta || meta.state === 'missing' || meta.state === 'incompatible' || (row.state !== 'ok' && row.state !== 'stopped')) return;
      const same = meta.state === row.state;
      if (same && meta.reason === row.reason && meta.watch === row.watch && meta.log === row.log && Boolean(meta.coming) === Boolean(row.coming)) return;
      const before = awaited(meta);
      meta.state = row.state;
      meta.coming = row.coming;
      meta.reason = row.reason;
      meta.watch = row.watch;
      meta.log = row.log;
      meta.canStart = row.canStart || meta.canStart;
      const page = pageOf(state.page);
      if (same) {
        // 只是换了说法（又试了一次之类），重画那一页的提示就行，别的页不用重新进。
        if (page && page.plugin === meta.id && meta.state !== 'ok') statePane(page);
      } else {
        changed = true;
        if (activate(meta)) {
          const instance = instances[meta.id];
          guard(meta.id, instance.init);
          guard(meta.id, instance.onState, [state.shared]);
          guard(meta.id, instance.start);
        }
      }
      if (awaited(meta) !== before) (meta.extends || []).forEach(function (name) { settled.add(name); });
    });
    // 等着的那个说明写坏了、被停用或移走了：重新载入前它不会来，别再等。
    DATA.plugins.forEach(function (meta) {
      if (!awaited(meta) || rows.some(function (row) { return row.id === meta.id && (row.state === 'ok' || row.state === 'stopped'); })) return;
      meta.coming = false;
      (meta.extends || []).forEach(function (name) { settled.add(name); });
    });
    if (changed) {
      show(state.page);
      renderSidebar();
      renderTopbar();
      if (pageOf(state.page)) enter(state.page);
      loadHosted();
    }
    settled.forEach(redraw);
  }

  function connectEvents() {
    const es = new EventSource('/api/events?token=' + encodeURIComponent(TOKEN));
    es.addEventListener('state', function (ev) {
      try { applyStatePayload(JSON.parse(ev.data)); } catch (_) {}
    });
    let opened = false;
    es.addEventListener('open', function () {
      // Whatever was sent while the line was down is gone, so read everything again.
      if (opened) {
        each('onReconnect');
        apiGet('/api/state').then(function (payload) {
          applyStatePayload(payload);
          refreshPage();
        }).catch(function () {});
      }
      opened = true;
    });
    es.addEventListener('resume', function (ev) {
      try {
        applyStatePayload(JSON.parse(ev.data));
        refreshPage();
      } catch (_) {}
    });
    es.addEventListener('front', function (ev) {
      try { applyFront(JSON.parse(ev.data).front); } catch (_) {}
    });
    es.addEventListener('todo', function (ev) {
      try { todo.setCount(JSON.parse(ev.data).count); } catch (_) {}
    });
    es.addEventListener('plugins', function (ev) {
      try { pluginsPage.changed(JSON.parse(ev.data).message); } catch (_) {}
    });
    es.addEventListener('navigate', function (ev) {
      try {
        const msg = JSON.parse(ev.data);
        if (msg && msg.page) switchPage(msg.page, false);
      } catch (_) {}
    });
    es.addEventListener('toast', function (ev) {
      try {
        const msg = JSON.parse(ev.data);
        if (msg && msg.message) showToast(msg.message);
      } catch (_) {}
    });
  }

  function refreshPage() {
    if (state.page === 'todo') todo.load();
    else if (state.page === 'plugins') pluginsPage.load();
    else if (state.page === 'guide') guide.load();
    else {
      run(pageOf(state.page), 'refresh');
      loadHosted();
    }
  }

  function bindShell() {
    els.navList.addEventListener('click', function (e) {
      const btn = e.target.closest('[data-nav]');
      if (!btn) return;
      switchPage(btn.getAttribute('data-nav'), true);
    });
    if (els.todoBellBtn) {
      els.todoBellBtn.addEventListener('click', function () { switchPage('todo', true); });
    }
    if (els.brandHeader) {
      els.brandHeader.addEventListener('click', function () { switchPage('plugins', true); });
      els.brandHeader.addEventListener('keydown', function (e) {
        if (e.key !== 'Enter' && e.key !== ' ') return;
        e.preventDefault();
        switchPage('plugins', true);
      });
    }
    els.themeToggleBtn.addEventListener('click', toggleTheme);
    els.topbarActions.addEventListener('click', function (e) {
      if (e.target.closest('#topRefreshTodoBtn')) todo.load();
      else if (e.target.closest('#topReloadPluginsBtn')) window.location.reload();
      else run(pageOf(state.page), 'topbarClick', e);
    });
    els.form.addEventListener('submit', submitModal);
    els.modalActions.addEventListener('click', function (e) {
      if (e.target.closest('[data-modal-close]')) closeModal();
    });
    els.modalClose.addEventListener('click', closeModal);

    // Global keyboard shortcuts
    document.addEventListener('keydown', function (e) {
      if (e.key === 'F5') {
        e.preventDefault();
        if (state.page === 'plugins') window.location.reload();
        else refreshPage();
        return;
      }
      if (e.key === 'Escape') {
        if (closeModal()) return;
        run(pageOf(state.page), 'escape');
        return;
      }
      run(pageOf(state.page), 'key', e);
    });

    window.addEventListener('unhandledrejection', function (event) {
      const match = /\/plugins\/([a-z0-9][a-z0-9.-]*)\//.exec(String((event.reason && event.reason.stack) || ''));
      if (match && metas[match[1]]) fail(match[1], event.reason);
    });
  }

  // ==================== Boot ====================
  async function boot() {
    bindShell();
    activateAll();
    todo.init();
    pluginsPage.init();
    guide.init();
    show(state.page);
    renderSidebar();
    renderTopbar();
    let entered = false;
    try {
      const initial = await apiGet('/api/state');
      applyStatePayload(initial);
      if (initial && initial.page && initial.page !== state.page) {
        switchPage(initial.page, false);
        entered = true;
      }
    } catch (_) {}
    if (!entered) {
      enter(state.page);
      loadHosted();
    }
    each('start');
    guide.start();
    connectEvents();

    if (!state.readySent) {
      state.readySent = true;
      requestAnimationFrame(function () {
        apiPost('/api/ready', {}).catch(function () {});
      });
    }

    // Coming back from the window that set the hours should show them.
    window.addEventListener('focus', function () { each('onFocus'); });
    if (DATA.plugins.some(function (meta) { return meta.state !== 'missing'; })) {
      setInterval(function () { if (!document.hidden) pollPlugins(); }, POLL_PLUGINS_MS);
    }
  }

  boot();
})();
