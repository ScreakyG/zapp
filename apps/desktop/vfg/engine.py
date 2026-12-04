"""Zapp frame generation engine (experimental, PC with an NVIDIA RTX GPU).

Reads a channel, generates intermediate frames with NVIDIA Video Frame Generation (nvidia-vfx),
re-encodes with NVENC and serves the result as MPEG-TS on http://127.0.0.1:<port>/stream.ts,
which the app plays like any channel (mpegts.js).

Protocol with apps/desktop/vfg.cjs:
- stdin: one JSON object {"url", "multiplier", "userAgent"}; the URL holds the credentials,
  so it never appears on the command line.
- stdout: JSON lines. {"type": "ready", "port", "inputFps", "outputFps", "width", "height"}
  once the stream can be read, then {"type": "stats", ...} every few seconds, or
  {"type": "error", "message"} before exiting.
- The engine exits when nobody reads the stream for IDLE_EXIT seconds (or when killed).
"""

from __future__ import annotations

import hmac
import json
import queue
import secrets
import sys
import threading
import time
from fractions import Fraction
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CLOCK = 90_000  # MPEG-TS clock
IDLE_EXIT = 20.0
# A jump of the source clock beyond this is a discontinuity, not a frame interval.
MAX_GAP = 0.5
# The share of each output frame interval the generation may use, to pick the quality mode.
GPU_BUDGET = 0.35
# Generation cost per 1080p frame on an RTX 5090 (ms), LOW / MEDIUM / HIGH; scaled by pixels.
MODE_COST_1080P = (0.7, 2.1, 6.5)


def emit(event: dict) -> None:
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


def log(text: str) -> None:
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


def describe(error: BaseException) -> str:
    """For the log, without the message: FFmpeg errors quote the URL, credentials included."""
    errno = getattr(error, "errno", None)
    return f"{type(error).__name__}" + (f" errno={errno}" if errno is not None else "")


class Clock:
    """Keeps one stream's times continuous across source clock jumps (reconnection, provider
    restart, 33-bit wrap): a jump becomes one normal frame interval. Each stream has its own,
    so audio and video are each corrected as soon as they see the jump, whatever the decoding
    delay between them."""

    def __init__(self, default_step: float) -> None:
        self.offset = 0.0
        self.last: float | None = None
        self.step = default_step

    def map(self, t: float, duration: float | None = None) -> tuple[float, bool]:
        jumped = False
        if self.last is not None:
            delta = t + self.offset - self.last
            if delta <= 0 or delta > MAX_GAP:
                self.offset = self.last + self.step - t
                jumped = True
            elif duration is None:
                self.step = delta
        if duration is not None:
            self.step = duration
        self.last = t + self.offset
        return self.last, jumped


TS_PACKET = 188
# A reader this many chunks behind is closed (it reconnects and resyncs), never fed a gap.
MAX_LAG = 2048
BACKLOG_BYTES = 64 << 20


class Hub:
    """Fans the muxer's bytes out to HTTP readers, in whole 188-byte TS packets so a reader can
    start anywhere and resync on the next tables and keyframe. The first reader also gets what
    was written before it connected (the stream's start: tables and the first keyframe)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._readers: list[queue.Queue[bytes | None]] = []
        self._backlog: list[bytes] | None = []
        self._backlog_size = 0
        self._partial = b""
        self.last_reader = time.monotonic()
        self.closed = False

    # File-like interface for av.open(..., "w").
    def write(self, data: bytes) -> int:
        size = len(data)
        buffered = self._partial + bytes(data)
        whole = len(buffered) - len(buffered) % TS_PACKET
        chunk, self._partial = buffered[:whole], buffered[whole:]
        if not chunk:
            return size
        with self._lock:
            if self._backlog is not None:
                self._backlog.append(chunk)
                self._backlog_size += len(chunk)
                # Nobody came: drop the oldest whole chunks.
                while self._backlog_size > BACKLOG_BYTES and len(self._backlog) > 1:
                    self._backlog_size -= len(self._backlog.pop(0))
            for reader in list(self._readers):
                if reader.qsize() < MAX_LAG:
                    reader.put(chunk)
                else:
                    self._readers.remove(reader)
                    reader.put(None)
        return size

    def flush(self) -> None:
        pass

    def subscribe(self) -> queue.Queue[bytes | None]:
        reader: queue.Queue[bytes | None] = queue.Queue()
        with self._lock:
            if self._backlog is not None:
                for chunk in self._backlog:
                    reader.put(chunk)
                self._backlog = None
            self._readers.append(reader)
        return reader

    def unsubscribe(self, reader: queue.Queue[bytes | None]) -> None:
        with self._lock:
            if reader in self._readers:
                self._readers.remove(reader)
            self.last_reader = time.monotonic()

    @property
    def readers(self) -> int:
        with self._lock:
            return len(self._readers)

    def close(self) -> None:
        with self._lock:
            self.closed = True
            for reader in self._readers:
                reader.put(None)


def serve(hub: Hub, path: str) -> ThreadingHTTPServer:
    """Serves the stream on a secret path: other programs on the machine cannot guess it. No
    CORS header: Electron adds it for the app's own page only."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if not hmac.compare_digest(self.path.split("?")[0], path):
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            reader = hub.subscribe()
            try:
                while True:
                    chunk = reader.get()
                    if chunk is None:
                        break
                    self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            finally:
                hub.unsubscribe(reader)

        def log_message(self, *_args) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class Color:
    """YUV 4:2:0 (limited range) <-> RGB float on the GPU, with the BT.709 matrix both ways, so
    the source frames' colours survive the round trip whatever their own matrix."""

    def __init__(self, torch, width: int, height: int) -> None:
        self.torch = torch
        self.F = torch.nn.functional
        self.w = width
        self.h = height

    def to_rgb(self, yuv):
        """(H*3/2, W) uint8 CUDA tensor -> (3, H, W) float32 in [0, 1]."""
        t, h, w = self.torch, self.h, self.w
        planes = yuv.float()
        y = (planes[:h] - 16.0) / 219.0
        uv = planes[h:].reshape(2, h // 2, w // 2)
        uv = self.F.interpolate(uv[None], size=(h, w), mode="bilinear", align_corners=False)[0]
        cb = (uv[0] - 128.0) / 224.0
        cr = (uv[1] - 128.0) / 224.0
        r = y + 1.5748 * cr
        g = y - 0.1873 * cb - 0.4681 * cr
        b = y + 1.8556 * cb
        return t.stack((r, g, b)).clamp_(0.0, 1.0)

    def to_yuv(self, rgb):
        """(3, H, W) float32 -> (H*3/2, W) uint8 CUDA tensor."""
        t, h, w = self.torch, self.h, self.w
        r, g, b = rgb[0], rgb[1], rgb[2]
        y = 0.2126 * r + 0.7152 * g + 0.0722 * b
        cb = (b - y) / 1.8556
        cr = (r - y) / 1.5748
        chroma = self.F.avg_pool2d(t.stack((cb, cr))[None], 2)[0]
        out = t.empty((h * 3 // 2, w), dtype=t.uint8, device=rgb.device)
        out[:h] = (16.0 + 219.0 * y).round_().clamp_(0, 255).to(t.uint8)
        out[h:] = (128.0 + 224.0 * chroma).round_().clamp_(0, 255).to(t.uint8).reshape(h // 2, w)
        return out


def pick_mode(Mode, output_fps: float, multiplier: int, width: int, height: int):
    """The best quality whose generated frames fit in GPU_BUDGET of the output time."""
    generated_per_s = output_fps * (multiplier - 1) / multiplier
    scale = (width * height) / (1920 * 1080)
    for mode, cost in zip((Mode.HIGH, Mode.MEDIUM, Mode.LOW), reversed(MODE_COST_1080P)):
        if generated_per_s * cost * scale / 1000 <= GPU_BUDGET:
            return mode
    return Mode.LOW


def main() -> int:
    config = json.loads(sys.stdin.read() or "{}")
    url = config.get("url")
    multiplier = int(config.get("multiplier", 2))
    user_agent = config.get("userAgent") or "VLC/3.0.20 LibVLC/3.0.20"
    if not isinstance(url, str) or multiplier not in (2, 3, 4):
        emit({"type": "error", "message": "Paramètres invalides"})
        return 2

    try:
        import av
        import numpy as np  # noqa: F401  (PyAV's ndarray support)
        import torch
        from nvvfx import VideoFrameGeneration
        from nvvfx.effects.video_frame_generation import Mode
    except Exception as error:  # noqa: BLE001
        emit({"type": "error", "message": f"Moteur incomplet : {error}"})
        return 3
    if not torch.cuda.is_available():
        emit({"type": "error", "message": "Aucune carte NVIDIA disponible"})
        return 3

    try:
        source = av.open(
            url,
            options={
                "user_agent": user_agent,
                "reconnect": "1",
                "reconnect_streamed": "1",
                "reconnect_delay_max": "5",
                "rw_timeout": "15000000",
            },
            timeout=(15.0, 15.0),
        )
    except Exception as error:  # noqa: BLE001
        log(f"open failed: {describe(error)}")
        emit({"type": "error", "message": "Impossible d’ouvrir la chaîne"})
        return 4

    if not source.streams.video:
        emit({"type": "error", "message": "Aucune image dans ce flux"})
        return 4
    vstream = source.streams.video[0]
    vstream.thread_type = "AUTO"
    astream = source.streams.audio[0] if source.streams.audio else None
    streams = [vstream] + ([astream] if astream else [])

    decoded: queue.Queue = queue.Queue(maxsize=48)
    stop = threading.Event()
    interlaced = threading.Event()

    def decode() -> None:
        """Network + decoding thread: video frames as YUV arrays, audio frames as they are,
        with times made continuous (see Clock)."""
        graph = None
        video_clock = Clock(1 / 25)
        audio_clock = Clock(0.02)
        try:
            for packet in source.demux(streams):
                if stop.is_set():
                    break
                for frame in packet.decode():
                    if packet.stream is vstream:
                        frames = [frame]
                        if graph is None and frame.interlaced_frame:
                            graph = deinterlacer(av, vstream)
                            interlaced.set()
                        if graph is not None:
                            graph.push(frame)
                            frames = drain(graph)
                        for f in frames:
                            if f.pts is None:
                                continue
                            t, jumped = video_clock.map(float(f.pts * f.time_base))
                            if f.format.name != "yuv420p" or f.width % 2 or f.height % 2:
                                f = f.reformat(
                                    width=f.width - f.width % 2,
                                    height=f.height - f.height % 2,
                                    format="yuv420p",
                                )
                            put(("v", t, (f.to_ndarray(), jumped)))
                    elif frame.pts is not None:
                        duration = frame.samples / (frame.sample_rate or 48_000)
                        t, _ = audio_clock.map(float(frame.pts * frame.time_base), duration)
                        put(("a", t, frame))
        except Exception as error:  # noqa: BLE001
            log(f"decode stopped: {describe(error)}")
        put(("end", 0.0, None))

    def put(item) -> None:
        """Blocks while the GPU side is behind, but gives up once the engine is stopping."""
        while not stop.is_set():
            try:
                decoded.put(item, timeout=0.2)
                return
            except queue.Full:
                continue

    decoder = threading.Thread(target=decode, daemon=True)
    decoder.start()

    # The first picture gives the size; the source's rate (doubled by the deinterlacer) the fps.
    first = None
    early_audio = []
    while first is None:
        kind, t, payload = decoded.get()
        if kind == "end":
            emit({"type": "error", "message": "La chaîne ne renvoie aucune image"})
            return 4
        if kind == "a":
            early_audio.append((t, payload))
        else:
            first = (t, payload)
    shape = first[1][0].shape
    height = shape[0] * 2 // 3
    width = shape[1]
    rate = vstream.average_rate or vstream.guessed_rate or Fraction(25)
    input_fps = float(rate)
    # Interlaced sources come out of bwdif at twice their frame rate (one picture per field).
    if interlaced.is_set():
        input_fps *= 2
    if not 10 <= input_fps <= 120:
        input_fps = 25.0
    output_fps = input_fps * multiplier

    device = torch.device("cuda")
    color = Color(torch, width, height)
    mode = pick_mode(Mode, output_fps, multiplier, width, height)
    vfg = VideoFrameGeneration(mode, automatic_shot_change_detection_enabled=True)
    vfg.input_width = width
    vfg.input_height = height
    vfg.frame_multiplier = multiplier
    vfg.load()

    hub = Hub()
    out = av.open(hub, "w", format="mpegts")
    venc = out.add_stream("h264_nvenc", rate=Fraction(round(output_fps * 1000), 1000))
    venc.width = width
    venc.height = height
    venc.pix_fmt = "yuv420p"
    venc.time_base = Fraction(1, CLOCK)
    venc.codec_context.time_base = Fraction(1, CLOCK)
    # Quality first on a local link: constant quality, a keyframe every second, no B-frames.
    venc.options = {
        "preset": "p5",
        "tune": "hq",
        "rc": "vbr",
        "cq": "19",
        "b": "0",
        "maxrate": str(60_000_000),
        "bufsize": str(120_000_000),
        "bf": "0",
        "g": str(max(1, round(output_fps))),
        "forced-idr": "1",
    }
    aenc = None
    resampler = None
    if astream is not None:
        aenc = out.add_stream("aac", rate=48_000)
        aenc.layout = "stereo"
        aenc.bit_rate = 192_000
        resampler = av.AudioResampler(format="fltp", layout="stereo", rate=48_000)
    try:
        # Now rather than at the first frame: an encoder that cannot start (GPU, NVENC session
        # limit) must fail before the app switches to this stream.
        venc.codec_context.open()
    except Exception as error:  # noqa: BLE001
        log(f"encoder failed: {describe(error)}")
        emit({"type": "error", "message": "L’encodeur NVENC n’a pas pu démarrer"})
        return 5

    path = f"/{secrets.token_urlsafe(24)}.ts"
    server = serve(hub, path)
    emit(
        {
            "type": "ready",
            "port": server.server_address[1],
            "path": path,
            "inputFps": round(input_fps, 3),
            "outputFps": round(output_fps, 3),
            "width": width,
            "height": height,
            "quality": mode.name.lower(),
        }
    )

    base = first[0]
    last_pts = -1
    audio_next: int | None = None
    prev = None  # (t, rgb, yuv) of the last source frame
    sent = generated = 0
    gpu_time = 0.0
    stats_at = time.monotonic()

    def put_video(yuv_cpu, t: float) -> None:
        nonlocal last_pts, sent
        pts = round((t - base) * CLOCK)
        if pts <= last_pts:
            pts = last_pts + 1
        last_pts = pts
        frame = av.VideoFrame.from_ndarray(yuv_cpu, format="yuv420p")
        frame.pts = pts
        frame.time_base = venc.time_base
        for packet in venc.encode(frame):
            out.mux(packet)
        sent += 1

    def put_audio(frame, t: float) -> None:
        nonlocal audio_next
        for chunk in resampler.resample(frame):
            start = round((t - base) * 48_000)
            # Small jitter is absorbed by keeping the samples contiguous; time never goes back.
            if audio_next is None or start - audio_next > 4_800:
                audio_next = max(start, audio_next or 0)
            elif start - audio_next < -4_800:
                continue
            if audio_next < 0:
                audio_next += chunk.samples
                continue
            chunk.pts = audio_next
            chunk.time_base = Fraction(1, 48_000)
            audio_next += chunk.samples
            for packet in aenc.encode(chunk):
                out.mux(packet)

    pending = [("a", t, f) for t, f in early_audio] + [("v", first[0], first[1])]
    try:
        while True:
            if pending:
                kind, t, payload = pending.pop(0)
            else:
                kind, t, payload = decoded.get()
            if kind == "end":
                emit({"type": "error", "message": "La chaîne s’est interrompue"})
                break
            if hub.closed or (hub.readers == 0 and time.monotonic() - hub.last_reader > IDLE_EXIT):
                break
            if kind == "a":
                if aenc is not None:
                    put_audio(payload, t)
                continue

            payload, jumped = payload
            if payload.shape != shape:
                emit({"type": "error", "message": "La résolution de la chaîne a changé"})
                break
            yuv = torch.from_numpy(payload).to(device, non_blocking=True)
            rgb = color.to_rgb(yuv)
            if prev is not None:
                gap = t - prev[0]
                # After a source clock jump the two pictures are unrelated: nothing to generate.
                if not (jumped or gap <= 0 or gap > MAX_GAP):
                    started = time.perf_counter()
                    for k in range(1, multiplier):
                        result = vfg.run(prev[1], rgb, frame_index=k)
                        mid = torch.from_dlpack(result.image)
                        put_video(color.to_yuv(mid).cpu().numpy(), prev[0] + gap * k / multiplier)
                        generated += 1
                    gpu_time += time.perf_counter() - started
            put_video(payload, t)
            prev = (t, rgb)

            now = time.monotonic()
            if now - stats_at >= 5:
                emit(
                    {
                        "type": "stats",
                        "framesPerSecond": round(sent / (now - stats_at), 1),
                        "generationMs": round(gpu_time * 1000 / max(1, generated), 2),
                        "backlog": decoded.qsize(),
                    }
                )
                sent = generated = 0
                gpu_time = 0.0
                stats_at = now
    finally:
        stop.set()
        # The decoder may be inside FFmpeg: let it notice the stop before closing the source.
        deadline = time.monotonic() + 5
        while decoder.is_alive() and time.monotonic() < deadline:
            try:
                decoded.get(timeout=0.1)
            except queue.Empty:
                pass
            decoder.join(timeout=0.1)
        try:
            for packet in venc.encode():
                out.mux(packet)
            out.close()
        except Exception:  # noqa: BLE001
            pass
        hub.close()
        vfg.close()
        # Still blocked on the network: the process exit will release it.
        if not decoder.is_alive():
            source.close()
    return 0


def deinterlacer(av, stream):
    """bwdif, one picture per field: 50i comes out as 50 progressive pictures per second."""
    graph = av.filter.Graph()
    src = graph.add_buffer(template=stream)
    bwdif = graph.add("bwdif", "mode=send_field:parity=auto:deint=interlaced")
    sink = graph.add("buffersink")
    src.link_to(bwdif)
    bwdif.link_to(sink)
    graph.configure()
    return graph


def drain(graph) -> list:
    frames = []
    while True:
        try:
            frames.append(graph.pull())
        except Exception:  # noqa: BLE001  (EAGAIN: needs more input)
            return frames


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
    except Exception as error:  # noqa: BLE001
        log(f"engine failed: {describe(error)}")
        emit({"type": "error", "message": "Le moteur a rencontré une erreur"})
        sys.exit(1)
