// Pick an AI, say what you want, and it does the rest in a window of its own. The accounts and the opening of the
// window come from the plugin that declares `provides.addAgent`; other questions are asked with `ask`.
'use strict';

window.createAddAgent = function ({ esc, apiGet, apiPost, showToast, renderAgentIcon, dialog, closeDialog, hint }) {
  const drafts = {};
  const ADD = { title: '添加 Agent', label: '要添加的 Agent', example: '再加一个 Claude 号', hint: '将在新窗口执行，如需登录也在该窗口操作。' };

  function dispatchOff(a) { return a.dispatch === 'off' || a.mode === 'off'; }
  function usable(a) { return dispatchOff(a) || a.available !== false; }

  // The AI with the most left on its tightest limit goes first.
  function left(a) {
    return a.quota.length ? Math.min.apply(null, a.quota.map(function (w) { return w.left == null ? 100 : w.left; })) : 0;
  }

  function choices(accounts, preferred) {
    const rows = accounts.filter(function (a) { return a.canOpen; });
    const ready = rows.filter(usable);
    const best = ready.find(function (a) { return a.id === preferred; }) || ready.sort(function (a, b) { return left(b) - left(a); })[0];
    return '<select class="form-control ai-select" id="addAgentAccount" name="account"><button type="button"><selectedcontent></selectedcontent></button>' + rows.map(function (a) {
      const ok = usable(a);
      const quota = a.quota.filter(function (w) { return w.left != null; }).map(function (w) { return w.label + '剩 ' + Math.floor(w.left) + '%'; }).join(' · ');
      const note = dispatchOff(a) ? ['派活停用', quota].filter(Boolean).join(' · ') : ok ? quota || '额度未知' : a.blocked || '暂不可用';
      return '<option value="' + esc(a.id) + '"' + (best && a.id === best.id ? ' selected' : '') + (ok ? '' : ' disabled') + '>' +
        renderAgentIcon({ tool: a.client, name: '' }) +
        '<span class="ai-name">' + esc(a.vendor + (a.label !== a.vendor ? ' ' + (a.command || a.label) : '')) + '</span>' +
        '<span class="ai-quota" title="' + esc(note) + '">' + esc(note) + '</span></option>';
    }).join('') + '</select>';
  }

  function form(accounts, ask) {
    ask = ask || ADD;
    return (ask.now ? '<div class="form-label">现在</div><p class="ask-now">' + esc(ask.now) + '</p>' : '') + '<label class="form-label" for="addAgentAccount">执行账号</label>' + choices(accounts, ask.preferred) +
      '<label class="form-label" for="addAgentText">' + esc(ask.label) + '</label>' +
      '<textarea class="form-control" id="addAgentText" name="text" rows="3" maxlength="4000" placeholder="例如：' + esc(ask.example) + '">' + esc(drafts[ask.draft || ''] || '') + '</textarea>' +
      '<p class="form-hint">' + esc(ask.hint) + '</p>';
  }

  // ask: { title, label, example, hint, now, preferred, draft, body }. `now` is shown above the form, `preferred` is the
  // account chosen at first, `draft` names the unsent text that is kept, `body` goes along to the plugin that opens the window.
  async function start(ask) {
    const key = ask.draft || '';
    let accounts;
    try {
      const data = await apiGet('/api/agents/accounts');
      if (data.ok === false) {
        showToast(data.error);
        return;
      }
      accounts = data.accounts;
    } catch (_) {
      showToast('无法获取可用账号，请稍后重试');
      return;
    }
    dialog(ask.title, form(accounts, ask), {
      label: '开始',
      busy: '正在打开窗口（约 30 秒）…',
      run: async function () {
        const data = new FormData(document.getElementById('modalForm'));
        drafts[key] = String(data.get('text') || '');
        await apiPost('/api/agents/open', Object.assign({}, ask.body, { account: data.get('account'), text: drafts[key] }));
        delete drafts[key];
        closeDialog();
        showToast('窗口已打开，任务已开始');
      }
    });
    // Esc on an open list closes the list, not the whole dialog.
    document.getElementById('addAgentAccount').addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && this.matches(':open')) e.stopPropagation();
    });
    document.getElementById('addAgentText').focus();
  }

  return { open: function () { return start(Object.assign({}, ADD, hint && hint() ? { hint: hint() } : {})); }, ask: start, form: form };
};
