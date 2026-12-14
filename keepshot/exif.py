"""Media discovery, EXIF timestamp parsing, visual clustering, and thumbnail generation."""

from __future__ import annotations

import contextlib
import hashlib
import io
import math
import os
import tempfile
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageOps

# Supported format groups in display order: (label, kind, suffixes). Only true aliases share
# a group (JPEG = .jpg/.jpeg); MOV and MP4 stay separate so users can pick either.
FORMAT_GROUPS: tuple[tuple[str, str, frozenset[str]], ...] = (
    ("JPEG", "photo", frozenset({".jpg", ".jpeg"})),
    ("PNG", "photo", frozenset({".png"})),
    ("WEBP", "photo", frozenset({".webp"})),
    ("TIFF", "photo", frozenset({".tif", ".tiff"})),
    ("MOV", "video", frozenset({".mov"})),
    ("MP4", "video", frozenset({".mp4", ".m4v"})),
)
PHOTO_SUFFIXES = frozenset().union(*(s for _, kind, s in FORMAT_GROUPS if kind == "photo"))
VIDEO_SUFFIXES = frozenset().union(*(s for _, kind, s in FORMAT_GROUPS if kind == "video"))
SUPPORTED_SUFFIXES = PHOTO_SUFFIXES | VIDEO_SUFFIXES
# Unattended runs default to photos only so scripts never copy gigabytes of video unasked.
DEFAULT_SUFFIXES = PHOTO_SUFFIXES
JPG_SUFFIXES = frozenset({".jpg", ".jpeg"})
EXIF_SUB_IFD = 0x8769
EXIF_DATE_TAGS = (
    36867,  # DateTimeOriginal
    36868,  # DateTimeDigitized
    306,  # DateTime
)

DEFAULT_SESSION_GAP_SECONDS = 600.0
DEFAULT_SIM_THRESHOLD = 0.68
MAX_CLUSTER_SIZE = 8


@dataclass
class PhotoInfo:
    """One photo or video file. Videos carry `kind="video"` and an optional duration."""

    path: Path
    # Path relative to the scanned folder (POSIX style). Equal to the bare
    # filename for non-recursive scans, which keeps results.json keys stable.
    name: str
    captured_at: datetime
    size_bytes: int
    cluster_id: int = -1
    thumb_name: str = ""
    kind: str = "photo"
    duration_s: float | None = None

    def __post_init__(self) -> None:
        if not self.thumb_name:
            self.thumb_name = default_thumb_name(self.name)


MediaInfo = PhotoInfo
VisualFeature = tuple[list[float], list[int]]


def flat_media_key(name: str) -> str:
    """Flatten a relative media name, keeping its extension (`a/B.JPG` -> `a__B.JPG`).

    Keeping the extension means `DSCF1234.JPG` and `DSCF1234.MOV` can never share a
    cached thumbnail or proxy file.
    """
    return "__".join(Path(name).parts)


def default_thumb_name(name: str) -> str:
    """Thumbnail filename for a relative media name (`a/B.JPG` -> `a__B.JPG.jpg`)."""
    return flat_media_key(name) + ".jpg"


def _unique_thumb_name(name: str, used: set[str]) -> str:
    thumb = default_thumb_name(name)
    if thumb.lower() in used:
        # Case-only twins (IMG.JPG vs img.jpg) on a case-insensitive output disk.
        digest = hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]
        thumb = f"{flat_media_key(name)}.{digest}.jpg"
    used.add(thumb.lower())
    return thumb


def format_group(suffix: str) -> tuple[str, str] | None:
    """Return (label, kind) for a supported suffix, or None."""
    suffix = suffix.lower()
    for label, kind, suffixes in FORMAT_GROUPS:
        if suffix in suffixes:
            return label, kind
    return None


@dataclass
class FormatCount:
    label: str
    kind: str
    suffixes: frozenset[str]
    count: int = 0
    size_bytes: int = 0


@dataclass
class Inventory:
    """One walk of the input folder: every candidate file plus per-format totals."""

    files: list[Path]
    groups: list[FormatCount]  # supported groups that are present, in FORMAT_GROUPS order
    skipped: dict[str, int]  # unsupported extension (e.g. ".RAF") -> count

    def suffixes(self, kind: str | None = None) -> frozenset[str]:
        return frozenset().union(
            *(g.suffixes for g in self.groups if kind is None or g.kind == kind)
        )


def normalize_suffixes(exts: Collection[str]) -> frozenset[str]:
    """Normalize extension strings like 'jpg', '.PNG', 'jpg,png' into lowercase '.ext' suffixes."""
    out: set[str] = set()
    for raw in exts:
        for part in raw.split(","):
            cleaned = part.strip().lower().lstrip(".")
            if not cleaned:
                continue
            if not cleaned.isalnum():
                raise ValueError(f"Invalid format extension: {part.strip()!r}")
            out.add(f".{cleaned}")
    if not out:
        raise ValueError("At least one format extension is required.")
    return frozenset(out)


def discover_photos(
    input_dir: Path,
    recursive: bool = False,
    exclude: tuple[Path, ...] = (),
    suffixes: Collection[str] = DEFAULT_SUFFIXES,
) -> list[Path]:
    """Find photo files matching `suffixes` in input_dir, sorted by relative path.

    Paths under any `exclude` directory (e.g. our own output folder) are skipped
    so thumbnails and staged copies are never re-ingested as source photos.
    """
    allowed = frozenset(s.lower() for s in suffixes)
    return [p for p in _walk_files(input_dir, recursive, exclude) if p.suffix.lower() in allowed]


def _walk_files(input_dir: Path, recursive: bool, exclude: tuple[Path, ...]) -> list[Path]:
    """All regular, non-hidden files with an extension, sorted by relative path."""
    excluded = tuple(p.resolve() for p in exclude)
    pattern = "**/*" if recursive else "*"
    found: list[Path] = []
    for p in input_dir.glob(pattern):
        if p.name.startswith(".") or not p.suffix:
            continue
        if not p.is_file():
            continue
        if excluded and any(p.parent.resolve().is_relative_to(ex) for ex in excluded):
            continue
        found.append(p)
    return sorted(found, key=lambda p: p.relative_to(input_dir).as_posix().lower())


def inventory_media(
    input_dir: Path,
    recursive: bool = False,
    exclude: tuple[Path, ...] = (),
) -> Inventory:
    """Walk input_dir once and count supported files per format group plus skipped files."""
    files = _walk_files(input_dir, recursive, exclude)
    counts = {label: FormatCount(label, kind, sfx) for label, kind, sfx in FORMAT_GROUPS}
    skipped: dict[str, int] = {}
    for p in files:
        group = format_group(p.suffix)
        if group is None:
            ext = p.suffix.upper()
            skipped[ext] = skipped.get(ext, 0) + 1
            continue
        fc = counts[group[0]]
        fc.count += 1
        with contextlib.suppress(OSError):
            fc.size_bytes += p.stat().st_size
    groups = [fc for fc in counts.values() if fc.count]
    return Inventory(files=files, groups=groups, skipped=dict(sorted(skipped.items())))


def discover_jpgs(
    input_dir: Path,
    recursive: bool = False,
    exclude: tuple[Path, ...] = (),
) -> list[Path]:
    """Backwards-compatible alias for discovering JPG/JPEG files."""
    return discover_photos(input_dir, recursive=recursive, exclude=exclude, suffixes=JPG_SUFFIXES)


def _parse_exif_datetime(raw: object) -> datetime | None:
    if isinstance(raw, bytes):
        raw = raw.decode("ascii", errors="ignore")
    if not isinstance(raw, str):
        return None
    try:
        return datetime.strptime(raw.strip().rstrip("\x00"), "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None


def read_capture_time(path: Path) -> datetime:
    """Read EXIF capture timestamp, falling back to file modification time."""
    try:
        with Image.open(path) as img:
            exif = img.getexif()
            if exif:
                exif_ifd = exif.get_ifd(EXIF_SUB_IFD)
                for tag in EXIF_DATE_TAGS:
                    parsed = _parse_exif_datetime(exif_ifd.get(tag) or exif.get(tag))
                    if parsed:
                        return parsed
    except Exception:  # any unreadable EXIF falls back to mtime
        pass
    return datetime.fromtimestamp(path.stat().st_mtime)


def scan_photos(
    input_dir: Path,
    recursive: bool = False,
    exclude: tuple[Path, ...] = (),
    suffixes: Collection[str] = DEFAULT_SUFFIXES,
    files: list[Path] | None = None,
) -> list[PhotoInfo]:
    """Discover photos and videos matching `suffixes` and sort them chronologically.

    Pass `files` (from `inventory_media`) to reuse an earlier folder walk. Videos get
    `kind="video"` and an mtime timestamp here; `keepshot.video` refines it via ffprobe.
    """
    allowed = frozenset(s.lower() for s in suffixes)
    if files is None:
        files = _walk_files(input_dir, recursive, exclude)
    items: list[PhotoInfo] = []
    used_thumbs: set[str] = set()
    for p in files:
        suffix = p.suffix.lower()
        if suffix not in allowed:
            continue
        name = p.relative_to(input_dir).as_posix()
        stat = p.stat()
        is_video = suffix in VIDEO_SUFFIXES
        items.append(
            PhotoInfo(
                path=p,
                name=name,
                captured_at=(
                    datetime.fromtimestamp(stat.st_mtime) if is_video else read_capture_time(p)
                ),
                size_bytes=stat.st_size,
                thumb_name=_unique_thumb_name(name, used_thumbs),
                kind="video" if is_video else "photo",
            )
        )
    items.sort(key=lambda x: (x.captured_at, x.name.lower()))
    return items


def atomic_write_bytes(dest: Path, data: bytes) -> None:
    """Write via a temp file + rename so an interrupted run never leaves a truncated file."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, dest)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def make_thumbnail(
    src: Path,
    dest: Path,
    max_size: int = 1024,
    quality: int = 82,
) -> bytes:
    """Create an EXIF-oriented resized JPEG thumbnail and return its bytes.

    An existing thumbnail at `dest` is reused as-is.
    """
    if dest.exists():
        return dest.read_bytes()

    with Image.open(src) as img:
        oriented = ImageOps.exif_transpose(img)
        if oriented.mode != "RGB":
            oriented = oriented.convert("RGB")
        oriented.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        oriented.save(buf, format="JPEG", quality=quality, optimize=True)
        data = buf.getvalue()

    atomic_write_bytes(dest, data)
    return data


def extract_visual_feature(image_bytes: bytes) -> VisualFeature:
    """Compute a lightweight normalized 16x16 RGB vector + 64-bit dHash for clustering."""
    with Image.open(io.BytesIO(image_bytes)) as img:
        rgb = img.convert("RGB")
        small = list(rgb.resize((16, 16), Image.Resampling.BILINEAR).get_flattened_data())
        vec = [c / 255.0 for pixel in small for c in pixel]
        mean = sum(vec) / len(vec)
        vec = [v - mean for v in vec]
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        vec = [v / norm for v in vec]

        gray = list(rgb.convert("L").resize((9, 8), Image.Resampling.BILINEAR).get_flattened_data())
        bits = [
            1 if gray[r * 9 + c] > gray[r * 9 + c + 1] else 0 for r in range(8) for c in range(8)
        ]
    return vec, bits


def visual_similarity(f1: VisualFeature, f2: VisualFeature) -> float:
    """Return visual similarity in [-0.65, 1.0] combining RGB structure and dHash."""
    v1, b1 = f1
    v2, b2 = f2
    cos = sum(a * b for a, b in zip(v1, v2, strict=True))
    dhash = sum(1 for a, b in zip(b1, b2, strict=True) if a == b) / 64.0
    return 0.65 * cos + 0.35 * dhash


def _split_large_cluster(
    indices: list[int],
    features: list[VisualFeature],
    max_size: int,
) -> list[list[int]]:
    """Recursively split an oversized cluster at its weakest adjacent visual boundary."""
    if len(indices) <= max_size:
        return [indices]
    margin = max(1, len(indices) // 3)
    lo = margin
    hi = max(lo, len(indices) - margin)
    split_at = min(
        range(lo, hi + 1),
        key=lambda k: visual_similarity(features[indices[k - 1]], features[indices[k]]),
    )
    return _split_large_cluster(indices[:split_at], features, max_size) + _split_large_cluster(
        indices[split_at:], features, max_size
    )


def cluster_photos(
    photos: list[PhotoInfo],
    features: list[VisualFeature],
    session_gap_seconds: float = DEFAULT_SESSION_GAP_SECONDS,
    sim_threshold: float = DEFAULT_SIM_THRESHOLD,
    max_cluster_size: int = MAX_CLUSTER_SIZE,
) -> list[list[PhotoInfo]]:
    """Group visually similar retakes within each time session without transitive chaining.

    Photos taken within `session_gap_seconds` of each other are placed in the same
    session, then clustered against each cluster's anchor (first member) so distinct
    subjects on a similar background cannot chain together into one huge group.
    """
    if not photos:
        return []

    sessions: list[list[int]] = [[0]]
    for idx in range(1, len(photos)):
        gap = (photos[idx].captured_at - photos[idx - 1].captured_at).total_seconds()
        if gap <= session_gap_seconds:
            sessions[-1].append(idx)
        else:
            sessions.append([idx])

    raw_clusters: list[list[int]] = []
    for session in sessions:
        session_clusters: list[list[int]] = []
        for idx in session:
            best_cluster: list[int] | None = None
            best_sim = sim_threshold
            for cluster in session_clusters:
                anchor_sim = visual_similarity(features[idx], features[cluster[0]])
                if anchor_sim >= best_sim:
                    best_sim = anchor_sim
                    best_cluster = cluster
            if best_cluster is not None:
                best_cluster.append(idx)
            else:
                session_clusters.append([idx])
        raw_clusters.extend(session_clusters)

    final_clusters: list[list[PhotoInfo]] = []
    for idxs in raw_clusters:
        idxs.sort()
        for chunk in _split_large_cluster(idxs, features, max_cluster_size):
            cid = len(final_clusters)
            group: list[PhotoInfo] = []
            for i in chunk:
                photos[i].cluster_id = cid
                group.append(photos[i])
            final_clusters.append(group)

    return final_clusters


DEFAULT_VIDEO_GAP_SECONDS = 90.0
# Stricter than photos: whole clips must look alike, not just share a background.
DEFAULT_VIDEO_SIM_THRESHOLD = 0.78
MAX_VIDEO_GROUP_SIZE = 4


def clip_similarity(frames: list[VisualFeature], anchor: list[VisualFeature]) -> float:
    """Mean best-match similarity of each sampled frame against the anchor clip's frames."""
    if not frames or not anchor:
        return -1.0
    best = [max(visual_similarity(f, a) for a in anchor) for f in frames]
    return sum(best) / len(best)


def cluster_videos(
    videos: list[PhotoInfo],
    frames: list[list[VisualFeature]],
    gap_seconds: float = DEFAULT_VIDEO_GAP_SECONDS,
    sim_threshold: float = DEFAULT_VIDEO_SIM_THRESHOLD,
    max_group_size: int = MAX_VIDEO_GROUP_SIZE,
    first_cluster_id: int = 0,
) -> list[list[PhotoInfo]]:
    """Group video retakes: a clip joins a group when it starts within `gap_seconds` of the
    group's last clip ending AND its frames strongly match the group's first (anchor) clip.

    Comparing against the anchor (not the previous clip) stops distinct scenes from chaining.
    Clips without a known duration or frames always stay standalone.
    """
    order = sorted(
        range(len(videos)), key=lambda i: (videos[i].captured_at, videos[i].name.lower())
    )
    groups: list[list[int]] = []
    for idx in order:
        clip = videos[idx]
        best: list[int] | None = None
        best_sim = sim_threshold
        if clip.duration_s is not None and frames[idx]:
            for group in groups:
                last = videos[group[-1]]
                if len(group) >= max_group_size or last.duration_s is None:
                    continue
                end = last.captured_at.timestamp() + last.duration_s
                if clip.captured_at.timestamp() - end > gap_seconds:
                    continue
                sim = clip_similarity(frames[idx], frames[group[0]])
                if sim >= best_sim:
                    best, best_sim = group, sim
        if best is not None:
            best.append(idx)
        else:
            groups.append([idx])

    out: list[list[PhotoInfo]] = []
    for offset, group in enumerate(groups):
        for i in group:
            videos[i].cluster_id = first_cluster_id + offset
        out.append([videos[i] for i in group])
    return out
