// Exposes the encrypted secret store to the UI (window.zappSecrets, see ui/src/app/settings.ts).
const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('zappSecrets', {
  get: (name) => ipcRenderer.invoke('secrets:get', String(name)),
  set: (name, value) =>
    ipcRenderer.invoke(
      'secrets:set',
      String(name),
      value === undefined ? undefined : String(value),
    ),
});

// Experimental frame generation engine (apps/desktop/vfg.cjs), see ui/src/player/vfg.ts.
contextBridge.exposeInMainWorld('zappVfg', {
  available: () => ipcRenderer.invoke('vfg:available'),
  start: (url, options) =>
    ipcRenderer.invoke('vfg:start', String(url), { multiplier: Number(options?.multiplier) }),
  stop: () => ipcRenderer.invoke('vfg:stop'),
  onEvent: (listener) => {
    const handler = (_event, data) => listener(data);
    ipcRenderer.on('vfg:event', handler);
    return () => ipcRenderer.removeListener('vfg:event', handler);
  },
});
