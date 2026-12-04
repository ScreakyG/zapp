// Experimental video frame generation (PC only): runs vfg/engine.py, which re-serves a channel
// with NVIDIA Video Frame Generation on 127.0.0.1, and exposes it to the UI (window.zappVfg).
// One engine at a time: starting another, or stop(), ends the previous one.
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const { clearTimeout } = require('node:timers');

/** Where vfg/setup.cmd installs the engine's Python (PyTorch, nvidia-vfx, PyAV). */
function pythonPath() {
  if (process.env.ZAPP_VFG_PYTHON) return process.env.ZAPP_VFG_PYTHON;
  const local = process.env.LOCALAPPDATA;
  return local ? path.join(local, 'Zapp', 'vfg-venv', 'Scripts', 'python.exe') : '';
}

function enginePath() {
  // Packaged: unpacked next to the asar (Python cannot read inside it).
  const packaged = path
    .join(__dirname, 'vfg', 'engine.py')
    .replace('app.asar', 'app.asar.unpacked');
  return packaged;
}

const MULTIPLIERS = [2, 3, 4];
/** Opening the channel and loading the model; the first start also warms PyTorch up. */
const START_TIMEOUT = 90_000;

/**
 * @param {{ userAgent: string, isOwn: (url: string) => boolean, ipcMain: Electron.IpcMain }} deps
 */
function handleVfg({ userAgent, isOwn, ipcMain }) {
  /** @type {import('node:child_process').ChildProcess | undefined} */
  let engine;
  /** @type {Electron.WebContents | undefined} */
  let target;
  let generation = 0;

  const send = (event) => {
    if (target && !target.isDestroyed()) target.send('vfg:event', event);
  };

  const stop = () => {
    generation++;
    if (engine && engine.exitCode === null) engine.kill();
    engine = undefined;
  };

  const available = () => fs.existsSync(pythonPath()) && fs.existsSync(enginePath());

  const start = (sender, url, multiplier) =>
    new Promise((resolve, reject) => {
      stop();
      const mine = generation;
      target = sender;
      const child = spawn(pythonPath(), ['-u', enginePath()], {
        stdio: ['pipe', 'pipe', 'pipe'],
        windowsHide: true,
      });
      engine = child;
      let settled = false;
      const settle = (fn, value) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        fn(value);
      };
      const timer = setTimeout(() => {
        settle(reject, new Error('Le moteur ne répond pas'));
        if (mine === generation) stop();
      }, START_TIMEOUT);

      let lastError = '';
      let buffered = '';
      child.stdout.setEncoding('utf8');
      child.stdout.on('data', (chunk) => {
        buffered += chunk;
        let line;
        while ((line = buffered.indexOf('\n')) >= 0) {
          const text = buffered.slice(0, line).trim();
          buffered = buffered.slice(line + 1);
          if (!text.startsWith('{')) continue;
          let event;
          try {
            event = JSON.parse(text);
          } catch {
            continue;
          }
          if (mine !== generation) return;
          if (event.type === 'ready') {
            settle(resolve, {
              url: `http://127.0.0.1:${Number(event.port)}${String(event.path)}`,
              inputFps: event.inputFps,
              outputFps: event.outputFps,
              width: event.width,
              height: event.height,
            });
          } else if (event.type === 'error') {
            lastError = String(event.message);
            settle(reject, new Error(lastError));
          }
          // The stream path is the engine's only access control: it stays out of the events.
          const shared = { ...event };
          delete shared.path;
          send(shared);
        }
      });
      // Python tracebacks: kept for the log, never sent to the page (they may hold the URL).
      child.stderr.setEncoding('utf8');
      child.stderr.on('data', (chunk) => process.stderr.write(`[vfg] ${chunk}`));
      child.on('error', (error) => settle(reject, error));
      child.on('exit', (code) => {
        settle(reject, new Error(lastError || `Le moteur s'est arrêté (code ${code})`));
        if (mine === generation) {
          engine = undefined;
          send({ type: 'exit', code, message: lastError || undefined });
        }
      });
      // The child may die before reading its input: an EPIPE must not crash the app.
      child.stdin.on('error', () => {});
      // The stream URL holds the credentials: stdin, not the command line other processes see.
      child.stdin.end(JSON.stringify({ url, multiplier, userAgent }));
    });

  ipcMain.handle('vfg:available', (event) => fromOwn(event) && available());
  ipcMain.handle('vfg:start', async (event, url, options) => {
    if (!fromOwn(event) || typeof url !== 'string' || !/^https?:\/\//.test(url)) {
      throw new Error('Flux non pris en charge');
    }
    const multiplier = Number(options?.multiplier);
    if (!MULTIPLIERS.includes(multiplier)) throw new Error('Multiplicateur non pris en charge');
    if (!available()) throw new Error('Moteur VFG non installé (apps/desktop/vfg/setup.cmd)');
    return start(event.sender, url, multiplier);
  });
  ipcMain.handle('vfg:stop', (event) => {
    if (fromOwn(event)) stop();
  });

  function fromOwn(event) {
    return isOwn(event.senderFrame?.url ?? '');
  }

  return { stop };
}

module.exports = { handleVfg };
