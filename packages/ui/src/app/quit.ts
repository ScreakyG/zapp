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
