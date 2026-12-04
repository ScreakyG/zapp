import { createRoot } from 'solid-js';
import { describe, expect, it, vi } from 'vitest';
import { createVfg, type VfgBridge, type VfgEvent, type VfgStream } from './vfg';

const stream: VfgStream = {
  url: 'http://127.0.0.1:5000/stream.ts',
  inputFps: 25,
  outputFps: 50,
  width: 1920,
  height: 1080,
};

function fakeBridge() {
  let emit: (event: VfgEvent) => void = () => {};
  const starts: { resolve: (s: VfgStream) => void; reject: (e: Error) => void }[] = [];
  const bridge: VfgBridge = {
    available: vi.fn(async () => true),
    start: vi.fn(
      () =>
        new Promise<VfgStream>((resolve, reject) => {
          starts.push({ resolve, reject });
        }),
    ),
    stop: vi.fn(async () => {}),
    onEvent: (listener) => {
      emit = listener;
      return () => {};
    },
  };
  return { bridge, starts, emit: (e: VfgEvent) => emit(e) };
}

const setup = (bridge?: VfgBridge) => createRoot(() => createVfg(bridge));
const tick = () => new Promise((r) => setTimeout(r));

describe('createVfg', () => {
  it('releases the channel while the engine opens it, then plays the processed stream', async () => {
    const { bridge, starts } = fakeBridge();
    const vfg = setup(bridge);
    const pending = vfg.select(2, 'http://iptv/1');
    expect(vfg.state()).toEqual({ phase: 'starting', mode: 2 });
    expect(vfg.streamFor('http://iptv/1')).toBeUndefined();
    starts[0]!.resolve(stream);
    await pending;
    expect(vfg.mode()).toBe(2);
    expect(vfg.streamFor('http://iptv/1')).toBe(stream.url);
    expect(bridge.start).toHaveBeenCalledWith('http://iptv/1', { multiplier: 2 });
  });

  it('a reset (new channel) wins over a start still in flight', async () => {
    const { bridge, starts } = fakeBridge();
    const vfg = setup(bridge);
    const pending = vfg.select(3, 'http://iptv/1');
    vfg.reset();
    starts[0]!.resolve(stream);
    await pending;
    expect(vfg.state()).toEqual({ phase: 'off' });
    expect(vfg.streamFor('http://iptv/2')).toBe('http://iptv/2');
    expect(bridge.stop).toHaveBeenCalled();
  });

  it('reports a failed start without the IPC prefix', async () => {
    const { bridge, starts } = fakeBridge();
    const vfg = setup(bridge);
    const pending = vfg.select(2, 'http://iptv/1');
    starts[0]!.reject(
      new Error("Error invoking remote method 'vfg:start': Error: Impossible d’ouvrir la chaîne"),
    );
    await pending;
    expect(vfg.state()).toEqual({ phase: 'error', message: 'Impossible d’ouvrir la chaîne' });
    expect(vfg.mode()).toBe(0);
  });

  it('falls back to the channel when the engine exits or its stream fails', async () => {
    const { bridge, starts, emit } = fakeBridge();
    const vfg = setup(bridge);
    const first = vfg.select(2, 'http://iptv/1');
    starts[0]!.resolve(stream);
    await first;
    emit({ type: 'exit', code: 1, message: 'La résolution de la chaîne a changé' });
    expect(vfg.state()).toEqual({ phase: 'error', message: 'La résolution de la chaîne a changé' });
    expect(vfg.streamFor('http://iptv/1')).toBe('http://iptv/1');

    const second = vfg.select(4, 'http://iptv/1');
    starts[1]!.resolve(stream);
    await second;
    vfg.fail('Flux traité illisible');
    expect(vfg.state()).toEqual({ phase: 'error', message: 'Flux traité illisible' });
  });

  it('is unavailable without the Electron bridge', async () => {
    const vfg = setup(undefined);
    await tick();
    expect(vfg.available()).toBe(false);
    await vfg.select(2, 'http://iptv/1');
    expect(vfg.state()).toEqual({ phase: 'off' });
  });
});
