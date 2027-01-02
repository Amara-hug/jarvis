// Shared by all views. Notices are local text and never enter the speech queue.
window.jarvisProactive = (() => {
  let panel, busy = false, checking = false;
  const endpoint = '/api/proactive';

  async function request(path, method = 'GET', body) {
    const response = await fetch(endpoint + path, {
      method, headers: {'Content-Type': 'application/json'},
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (!response.ok) throw new Error(String(response.status));
    return response.json();
  }

  async function poll(available, display) {
    if (checking || document.hidden || panel?.open || !available()) return;
    checking = true;
    try {
      const data = await request('/check', 'POST', {});
      for (const item of data.notices || []) display(item.message);
    } catch {
      // The next visible idle interval will retry.
    } finally {
      checking = false;
    }
  }

  function start(available, display) {
    const check = () => poll(available, display);
    setInterval(check, 30000);
    setTimeout(check, 2500);
  }

  function render(data) {
    panel.querySelector('#dailyEnabled').checked = data.daily_enabled;
    panel.querySelector('#summaryTime').value = data.summary_time;
    panel.querySelector('#habitsEnabled').checked = data.habits_enabled;
    const list = panel.querySelector('#habitRules');
    list.replaceChildren();
    if (!data.rules.length) {
      list.textContent = data.habits_enabled ? '暂时没有发现重复的提醒。' : '启用习惯建议后，可在这里逐条确认。';
    }
    for (const rule of data.rules) {
      const row = document.createElement('div');
      row.className = 'habit-rule';
      const copy = document.createElement('div');
      const name = document.createElement('strong');
      name.textContent = rule.message;
      const detail = document.createElement('small');
      const status = {confirmed: '已确认', proposed: '待确认', dismissed: '已忽略'}[rule.status];
      detail.textContent = rule.trigger + ' · ' + rule.days + ' 天记录 · ' + status;
      copy.append(name, detail);
      row.append(copy);
      const action = (label, target) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = label;
        button.onclick = () => update('/habits/' + encodeURIComponent(rule.id), 'POST', {status: target});
        row.append(button);
      };
      if (rule.status !== 'confirmed') action(rule.status === 'dismissed' ? '重新启用' : '确认', 'confirmed');
      if (rule.status !== 'dismissed') action(rule.status === 'confirmed' ? '停用' : '忽略', 'dismissed');
      list.append(row);
    }
  }

  async function update(path, method, body) {
    if (busy) return;
    busy = true;
    const status = panel.querySelector('#proactiveStatus');
    const fields = panel.querySelector('fieldset');
    fields.disabled = true;
    status.textContent = method === 'GET' ? '正在读取本机设置…' : '正在保存…';
    try {
      render(await request(path, method, body));
      fields.disabled = false;
      status.textContent = method === 'GET' ? '' : '已保存到本机';
    } catch {
      status.textContent = '操作失败，请关闭后重新打开。';
    } finally {
      busy = false;
    }
  }

  function open() {
    if (!panel) {
      panel = document.createElement('dialog');
      panel.id = 'proactivePanel';
      panel.setAttribute('aria-labelledby', 'proactiveTitle');
      panel.innerHTML = `
        <header><h2 id="proactiveTitle">主动管家</h2><button type="button" aria-label="关闭" class="close">×</button></header>
        <p>22:00 至次日 08:00 免打扰。手动设置的提醒照常触发。</p>
        <fieldset disabled>
          <label>每日提醒总结<input id="dailyEnabled" class="switch" type="checkbox"></label>
          <label>总结时间<input id="summaryTime" type="time" min="08:00" max="21:59" required></label>
          <label>习惯建议与提醒<input id="habitsEnabled" class="switch" type="checkbox"></label>
          <p>启用后在本机分析近 28 天已触发的提醒。只提醒你确认过的习惯。关闭后暂停学习和通知，保留已做的选择。</p>
          <h3>提醒习惯</h3><div id="habitRules"></div>
        </fieldset>
        <footer role="status" id="proactiveStatus"></footer>`;
      document.body.appendChild(panel);
      panel.querySelector('.close').onclick = () => panel.close();
      panel.addEventListener('keydown', event => event.stopPropagation());
      for (const [id, key] of [['dailyEnabled', 'daily_enabled'], ['habitsEnabled', 'habits_enabled'], ['summaryTime', 'summary_time']]) {
        const input = panel.querySelector('#' + id);
        input.onchange = () => {
          if (!input.reportValidity()) return;
          update('', 'PATCH', {[key]: input.type === 'checkbox' ? input.checked : input.value});
        };
      }
    }
    panel.showModal();
    update('', 'GET');
  }

  return { open, start, poll };
})();
