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

  return { events, decide, isTypingShortcut, isExpandCommand, drainSpeech };
})();
