// Shared by the pet, immersive and browser views.
window.jarvisChat = (() => {
  async function* events(response) {
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    let complete = false;
    try {
      while (true) {
        const { value, done } = await reader.read();
        buffer += decoder.decode(value, { stream: !done });
        const blocks = buffer.split(/\r?\n\r?\n/);
        buffer = blocks.pop();
        for (const block of blocks) {
          const lines = block.split(/\r?\n/);
          const name = lines.find(line => line.startsWith('event:'))?.slice(6).trim();
          const data = lines.filter(line => line.startsWith('data:'))
            .map(line => line.slice(5).trimStart()).join('\n');
          if (!name || !data) continue;
          const payload = JSON.parse(data);
          if (['done', 'error', 'cancelled'].includes(name)) complete = true;
          yield [name, payload];
        }
        if (done) break;
      }
      if (!complete) throw new Error('连接在回复完成前中断');
    } finally {
      if (!complete) await reader.cancel().catch(() => {});
      reader.releaseLock();
    }
  }

  async function decide(approval, approved) {
    const resp = await fetch('/api/approvals/' + encodeURIComponent(approval.approval_id), {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ approved: Boolean(approved) }),
    });
    if (!resp.ok) throw new Error('HTTP ' + resp.status);
    const result = await resp.json();
    if (result.status !== (approved ? 'approved' : 'denied')) {
      throw new Error('请求已过期或已处理');
    }
  }

  function isTypingShortcut(event) {
    return !event.defaultPrevented && !event.isComposing && event.keyCode !== 229 &&
      event.key.length === 1 && !event.ctrlKey && !event.altKey && !event.metaKey &&
      !event.target?.isContentEditable &&
      !event.target?.closest?.('input, textarea, select, button, [role="dialog"], [role="alertdialog"]');
  }

  function isExpandCommand(text) {
    const command = text.replace(/[\s，。！？,.!?]/g, '');
    return /^(?:(?:贾维斯|jarvis))?(?:请|帮我|请帮我)?(?:(?:打开|展开|放大|切换到?|进入)(?:贾维斯|jarvis)?(?:主界面|完整界面|沉浸(?:式)?(?:模式|界面)|全屏(?:模式|界面)?|控制台)|展开|全屏|放大)(?:吧)?$/i.test(command);
  }

  // All three views share the same boundary between a preview and a command.
  function captureCommand({ isCurrent, preview, submit, review }) {
    let partial = '';
    let settled = false;
    const active = () => !settled && isCurrent() && !document.hidden;

    function onPartial(text) {
      if (!active() || !text.trim()) return;
      partial = text.trim();
      preview(partial);
    }

    function incomplete(error = 'no-speech') {
      if (!active()) return;
      settled = true;
      review(partial, error);
    }

    function onFinal(text) {
      if (!active()) return;
      const command = text.trim();
      if (!command) return incomplete();
      settled = true;
      submit(command);
    }

    async function startLocal() {
      // Startup failures can still fall back to the browser. Once ready, a
      // closed connection must never dispatch the last partial transcript.
      let ready = false;
      ready = await window.jarvisLocalSpeech.start('command', {
        onPartial, onFinal,
        onError() { if (ready) incomplete('local-engine'); },
        onEnd() { if (ready) incomplete(); },
      });
      return ready;
    }

    function attachBrowser(rec) {
      rec.lang = 'zh-CN';
      rec.interimResults = true;
      rec.continuous = false;
      rec.maxAlternatives = 1;
      rec.onresult = event => {
        const parts = Array.from(event.results);
        const text = parts.map(part => part[0]?.transcript || '').join('');
        if (parts.length && parts.every(part => part.isFinal && part[0]?.transcript?.trim())) {
          onFinal(text);
        } else {
          onPartial(text);
        }
      };
      rec.onspeechend = () => {
        if (!active()) return;
        try { rec.stop(); } catch { incomplete(); }
      };
      rec.onnomatch = () => incomplete('no-speech');
      rec.onerror = event => incomplete(event.error);
      rec.onend = () => incomplete();
    }

    return { startLocal, attachBrowser, timeout: () => incomplete() };
  }

  // Start the first clause promptly. Keep subsequent chunks sentence-sized.
  function drainSpeech(queue, enqueue, flush) {
    while (queue.buffer) {
      const first = !queue.hasSegment;
      const limit = first ? 40 : 110;
      const part = queue.buffer.slice(0, limit);
      const boundary = part.match(/[。！？!?；;\n]|[.](?=\s|$)/);
      let end = boundary ? boundary.index + 1 : 0;
      if (first) {
        const comma = part.slice(8).search(/[，、]|,(?=\s)/);
        if (comma >= 0 && (!end || comma + 9 < end)) end = comma + 9;
      }
      if (!end && queue.buffer.length >= limit) {
        const cut = Math.max(part.lastIndexOf(' '), part.lastIndexOf('，'));
        end = cut >= limit / 2 ? cut + 1 : limit;
        if (/[\uD800-\uDBFF]/.test(part[end - 1])) end--;
      }
      if (!end && !flush) break;
      if (!end) end = queue.buffer.length;
      const segment = queue.buffer.slice(0, end);
      queue.buffer = queue.buffer.slice(end);
      if (segment.trim()) {
        queue.hasSegment = true;
        enqueue(queue, segment);
      }
    }
  }

  const toolLabels = {
    open_app: '打开应用', search_web: '打开搜索页', web_lookup: '联网查询', get_system_info: '读取电脑状态',
    get_usage: '查询用量和余额',
    take_screenshot: '识别屏幕文字', read_clipboard: '读取剪贴板', write_clipboard: '写入剪贴板',
    set_timer: '设置提醒', set_reminder: '设置提醒', cancel_reminder: '取消提醒',
  };
  const toolStatus = state => '正在' + (toolLabels[state.slice(5)] || '执行 ' + state.slice(5)) + '…';

  const statusLabels = {
    planning: '正在执行本地任务', aggregating: '正在汇总结果', thinking: '正在思考', generating: '正在组织回答',
    knowledge: '正在查阅资料', agenda: '正在查看日程', review: '正在整理总结', usage: '正在查询用量',
    screen: '正在识别屏幕',
  };
  const statusText = state => state?.startsWith('tool:') ? toolStatus(state) : statusLabels[state] || '正在处理';

  // Sources come from a web search. Only ordinary web addresses become links.
  function showSources(container, sources) {
    const links = (sources || []).filter(item => /^https?:\/\//i.test(item?.url || ''));
    if (!links.length) return;
    const box = document.createElement('div');
    box.className = 'reply-sources';
    box.textContent = '来源';
    for (const item of links) {
      const link = document.createElement('a');
      link.href = item.url;
      link.title = item.url;
      link.textContent = item.title || item.url;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      box.appendChild(link);
    }
    container.appendChild(box);
  }

  function requestId() {
    return window.crypto?.randomUUID?.() || 'chat-' + Date.now() + '-' + Math.random().toString(16).slice(2);
  }

  return { events, decide, isTypingShortcut, isExpandCommand, captureCommand, drainSpeech,
    toolStatus, statusText, showSources, requestId };
})();
