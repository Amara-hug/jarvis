// Single-use image workspace. No persistence, automatic upload to a model, or TTS.
window.jarvisVision = (() => {
  let active = null;

  async function request(path, body, signal) {
    const response = await fetch('/api/vision/' + path, {
      method: 'POST', headers: {'X-Jarvis-Vision': '1'}, body, signal, cache: 'no-store',
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.message || '无法处理这张图片。');
    return data;
  }

  async function capture(panel, signal) {
    if (!navigator.mediaDevices?.getDisplayMedia) {
      throw new Error('当前窗口不支持屏幕选择。可用 Win+Shift+S 截图，再按 Ctrl+V 粘贴。');
    }
    let stream;
    try {
      panel.classList.add('capturing');
      stream = await navigator.mediaDevices.getDisplayMedia({video: true, audio: false});
      if (signal.aborted) return;
      const video = document.createElement('video');
      video.muted = true;
      video.srcObject = stream;
      await Promise.race([video.play(), new Promise((_, reject) => setTimeout(reject, 6000))]);
      if (signal.aborted) return;
      const scale = Math.min(1, 1920 / Math.max(video.videoWidth, video.videoHeight));
      const canvas = document.createElement('canvas');
      canvas.width = Math.round(video.videoWidth * scale);
      canvas.height = Math.round(video.videoHeight * scale);
      canvas.getContext('2d').drawImage(video, 0, 0, canvas.width, canvas.height);
      return await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', 0.95));
    } catch {
      throw new Error('没有获取屏幕。可重新选择窗口，或直接粘贴截图。');
    } finally {
      stream?.getTracks().forEach(track => track.stop());
      panel.classList.remove('capturing');
    }
  }

  function open() {
    if (active) return;
    const panel = document.createElement('dialog');
    active = panel;
    panel.id = 'visionPanel';
    panel.setAttribute('aria-labelledby', 'visionTitle');
    panel.innerHTML = `
      <header><div><h2 id="visionTitle">视觉助手</h2><p>先在本机识别，确认后再发送。关闭即清除本次内容。</p></div>
        <button class="vision-close" aria-label="关闭视觉助手">×</button></header>
      <div class="vision-columns">
        <div>
          <div class="vision-preview">
            <img alt="本次图片预览" hidden>
            <div class="vision-empty"><svg viewBox="0 0 48 48" width="48" height="48" fill="none" stroke="currentColor" stroke-width="2">
              <rect x="5" y="8" width="38" height="32" rx="5"/><circle cx="17" cy="19" r="4"/>
              <path d="m6 35 12-9 8 6 8-10 9 10"/></svg>
              <strong>拖入图片或按 Ctrl+V 粘贴</strong>
              <p>PNG、JPEG、WebP · 最大 8 MiB</p></div>
          </div>
          <div class="vision-row"><input type="file" accept="image/png,image/jpeg,image/webp" hidden>
            <button id="visionPick">选择图片</button><button id="visionScreen">截取屏幕</button>
            <small id="visionSize"></small></div>
        </div>
        <div class="vision-text">
          <div class="vision-row"><label for="visionOCR">识别文字</label>
            <button id="visionCopy" disabled>复制文字</button></div>
          <textarea id="visionOCR" maxlength="4000" disabled spellcheck="false" placeholder="识别后可在这里校对或删去敏感文字。"></textarea>
        </div>
      </div>
      <p id="visionStatus" role="status"></p>
      <label for="visionQuestion">想了解什么？</label>
      <input type="text" id="visionQuestion" maxlength="512" autocomplete="off" placeholder="例如，这个报错是什么意思？接下来应该点哪里？">
      <div class="vision-row" id="visionActions">
        <button id="askText" disabled>只发文字提问</button><button id="askImage" disabled>发送整图提问</button>
        <small id="visionProvider"></small></div>
      <div id="visionConfirm" hidden><p></p>
        <div class="vision-row"><button id="visionSend">确认发送</button><button id="visionBack">返回编辑</button></div></div>
      <div id="visionAnswer" role="status" hidden></div>`;
    document.body.appendChild(panel);
    const find = css => panel.querySelector(css);
    const controller = new AbortController();
    const signal = controller.signal;
    const pick = find('#visionPick'), screen = find('#visionScreen'), file = find('[type=file]');
    const preview = find('img'), ocr = find('#visionOCR'), question = find('#visionQuestion');
    const status = find('#visionStatus'), answer = find('#visionAnswer'), copy = find('#visionCopy');
    const text = find('#askText'), image = find('#askImage'), confirmBox = find('#visionConfirm');
    let result = null, busy = false, mode = '';

    function controls() {
      const locked = busy || Boolean(mode);
      pick.disabled = screen.disabled = question.disabled = locked;
      ocr.disabled = locked || !result;
      copy.disabled = locked || !ocr.value.trim();
      text.disabled = locked || !result?.text_enabled || !ocr.value.trim() || !question.value.trim();
      image.disabled = locked || !result?.vision_host || !question.value.trim();
      confirmBox.hidden = !mode;
      find('#visionActions').hidden = Boolean(mode);
    }

    async function load(source) {
      if (busy || mode) return;
      busy = true;
      controls();
      status.textContent = '正在准备图片…';
      try {
        const blob = source || await capture(panel, signal);
        if (signal.aborted) return;
        if (!blob || !blob.size || blob.size > 8388608) throw new Error('请选择不超过 8 MiB 的非空图片。');
        status.textContent = '正在本机识别文字…';
        const data = await request('inspect', blob, signal);
        if (signal.aborted) return;
        result = data;
        preview.src = 'data:image/jpeg;base64,' + data.preview;
        preview.hidden = false;
        find('.vision-empty').hidden = true;
        find('#visionSize').textContent = data.width + ' × ' + data.height;
        ocr.value = data.text;
        answer.hidden = true;
        answer.textContent = '';
        status.textContent = data.warning || '本机识别完成。请核对文字，尤其是数字和按钮名称。';
        find('#visionProvider').textContent = [
          data.text_enabled ? '文字 · DeepSeek' : '文字问答未配置',
          data.vision_host ? '整图 · ' + data.vision_host : '整图模型未配置',
        ].join('  /  ');
      } catch (error) {
        status.textContent = error.message + (result ? ' 当前仍显示上一张图片。' : '');
      } finally {
        busy = false;
        controls();
      }
    }

    function confirmSend(choice) {
      mode = choice;
      find('#visionConfirm p').textContent = choice === 'text'
        ? '将问题和上方编辑后的文字发送给 DeepSeek（api.deepseek.com）。不会发送图片。'
        : '将问题和完整预览图发送给 ' + result.vision_host + '。修改识别文字不会遮盖图片内容。';
      controls();
      find('#visionBack').focus();
    }

    find('#visionSend').onclick = async () => {
      if (!mode || busy) return;
      const body = {question: question.value.trim(), confirmed: true};
      if (mode === 'text') body.text = ocr.value.trim();
      else {
        body.image = result.preview;
        body.host = result.vision_host;
      }
      mode = '';
      busy = true;
      controls();
      status.textContent = '已发送，正在等待回答…';
      answer.hidden = true;
      try {
        const data = await request('ask', JSON.stringify(body), signal);
        if (signal.aborted) return;
        answer.textContent = data.answer;
        answer.hidden = false;
        status.textContent = '本次回答仅显示在这里。';
        answer.scrollIntoView({block: 'nearest'});
      } catch (error) {
        status.textContent = error.message;
      } finally {
        busy = false;
        controls();
      }
    };
    find('#visionBack').onclick = () => { mode = ''; controls(); question.focus(); };
    text.onclick = () => confirmSend('text');
    image.onclick = () => confirmSend('image');
    question.oninput = ocr.oninput = controls;
    pick.onclick = () => file.click();
    file.onchange = () => { if (file.files[0]) load(file.files[0]); file.value = ''; };
    screen.onclick = () => load(null);
    copy.onclick = async () => {
      try {
        await navigator.clipboard.writeText(ocr.value);
        status.textContent = '文字已复制。';
      } catch {
        ocr.select();
        status.textContent = '请按 Ctrl+C 复制选中文字。';
      }
    };
    panel.ondragover = event => event.preventDefault();
    panel.ondrop = event => {
      event.preventDefault();
      if (event.dataTransfer.files[0]) load(event.dataTransfer.files[0]);
    };
    panel.onpaste = event => {
      const blob = event.clipboardData.files[0];
      if (blob) { event.preventDefault(); load(blob); }
    };
    panel.onkeydown = event => event.stopPropagation();
    find('.vision-close').onclick = () => panel.close();
    panel.onclose = () => {
      controller.abort();
      result = null;
      preview.removeAttribute('src');
      panel.remove();
      active = null;
    };
    panel.showModal();
    controls();
    pick.focus();
  }
  return {open, isOpen: () => Boolean(active)};
})();
