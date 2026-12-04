import { describe, expect, it } from 'vitest';
import { quitDialogKey } from './quit';

describe('quitDialogKey', () => {
  it('OK on the first focus (Non) does not quit', () => {
    expect(quitDialogKey(0, 'ok')).toEqual({ focus: 0, answer: false });
  });

  it('→ then OK quits, ← comes back to Non', () => {
    const oui = quitDialogKey(0, 'right');
    expect(oui).toEqual({ focus: 1 });
    expect(quitDialogKey(oui.focus, 'ok')).toEqual({ focus: 1, answer: true });
    expect(quitDialogKey(oui.focus, 'left')).toEqual({ focus: 0 });
  });

  it('Back closes without quitting, even on Oui', () => {
    expect(quitDialogKey(1, 'back')).toEqual({ focus: 1, answer: false });
  });

  it('↑ ↓ and digits change nothing', () => {
    for (const action of ['up', 'down', { digit: 5 }] as const) {
      expect(quitDialogKey(1, action)).toEqual({ focus: 1 });
    }
  });
});
