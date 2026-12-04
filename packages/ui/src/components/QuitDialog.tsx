import { For, createSignal, onCleanup } from 'solid-js';
import { toAction } from '@zapp/core';
import type { App } from '../app/createApp';
import './QuitDialog.css';

/** Left to right; "Non" first and focused, so an extra OK never leaves the app by mistake. */
const CHOICES = [
  { label: 'Non', yes: false },
  { label: 'Oui', yes: true },
] as const;

/**
 * "Quitter Zapp ?", opened by Back on home. While open it takes every key: ← → pick, OK answers,
 * Back closes it.
 */
export function QuitDialog(props: { app: App }) {
  const [focus, setFocus] = createSignal(0);

  const release = props.app.captureKeys(
    (e) => {
      const action = toAction(e);
      if (!action) return false;
      // The Back that opened the dialog, held down, must not close it right away.
      if (e.repeat) return true;
      if (action === 'left' || action === 'right') setFocus(action === 'left' ? 0 : 1);
      if (action === 'ok') props.app.answerQuit(CHOICES[focus()]!.yes);
      if (action === 'back') props.app.answerQuit(false);
      return true;
    },
    { modal: true },
  );
  onCleanup(release);

  return (
    <div class="quit" role="alertdialog" aria-labelledby="quit-title">
      <div class="quit-panel">
        <div id="quit-title" class="quit-title title">
          Quitter Zapp ?
        </div>
        <div class="quit-choices">
          <For each={CHOICES}>
            {(choice, i) => (
              <span
                {...(props.app.pointer
                  ? {
                      onMouseMove: () => setFocus(i()),
                      onClick: () => props.app.answerQuit(choice.yes),
                    }
                  : {})}
                class="quit-choice heading"
                classList={{ focused: focus() === i() }}
              >
                {choice.label}
              </span>
            )}
          </For>
        </div>
      </div>
    </div>
  );
}
