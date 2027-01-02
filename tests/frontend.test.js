// Offline UI tests. No browser, real timers, audio devices or network.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function element(canvas = {}) {
  const classes = new Set();
  return {
    children: [], value: '', dataset: {}, style: { setProperty(name, value) { this[name] = value; } },
    classList: {
      add: key => classes.add(key), remove: key => classes.delete(key),
      contains: key => classes.has(key),
      toggle(key, enabled) { if (enabled) classes.add(key); else classes.delete(key); },
    },
    get firstElementChild() { return this.children[0]; },
    appendChild(node) { this.children.push(node); node.parentNode = this; },
    append(...nodes) { nodes.forEach(node => this.appendChild(node)); },
    replaceChildren(...nodes) { this.children = []; this.append(...nodes); },
    setAttribute(name, value) { this[name] = value; },
    remove() { this.parentNode.children.splice(this.parentNode.children.indexOf(this), 1); },
    focus() {}, blur() {}, getContext() { return canvas; },
    addEventListener(type, fn) { this['on' + type] = fn; },
  };
}

function page(name, canvas = {}) {
  const nodes = new Map();
  const handlers = {};
  const byId = id => {
    if (!nodes.has(id)) nodes.set(id, element(canvas));
    return nodes.get(id);
  };
  let scheduled = 0;
  const ctx = vm.createContext({
    console, TextDecoder, AbortController, AbortSignal, DOMException, performance,
    document: {
      body: element(), readyState: 'loading', createElement: () => element(canvas), getElementById: byId,
      addEventListener(type, fn) { handlers[type] = fn; },
      querySelector() { return null; },
    },
    addEventListener(type, fn) { handlers[type] = fn; },
    setInterval() {}, clearInterval() {}, clearTimeout() {},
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

// Drive actual page scripts with fake animation frames and a counting canvas.
function animationPage(name) {
  const calls = {};
  const canvas = new Proxy({ globalAlpha: 1 }, {
    get(target, key) {
      if (key in target) return target[key];
      return (...args) => {
        assert.ok(!args.some(arg => typeof arg === 'number' && !Number.isFinite(arg)), key);
        calls[key] = (calls[key] || 0) + 1;
        if (key === 'createRadialGradient' || key === 'createLinearGradient') {
          return { addColorStop() {} };
        }
      };
    },
  });
  const { ctx, handlers } = page(name, canvas);
  const queue = new Map();
  let id = 0;
  Object.assign(ctx, {
    innerWidth: name === 'pet' ? 280 : 1280,
    innerHeight: name === 'pet' ? 220 : 720,
    devicePixelRatio: 3,
    requestAnimationFrame(fn) { queue.set(++id, fn); return id; },
    cancelAnimationFrame(key) { queue.delete(key); },
  });
  const run = code => vm.runInContext(code, ctx, { timeout: 1000 });
  function tick(now) {
    assert.equal(queue.size, 1);
    const [key, fn] = queue.entries().next().value;
    queue.delete(key);
    fn(now);
  }
  return { ctx, handlers, queue, tick, run, calls };
}

for (const name of ['pet', 'immersive']) {
  const angle = name === 'pet' ? 'petAngle' : 'coreAngle';
  test(name + ' freezes particles and paints state changes only once with animation off', () => {
    const { ctx, run, queue, tick, handlers } = animationPage(name);
    run('renderer.start()');
    tick(0);
    tick(17);
    run('renderer.configure({animations_enabled:false})');
    tick(34);
    assert.equal(queue.size, 0);
    assert.ok(ctx.document.body.classList.contains('animations-off'));
    const snapshot = 'JSON.stringify([t, ' + angle + ', particles, ' +
      (name === 'pet' ? 'petMotes' : 'energyMotes') + '])';
    const frozen = run(snapshot);
    run('setState(STATE.LISTENING); setState(STATE.SPEAKING)');
    tick(5000);
    assert.equal(queue.size, 0);
    assert.equal(run(snapshot), frozen);
    if (name === 'immersive') {
      assert.equal(run('waveformInterval'), null);
      assert.equal(run('coreSmooth.hue'), 194);
    }
    handlers.resize();
    tick(5100);
    assert.equal(queue.size, 0);
    run('renderer.configure({animations_enabled:true})');
    tick(9999);
    tick(10016);
    assert.ok(run('t') > 2 && run('t') < 2.1);
  });

  test(name + ' resumes without a time jump and integrates rotation across state changes', () => {
    const { ctx, run, queue, tick } = animationPage(name);
    run('renderer.start(); t = 99999');
    tick(0);
    tick(17);
    const before = run(angle);
    run('setState(STATE.THINKING)');
    tick(34);
    assert.ok(run('t') > 100000);
    assert.ok(run(angle) > before && run(angle) - before < 0.025);
    ctx.document.hidden = true;
    run('renderer.visibilityChanged()');
    assert.equal(queue.size, 0);
    const paused = run('t');
    ctx.document.hidden = false;
    run('renderer.visibilityChanged()');
    tick(3600000);
    assert.equal(run('t'), paused);
  });

  test(name + ' reuses glows, honors DPI limits and reduces work on low quality', () => {
    const { ctx, run, tick, calls } = animationPage(name);
    run('renderer.configure({render_quality:"high"}); renderer.start()');
    tick(0);
    const gradients = calls.createRadialGradient;
    const sprites = calls.drawImage;
    const strokes = calls.stroke;
    assert.equal(run('canvas.width'), 2 * ctx.innerWidth);
    tick(17);
    assert.ok(calls.createRadialGradient - gradients < 15);
    run('renderer.configure({render_quality:"low"})');
    const before = { ...calls };
    tick(34);
    assert.equal(run('canvas.width'), ctx.innerWidth);
    assert.ok(calls.drawImage - before.drawImage < sprites);
    if (name === 'immersive') {
      assert.ok(calls.stroke - before.stroke < strokes);
      assert.equal(run('hexLayer'), null);
    }
  });
}

test('animation clock maintains 60/45/30 fps pacing on a 60 Hz display', () => {
  for (const [quality, fps] of [['high', 60], ['balanced', 45], ['low', 30]]) {
    const { ctx, tick } = animationPage('pet');
    let elapsed = 0, paints = 0;
    const engine = ctx.JarvisRender.create({
      resize() {}, draw(dt) { elapsed += dt; paints++; },
    });
    engine.configure({ render_quality: quality });
    engine.start();
    for (let i = 0; i <= 60; i++) tick(i * 1000 / 60);
    assert.equal(paints, fps + 1);
    assert.ok(Math.abs(elapsed - 60) < 0.001);
  }
});

test('auto quality reacts to slow presentation, manual quality stays fixed', () => {
  const { ctx, tick } = animationPage('immersive');
  const engine = ctx.JarvisRender.create({ resize() {}, draw() {} });
  engine.start();
  for (let i = 0; i <= 30; i++) tick(50 * i);
  assert.equal(engine.quality, 'low');
  tick(1550);
  assert.equal(ctx.document.body.dataset.quality, 'low');
  for (let i = 1; i <= 90; i++) tick(1550 + i * 1000 / 30);
  assert.equal(engine.quality, 'balanced');
  engine.configure({ render_quality: 'high' });
  for (let i = 0; i <= 30; i++) tick(5000 + 50 * i);
  assert.equal(engine.quality, 'high');
});

test('particles follow the same path at 30 and 60 fps', () => {
  const { ctx } = animationPage('pet');
  const start = { x: 100, y: 120, vx: 0.16, vy: -0.2, life: 0, maxLife: 1 };
  for (const state of ['idle', 'listening', 'thinking', 'speaking', 'waking']) {
    const opts = { state, cx: 140, cy: 110, width: 280, height: 220, pet: true };
    const fast = [{ ...start }], slow = [{ ...start }];
    for (let i = 0; i < 60; i++) ctx.JarvisRender.stepParticles(fast, 1, opts);
    for (let i = 0; i < 30; i++) ctx.JarvisRender.stepParticles(slow, 2, opts);
    assert.deepEqual(fast, slow);
  }
});

test('large displays cap canvas allocation even at high quality', () => {
  const { ctx } = animationPage('immersive');
  const canvas = {};
  ctx.JarvisRender.fitCanvas(canvas, 3840, 2160, 'high');
  assert.equal(canvas.width * canvas.height, 3840 * 2160);
});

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
  ctx.ask = async () => true;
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

// Feed recognizer events directly. Never request hardware or execute tools.
function result(transcript, isFinal) {
  return { 0: { transcript }, isFinal };
}

async function commandPage(name, browser = false) {
  const { ctx, byId, handlers } = page(name);
  const pet = name === 'pet';
  const sent = [], timers = new Map();
  let local, rec;
  ctx.console = { ...console, warn() {} };
  ctx.processUserInput = text => sent.push(text);
  ctx.expandToImmersive = () => sent.push('expand');
  ctx.setState = state => {
    ctx.nextState = state;
    vm.runInContext('currentState = nextState', ctx);
  };
  ctx.setTimeout = (fn, delay) => {
    if (delay === 80) fn();
    else timers.set(delay, fn);
    return delay;
  };
  ctx.clearTimeout = id => timers.delete(id);
  ctx.jarvisLocalSpeech.start = async (_, callbacks) => {
    local = callbacks;
    return !browser;
  };
  ctx.ensurePetMicrophoneAccess = ctx.ensureMicrophoneAccess = async () => true;
  ctx.SpeechRecognition = class {
    start() { rec = this; }
    stop() {}
    abort() {}
  };
  if (pet) {
    vm.runInContext('currentState = STATE.LISTENING', ctx);
    await ctx.startCommandListening();
  } else {
    await ctx.startListening();
  }
  return { ctx, handlers, sent, local, rec, timers,
    input: byId(pet ? 'petTextInput' : 'textInput'),
    bar: byId(pet ? 'petInputBar' : 'textBar') };
}

for (const name of ['pet', 'immersive']) {
  for (const event of ['onError', 'onEnd', 'onFinal', 'timeout']) {
    test(name + ' keeps unfinished commands editable on ' + event, async () => {
      const { local, sent, input, bar, ctx, timers } = await commandPage(name);
      local.onPartial('打开浏览器');
      if (event === 'timeout') timers.get(12000)();
      else local[event]('');
      local.onFinal('展开完整界面'); // stale callback
      assert.deepEqual(sent, []);
      assert.ok(bar.classList.contains('visible'));
      assert.equal(input.value, '打开浏览器');
      input.value = '打开计算器';
      if (name === 'pet') ctx.sendPetText();
      else ctx.sendText();
      assert.deepEqual(sent, ['打开计算器']);
    });
  }

  test(name + ' accepts a final once and ignores hidden callbacks', async () => {
    const normal = await commandPage(name);
    normal.local.onPartial('打开');
    normal.local.onFinal('打开计算器');
    normal.local.onEnd();
    assert.deepEqual(normal.sent, ['打开计算器']);
    const hidden = await commandPage(name);
    hidden.local.onPartial('打开浏览器');
    hidden.ctx.document.hidden = true;
    hidden.handlers.visibilitychange();
    hidden.local.onFinal('打开浏览器');
    assert.deepEqual(hidden.sent, []);
    assert.equal(hidden.input.value, '');
  });

  test(name + ' browser fallback never promotes mixed or interrupted results', async () => {
    const { rec, sent, input, handlers } = await commandPage(name, true);
    rec.onresult({ results: [result('打开', true), result('浏览器', false)] });
    rec.onerror({ error: 'network' });
    rec.onend();
    assert.deepEqual(sent, []);
    assert.equal(input.value, '打开浏览器');
    handlers.keydown({ key: 'Escape' });
    assert.equal(input.value, '');
    assert.deepEqual(sent, []);
  });

  test(name + ' preserves a typed draft on interruption', async () => {
    const { local, input, sent } = await commandPage(name);
    input.value = '已有文字';
    local.onPartial('展开完整界面');
    local.onEnd();
    assert.equal(input.value, '已有文字');
    assert.deepEqual(sent, []);
  });

  test(name + ' accepts a fully final fallback utterance', async () => {
    const { rec, sent } = await commandPage(name, true);
    rec.onresult({ results: [result('打开', true), result('计算器', true)] });
    rec.onend();
    assert.deepEqual(sent, ['打开计算器']);
  });
}

test('web keeps an interrupted transcript as a draft and ignores a late final', () => {
  const { ctx, input, recognizers, callbacks } = webVoice();
  ctx.toggleMic();
  const rec = recognizers[0];
  rec.onresult({ results: [result('打开', true), result('浏览器', false)] });
  rec.onend();
  rec.onresult({ results: [result('打开浏览器', true)] });
  assert.equal(input.value, '打开浏览器');
  assert.equal(callbacks.length, 0);
  input.onkeydown({ key: 'Escape' });
  assert.equal(input.value, '');
});

test('web does not restart after a late playback callback or an old recognizer result', async () => {
  const { ctx, recognizers, continuous, callbacks, tick, input } = webVoice();
  continuous.checked = true;
  ctx.toggleMic();
  const old = recognizers[0];
  old.onresult({ results: [result('你好', true)] });
  await new Promise(resolve => setImmediate(resolve));
  ctx.toggleVoice();
  ctx.toggleVoice();
  callbacks.pop()();
  tick();
  assert.equal(recognizers.length, 1);
  ctx.toggleMic();
  old.onresult({ results: [result('打开应用', true)] });
  assert.equal(input.value, '');
  assert.ok(!recognizers[1].aborted);
});

test('web forget action targets the selected ID even for identical keys', async () => {
  const { ctx, byId } = page('index');
  const profiles = ['habit', 'goal'].map((category, i) => ({
    id: 'row-' + i, category, key: '时间', confidence: 0.5, value: '早上',
  }));
  const deleted = [];
  ctx.fetch = async (url, opts) => {
    if (opts?.method === 'DELETE') deleted.push(url);
    return { ok: true, json: async () => ({ profiles }) };
  };
  await ctx.refreshProfile();
  const row = byId('profileList').children[1];
  await row.children.find(node => node.className === 'del').onclick({ stopPropagation() {} });
  assert.deepEqual(deleted, ['/api/profile/by-id/row-1']);
});

test('immersive release of the microphone cancels delayed interruption listening', () => {
  for (const action of ['mute', 'hide']) {
    const { ctx, handlers } = page('immersive');
    let resume, starts = 0;
    ctx.setTimeout = (fn, ms) => { if (ms === 240) resume = fn; };
    ctx.startListening = () => { starts++; };
    vm.runInContext('currentState = STATE.SPEAKING; interruptAssistantSpeech()', ctx);
    if (action === 'mute') {
      ctx.toggleVoice();
      ctx.toggleVoice();
    } else {
      ctx.document.hidden = true;
      handlers.visibilitychange();
      ctx.document.hidden = false;
    }
    resume();
    assert.equal(starts, 0);
  }
});

function webVoice() {
  const { ctx, byId, handlers } = page('index');
  const recognizers = [], callbacks = [], timers = [];
  ctx.removeEmptyState = ctx.refreshProfile = () => {};
  ctx.addMessage = () => ({ querySelector: element });
  ctx.speakText = (_, onEnd) => callbacks.push(onEnd);
  ctx.speechSynthesis = { cancel() {} };
  ctx.ask = async () => true;
  ctx.fetch = async url => url === '/api/chat'
    ? stream('event: done\ndata: {"text":"收到"}\n\n') : { ok: true };
  ctx.setTimeout = fn => timers.push(fn);
  ctx.SpeechRecognition = class {
    start() { recognizers.push(this); }
    abort() { this.aborted = true; }
    stop() {}
  };
  const continuous = byId('continuousVoice');
  const input = byId('userInput');
  async function ask() {
    ctx.toggleMic();
    recognizers.at(-1).onresult({ results: [result('你好', true)] });
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(callbacks.length, 1);
    callbacks.pop()?.();
  }
  // Exercise even callbacks that were already dispatched at cancellation.
  function tick() { timers.splice(0).forEach(fn => fn()); }
  return { ctx, input, handlers, recognizers, continuous, ask, tick, callbacks };
}

test('web typing never requests a microphone even with continuation enabled', async () => {
  const { input, ctx, callbacks, continuous, tick, recognizers } = webVoice();
  continuous.checked = true;
  input.value = '文字';
  await ctx.sendMessage();
  callbacks.pop()?.();
  tick();
  assert.equal(recognizers.length, 0);
});

test('web requires opt-in to continue and stops listening when hidden', async () => {
  const { ctx, ask, continuous, handlers, tick, recognizers } = webVoice();
  await ask();
  tick();
  assert.equal(recognizers.length, 1);
  continuous.checked = true;
  await ask();
  tick();
  assert.equal(recognizers.length, 3);
  ctx.document.hidden = true;
  handlers.visibilitychange();
  assert.ok(recognizers.at(-1).aborted);
  ctx.toggleMic();
  assert.equal(recognizers.length, 3);
});

for (const reason of ['mute', 'hide', 'clear', 'typing', 'disable', 'blur']) {
  test('web cancels pending voice continuation on ' + reason, async () => {
    const { ctx, input, handlers, ask, continuous, tick, recognizers } = webVoice();
    continuous.checked = true;
    await ask();
    if (reason === 'mute') ctx.toggleVoice();
    if (reason === 'hide') {
      ctx.document.hidden = true;
      handlers.visibilitychange();
      ctx.document.hidden = false;
    }
    if (reason === 'clear') await ctx.clearMemory();
    if (reason === 'typing') input.value = '草稿';
    if (reason === 'disable') continuous.checked = false;
    if (reason === 'blur') handlers.blur();
    tick();
    assert.equal(recognizers.length, 1);
  });
}

for (const name of ['index', 'pet', 'immersive']) {
  test(name + ' shows knowledge results without passing documents to speech', async () => {
    const { ctx, byId } = page(name);
    const spoken = [];
    const bubble = Object.assign(element(), {childNodes: [], querySelector() { return null; }});
    ctx.document.createTextNode = text => ({textContent: text});
    ctx.createChatBubble = () => bubble;
    ctx.setState = ctx.startTypewriter = ctx.finishTypewriter = ctx.refreshProfile =
      ctx.removeEmptyState = ctx.cancelActiveChat = ctx.dismissToolApproval = () => {};
    ctx.updateTypewriter = ctx.showPetText = text => { bubble.textContent = text; };
    ctx.createChatRequestId = () => 'kb';
    ctx.addMessage = () => ({querySelector: () => bubble});
    ctx.speakText = text => spoken.push(text);
    ctx.createStreamingSpeech = () => ({push: ctx.speakText, finish() {}});
    ctx.fetch = async () => stream(
      'event: meta\ndata: {"text_only":true}\n\nevent: text\ndata: {"text":"内部"}\n\n' +
      'event: done\ndata: {"text":"内部文件"}\n\n');
    if (name === 'index') {
      byId('userInput').value = '/kb 文件';
      await ctx.sendMessage();
    } else {
      await ctx.processUserInput('/kb 文件');
    }
    assert.equal(bubble.textContent, '内部文件');
    assert.deepEqual(spoken, []);
  });
}

test('agenda shortcuts preserve the draft and send only the chosen command', async () => {
  const { ctx, input, callbacks } = webVoice();
  const queries = [];
  ctx.fetch = async (_, options) => {
    queries.push(JSON.parse(options.body).message);
    return stream('event: meta\ndata: {"text_only":true}\n\nevent: done\ndata: {"text":"日程"}\n\n');
  };
  input.value = '尚未发送的内容';
  await ctx.sendQuick('/agenda');
  await ctx.sendQuick('/brief');
  assert.deepEqual(queries, ['/agenda', '/brief']);
  assert.equal(input.value, '尚未发送的内容');
  assert.deepEqual(callbacks, []);
});

test('proactive notices only poll while visible and idle, never using speech', async () => {
  const {ctx} = page('index');
  const calls = [], displayed = [];
  ctx.speakText = () => assert.fail('private reminder must not be spoken');
  ctx.fetch = async (path, opts) => {
    calls.push([path, opts.method]);
    return {ok:true, json:async () => ({notices:[{message:'每日总结'}]})};
  };
  ctx.document.hidden = true;
  await ctx.jarvisProactive.poll(() => true, text => displayed.push(text));
  ctx.document.hidden = false;
  await ctx.jarvisProactive.poll(() => false, text => displayed.push(text));
  await ctx.jarvisProactive.poll(() => true, text => displayed.push(text));
  assert.deepEqual(calls, [['/api/proactive/check', 'POST']]);
  assert.deepEqual(displayed, ['每日总结']);
});

test('vision preview waits for confirmation and keeps text and image requests separate', async () => {
  const {ctx} = page('index');
  const dialog = element(), nodes = new Map(), posts = [];
  dialog.querySelector = selector => {
    if (!nodes.has(selector)) nodes.set(selector, element());
    return nodes.get(selector);
  };
  dialog.setAttribute = dialog.showModal = () => {};
  ctx.document.createElement = () => dialog;
  const find = dialog.querySelector;
  find('img').removeAttribute = () => {};
  find('#visionAnswer').scrollIntoView = () => {};
  ctx.fetch = async (url, options) => {
    assert.equal(options.headers['X-Jarvis-Vision'], '1');
    if (url.endsWith('/inspect')) {
      return {ok: true, json: async () => ({preview:'pixels', text:'sensitive', text_enabled:true,
        width:110, height:90, vision_host:'model.example'})};
    }
    posts.push(JSON.parse(options.body));
    return {ok:true, json: async () => ({answer:'answer'})};
  };
  ctx.jarvisVision.open();
  dialog.ondrop({preventDefault() {}, dataTransfer:{files:[{size:10}]}});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(find('#visionOCR').value, 'sensitive');
  find('#visionOCR').value = 'edited';
  find('#visionQuestion').value = '问题';
  find('#visionQuestion').oninput();
  find('#askText').onclick();
  find('#visionBack').onclick();
  assert.deepEqual(posts, []);
  find('#askText').onclick();
  await find('#visionSend').onclick();
  assert.deepEqual(posts[0], {question:'问题',confirmed:true,text:'edited'});
  find('#askImage').onclick();
  assert.match(find('#visionConfirm p').textContent, /model.example/);
  await find('#visionSend').onclick();
  assert.deepEqual(posts[1], {question:'问题',confirmed:true,image:'pixels',host:'model.example'});
  dialog.onclose();
  assert.equal(ctx.jarvisVision.isOpen(), false);
});

test('mobile worker handles only public files and never replays API requests', async () => {
  const handlers = {};
  let shell, removed = [], fetches = [];
  const origin = 'https://192.168.0.2:8801';
  const ctx = vm.createContext({
    URL,
    self: {
      location: { origin },
      clients: { claim() {} },
      addEventListener(name, fn) { handlers[name] = fn; },
    },
    caches: {
      async open() {
        return {
          async addAll(files) { shell = Array.from(files); },
          async match(req) { return new URL(req.url).pathname === '/' ? 'offline' : null; },
        };
      },
      async keys() { return ['other-app', 'jarvis-mobile-old']; },
      async delete(name) { removed.push(name); },
    },
    async fetch(req) { fetches.push(req.url); },
  });
  vm.runInContext(fs.readFileSync('jarvis/mobile_web/sw.js', 'utf8'), ctx);
  let finished;
  for (const stage of ['install', 'activate']) {
    handlers[stage]({ waitUntil(job) { finished = job; } });
    await finished;
  }
  assert.deepEqual(shell.sort(), ['/', '/chat-client.js', '/icon-192.png', '/icon-512.png',
    '/manifest.webmanifest', '/mobile.css', '/mobile.js']);
  assert.deepEqual(removed, ['jarvis-mobile-old']);
  function intercept(path, method = 'GET') {
    let result;
    handlers.fetch({
      request: { method, url: new URL(path, origin).href },
      respondWith(job) { result = job; },
    });
    return result;
  }
  assert.equal(await intercept('/'), 'offline');
  for (const path of ['/api/session', '/api/query', '/?text=private', 'https://example.org/']) {
    assert.equal(intercept(path), undefined);
  }
  assert.equal(intercept('/', 'POST'), undefined);
  assert.equal(intercept('/api/query', 'POST'), undefined);
  assert.deepEqual(fetches, []);
});

test('plan editor submits only the edited steps, keeps chat draft and stays silent', async () => {
  const {ctx, input, callbacks} = webVoice();
  let opened = false;
  const dialog = ctx.document.getElementById('planDialog');
  dialog.showModal = () => { opened = true; };
  dialog.close = () => { opened = false; };
  const editor = ctx.document.getElementById('planSteps');
  const requests = [];
  const bubble = element();
  ctx.addMessage = () => ({querySelector: () => bubble});
  ctx.fetch = async (_, options) => {
    requests.push(JSON.parse(options.body).message);
    return stream('event: meta\ndata: {"text_only":true}\n\nevent: status\ndata: {"state":"planning"}\n\n' +
      'event: status\ndata: {"state":"aggregating"}\n\nevent: done\ndata: {"text":"汇总完成"}\n\n');
  };
  input.value = '聊天草稿';
  ctx.openPlan();
  assert.equal(opened, true);
  editor.value = '  ';
  await ctx.runPlan();
  assert.equal(requests.length, 0);
  editor.value = '昨日总结\n明天的简报';
  await ctx.runPlan();
  assert.equal(opened, false);
  assert.deepEqual(requests, ['/plan 昨日总结\n明天的简报']);
  assert.equal(input.value, '聊天草稿');
  assert.equal(bubble.textContent, '汇总完成');
  assert.deepEqual(callbacks, []);
});

// Answers reminder requests like the server and records what was asked.
function reminderServer(ctx, answers = {}) {
  const calls = [];
  ctx.fetch = async (path, options = {}) => {
    const method = options.method || 'GET';
    calls.push([method, path, options.body ? JSON.parse(options.body) : null]);
    const answer = answers[method + ' ' + path] ?? {};
    return { ok: !answer.message, json: async () => answer };
  };
  return calls;
}

const settle = () => new Promise(resolve => setImmediate(resolve));

// Stands in for the dialog that a panel builds from its markup.
function fakeDialog(ctx) {
  const nodes = new Map();
  const dialog = Object.assign(element(), {
    showModal() { this.shown = true; }, close() { this.shown = false; },
    querySelector(selector) {
      if (!nodes.has(selector)) nodes.set(selector, element());
      return nodes.get(selector);
    },
  });
  const create = ctx.document.createElement;
  ctx.document.createElement = tag => tag === 'dialog' ? dialog : create(tag);
  return dialog;
}

test('hidden windows leave reminders to the desktop app, a background tab offers to help', async () => {
  for (const name of ['pet', 'immersive', 'index']) {
    const { ctx } = page(name);
    const calls = reminderServer(ctx);
    ctx.document.hidden = true;
    await vm.runInContext('checkReminders()', ctx);
    assert.deepEqual(calls, name === 'index' ? [['POST', '/api/reminders/check', { visible: false }]] : []);
    ctx.document.hidden = false;
    await vm.runInContext('checkReminders()', ctx);
    assert.deepEqual(calls.at(-1), ['POST', '/api/reminders/check', { visible: true }]);
  }
});

test('a due reminder stays on every view until it is answered', async () => {
  for (const [name, stack] of [['pet', 'petNotifStack'], ['immersive', 'notifStack'], ['index', 'noticeStack']]) {
    const { ctx, byId } = page(name);
    const calls = reminderServer(ctx, {
      'POST /api/reminders/check': { reminders: [{ id: 'r1', message: '开会', text: '提醒：开会' }] },
    });
    ctx.speakText = ctx.playChime = ctx.updateNotifBadge = () => {};
    await vm.runInContext('checkReminders()', ctx);
    const find = node => node.className === 'reminder-notice' ? node : node.children.map(find).find(Boolean);
    const [text, later, done] = find(byId(stack)).children;
    assert.equal(text.textContent, '提醒：开会', name);
    assert.deepEqual([later.textContent, done.textContent], ['10 分钟后', '知道了']);
    await later.onclick();
    assert.deepEqual(calls.at(-1), ['POST', '/api/reminders', { message: '开会', delay_minutes: 10 }], name);
  }
});

test('passing messages never push out a reminder that waits for an answer', () => {
  for (const [name, show, stack] of [['pet', 'showPetNotification', 'petNotifStack'], ['immersive', 'showNotification', 'notifStack']]) {
    const { ctx, byId } = page(name);
    const reminder = element();
    ctx[show](reminder);
    for (let i = 0; i < 8; i++) ctx[show]('状态 ' + i);
    const items = byId(stack).children;
    assert.equal(items[0].children[0], reminder, name);
    assert.equal(items.at(-1).textContent, '状态 7', name);
    assert.ok(items.length <= 5, name);
  }
});

test('a reminder that could not be postponed remains visible and can be retried', async () => {
  const { ctx } = page('index');
  reminderServer(ctx, { 'POST /api/reminders': { message: '数据库忙。' } });
  let closed = 0;
  const [text, later, done] = ctx.jarvisReminders.notice({ message: '喝水', text: '提醒：喝水' }, () => closed++).children;
  await later.onclick();
  assert.equal(closed, 0);
  assert.equal(later.disabled, false);
  assert.match(text.textContent, /没有推迟成功/);
  const calls = reminderServer(ctx);
  done.onclick();
  assert.deepEqual([closed, calls], [1, []]);
});

test('immersive view speaks a reminder only when nothing else is going on', async () => {
  for (const [state, expected] of [['IDLE', ['提醒：开会']], ['LISTENING', []]]) {
    const { ctx } = page('immersive');
    const spoken = [];
    ctx.speakText = text => spoken.push(text);
    ctx.setState = () => {};
    reminderServer(ctx, { 'POST /api/reminders/check': { reminders: [{ id: 'r1', message: '开会', text: '提醒：开会' }] } });
    vm.runInContext('currentState = STATE.' + state, ctx);
    await vm.runInContext('checkReminders()', ctx);
    assert.deepEqual(spoken, expected);
  }
});

test('reminder panel adds an item and asks twice before cancelling one', async () => {
  const { ctx } = page('index');
  const saved = { id: 'a/b', message: '周会', when: '明天 09:00', repeat: 'weekly', repeat_label: '每周四' };
  const calls = reminderServer(ctx, {
    'GET /api/reminders': { reminders: [saved], recent: [{ message: '<b>吃药</b>', when: '今天 08:00' }] },
    'POST /api/reminders': { when: '2月14日 周日 09:00', note: '。春节放假期间不提醒' },
  });
  const dialog = fakeDialog(ctx);
  const find = selector => dialog.querySelector(selector);

  ctx.jarvisReminders.open();
  await settle();
  assert.ok(dialog.shown);
  assert.match(find('#reminderAt').value, /^\d{4}-\d\d-\d\dT\d\d:\d\d$/);
  const [copy, cancel] = find('#reminderList').children[0].children;
  assert.deepEqual(copy.children.map(node => node.textContent), ['周会', '明天 09:00 · 每周四']);
  assert.equal(find('#reminderRecent').children[0].children[0].children[0].textContent, '<b>吃药</b>');

  Object.assign(find('#reminderMessage'), { value: '交报告' });
  Object.assign(find('#reminderAt'), { value: '2030-01-02T09:00' });
  Object.assign(find('#reminderRepeat'), { value: 'monthly' });
  find('form').onsubmit({ preventDefault() {} });
  await settle();
  assert.deepEqual(calls[1], ['POST', '/api/reminders', { message: '交报告', at: '2030-01-02T09:00', repeat: 'monthly' }]);
  assert.equal(find('#reminderStatus').textContent, '已添加，2月14日 周日 09:00 提醒。春节放假期间不提醒');
  assert.equal(find('#reminderMessage').value, '');

  cancel.onclick();
  await settle();
  assert.equal(cancel.textContent, '停止重复');
  assert.ok(calls.every(([method]) => method !== 'DELETE'));
  cancel.onclick();
  await settle();
  assert.deepEqual(calls.at(-2), ['DELETE', '/api/reminders/a%2Fb', null]);
});

test('usage panel asks only when it is opened and shows a failure instead of old numbers', async () => {
  const { ctx } = page('immersive');
  const item = (name, cost, requests, share) => ({ name, cost, requests, share });
  const answers = { 'GET /api/usage': {
    balance: '', balance_note: '<b>查不到余额</b>', today: item('今天', '0.50 元', 3, 1), month: item('本月', '2.00 元', 9, 1),
    days: [item('今天', '0.50 元', 3, 1), item('昨天', '0.00 元', 0, 0)], parts: [], note: '费用是估算',
  } };
  const calls = reminderServer(ctx, answers);
  const dialog = fakeDialog(ctx);
  const find = selector => dialog.querySelector(selector);
  assert.deepEqual(calls, []);

  ctx.jarvisUsage.open();
  assert.ok(dialog.shown);
  assert.equal(find('#usageStatus').textContent, '正在查询…');
  await settle();
  assert.deepEqual(calls, [['GET', '/api/usage', null]]);
  assert.deepEqual(find('#usageTotals').children.map(box => box.children.map(node => node.textContent)),
    [['DeepSeek 余额', '—', '<b>查不到余额</b>', '账单和充值'], ['今天', '0.50 元', '3 次请求'], ['本月', '2.00 元', '9 次请求']]);
  const [today, yesterday] = find('#usageDays').children.map(row => row.children);
  assert.deepEqual(today.map(cell => cell.textContent), ['今天', '', '0.50 元', '3 次']);
  assert.equal(today[1].children[0].style.width, '100%');
  assert.deepEqual(yesterday[1].children, []);
  assert.equal(find('#usageMonth').hidden, true);
  assert.equal(find('#usageStatus').textContent, '');

  ctx.fetch = async () => ({ ok: false, status: 500 });
  await ctx.jarvisUsage.open();
  assert.match(find('#usageStatus').textContent, /无法读取用量/);
  assert.equal(find('#usageNumbers').hidden, true);
});

test('web stop button ends the reply on both sides and keeps what was already written', async () => {
  const { ctx, input, callbacks } = webVoice();
  const bubble = element(), button = ctx.document.getElementById('sendBtn');
  const cancelled = [];
  let sent;
  ctx.addMessage = () => ({ querySelector: () => bubble });
  ctx.fetch = async (path, options) => {
    if (path !== '/api/chat') {
      cancelled.push([options.method, path]);
      return { ok: true };
    }
    sent = JSON.parse(options.body);
    const encoder = new TextEncoder();
    return { ok: true, body: new ReadableStream({
      start(controller) {
        controller.enqueue(encoder.encode('event: text\ndata: {"text":"第一段"}\n\n'));
        options.signal.addEventListener('abort', () => controller.error(options.signal.reason));
      },
    }) };
  };
  input.value = '讲个故事';
  const reply = ctx.sendMessage();
  await settle();
  assert.equal(button.textContent, '停止');
  assert.equal(bubble.textContent, '第一段');
  ctx.stopReply();
  await reply;
  assert.ok(sent.request_id);
  assert.deepEqual(cancelled, [['POST', '/api/chat/' + sent.request_id + '/cancel?conversation_id=default']]);
  assert.equal(bubble.textContent, '第一段（已停止）');
  assert.equal(button.textContent, '发送');
  assert.deepEqual(callbacks, []);
  ctx.stopReply();
  assert.equal(cancelled.length, 1);
});

test('web shows the previous conversation unless the user already started a new one', async () => {
  for (const [started, expected] of [[false, [['user', '你好'], ['jarvis', '在的']]], [true, []]]) {
    const { ctx } = page('index');
    const shown = [];
    ctx.document.getElementById('messages').querySelector = () => started ? null : element();
    ctx.addMessage = (role, text) => shown.push([role, text]);
    ctx.removeEmptyState = () => {};
    ctx.fetch = async () => ({ ok: true, json: async () => ({
      turns: [{ role: 'user', content: '你好' }, { role: 'assistant', content: '在的' }],
    }) });
    await ctx.restoreHistory();
    assert.deepEqual(shown, expected);
  }
});

test('web lookup shows its progress and links only to ordinary web addresses', async () => {
  const { ctx, input } = webVoice();
  const bubble = element(), progress = [];
  Object.defineProperty(bubble, 'textContent', {
    get() { return this.text; }, set(text) { this.text = text; progress.push(text); },
  });
  ctx.addMessage = () => ({ querySelector: () => bubble });
  ctx.fetch = async () => stream(
    'event: status\ndata: {"state":"tool:web_lookup"}\n\nevent: status\ndata: {"state":"tool:new_tool"}\n\n' +
    'event: text\ndata: {"text":"晴"}\n\n' +
    'event: sources\ndata: {"sources":[{"title":"天气网","url":"https://weather.example/today"},' +
    '{"title":"点我","url":"javascript:alert(1)"},{"title":"文件","url":"file:///C:/a.txt"},{"url":"http://b.example"}]}\n\n' +
    'event: done\ndata: {"text":"晴"}\n\n');
  input.value = '今天天气';
  await ctx.sendMessage();
  assert.deepEqual(progress, ['正在联网查询…', '正在执行 new_tool…', '晴', '晴']);
  assert.deepEqual(bubble.children[0].children.map(link => [link.href, link.textContent, link.rel]), [
    ['https://weather.example/today', '天气网', 'noopener noreferrer'],
    ['http://b.example', 'http://b.example', 'noopener noreferrer'],
  ]);
});

test('immersive status panel shows measured values and admits what it does not know', async () => {
  const { ctx, byId } = page('immersive');
  const read = () => ['metricCpu', 'metricMemory', 'metricModel', 'metricVoice'].map(id =>
    byId(id).textContent + (byId(id).classList.contains('warn') ? ' !' : ''));
  const answer = data => { ctx.fetch = async () => ({ ok: true, json: async () => data }); };
  answer({ cpu: 12, memory: 93, model: 'deepseek-v4-pro', voice: 'local' });
  await ctx.updateSystemStatus();
  assert.deepEqual(read(), ['12%', '93% !', 'deepseek-v4-pro', '本地']);
  assert.equal(byId('meterMemory').style['--value'], '93%');
  answer({ model: '', voice: 'none' });
  await ctx.updateSystemStatus();
  assert.deepEqual(read(), ['--', '--', '未配置密钥 !', '不可用 !']);
  ctx.fetch = async () => { throw new Error('offline'); };
  await ctx.updateSystemStatus();
  assert.deepEqual(read(), ['--', '--', '--', '--']);
  assert.equal(byId('meterMemory').style['--value'], '0%');
});

test('pet chimes on the full hour in the daytime only, and never when muted or busy', () => {
  const { ctx } = page('pet');
  const allowed = (hour, minute, setup = '') =>
    vm.runInContext(`voiceEnabled = true; currentState = STATE.IDLE; ${setup}; chimeAllowed(new Date(2030, 0, 2, ${hour}, ${minute}))`, ctx);
  assert.deepEqual([7, 8, 21, 22, 0].map(hour => allowed(hour, 0)), [false, true, true, false, false]);
  assert.equal(allowed(10, 7), false);
  assert.equal(allowed(10, 0, 'voiceEnabled = false'), false);
  assert.equal(allowed(10, 0, 'currentState = STATE.LISTENING'), false);
});

test('pages contain every element that their scripts look up and every file they load', () => {
  for (const name of ['index', 'immersive', 'pet']) {
    const html = fs.readFileSync('jarvis/web/' + name + '.html', 'utf8');
    for (const [, id] of html.matchAll(/getElementById\(["']([\w-]+)["']\)/g)) {
      assert.ok(html.includes(`id="${id}"`), name + ' is missing #' + id);
    }
    for (const [, id] of html.matchAll(/href="#([\w-]+)"/g)) assert.ok(html.includes(`id="${id}"`), id);
    for (const [, file] of html.matchAll(/"\/static\/([\w.-]+)"/g)) {
      assert.ok(fs.existsSync('jarvis/web/' + file), name + ' loads a missing file ' + file);
    }
    const ids = html.replace(/<script[\s\S]*?<\/script>/g, '').match(/ id="[\w-]+"/g);
    assert.equal(ids.length, new Set(ids).size, name + ' uses an id twice');
  }
});

test('web asks inside the page and only the confirming button agrees', async () => {
  for (const [press, expected] of [['允许一次', true], ['拒绝', false], ['', false]]) {
    const { ctx } = page('index');
    const dialog = fakeDialog(ctx);
    dialog.close = () => dialog.onclose();
    ctx.document.body.appendChild = node => { node.parentNode = { children: [node] }; };
    const answer = ctx.ask('需要你的确认', '读取剪贴板', '允许一次', '拒绝');
    assert.ok(dialog.shown);
    const [heading, detail, footer] = dialog.children;
    assert.deepEqual([heading.textContent, detail.textContent], ['需要你的确认', '读取剪贴板']);
    // The button that receives the focus must be the harmless one.
    assert.deepEqual(footer.children.map(node => node.textContent), ['拒绝', '允许一次']);
    const button = footer.children.find(node => node.textContent === press);
    if (button) button.onclick();
    else dialog.onclose(); // Escape closes a dialog without pressing anything.
    assert.equal(await answer, expected);
  }
});

test('web passes the answer to a tool request on to the server', async () => {
  for (const allowed of [true, false]) {
    const { ctx, input } = webVoice();
    const decisions = [];
    ctx.ask = async (title, detail) => { decisions.push(detail); return allowed; };
    ctx.fetch = async (url, options) => {
      if (url !== '/api/chat') {
        decisions.push([url, JSON.parse(options.body).approved]);
        return { ok: true, json: async () => ({ status: allowed ? 'approved' : 'denied' }) };
      }
      return stream('event: approval\ndata: {"approval_id":"a1","detail":"读取剪贴板"}\n\n' +
        'event: done\ndata: {"text":"好"}\n\n');
    };
    input.value = '看看剪贴板';
    await ctx.sendMessage();
    assert.deepEqual(decisions, ['读取剪贴板', ['/api/approvals/a1', allowed]]);
  }
});

test('immersive lists the next reminders without collecting them', async () => {
  const { ctx, byId } = page('immersive');
  const read = () => byId('upcomingList').children.map(row =>
    row.children.length ? row.children.map(node => node.textContent) : row.textContent);
  const item = (message, repeat_label = '') => ({ message, when: '明天 09:00', repeat_label });
  const calls = reminderServer(ctx, {
    'GET /api/reminders': { reminders: [item('<b>周会</b>', '每周四'), item('二'), item('三'), item('四'), item('五')] },
  });
  await ctx.updateUpcoming();
  assert.deepEqual(read(), [['<b>周会</b>', '明天 09:00，每周四'], ['二', '明天 09:00'], ['三', '明天 09:00'], ['四', '明天 09:00']]);
  assert.deepEqual(calls.map(call => call.slice(0, 2)), [['GET', '/api/reminders']]);
  reminderServer(ctx);
  await ctx.updateUpcoming();
  assert.deepEqual(read(), ['没有待提醒的事项。']);
  ctx.fetch = async () => { throw new Error('offline'); };
  await ctx.updateUpcoming();
  assert.deepEqual(read(), ['暂时无法读取提醒。']);
});

test('every view says when the connection is lost and when it is back', async () => {
  for (const [name, check, label] of [['index', 'checkServer', 'serverState'],
    ['immersive', 'checkServerHealth', 'serverState'], ['pet', 'checkServerHealth', 'petStateLabel']]) {
    const { ctx, byId } = page(name);
    ctx.fetch = async () => { throw new Error('offline'); };
    await ctx[check]();
    assert.equal(byId(label).textContent, '连接已中断', name);
    assert.ok(ctx.document.body.classList.contains('offline'), name);
    ctx.fetch = async () => ({ ok: true });
    await ctx[check]();
    assert.notEqual(byId(label).textContent, '连接已中断', name);
    assert.ok(!ctx.document.body.classList.contains('offline'), name);
  }
});
