// 用量和余额. The numbers are requested when the panel opens and never refresh by themselves.
window.jarvisUsage = (() => {
  let panel;

  function element(tag, text, className = '') {
    const item = document.createElement(tag);
    item.textContent = text;
    item.className = className;
    return item;
  }

  function tile(name, value, detail) {
    const box = element('div', '');
    box.append(element('small', name), element('strong', value), element('small', detail));
    return box;
  }

  function rows(items) {
    return items.map(item => {
      const row = element('tr', '');
      const name = element('th', item.name);
      name.scope = 'row';
      const bar = element('td', '', 'usage-bar');
      if (item.share) {
        const fill = element('i', '');
        fill.style.width = item.share * 100 + '%';
        bar.append(fill);
      }
      row.append(name, bar, element('td', item.cost), element('td', item.requests + ' 次'));
      return row;
    });
  }

  function render(data) {
    const account = tile('DeepSeek 余额', data.balance || '—', data.balance_note);
    const link = element('a', '账单和充值');
    Object.assign(link, {href: 'https://platform.deepseek.com/', target: '_blank', rel: 'noopener noreferrer'});
    account.append(link);
    const total = item => tile(item.name, item.cost, item.requests + ' 次请求');
    panel.querySelector('#usageTotals').replaceChildren(account, total(data.today), total(data.month));
    panel.querySelector('#usageDays').replaceChildren(...rows(data.days));
    panel.querySelector('#usageParts').replaceChildren(...rows(data.parts));
    panel.querySelector('#usageMonth').hidden = !data.parts.length;
    panel.querySelector('#usageNote').textContent = data.note;
  }

  function build() {
    panel = document.createElement('dialog');
    panel.id = 'usagePanel';
    panel.setAttribute('aria-labelledby', 'usageTitle');
    panel.innerHTML = `
      <header><h2 id="usageTitle">用量和余额</h2><button type="button" aria-label="关闭" class="close">×</button></header>
      <p id="usageStatus" role="status"></p>
      <div id="usageNumbers" hidden>
        <div id="usageTotals"></div>
        <table><caption>最近 7 天</caption><tbody id="usageDays"></tbody></table>
        <table id="usageMonth"><caption>本月花在哪里</caption><tbody id="usageParts"></tbody></table>
        <p id="usageNote"></p>
      </div>`;
    document.body.appendChild(panel);
    panel.querySelector('.close').onclick = () => panel.close();
    // Page shortcuts such as Escape and typing must not react to this dialog.
    panel.addEventListener('keydown', event => event.stopPropagation());
  }

  async function open() {
    if (!panel) build();
    panel.showModal();
    const status = panel.querySelector('#usageStatus'), numbers = panel.querySelector('#usageNumbers');
    status.textContent = '正在查询…';
    try {
      const response = await fetch('/api/usage');
      if (!response.ok) throw new Error('HTTP ' + response.status);
      render(await response.json());
      numbers.hidden = false;
      status.textContent = '';
    } catch {
      numbers.hidden = true;
      status.textContent = '无法读取用量，请确认 Jarvis 正在运行。';
    }
  }

  return { open };
})();
