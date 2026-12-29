(function () {
  'use strict';

  const TARGET_SAMPLE_RATE = 16000;

  class JarvisLocalSpeechClient {
    constructor() {
      this.status = null;
      this.statusPromise = null;
      this.stream = null;
      this.context = null;
      this.source = null;
      this.processor = null;
      this.silentGain = null;
      this.socket = null;
      this.mode = null;
      this.handlers = {};
      this.generation = 0;
      this.pendingStartResolve = null;
    }

    async getStatus(force = false) {
      if (force) {
        this.status = null;
        this.statusPromise = null;
      }
      if (this.status) return this.status;
      if (!this.statusPromise) {
        this.statusPromise = fetch('/api/speech/status', {
          cache: 'no-store',
          signal: AbortSignal.timeout(5000),
        }).then(async response => {
          if (!response.ok) throw new Error(`speech status ${response.status}`);
          this.status = await response.json();
          return this.status;
        }).catch(error => {
          this.statusPromise = null;
          return { available: false, fallback: 'web-speech', error: String(error) };
        });
      }
      return this.statusPromise;
    }

    async isAvailable() {
      const status = await this.getStatus();
      return Boolean(status?.available && navigator.mediaDevices?.getUserMedia);
    }

    async ensureMicrophone(generation) {
      if (this.stream?.active && this.context && this.processor) {
        if (this.context.state === 'suspended') await this.context.resume();
        return;
      }

      this.releaseMicrophone();
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
      // A permission prompt can resolve after a mode change or stop(true).
      // Only dispose the late stream, never a newer session's microphone.
      if (generation !== this.generation) {
        stream.getTracks().forEach(track => track.stop());
        return;
      }
      this.stream = stream;
      const AudioContextClass = window.AudioContext || window.webkitAudioContext;
      if (!AudioContextClass) throw new Error('AudioContext is unavailable');
      this.context = new AudioContextClass({ latencyHint: 'interactive' });
      await this.context.resume();
      if (generation !== this.generation) return;
      this.source = this.context.createMediaStreamSource(this.stream);
      this.processor = this.context.createScriptProcessor(4096, 1, 1);
      this.silentGain = this.context.createGain();
      this.silentGain.gain.value = 0;
      this.processor.onaudioprocess = event => this.handleAudio(event);
      this.source.connect(this.processor);
      this.processor.connect(this.silentGain);
      this.silentGain.connect(this.context.destination);
    }

    downsample(input, inputRate) {
      if (inputRate === TARGET_SAMPLE_RATE) return new Float32Array(input);
      if (inputRate < TARGET_SAMPLE_RATE) return new Float32Array(input);
      const ratio = inputRate / TARGET_SAMPLE_RATE;
      const length = Math.max(1, Math.floor(input.length / ratio));
      const output = new Float32Array(length);
      let inputOffset = 0;
      for (let outputOffset = 0; outputOffset < length; outputOffset++) {
        const nextOffset = Math.min(input.length, Math.round((outputOffset + 1) * ratio));
        let total = 0;
        let count = 0;
        while (inputOffset < nextOffset) {
          total += input[inputOffset++];
          count++;
        }
        output[outputOffset] = count ? total / count : 0;
      }
      return output;
    }

    handleAudio(event) {
      const socket = this.socket;
      if (!socket || socket.readyState !== WebSocket.OPEN || !this.context) return;
      const samples = this.downsample(
        event.inputBuffer.getChannelData(0),
        this.context.sampleRate,
      );
      if (socket.bufferedAmount < 512 * 1024) socket.send(samples.buffer);
    }

    async start(mode, handlers = {}) {
      if (mode !== 'wake' && mode !== 'command') return false;
      if (this.pendingStartResolve) this.pendingStartResolve(false);
      const generation = ++this.generation;
      this.closeSocket(false);
      if (!await this.isAvailable() || generation !== this.generation) return false;
      this.mode = mode;
      this.handlers = handlers;
      try {
        await this.ensureMicrophone(generation);
      } catch (error) {
        if (generation !== this.generation) return false;
        this.releaseMicrophone();
        handlers.onError?.(error);
        return false;
      }
      if (generation !== this.generation) return false;

      const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:';
      const url = `${scheme}//${location.host}/api/speech/ws?mode=${encodeURIComponent(mode)}`;
      return new Promise(resolve => {
        let settled = false;
        const finishStart = value => {
          if (settled) return;
          settled = true;
          if (this.pendingStartResolve === finishStart) this.pendingStartResolve = null;
          resolve(value);
        };
        this.pendingStartResolve = finishStart;
        const socket = new WebSocket(url);
        socket.binaryType = 'arraybuffer';
        this.socket = socket;
        const timer = setTimeout(() => {
          if (generation !== this.generation || settled) return;
          this.closeSocket(false);
          handlers.onError?.(new Error('Local speech startup timed out'));
          finishStart(false);
        }, 10000);

        socket.onmessage = event => {
          if (generation !== this.generation) return;
          let message;
          try { message = JSON.parse(event.data); } catch (_) { return; }
          if (message.type === 'ready') {
            clearTimeout(timer);
            finishStart(true);
          } else if (message.type === 'partial') {
            handlers.onPartial?.(message.text || '');
          } else if (message.type === 'final') {
            handlers.onFinal?.(message.text || '');
          } else if (message.type === 'wake') {
            handlers.onWake?.(message.text || '');
          } else if (message.type === 'error') {
            handlers.onError?.(new Error(message.message || 'Local speech error'));
          }
        };
        socket.onerror = () => {
          if (generation !== this.generation) return;
          handlers.onError?.(new Error('Local speech connection failed'));
        };
        socket.onclose = () => {
          clearTimeout(timer);
          if (generation !== this.generation) return;
          if (this.socket === socket) this.socket = null;
          if (!settled) {
            finishStart(false);
          } else {
            handlers.onEnd?.();
          }
        };
      });
    }

    finish() {
      if (this.socket?.readyState === WebSocket.OPEN) {
        this.socket.send(JSON.stringify({ type: 'finish' }));
      }
    }

    stop(releaseMicrophone = false) {
      if (this.pendingStartResolve) this.pendingStartResolve(false);
      this.generation++;
      this.closeSocket(false);
      this.handlers = {};
      this.mode = null;
      if (releaseMicrophone) this.releaseMicrophone();
    }

    closeSocket(notify = false) {
      const socket = this.socket;
      this.socket = null;
      if (!socket) return;
      if (!notify) {
        socket.onclose = null;
        socket.onerror = null;
        socket.onmessage = null;
      }
      try { socket.close(1000); } catch (_) {}
    }

    releaseMicrophone() {
      if (this.processor) {
        this.processor.onaudioprocess = null;
        try { this.processor.disconnect(); } catch (_) {}
      }
      try { this.source?.disconnect(); } catch (_) {}
      try { this.silentGain?.disconnect(); } catch (_) {}
      if (this.stream) this.stream.getTracks().forEach(track => track.stop());
      if (this.context) this.context.close().catch(() => {});
      this.stream = null;
      this.context = null;
      this.source = null;
      this.processor = null;
      this.silentGain = null;
    }

    destroy() {
      this.stop(true);
    }
  }

  window.JarvisLocalSpeechClient = JarvisLocalSpeechClient;
  window.jarvisLocalSpeech = new JarvisLocalSpeechClient();
  window.addEventListener('beforeunload', () => window.jarvisLocalSpeech.destroy());
})();
