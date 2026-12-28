// 「开始使用」页和管家的安装说明（外壳）。出现不出现、每步做没做完由后端定，这里照着画。
// 有哪几步、管家叫什么、怎么装都来自安装来源清单。
'use strict';

window.createGuidePage = function (app, initial) {
  const { esc, apiGet, apiPost, paint, showToast, copyText, dialog } = app;
  const POLL_MS = 5000;
  const WORDS = { done: ['已完成', 'running'], todo: ['未完成', 'idle'], partial: ['还差中控台插件', 'attention'],
    unknown: ['还没查到', 'idle'], skipped: ['已跳过', 'idle'] };
  const waiting = function (after) { return ['等第 ' + after + ' 步', 'idle']; };
  let data = initial || { visible: false, steps: [], managers: [] };
  const loadedWith = data.plugins;
  let shown = null;  // the manager whose instructions are open
  const view = function () { return document.getElementById('view-guide'); };

  function visible() { return Boolean(data.visible); }

  function manager(id) { return (data.managers || []).find(function (m) { return m.id === id; }) || null; }

  // 名字是英文开头时前面空一格，中文开头不空。
  function named(verb, name) { return verb + (/^[\x21-\x7e]/.test(name) ? ' ' : '') + name; }

  function button(label, attributes, primary) {
    return '<button type="button" class="btn btn-sm ' + (primary ? 'btn-primary' : 'btn-secondary') + '" ' + attributes + '>' + esc(label) + '</button>';
  }

  // A published package installs in one click; until then there are instructions to follow.
  function installButton(m, done) {
    if (!m) return '';
    return button(m.package ? '安装' : '安装说明', 'data-guide-install="' + esc(m.id) + '" data-key="install-' + esc(m.id) + '"', !done);
  }

  function step(s, index) {
    const done = s.state === 'done';
    const word = s.state === 'waiting' ? waiting(s.after) : WORDS[s.state] || WORDS.unknown;
    const m = s.kind === 'install' ? manager(s.id) : null;
    const title = s.kind === 'install' ? named('安装', m ? m.name : '管家') : s.title;
    const buttons = s.kind !== 'install' ? '' : installButton(m, done) +
      (s.optional && (s.state === 'todo' || s.state === 'partial') ? button('跳过', 'data-guide-skip="' + esc(s.id) + '" data-key="skip-' + esc(s.id) + '"') : '');
    return '<li class="guide-step' + (done ? ' done' : '') + '"><span class="step-num">' + (done ? '✓' : index + 1) + '</span>' +
      '<p class="guide-text"><strong>' + esc(title) + '</strong>' + (s.optional ? '（可选）' : '') + '：' + esc(s.text) + '</p>' +
      '<span class="status-pill ' + word[1] + '"><span class="dot"></span>' + word[0] + '</span>' +
      '<span class="guide-actions">' + buttons + '</span></li>';
  }

  function render() {
    if (!visible()) return;
    paint(view(), '<div class="guide"><h2 class="guide-title">还差几步就能用</h2><ol class="guide-steps">' + data.steps.map(step).join('') +
      '</ol><div class="guide-foot">' + button('关闭', 'data-guide-close data-key="close"') + '</div></div>');
  }

  // New plugin pages only come with a reload; never one that would wipe what is being typed elsewhere.
  function settle() {
    const here = app.page() === 'guide';
    if (!visible()) {
      app.removeNav();
      if (here) app.reload();
    } else if (here && data.plugins !== loadedWith && !app.dialogOpen()) app.reload();
    else render();
  }

  async function load() {
    let next;
    try {
      next = await apiGet('/api/guide');
    } catch (_) {
      return;
    }
    if (!next || !next.steps) return;
    data = next;
    settle();
  }

  async function act(body) {
    let next;
    try {
      next = await apiPost('/api/guide', body);
    } catch (err) {
      showToast(err.message || '没做成');
      return;
    }
    if (!next || !next.steps) return;
    data = next;
    settle();
  }

  function instructions(m) {
    shown = m;
    const guide = m.guide;
    dialog('安装说明 · ' + m.name, '<div class="install-guide">' +
      (m.homepage ? '' : '<p class="install-note">还没有下载地址，用从文件安装</p>') +
      '<p>' + (m.homepage ? button('打开下载页', 'data-guide-home', true) + ' ' : '') + button('从文件安装', 'data-guide-file', !m.homepage) + '</p>' +
      (guide.needs.length ? '<p class="form-label">需要先有</p><ul class="install-needs">' +
        guide.needs.map(function (x) { return '<li>' + esc(x) + '</li>'; }).join('') + '</ul>' : '') +
      (guide.steps.length ? '<p class="form-label">按顺序做</p><ol class="install-steps">' + guide.steps.map(function (s, index) {
        return '<li><p>' + esc(s.text) + '</p>' + (s.commands.length ? '<div class="install-commands"><pre>' + esc(s.commands.join('\n')) +
          '</pre>' + button('复制', 'data-guide-copy="' + index + '"') + '</div>' : '') + '</li>';
      }).join('') + '</ol>' : '') + '</div>');
  }

  function install(id) {
    const m = manager(id);
    if (!m) return;
    if (m.package) app.installPackage(m.id);
    else instructions(m);
  }

  function dialogClick(e) {
    const copy = e.target.closest('[data-guide-copy]');
    if (copy) copyText(shown.guide.steps[Number(copy.getAttribute('data-guide-copy'))].commands.join('\n'), '已复制');
    else if (e.target.closest('[data-guide-file]')) app.installFile().catch(function (err) { showToast(err.message || '没做成'); });
    else if (e.target.closest('[data-guide-home]')) act({ action: 'homepage', id: shown.id });
  }

  function click(e) {
    const chosen = e.target.closest('[data-guide-install]');
    if (chosen) install(chosen.getAttribute('data-guide-install'));
    const skipped = e.target.closest('[data-guide-skip]');
    if (skipped) act({ action: 'skip', id: skipped.getAttribute('data-guide-skip') });
    else if (e.target.closest('[data-guide-close]')) act({ action: 'close' });
  }

  function topbar() { return { title: '开始使用', pill: null, actions: '' }; }

  function init() {
    view().addEventListener('click', click);
    app.dialogContent.addEventListener('click', dialogClick);
  }

  // 装完一步不用重开程序：引导还开着就一直查着。
  function start() {
    if (!visible()) return;
    const timer = setInterval(function () {
      if (!visible()) clearInterval(timer);
      else if (!document.hidden) load();
    }, POLL_MS);
  }

  return { visible: visible, named: named, install: install, load: load, render: render, topbar: topbar, init: init, start: start };
};
