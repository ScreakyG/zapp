import { createSignal, getOwner, onCleanup } from 'solid-js';

/** What the engine reports once it serves the channel (apps/desktop/vfg.cjs). */
export interface VfgStream {
  url: string;
  inputFps: number;
  outputFps: number;
  width: number;
  height: number;
}

export interface VfgEvent {
  type: string;
  [key: string]: unknown;
}

/** The experimental frame generation engine, exposed by the Electron preload (PC only). */
export interface VfgBridge {
  available(): Promise<boolean>;
  start(url: string, options: { multiplier: number }): Promise<VfgStream>;
  stop(): Promise<void>;
  onEvent(listener: (event: VfgEvent) => void): () => void;
}

declare global {
  interface Window {
    zappVfg?: VfgBridge;
  }
}

/** Off, or how many frames the engine shows for each frame of the channel. */
export type VfgMode = 0 | 2 | 3 | 4;
export const VFG_MODES: VfgMode[] = [0, 2, 3, 4];

export type VfgState =
  | { phase: 'off' }
  | { phase: 'starting'; mode: VfgMode }
  | { phase: 'on'; mode: VfgMode; stream: VfgStream }
  | { phase: 'error'; message: string };

/**
 * Frame generation for the channel on screen, only when the user asks for it: the channel
 * plays directly until the engine serves the processed stream, and any change of channel turns
 * it off (zapping stays as fast as without it).
 */
export function createVfg(bridge: VfgBridge | undefined = globalThis.window?.zappVfg) {
  const [state, setState] = createSignal<VfgState>({ phase: 'off' });
  const [available, setAvailable] = createSignal(false);
  /** Bumped by every change so a slow start never applies to another channel or mode. */
  let generation = 0;

  if (bridge) {
    void bridge.available().then(setAvailable, () => setAvailable(false));
    const off = bridge.onEvent((event) => {
      if (event.type === 'exit' && state().phase === 'on') {
        generation++;
        const message = typeof event.message === 'string' ? event.message : undefined;
        setState({ phase: 'error', message: message ?? 'Le moteur s’est arrêté' });
      }
    });
    if (getOwner()) onCleanup(off);
  }

  const mode = (): VfgMode => {
    const s = state();
    return s.phase === 'starting' || s.phase === 'on' ? s.mode : 0;
  };

  /** Turns frame generation off (no-op when it is). */
  const reset = () => {
    generation++;
    if (state().phase !== 'off') {
      setState({ phase: 'off' });
      void bridge?.stop().catch(() => {});
    }
  };

  const select = async (next: VfgMode, source: string) => {
    if (next === 0 || !bridge || !source) {
      reset();
      return;
    }
    if (next === mode()) return;
    const mine = ++generation;
    setState({ phase: 'starting', mode: next });
    try {
      const stream = await bridge.start(source, { multiplier: next });
      if (mine === generation) setState({ phase: 'on', mode: next, stream });
    } catch (error) {
      if (mine !== generation) return;
      setState({ phase: 'error', message: errorMessage(error) });
    }
  };

  /** The processed stream failed to play: back to the channel itself. */
  const fail = (message: string) => {
    if (state().phase !== 'on') return;
    generation++;
    setState({ phase: 'error', message });
    void bridge?.stop().catch(() => {});
  };

  /**
   * What the player should play for this channel: nothing while the engine starts, as most
   * IPTV accounts allow a single connection and the engine is opening the channel itself.
   */
  const streamFor = (source: string) => {
    const s = state();
    if (s.phase === 'on') return s.stream.url;
    return s.phase === 'starting' ? undefined : source;
  };

  return { state, available, mode, select, reset, fail, streamFor };
}

export type Vfg = ReturnType<typeof createVfg>;

/** "Fluidité ×2", or "Désactivée". */
export function modeLabel(mode: VfgMode): string {
  return mode === 0 ? 'Désactivée' : `Fluidité ×${mode}`;
}

function errorMessage(error: unknown): string {
  const text = error instanceof Error ? error.message : String(error);
  // Electron prefixes IPC errors: "Error invoking remote method 'vfg:start': Error: …".
  return text.replace(/^Error invoking remote method '[^']+': (?:Error: )?/, '');
}
