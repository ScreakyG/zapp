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

import json
import queue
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


class Hub:
    """Fans the muxer's bytes out to HTTP readers. The first reader also gets what was written
    before it connected (the stream's start: tables and the first keyframe)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._readers: list[queue.Queue[bytes | None]] = []
        self._backlog: list[bytes] | None = []
        self.last_reader = time.monotonic()
        self.closed = False

    # File-like interface for av.open(..., "w").
    def write(self, data: bytes) -> int:
        chunk = bytes(data)
        with self._lock:
            if self._backlog is not None:
                self._backlog.append(chunk)
                # Nobody came: keep only the start (about 64 MB), the rest is lost anyway.
                if sum(len(c) for c in self._backlog) > 64 << 20:
                    self._backlog.pop(1)
            for reader in self._readers:
                if reader.qsize() < 512:
                    reader.put(chunk)
        return len(chunk)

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


def serve(hub: Hub) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path.split("?")[0] != "/stream.ts":
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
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
        log(f"open failed: {error!r}")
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
        """Network + decoding thread: video frames as YUV arrays, audio frames as they are."""
        graph = None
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
                            t = float(f.pts * f.time_base)
                            if f.format.name != "yuv420p" or f.width % 2 or f.height % 2:
                                f = f.reformat(
                                    width=f.width - f.width % 2,
                                    height=f.height - f.height % 2,
                                    format="yuv420p",
                                )
                            decoded.put(("v", t, f.to_ndarray()))
                    elif frame.pts is not None:
                        decoded.put(("a", float(frame.pts * frame.time_base), frame))
        except Exception as error:  # noqa: BLE001
            log(f"decode stopped: {error!r}")
        decoded.put(("end", 0.0, None))

    threading.Thread(target=decode, daemon=True).start()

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
    height = first[1].shape[0] * 2 // 3
    width = first[1].shape[1]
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

    server = serve(hub)
    emit(
        {
            "type": "ready",
            "port": server.server_address[1],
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
            # Small jitter is absorbed by keeping the samples contiguous.
            if audio_next is None or abs(start - audio_next) > 4_800:
                audio_next = start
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

            yuv = torch.from_numpy(payload).to(device, non_blocking=True)
            rgb = color.to_rgb(yuv)
            if prev is not None:
                gap = t - prev[0]
                if gap <= 0 or gap > MAX_GAP:
                    # Clock jump: keep the output continuous, nothing to interpolate across.
                    base += gap - 1.0 / input_fps
                else:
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
        try:
            for packet in venc.encode():
                out.mux(packet)
            out.close()
        except Exception:  # noqa: BLE001
            pass
        hub.close()
        vfg.close()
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
        log(f"engine failed: {error!r}")
        emit({"type": "error", "message": "Le moteur a rencontré une erreur"})
        sys.exit(1)
