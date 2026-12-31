// Shared scheduling and drawing primitives for the two desktop canvases.
(function () {
  'use strict';

  const fps = { high: 60, balanced: 45, low: 30 };
  const pixelRatio = { high: 2, balanced: 1.5, low: 1 };

  function fitCanvas(canvas, width, height, quality) {
    // Keep a single full-screen layer within roughly one 4K frame.
    const cap = Math.sqrt(3840 * 2160 / Math.max(1, width * height));
    const dpr = Math.min(window.devicePixelRatio || 1, pixelRatio[quality], cap);
    canvas.width = Math.max(1, Math.round(width * dpr));
    canvas.height = Math.max(1, Math.round(height * dpr));
    return dpr;
  }

  const sprites = new Map();
  function drawGlow(ctx, hue, x, y, radius, alpha) {
    if (alpha <= 0) return;
    const key = Math.round(hue / 3) * 3;
    let sprite = sprites.get(key);
    if (!sprite) {
      sprite = document.createElement('canvas');
      sprite.width = sprite.height = 64;
      const g = sprite.getContext('2d');
      const grad = g.createRadialGradient(32, 32, 0, 32, 32, 32);
      grad.addColorStop(0, `hsla(${key}, 90%, 80%, 1)`);
      grad.addColorStop(0.3, `hsla(${key}, 80%, 60%, 0.6)`);
      grad.addColorStop(1, `hsla(${key}, 70%, 50%, 0)`);
      g.fillStyle = grad;
      g.fillRect(0, 0, 64, 64);
      sprites.set(key, sprite);
    }
    const previous = ctx.globalAlpha;
    ctx.globalAlpha = previous * Math.min(1, alpha);
    ctx.drawImage(sprite, x - radius, y - radius, 2 * radius, 2 * radius);
    ctx.globalAlpha = previous;
  }

  // The two scenes use the same forces at different scales. Split long frames
  // into 60 Hz steps so low quality does not change the orbit or damping.
  function stepParticles(particles, dt, { state, cx, cy, width, height, spawn, pet = false }) {
    if (dt <= 0) return;
    const margin = pet ? 30 : 50;
    const orbit = pet ? 0.04 : 0.03;
    const push = pet ? -0.01 : -0.015;
    const pull = state === 'waking' ? 0.12 : pet ? 0.03 : 0.05;
    const drag = state === 'waking' ? 0.95 : state === 'listening' ? 0.98 : 0.995;
    const bright = state === 'waking' || state === 'listening' || state === 'speaking';
    for (let remaining = dt; remaining > 0; remaining -= 1) {
      const step = Math.min(remaining, 1);
      const damping = Math.pow(drag, step);
      for (const p of particles) {
        p.life += (pet ? 0.0004 : 0.0003) * step;
        if (p.life >= p.maxLife) {
          Object.assign(p, spawn(bright));
          p.life = 0;
        }
        if (state !== 'idle') {
          const dx = cx - p.x, dy = cy - p.y;
          const dist = Math.hypot(dx, dy) + 0.01;
          if (state === 'thinking') {
            p.vx -= dy / dist * orbit * step;
            p.vy += dx / dist * orbit * step;
          } else {
            const force = state === 'speaking' ? push : pull / dist;
            p.vx += dx / dist * force * step;
            p.vy += dy / dist * force * step;
          }
          p.vx *= damping;
          p.vy *= damping;
        }
        p.x += p.vx * step;
        p.y += p.vy * step;
        if (p.x < -margin) p.x = width + margin;
        if (p.x > width + margin) p.x = -margin;
        if (p.y < -margin) p.y = height + margin;
        if (p.y > height + margin) p.y = -margin;
      }
    }
  }

  function create({ draw, resize, pet = false }) {
    let started = false, pending = null, last = null, next = 0;
    let needsResize = true;
    let samples = 0, cost = 0, frameTime = 0, smoothWindows = 0;
    const engine = {
      mode: 'auto', quality: 'high', animated: true,
      start() {
        started = true;
        refresh();
      },
      configure(settings) {
        const mode = ['low', 'balanced', 'high'].includes(settings.render_quality)
          ? settings.render_quality : 'auto';
        const animated = settings.animations_enabled !== false;
        if (mode !== engine.mode) {
          engine.mode = mode;
          engine.quality = mode === 'auto' ? 'high' : mode;
          needsResize = true;
        }
        engine.animated = animated;
        document.body.classList.toggle('animations-off', !animated);
        resetClock();
      },
      invalidate,
      visibilityChanged: resetClock,
    };

    // Merge state changes into one paint. Static mode has no recurring timer.
    function invalidate() {
      if (started && !document.hidden && pending === null) {
        pending = requestAnimationFrame(frame);
      }
    }

    function resetClock() {
      if (pending !== null) cancelAnimationFrame(pending);
      pending = last = null;
      next = samples = cost = frameTime = smoothWindows = 0;
      invalidate();
    }

    function refresh() {
      needsResize = true;
      resetClock();
    }

    function adapt(elapsed, gap) {
      if (engine.mode !== 'auto') return;
      cost += elapsed;
      // JS timers alone miss rasterization and compositing on other threads.
      frameTime += Math.min(100, gap);
      if (++samples < 30) return;
      const average = cost / samples;
      const period = frameTime / samples;
      samples = cost = frameTime = 0;
      const quality = engine.quality;
      const fast = quality === 'low'
        ? average < (pet ? 3 : 6) && period < 35
        : average < (pet ? 2 : 4.5) && period < 24;
      smoothWindows = fast ? smoothWindows + 1 : 0;
      if (average > (pet ? 12 : 18) || period > 40) engine.quality = 'low';
      else if (quality === 'high' && (average > (pet ? 7 : 11) || period > 25)) engine.quality = 'balanced';
      else if (smoothWindows >= 3 && quality === 'low') engine.quality = 'balanced';
      else if (smoothWindows >= 3 && quality === 'balanced') engine.quality = 'high';
      if (quality !== engine.quality) refresh();
    }

    function frame(now) {
      pending = null;
      if (document.hidden) return;
      if (engine.animated) invalidate();
      // Carry fractional frame deadlines forward (45 fps on a 60 Hz display).
      if (engine.animated && now + 0.5 < next) return;
      const interval = 1000 / fps[engine.quality];
      const gap = last === null || !engine.animated ? 0 : Math.max(0, now - last);
      const dt = Math.min(100, gap) * 0.06;
      next = last === null || now - next >= interval ? now + interval : next + interval;
      last = now;
      // Resize just before drawing. Changing the backing store clears it.
      if (needsResize) {
        document.body.dataset.quality = engine.quality;
        resize();
        needsResize = false;
      }
      const start = performance.now();
      draw(dt);
      if (gap > 0) adapt(performance.now() - start, gap);
    }

    window.addEventListener('resize', refresh);
    return engine;
  }

  window.JarvisRender = { create, fitCanvas, drawGlow, stepParticles };
})();
