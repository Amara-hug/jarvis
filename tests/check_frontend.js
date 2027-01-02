const fs = require('fs');

for (const file of ['jarvis/web/immersive.html', 'jarvis/web/pet.html', 'jarvis/web/index.html', 'jarvis/mobile_web/index.html']) {
  const html = fs.readFileSync(file, 'utf8');
  const scripts = [...html.matchAll(/<script[^>]*>([\s\S]*?)<\/script>/gi)];
  if (!scripts.length) throw new Error(`${file}: no script block found`);
  for (const match of scripts) new Function(match[1]);
  process.stdout.write(`${file}: JavaScript syntax ok\n`);
}

for (const file of ['jarvis/web/speech-client.js', 'jarvis/web/chat-client.js', 'jarvis/web/proactive.js', 'jarvis/web/reminders.js', 'jarvis/web/usage.js', 'jarvis/web/vision.js', 'jarvis/web/render-engine.js',
  'jarvis/mobile_web/mobile.js', 'jarvis/mobile_web/sw.js']) {
  new Function(fs.readFileSync(file, 'utf8'));
  process.stdout.write(`${file}: JavaScript syntax ok\n`);
}
