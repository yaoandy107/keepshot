"""Video metadata, poster frames, and Gemini proxies via optional external ffmpeg/ffprobe."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .exif import PhotoInfo, VisualFeature, atomic_write_bytes, extract_visual_feature

INSTALL_HINT = (
    "ffmpeg/ffprobe not found, so videos are kept without AI review or posters. "
    "Install ffmpeg (e.g. 'brew install ffmpeg' or 'sudo apt install ffmpeg') to enable them."
)

# Only short retakes are sent to Gemini; longer clips are kept for manual review.
MAX_AI_CLIP_SECONDS = 60.0
# Conservative serialized request budget per Gemini call (base64 inflates bytes by 4/3).
REQUEST_BUDGET_BYTES = 12 * 1024 * 1024
REQUEST_TEXT_OVERHEAD_BYTES = 16 * 1024
FRAME_POSITIONS = (0.15, 0.50, 0.85)
FRAME_MAX_SIZE = 256
PROXY_MAX_EDGE = 480
PROXY_FPS = 8
PROXY_BITRATE = "400k"
PROBE_TIMEOUT_S = 30
FRAME_TIMEOUT_S = 60
PROXY_TIMEOUT_S = 600


class VideoToolError(RuntimeError):
    """ffmpeg/ffprobe failed on a file."""


@dataclass(frozen=True)
class VideoTools:
    ffmpeg: str
    ffprobe: str


@dataclass
class VideoMeta:
    duration_s: float | None
    captured_at: datetime
    has_creation_time: bool


def find_tools() -> VideoTools | None:
    """Return ffmpeg/ffprobe paths, or None if either is missing."""
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        return None
    return VideoTools(ffmpeg=ffmpeg, ffprobe=ffprobe)


def _run(cmd: list[str], timeout: float) -> bytes:
    try:
        proc = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise VideoToolError(f"{Path(cmd[0]).name} failed: {exc}") from exc
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip().splitlines()
        raise VideoToolError(
            f"{Path(cmd[0]).name} exited {proc.returncode}: {detail[-1] if detail else ''}"
        )
    return proc.stdout


def parse_creation_time(raw: object) -> datetime | None:
    """Parse an ffprobe creation_time tag into a naive local datetime (matching EXIF times).

    Timestamps with a zone (`...Z`, `+0800`) are converted to the local zone; naive ones
    are taken as already local.
    """
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    # Apple writes "+0800"; fromisoformat wants "+08:00" on older inputs.
    if len(text) > 5 and text[-5] in "+-" and text[-4:].isdigit() and ":" not in text[-5:]:
        text = f"{text[:-2]}:{text[-2:]}"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    if parsed.year < 1971:  # 1904/1970 epoch placeholders written by some cameras
        return None
    return parsed.replace(microsecond=0)


def _parse_probe(data: dict, path: Path) -> VideoMeta:
    fmt = data.get("format") or {}
    duration: float | None = None
    for raw in [fmt.get("duration")] + [s.get("duration") for s in data.get("streams") or []]:
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if value > 0:
            duration = value
            break
    tags = {str(k).lower(): v for k, v in (fmt.get("tags") or {}).items()}
    for stream in data.get("streams") or []:
        for k, v in (stream.get("tags") or {}).items():
            tags.setdefault(str(k).lower(), v)
    # Apple's tag carries the real local offset; creation_time is UTC.
    created = parse_creation_time(tags.get("com.apple.quicktime.creationdate")) or (
        parse_creation_time(tags.get("creation_time"))
    )
    return VideoMeta(
        duration_s=round(duration, 3) if duration else None,
        captured_at=created or datetime.fromtimestamp(path.stat().st_mtime),
        has_creation_time=created is not None,
    )


def probe_video(path: Path, tools: VideoTools) -> VideoMeta:
    """Read duration and capture time with ffprobe (falls back to mtime for the time)."""
    out = _run(
        [
            tools.ffprobe,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_entries",
            "format=duration:format_tags:stream=duration:stream_tags",
            str(path),
        ],
        PROBE_TIMEOUT_S,
    )
    try:
        data = json.loads(out or b"{}")
    except ValueError as exc:
        raise VideoToolError(f"ffprobe returned invalid JSON: {exc}") from exc
    return _parse_probe(data if isinstance(data, dict) else {}, path)


def extract_frame(path: Path, at_s: float, max_size: int, tools: VideoTools) -> bytes:
    """Return one JPEG frame at `at_s` seconds, scaled to fit `max_size`."""
    scale = (
        f"scale='min({max_size},iw)':'min({max_size},ih)'"
        ":force_original_aspect_ratio=decrease:force_divisible_by=2"
    )
    data = _run(
        [
            tools.ffmpeg,
            "-v",
            "error",
            "-nostdin",
            "-ss",
            f"{max(at_s, 0.0):.3f}",
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-an",
            "-vf",
            scale,
            "-q:v",
            "4",
            "-f",
            "image2pipe",
            "-c:v",
            "mjpeg",
            "pipe:1",
        ],
        FRAME_TIMEOUT_S,
    )
    if not data:
        raise VideoToolError(f"ffmpeg returned no frame at {at_s:.1f}s")
    return data


def _poster_time(duration: float | None) -> float:
    # Skip a possibly black first frame without seeking past very short clips.
    return min(1.0, duration * 0.1) if duration else 0.0


def make_poster(video: PhotoInfo, dest: Path, max_size: int, tools: VideoTools) -> bytes:
    """Create (or reuse) the JPEG poster thumbnail shown in the gallery."""
    if dest.exists():
        return dest.read_bytes()
    data = extract_frame(video.path, _poster_time(video.duration_s), max_size, tools)
    atomic_write_bytes(dest, data)
    return data


def sample_features(video: PhotoInfo, frames_dir: Path, tools: VideoTools) -> list[VisualFeature]:
    """Visual features of small frames at ~15%, 50%, and 85% of the clip (cached on disk)."""
    duration = video.duration_s or 0.0
    features: list[VisualFeature] = []
    for i, pos in enumerate(FRAME_POSITIONS):
        dest = frames_dir / f"{Path(video.thumb_name).stem}.{i}.jpg"
        if dest.exists():
            data = dest.read_bytes()
        else:
            data = extract_frame(video.path, duration * pos, FRAME_MAX_SIZE, tools)
            atomic_write_bytes(dest, data)
        features.append(extract_visual_feature(data))
    return features


def proxy_name(video: PhotoInfo) -> str:
    """Proxy filename keyed by the full relative name (`a/B.MOV` -> `a__B.MOV.mp4`)."""
    return Path(video.thumb_name).stem + ".mp4"


def make_proxy(video: PhotoInfo, proxies_dir: Path, tools: VideoTools) -> bytes:
    """Transcode (or reuse) a small muted H.264 MP4 proxy for Gemini and return its bytes."""
    dest = proxies_dir / proxy_name(video)
    if dest.exists() and dest.stat().st_size > 0:
        return dest.read_bytes()
    proxies_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=proxies_dir, prefix=f".{dest.name}.", suffix=".mp4")
    os.close(fd)
    try:
        _run(
            [
                tools.ffmpeg,
                "-v",
                "error",
                "-nostdin",
                "-y",
                "-i",
                str(video.path),
                "-an",
                "-sn",
                "-dn",
                "-map_metadata",
                "-1",
                "-vf",
                f"fps={PROXY_FPS},scale='min({PROXY_MAX_EDGE},iw)':'min({PROXY_MAX_EDGE},ih)'"
                ":force_original_aspect_ratio=decrease:force_divisible_by=2",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-b:v",
                PROXY_BITRATE,
                "-maxrate",
                PROXY_BITRATE,
                "-bufsize",
                "800k",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                "-f",
                "mp4",
                tmp,
            ],
            PROXY_TIMEOUT_S,
        )
        if Path(tmp).stat().st_size == 0:
            raise VideoToolError("ffmpeg produced an empty proxy")
        os.replace(tmp, dest)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return dest.read_bytes()


def serialized_size(raw_sizes: list[int]) -> int:
    """Estimated request bytes for proxies of `raw_sizes` once base64-encoded, plus text."""
    return sum(4 * ((n + 2) // 3) for n in raw_sizes) + REQUEST_TEXT_OVERHEAD_BYTES
