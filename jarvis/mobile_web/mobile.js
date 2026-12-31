'use strict';
const $ = selector => document.querySelector(selector);
const modes = {
  agenda: ['查看日程', '仅查看 Jarvis 提醒，不会修改或触发提醒。'],
  brief: ['生成简报', '按下一条待提醒的内容，在电脑知识库里匹配资料。'],
  search: ['搜索资料', '只在电脑知识库中查找原文，结果附文件名和行号。', '搜索关键词'],
  ask: ['发送给 DeepSeek', '仅发送本次问题。不会附加日程、资料或对话历史。', '单次提问'],
};
let mode = 'agenda';
let active;
let canAsk = false;
let installPrompt;

function resetQuery() {
  active?.abort();
  active = null;
  $('#result').textContent = '';
  $('article').hidden = true;
  $('#status').textContent = '';
  $('#submit').disabled = mode === 'ask' && !canAsk;
  $('#submit').textContent = modes[mode][0];
}

function selectMode(next) {
  mode = next;
  resetQuery();
  for (const tab of document.querySelectorAll('[data-mode]')) {
    tab.setAttribute('aria-pressed', String(tab.dataset.mode === next));
  }
  const [, description, label] = modes[mode];
  $('#dates').hidden = !!label;
  $('#words').hidden = !label;
  $('#text').value = '';
  $('#text').required = !!label;
  $('#words label').textContent = label || '';
  $('#hint').textContent = mode === 'ask' && !canAsk
    ? '电脑未配置 DeepSeek 密钥，仍可查看日程、简报和资料。' : description;
}

function show(panel, message = '') {
  selectMode('agenda');
  $('#pin').value = '';
  for (const section of document.querySelectorAll('main section')) {
    section.hidden = section.id !== panel;
  }
  $('#logout').hidden = panel !== 'home';
  $('#status').textContent = message;
}

async function api(name, body, signal) {
  const options = { headers: { 'X-Jarvis-Mobile': '1' }, signal, cache: 'no-store' };
  if (body) {
    options.method = 'POST';
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  const response = await fetch('/api/' + name, options);
  if (signal?.aborted) return null;
  if (response.status === 401) {
    show('connect', name === 'session' ? '' : '配对已失效，请重新连接。');
    return null;
  }
  return response;
}

async function connect() {
  show('', '正在连接…');
  try {
    const response = await api('session');
    if (!response) return;
    if (!response.ok) throw new Error();
    canAsk = (await response.json()).ask;
    show('home');
  } catch {
    show('offline');
  }
}

$('#start').onclick = async () => {
  $('#start').disabled = true;
  try {
    const response = await api('start', {});
    $('#status').textContent = response.ok ? '请查看电脑终端里的有效配对码。'
      : response.status === 429 ? '尝试次数过多，请 1 分钟后再获取。' : '获取失败，请检查连接地址。';
    if (response.ok) $('#pin').focus();
  } catch {
    show('offline');
  } finally {
    $('#start').disabled = false;
  }
};
$('#pair').onsubmit = async event => {
  event.preventDefault();
  const submit = $('#pair button[type=submit]');
  submit.disabled = true;
  try {
    const response = await api('pair', { code: $('#pin').value });
    $('#pin').value = '';
    if (response.ok) await connect();
    else $('#status').textContent = '配对码错误或已过期，请检查或重新获取。';
  } catch {
    show('offline');
  } finally {
    submit.disabled = false;
  }
};
$('#logout').onclick = async () => {
  show('', '正在退出…');
  try {
    const response = await api('logout', {});
    if (response?.ok) show('connect', '已退出配对。');
    else if (response) throw new Error();
  } catch {
    show('offline', '未能退出配对。请重连后重试，或在电脑上停止手机端服务。');
  }
};

for (const tab of document.querySelectorAll('[data-mode]')) {
  tab.onclick = () => selectMode(tab.dataset.mode);
}
$('#period').onchange = resetQuery;
$('#clear').onclick = resetQuery;
$('#query').onsubmit = async event => {
  event.preventDefault();
  if (active) return resetQuery();
  const text = $('#text').value.trim();
  if ($('#text').required && !text) {
    $('#status').textContent = '请先输入内容。';
    return;
  }
  resetQuery();
  const controller = new AbortController();
  active = controller;
  $('#submit').textContent = '停止接收';
  $('#status').textContent = '正在处理…';
  $('#source').textContent = mode === 'ask' ? 'DeepSeek 回答' : '电脑本地结果';
  try {
    const response = await api('query', { mode, period: $('#period').value, text }, controller.signal);
    if (!response || active !== controller) return;
    if (!response.ok) throw new Error();
    for await (const [name, value] of window.jarvisChat.events(response)) {
      if (active !== controller) return;
      $('#status').textContent = '';
      if (name === 'error') $('#status').textContent = value;
      if (name === 'text') {
        $('article').hidden = false;
        $('#result').textContent += value;
      }
    }
  } catch {
    if (active === controller) show('offline', '请求中断，未自动重发。');
  } finally {
    if (active === controller) {
      active = null;
      $('#submit').textContent = modes[mode][0];
    }
  }
};

$('#retry').onclick = connect;
window.addEventListener('offline', () => show('offline', active ? '请求中断，未自动重发。' : ''));
window.addEventListener('online', connect);
window.addEventListener('pagehide', () => show(''));
window.addEventListener('pageshow', event => { if (event.persisted) connect(); });
window.addEventListener('beforeinstallprompt', event => {
  event.preventDefault();
  installPrompt = event;
  $('#install').hidden = false;
});
$('#install').onclick = async () => {
  $('#install').hidden = true;
  await installPrompt.prompt();
  installPrompt = null;
};
if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('/sw.js').catch(() => {
    $('footer').textContent = '离线页面不可用，仍可在线使用';
  });
}
connect();
