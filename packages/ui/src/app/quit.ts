import type { Action } from '@zapp/core';

/** "Quitter Zapp ?" choices, left to right: "Non" (0) first and focused at opening. */
export const QUIT_CHOICES = ['Non', 'Oui'] as const;

/**
 * One key in "Quitter Zapp ?": ← → move between the choices; OK answers the focused one; Back
 * answers no. `answer` is set once the dialog must close (true: leave the app).
 */
export function quitDialogKey(focus: number, action: Action): { focus: number; answer?: boolean } {
  if (action === 'left') return { focus: 0 };
  if (action === 'right') return { focus: 1 };
  if (action === 'ok') return { focus, answer: focus === 1 };
  if (action === 'back') return { focus, answer: false };
  return { focus };
}

/** What webOS puts on `window` for its web apps (webOSTV.js wraps the same call). */
interface PalmSystem {
  platformBack?: () => void;
}

/**
 * Leaves the app, whatever hosts it:
 * - webOS: `platformBack` hands the TV back to its launcher, as LG asks of apps that take the Back
 *   key (`disableBackHistoryAPI`);
 * - Electron (PC): closing the only window quits the app (`window-all-closed` in main.cjs);
 * - a browser tab (dev): `window.close()` does nothing on a tab the script did not open.
 */
export function quitApp(): void {
  const palm = (window as unknown as { PalmSystem?: PalmSystem }).PalmSystem;
  if (typeof palm?.platformBack === 'function') palm.platformBack();
  else window.close();
}
