import { For, createSignal, onCleanup } from 'solid-js';
import { toAction } from '@zapp/core';
import type { App } from '../app/createApp';
import { QUIT_CHOICES, quitDialogKey } from '../app/quit';
import './QuitDialog.css';

/**
 * "Quitter Zapp ?", opened by Back on home. While open it takes every key: ← → pick, OK answers,
 * Back closes it. "Non" has the focus first, so an extra OK never leaves the app by mistake.
 */
export function QuitDialog(props: { app: App }) {
  const [focus, setFocus] = createSignal(0);

  const release = props.app.captureKeys(
    (e) => {
      const action = toAction(e);
      if (!action) return false;
      // The Back that opened the dialog, held down, must not close it right away.
      if (e.repeat) return true;
      const next = quitDialogKey(focus(), action);
      setFocus(next.focus);
      if (next.answer !== undefined) props.app.answerQuit(next.answer);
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
          <For each={QUIT_CHOICES}>
            {(label, i) => (
              <span
                {...(props.app.pointer
                  ? {
                      onMouseMove: () => setFocus(i()),
                      onClick: () => props.app.answerQuit(i() === 1),
                    }
                  : {})}
                class="quit-choice heading"
                classList={{ focused: focus() === i() }}
              >
                {label}
              </span>
            )}
          </For>
        </div>
      </div>
    </div>
  );
}
