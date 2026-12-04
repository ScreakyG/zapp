import { Show, createEffect, createMemo, createSignal, on, onCleanup } from 'solid-js';
import { toAction } from '@zapp/core';
import type { App } from '../app/createApp';
import { VfgMenu } from '../components/VfgMenu';
import { ZapBanner } from '../components/ZapBanner';
import { imageUrl } from '../images';
import { createPlayback } from '../player/playback';
import { VFG_MODES, createVfg, modeLabel, type VfgMode } from '../player/vfg';
import './Player.css';

/** Full-screen playback with the zap banner (HANDOFF §4 "Lecteur"). */
export function Player(props: { app: App }) {
  const video = (<video class="player-video" autoplay playsinline />) as HTMLVideoElement;
  const playback = createPlayback(video);

  const index = () => props.app.nav().player.channel;
  const channel = createMemo(() => props.app.channels()[index()]);
  const air = createMemo(() => props.app.onAir(index()));
  // The banner shows the current program; neighbours are asked ahead of ↑ ↓ zapping.
  createEffect(() => {
    const n = props.app.channels().length;
    if (n > 0) props.app.wantPrograms([index(), (index() + 1) % n, (index() - 1 + n) % n]);
  });

  /** By value: reloading the channel list must not restart the same stream. */
  const url = createMemo(() => channel()?.streamUrl ?? '');
  /**
   * Player opened by the first digit of a number zap: wait for the number instead of starting
   * the old channel's stream for two seconds.
   */
  const holding = () => props.app.zap().typed !== '' && playback.status().state === 'idle';

  // Frame generation (PC, experimental): only on request, and a new channel turns it off.
  const vfg = createVfg();
  onCleanup(() => vfg.reset());
  createEffect(on(url, () => vfg.reset(), { defer: true }));
  /**
   * What actually plays: the engine's stream once it is ready, the channel otherwise, and
   * nothing while the engine starts (it holds the provider's connection).
   */
  const played = createMemo(() => vfg.streamFor(url()));

  // Retune whenever the stream changes; leaving the screen stops playback (onCleanup).
  let tuned: string | undefined;
  createEffect(
    on([played, holding], ([u, hold]) => {
      if (hold || u === tuned) return;
      tuned = u;
      if (u === undefined) playback.stop();
      else void playback.play(u);
    }),
  );
  // The processed stream, actually tuned, does not play: back to the channel itself.
  createEffect(() => {
    const s = playback.status();
    const v = vfg.state();
    if (s.state === 'error' && v.phase === 'on' && tuned === v.stream.url) {
      vfg.fail(`Flux traité illisible : ${s.message}`);
    }
  });

  const [menu, setMenu] = createSignal(false);
  const [menuFocus, setMenuFocus] = createSignal(0);
  const canEnhance = () => vfg.available() && !!url();
  const openMenu = () => {
    setMenuFocus(Math.max(0, VFG_MODES.indexOf(vfg.mode())));
    setMenu(true);
  };
  // The menu stays up while the engine starts (the screen is black meanwhile), then closes.
  createEffect(
    on(
      () => vfg.state().phase,
      (phase) => phase === 'on' && setMenu(false),
    ),
  );
  const pick = (mode: VfgMode) => {
    if (mode === vfg.mode()) {
      setMenu(false);
      return;
    }
    if (mode === 0) setMenu(false);
    void vfg.select(mode, url());
  };
  onCleanup(
    props.app.captureKeys((e) => {
      const action = toAction(e);
      if (!menu()) {
        if (action === 'right' && canEnhance()) {
          if (!e.repeat) openMenu();
          return true;
        }
        return false;
      }
      if (action === 'up' || action === 'down') {
        const n = VFG_MODES.length;
        setMenuFocus((i) => (i + (action === 'up' ? n - 1 : 1)) % n);
      } else if (action === 'ok') {
        if (!e.repeat) pick(VFG_MODES[menuFocus()]!);
      } else if (action === 'back' || action === 'left') {
        setMenu(false);
      } else {
        // Digits zap as usual (the new channel turns frame generation off).
        setMenu(false);
        return false;
      }
      return true;
    }),
  );

  /** Demo channels have no stream: their picture stands in for the video. */
  const noStream = () => !url();
  const playbackError = () => {
    const s = playback.status();
    return s.state === 'error' && !noStream() ? s.message : undefined;
  };

  return (
    // A click shows the banner, like OK on the remote.
    <div class="player" onClick={() => props.app.pointer && props.app.press('ok')}>
      {video}
      {/* Only for stream-less demo channels: real channels' images are often small logos. */}
      <Show when={noStream() && imageUrl(channel()?.image)}>
        {(src) => <img class="player-poster" src={src()} alt="" />}
      </Show>
      <Show when={props.app.banner()}>
        <ZapBanner
          channel={channel()}
          image={imageUrl(channel()?.image)}
          program={air().program}
          next={air().next}
          progress={air().progress}
          typed={props.app.zap().typed}
          zapError={props.app.zap().error}
          playbackError={playbackError()}
          onBack={props.app.pointer ? () => props.app.press('back') : undefined}
          enhance={canEnhance() ? modeLabel(vfg.mode()) : undefined}
          onEnhance={props.app.pointer ? openMenu : undefined}
        />
      </Show>
      <Show when={menu()}>
        <VfgMenu state={vfg.state()} mode={vfg.mode()} focus={menuFocus()} onPick={pick} />
      </Show>
    </div>
  );
}
