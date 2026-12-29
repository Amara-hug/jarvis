// Offline UI tests. No browser, real timers, audio devices or network.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function element() {
  const classes = new Set();
  return {
    children: [], value: '', dataset: {}, style: {},
    classList: {
      add: key => classes.add(key), remove: key => classes.delete(key),
      contains: key => classes.has(key),
    },
    get firstElementChild() { return this.children[0]; },
    appendChild(node) { this.children.push(node); node.parentNode = this; },
    remove() { this.parentNode.children.splice(this.parentNode.children.indexOf(this), 1); },
    focus() {}, blur() {}, getContext() { return {}; },
  };
}

function page(name) {
  const nodes = new Map();
  const handlers = {};
  const byId = id => {
    if (!nodes.has(id)) nodes.set(id, element());
    return nodes.get(id);
  };
  let scheduled = 0;
  const ctx = vm.createContext({
    console, TextDecoder, AbortController, AbortSignal, DOMException, performance,
    document: {
      body: element(), readyState: 'loading', createElement: element, getElementById: byId,
      addEventListener(type, fn) { handlers[type] = fn; },
      querySelector() { return null; },
    },
    addEventListener() {}, setInterval() {}, clearInterval() {}, clearTimeout() {},
    setTimeout() {
      if (++scheduled > 200) throw new Error('Unexpected timer loop');
      return scheduled;
    },
    Audio: class { pause() {} removeAttribute() {} },
    fetch: async () => ({ ok: true, json: async () => ({ profiles: [] }) }),
  });
  ctx.window = ctx;
  const html = fs.readFileSync('jarvis/web/' + name + '.html', 'utf8');
  for (const [, path, body] of html.matchAll(/<script(?: src="\/static\/([^"]+)")?>([\s\S]*?)<\/script>/g)) {
    const source = path ? fs.readFileSync('jarvis/web/' + path, 'utf8') : body;
    vm.runInContext(source, ctx, { timeout: 1000 });
  }
  return { ctx, handlers, byId };
}

function stream(text) {
  const bytes = new TextEncoder().encode(text);
  return new Response(new ReadableStream({
    start(controller) {
      for (const byte of bytes) controller.enqueue(Uint8Array.of(byte));
      controller.close();
    },
  }));
}

for (const name of ['pet', 'immersive']) {
  test(name + ' opens input once and preserves text and IME composition', () => {
    const { handlers, byId } = page(name);
    const input = byId(name === 'pet' ? 'petTextInput' : 'textInput');
    let prevented = false;
    handlers.keydown({ key: 'a', preventDefault() { prevented = true; } });
    assert.ok(prevented);
    assert.equal(input.value, 'a');
    input.value = '旧文字';
    handlers.keydown({ key: 'b', target: { closest: () => input } });
    handlers.keydown({ key: 'c', isComposing: true });
    handlers.keydown({ key: 'Enter', isComposing: true });
    assert.equal(input.value, '旧文字');
  });

  test(name + ' evicts oldest notification immediately', () => {
    const { ctx, byId } = page(name);
    const max = name === 'pet' ? 3 : 5;
    const stack = byId(name === 'pet' ? 'petNotifStack' : 'notifStack');
    const show = ctx.showPetNotification || ctx.showNotification;
    for (let i = 0; i < 10; ++i) show(String(i));
    assert.equal(stack.children.length, max);
    assert.equal(stack.children[0].textContent, String(10 - max));
    assert.equal(stack.children.at(-1).textContent, '9');
  });

  test(name + ' muting while text is still arriving ends the turn once', () => {
    const { ctx } = page(name);
    let ended = 0;
    const speech = ctx.createStreamingSpeech(() => { ended++; });
    speech.push('未读完');
    ctx.stopAssistantSpeech();
    speech.push('这部分只显示文本');
    speech.finish();
    speech.finish();
    assert.equal(ended, 1);
  });

  test(name + ' starts at first clause, limits prefetch and preserves order', async () => {
    const { ctx } = page(name);
    const started = [], played = [];
    ctx.prepareSpeechSegment = async text => { started.push(text); return text; };
    ctx.playSpeechEntry = async text => { played.push(text); };
    let resolve;
    const done = new Promise(r => { resolve = r; });
    const speech = ctx.createStreamingSpeech(resolve);
    speech.push('这是今天的工作安排，');
    assert.equal(started.length, 1);
    speech.push('第一步。第二步。第三步。最后一步');
    speech.finish();
    assert.equal(started.length, 2);
    await done;
    assert.deepEqual(played, ['这是今天的工作安排，', '第一步。', '第二步。', '第三步。', '最后一步']);
  });
}

test('pet routes spoken app commands to chat and only expands explicit UI requests', () => {
  const { ctx } = page('pet');
  const results = [];
  ctx.expandToImmersive = () => results.push('expand');
  ctx.processUserInput = text => results.push(text);
  const inputs = ['打开计算器', '帮我打开记事本', '提醒我五分钟后打开烤箱', '切换到全屏', '展开完整界面'];
  inputs.forEach((text, i) => ctx.finishCommandRecognition(i, text));
  assert.deepEqual(results, [...inputs.slice(0, 3), 'expand', 'expand']);
});

test('split UTF-8 and event fields are reassembled and early EOF is detected', async () => {
  const { ctx } = page('index');
  const text = 'event: text\r\ndata: {"text":"你好"}\r\n\r\n';
  const results = [];
  for await (const [kind, data] of ctx.jarvisChat.events(
    stream(text + 'event: done\ndata: {"text":"你好"}\n\n')
  )) results.push([kind, data.text]);
  assert.deepEqual(results, [['text', '你好'], ['done', '你好']]);
  await assert.rejects(async () => {
    for await (const event of ctx.jarvisChat.events(stream(text))) void event;
  }, /中断/);
});

test('web can finish a chat, speak the result and clear only the web history', async () => {
  const { ctx, byId } = page('index');
  const bubble = element();
  const calls = [];
  ctx.removeEmptyState = ctx.refreshProfile = () => {};
  ctx.addMessage = () => ({ querySelector: () => bubble });
  ctx.speakText = text => calls.push(text);
  ctx.confirm = () => true;
  ctx.fetch = async (url, options) => {
    if (url === '/api/chat') {
      calls.push(JSON.parse(options.body).conversation_id);
      return stream('event: text\ndata: {"text":"好"}\n\nevent: done\ndata: {"text":"好"}\n\n');
    }
    calls.push(url);
    return { ok: true };
  };
  byId('userInput').value = 'test';
  await ctx.sendMessage();
  await ctx.clearMemory();
  assert.equal(bubble.textContent, '好');
  assert.deepEqual(calls, ['default', '好', '/api/memory?conversation_id=default']);
});

test('expired approvals do not show an authorization success', async () => {
  const { ctx } = page('index');
  ctx.fetch = async () => ({ ok: true, json: async () => ({ status: 'not_found' }) });
  await assert.rejects(ctx.jarvisChat.decide({ approval_id: 'expired' }, true), /过期/);
});

test('a late permission result cannot reopen audio after hiding the pet', async () => {
  const { ctx, handlers } = page('pet');
  let grant, requested;
  const waiting = new Promise(resolve => { requested = resolve; });
  let releases = 0;
  ctx.navigator = { mediaDevices: { getUserMedia() {
    requested();
    return new Promise(resolve => { grant = resolve; });
  } } };
  ctx.jarvisLocalSpeech.status = { available: true };
  const starting = ctx.jarvisLocalSpeech.start('wake');
  await waiting;
  ctx.document.hidden = true;
  handlers.visibilitychange();
  grant({ getTracks: () => [{ stop() { releases++; } }] });
  assert.equal(await starting, false);
  assert.equal(releases, 1);
  assert.equal(ctx.jarvisLocalSpeech.stream, null);
  assert.equal(ctx.jarvisLocalSpeech.socket, null);
});

test('immersive cancel clears the pending bubble and targets only the desktop request', () => {
  const { ctx } = page('immersive');
  let path, removed = false;
  const controller = new AbortController();
  ctx.fetch = async url => { path = url; };
  ctx.testBubble = { remove() { removed = true; } };
  ctx.testController = controller;
  vm.runInContext(`
    currentState = STATE.THINKING;
    currentStreamingBubble = testBubble;
    activeChatController = testController;
    activeChatRequestId = 'active';
    cancelAction();
  `, ctx);
  assert.equal(path, '/api/chat/active/cancel?conversation_id=desktop');
  assert.equal(removed, true);
  assert.equal(controller.signal.aborted, true);
  assert.equal(vm.runInContext('currentState', ctx), 'idle');
});

test('stopping during a speech status check never requests a microphone', async () => {
  const { ctx } = page('immersive');
  const client = ctx.jarvisLocalSpeech;
  let finish, requested = false;
  client.isAvailable = () => new Promise(resolve => { finish = resolve; });
  client.ensureMicrophone = async () => { requested = true; };
  const task = client.start('command');
  client.stop(true);
  finish(true);
  assert.equal(await task, false);
  assert.equal(requested, false);
});
