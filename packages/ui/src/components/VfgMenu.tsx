import { For, Show } from 'solid-js';
import { VFG_MODES, modeLabel, type VfgMode, type VfgState } from '../player/vfg';
import './VfgMenu.css';

export interface VfgMenuProps {
  state: VfgState;
  /** Mode playing or starting (0: off). */
  mode: VfgMode;
  /** Focused entry, an index into VFG_MODES. */
  focus: number;
  onPick?: (mode: VfgMode) => void;
}

/** The player's frame generation menu (experimental, PC only): off, ×2, ×3, ×4. */
export function VfgMenu(props: VfgMenuProps) {
  return (
    <div class="vfg" onClick={(e) => e.stopPropagation()}>
      <div class="vfg-title label">Fluidité · NVIDIA VFG</div>
      <div class="vfg-hint caption">Images intermédiaires générées par la carte graphique</div>
      <For each={VFG_MODES}>
        {(mode, i) => (
          <div
            class="vfg-item body"
            classList={{ focused: props.focus === i(), current: props.mode === mode }}
            onClick={() => props.onPick?.(mode)}
          >
            <span>{modeLabel(mode)}</span>
            <Show when={props.mode === mode}>
              <span class="vfg-check">✓</span>
            </Show>
          </div>
        )}
      </For>
      <div class="vfg-status caption">{statusText(props.state)}</div>
    </div>
  );
}

function statusText(state: VfgState): string {
  switch (state.phase) {
    case 'off':
      return 'Image d’origine';
    case 'starting':
      return 'Activation… (chargement du modèle)';
    case 'on': {
      const s = state.stream;
      return `${fps(s.inputFps)} → ${fps(s.outputFps)} i/s · ${s.width}×${s.height}`;
    }
    case 'error':
      return state.message;
  }
}

const fps = (n: number) => (Number.isInteger(n) ? String(n) : n.toFixed(1).replace('.', ','));
