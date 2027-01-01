// Shared by all views. Delivers due reminders and manages the list stored on this computer.
window.jarvisReminders = (() => {
  let panel, busy = false, checking = false;
  const endpoint = '/api/reminders';

  async function request(path = '', method = 'GET', body) {
    const response = await fetch(endpoint + path, {
      method, headers: {'Content-Type': 'application/json'},
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.message || '请检查填写的内容。');
    return data;
  }

  async function poll(display, whileHidden = false) {
    if (checking || (document.hidden && !whileHidden)) return;
    checking = true;
    try {
      // The server keeps a reminder back from a hidden page while something visible can show it.
      const data = await request('/check', 'POST', {visible: !document.hidden});
      for (const reminder of data.reminders || []) display(reminder);
    } catch {
      // Reminders that were not collected stay pending, so the next interval retries.
    } finally {
      checking = false;
    }
  }

  function start(display, {whileHidden = false} = {}) {
    const check = () => poll(display, whileHidden);
    setInterval(check, 15000);
    setTimeout(check, 1500);
    return check;
  }

  // A reminder waits for an answer. It may have arrived while nobody was looking.
  function notice(reminder, close) {
    const box = document.createElement('div');
    box.className = 'reminder-notice';
    box.setAttribute('role', 'alert');
    const text = document.createElement('span');
    text.textContent = text.title = reminder.text || '提醒：' + reminder.message;
    const action = (label, run) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = label;
      button.onclick = run;
      return button;
    };
    const later = action('10 分钟后', async () => {
      later.disabled = true;
      try {
        await request('', 'POST', {message: reminder.message, delay_minutes: 10});
        close();
      } catch (error) {
        text.textContent = '没有推迟成功，' + error.message;
        later.disabled = false;
      }
    });
    box.append(text, later, action('知道了', close));
    return box;
  }

  function notifySystem(reminder) {
    if (window.Notification?.permission === 'granted') {
      new Notification('Jarvis 提醒', {body: reminder.text, tag: reminder.id});
    }
  }

  function line(item, cancellable) {
    const row = document.createElement('div');
    row.className = 'habit-rule';
    const copy = document.createElement('div');
    const name = document.createElement('strong');
    name.textContent = item.message;
    const detail = document.createElement('small');
    detail.textContent = item.when + (item.repeat_label ? ' · ' + item.repeat_label : '');
    copy.append(name, detail);
    row.append(copy);
    if (cancellable) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = '取消';
      button.setAttribute('aria-label', '取消提醒 ' + item.message);
      button.onclick = () => {
        if (button.textContent === '取消') {
          button.textContent = item.repeat ? '停止重复' : '确认取消';
          button.setAttribute('aria-label', button.textContent + ' ' + item.message);
          return;
        }
        run('正在取消…', async () => {
          await request('/' + encodeURIComponent(item.id), 'DELETE');
          return '已取消';
        });
      };
      row.append(button);
    }
    return row;
  }

  function render(data) {
    for (const [id, items, empty, cancellable] of [
      ['#reminderList', data.reminders, '没有待提醒的事项。', true],
      ['#reminderRecent', data.recent, '最近 7 天没有触发过提醒。', false],
    ]) {
      const list = panel.querySelector(id);
      list.replaceChildren(...(items || []).map(item => line(item, cancellable)));
      if (!items?.length) list.textContent = empty;
    }
  }

  async function run(progress, task) {
    if (busy) return;
    busy = true;
    const status = panel.querySelector('#reminderStatus');
    status.textContent = progress;
    try {
      status.textContent = await task();
    } catch (error) {
      status.textContent = '没有完成，' + error.message;
    }
    try {
      render(await request());
    } catch {
      status.textContent = '无法读取提醒，请确认 Jarvis 正在运行。';
    } finally {
      busy = false;
    }
  }

  function suggestedTime() {
    const time = new Date(Date.now() + 65 * 60000);
    time.setMinutes(Math.floor(time.getMinutes() / 5) * 5);
    const pad = value => String(value).padStart(2, '0');
    return [time.getFullYear(), pad(time.getMonth() + 1), pad(time.getDate())].join('-') +
      'T' + pad(time.getHours()) + ':' + pad(time.getMinutes());
  }

  function build() {
    panel = document.createElement('dialog');
    panel.id = 'reminderPanel';
    panel.setAttribute('aria-labelledby', 'reminderTitle');
    panel.innerHTML = `
      <header><h2 id="reminderTitle">提醒</h2><button type="button" aria-label="关闭" class="close">×</button></header>
      <p>只保存在本机。也可以直接说「明天早上八点提醒我开会」。</p>
      <form>
        <label>内容<input id="reminderMessage" type="text" maxlength="500" required autocomplete="off" autofocus></label>
        <label>时间<input id="reminderAt" type="datetime-local" required></label>
        <label>重复<select id="reminderRepeat">
          <option value="">不重复</option><option value="daily">每天</option><option value="weekdays">工作日（避开法定节假日）</option>
          <option value="weekly">每周</option><option value="monthly">每月</option></select></label>
        <button type="submit">添加提醒</button>
      </form>
      <p id="reminderStatus" role="status"></p>
      <h3>待提醒</h3><div id="reminderList"></div>
      <h3>最近已触发</h3><div id="reminderRecent"></div>
      <footer><button type="button" id="reminderNotify" hidden>页面在后台时用系统通知提醒我</button></footer>`;
    document.body.appendChild(panel);
    panel.querySelector('.close').onclick = () => panel.close();
    // Page shortcuts such as Escape and typing must not react to this dialog.
    panel.addEventListener('keydown', event => event.stopPropagation());
    const field = id => panel.querySelector(id);
    field('form').onsubmit = event => {
      event.preventDefault();
      run('正在保存…', async () => {
        const saved = await request('', 'POST', {
          message: field('#reminderMessage').value, at: field('#reminderAt').value,
          repeat: field('#reminderRepeat').value,
        });
        field('#reminderMessage').value = '';
        field('#reminderRepeat').value = '';
        return '已添加，' + saved.when + ' 提醒' + saved.note;
      });
    };
    field('#reminderNotify').onclick = async event => {
      event.target.hidden = true;
      const answer = await Notification.requestPermission();
      field('#reminderStatus').textContent = answer === 'granted' ? '已开启系统通知' : '浏览器没有允许通知';
    };
  }

  function open({systemNotices = false} = {}) {
    if (!panel) build();
    panel.querySelector('#reminderAt').value = suggestedTime();
    panel.querySelector('#reminderNotify').hidden =
      !systemNotices || window.Notification?.permission !== 'default';
    panel.showModal();
    run('正在读取…', async () => '');
  }

  return { open, start, poll, notice, notifySystem };
})();
