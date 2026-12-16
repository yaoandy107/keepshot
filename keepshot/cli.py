"""Command-line interface for keepshot."""

from __future__ import annotations

import argparse
import getpass
import json
import math
import os
import shutil
import sys
import webbrowser
from collections.abc import Callable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from pathlib import Path, PurePosixPath
from typing import Any

from rich.console import Console
from rich.progress import (
    BarColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
)
from rich.table import Table

from .config import clear_api_key, load_api_key, save_api_key
from .exif import (
    DEFAULT_SESSION_GAP_SECONDS,
    DEFAULT_SIM_THRESHOLD,
    DEFAULT_SUFFIXES,
    Inventory,
    MediaInfo,
    PhotoInfo,
    VisualFeature,
    atomic_write_bytes,
    cluster_photos,
    cluster_videos,
    extract_visual_feature,
    inventory_media,
    make_thumbnail,
    normalize_suffixes,
    scan_photos,
)
from .judge import (
    DEFAULT_MODEL,
    UsageStats,
    cluster_cache_key,
    create_client,
    estimate_cost_usd,
    judge_cluster,
    judge_video_cluster,
    manual_video_record,
)
from .review import render_review_html, write_review_html
from .server import ReviewServer, reveal_folder
from .video import (
    INSTALL_HINT,
    MAX_AI_CLIP_SECONDS,
    REQUEST_BUDGET_BYTES,
    VideoToolError,
    VideoTools,
    find_tools,
    make_poster,
    make_proxy,
    probe_video,
    sample_features,
    serialized_size,
)

console = Console()

# Rough dry-run estimate: ~1,200 tokens per 1024px image + ~350 text tokens per cluster.
EST_TOKENS_PER_IMAGE = 1200
EST_TEXT_TOKENS_PER_CLUSTER = 350

REQUIRED_RECORD_KEYS = frozenset(
    {"name", "thumb_rel", "captured_at", "decision", "keep_prob", "choice"}
)


UPLOAD_DIR_ENV = "KEEPSHOT_UPLOAD_DIR"
# Video transcoding and evaluation are CPU/memory heavy: keep concurrency low.
VIDEO_WORKERS = 2
# Free space to leave on the destination disk after staging.
SPACE_HEADROOM_BYTES = 32 * 1024 * 1024


class CacheError(Exception):
    """results.json exists but cannot be trusted; refuse to overwrite it."""


class InsufficientSpaceError(OSError):
    """The destination disk cannot hold the files to stage."""


def _existing_ancestor(path: Path) -> Path:
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def _ensure_free_space(names: Iterable[str], source_dir: Path, dest_dir: Path, clear: bool) -> None:
    """Raise InsufficientSpaceError before touching anything if copies would not fit."""
    needed = 0
    for name in names:
        src = _safe_child(source_dir, name)
        dst = _safe_child(dest_dir, name)
        if src is None or dst is None or not src.is_file():
            continue
        needed += src.stat().st_size
        if not clear and dst.is_file() and not dst.is_symlink():
            needed -= dst.stat().st_size  # replaced in place
    if clear and dest_dir.is_dir():
        needed -= sum(
            f.stat().st_size for f in dest_dir.rglob("*") if f.is_file() and not f.is_symlink()
        )
    if needed <= 0:
        return
    free = shutil.disk_usage(_existing_ancestor(dest_dir)).free
    if needed + SPACE_HEADROOM_BYTES > free:
        raise InsufficientSpaceError(
            f"Not enough free space in {dest_dir}: need {_fmt_bytes(needed)}, "
            f"only {_fmt_bytes(free)} available. Free up space, choose another --dest, "
            "or use --symlink."
        )


def _safe_child(base: Path, name: str) -> Path | None:
    """Join a relative photo name onto `base`, or None if it could escape (`../x`, `/etc/x`)."""
    rel = PurePosixPath(name)
    if not name or rel.is_absolute() or ".." in rel.parts:
        return None
    return base.joinpath(*rel.parts)


def _stage_files(
    names: Iterable[str],
    source_dir: Path,
    dest_dir: Path,
    symlink: bool = False,
    clear: bool = False,
    check_space: bool = True,
) -> tuple[int, list[str]]:
    """Copy or symlink `names` from source_dir into dest_dir.

    Only `clear=True` (used for our own managed to_upload/ folder) wipes dest_dir
    first; a user-chosen export folder is never deleted. Returns (staged, skipped).
    Copies are checked against free disk space first (InsufficientSpaceError).
    """
    names = list(names)
    if check_space and not symlink:
        _ensure_free_space(names, source_dir, dest_dir, clear)
    if clear and dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    skipped: list[str] = []
    for name in names:
        src = _safe_child(source_dir, name)
        dst = _safe_child(dest_dir, name)
        if src is None or dst is None or not src.is_file():
            skipped.append(name)
            continue
        if dst.exists() and not dst.is_symlink() and src.resolve() == dst.resolve():
            skipped.append(name)
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.is_symlink() or dst.exists():
            dst.unlink()
        if symlink:
            dst.symlink_to(src.resolve())
        else:
            shutil.copy2(src, dst)
        count += 1
    return count, skipped


def _resolve_dest(args: argparse.Namespace, input_dir: Path, out_dir: Path) -> tuple[Path, bool]:
    """Return (final folder for Keep JPGs, managed). Managed folders are ours to rebuild.

    `--dest` / KEEPSHOT_UPLOAD_DIR stage into `<dest>/<folder_name>/`, which may already hold
    earlier uploads, so it is never wiped.
    """
    root = args.dest or os.environ.get(UPLOAD_DIR_ENV, "").strip()
    if not root:
        return out_dir / "to_upload", True
    root_dir = Path(root).expanduser().resolve()
    dest_dir = root_dir / input_dir.name
    if root_dir == input_dir or input_dir.is_relative_to(dest_dir):
        raise ValueError(f"Destination {dest_dir} cannot be or contain the source folder.")
    return dest_dir, False


def _stage_keeps(
    records: list[dict[str, Any]],
    source_dir: Path,
    dest_dir: Path,
    managed: bool,
    symlink: bool,
) -> int:
    """Stage Keep JPGs into dest_dir and return how many were staged.

    A managed folder is rebuilt; an external one only loses earlier copies of photos that are
    now Reject, so unrelated files there are never touched. Originals are always staged,
    never thumbnails or proxies.
    """
    keep_names = [rec["name"] for rec in records if rec["decision"] == "keep"]
    if not symlink:
        _ensure_free_space(keep_names, source_dir, dest_dir, clear=managed)
    if not managed:
        for rec in records:
            dst = _safe_child(dest_dir, rec["name"]) if rec["decision"] != "keep" else None
            src = _safe_child(source_dir, rec["name"])
            if dst is None or not (dst.is_symlink() or dst.is_file()):
                continue
            if src is not None and src.exists() and dst.resolve() == src.resolve():
                continue  # never delete an original
            dst.unlink()
    staged, missing = _stage_files(
        keep_names, source_dir, dest_dir, symlink=symlink, clear=managed, check_space=False
    )
    if missing:
        console.print(
            f"[yellow]Skipped {len(missing)} Keep files not found in {source_dir}[/yellow]"
        )
    return staged


def _load_cache(results_path: Path) -> tuple[dict[str, list[dict[str, Any]]], int, str | None]:
    """Return (cached photo records grouped by cluster_cache_key, cumulative input tokens, model)."""
    try:
        prev = json.loads(results_path.read_text(encoding="utf-8"))
        by_cluster: dict[str, list[dict[str, Any]]] = {}
        for item in prev.get("photos", []):
            missing = REQUIRED_RECORD_KEYS - item.keys()
            if missing:
                raise ValueError(
                    f"photo {item.get('name')!r} is missing {', '.join(sorted(missing))}"
                )
            members = item.get("cluster_members") or [item["name"]]
            by_cluster.setdefault(cluster_cache_key(map(str, members)), []).append(item)
        return by_cluster, int(prev.get("input_tokens", 0)), prev.get("model")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise CacheError(f"Could not read cached results {results_path}: {exc}") from exc


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    atomic_write_bytes(path, json.dumps(payload, indent=2).encode("utf-8"))


def _prompt_and_save_api_key() -> str | None:
    console.print(
        "No Gemini API key found. Get one at [link]https://aistudio.google.com/apikey[/link]"
    )
    try:
        entered = getpass.getpass("Gemini API key (input hidden): ").strip()
    except EOFError:
        return None
    if not entered:
        return None
    saved = save_api_key(entered)
    console.print(
        f"[green]Saved API key to {saved}[/green] [dim](run 'keepshot auth --clear' to remove)[/dim]"
    )
    return entered


def _read_api_key(args: argparse.Namespace) -> str | None:
    if args.api_key:
        return args.api_key
    if args.api_key_file:
        return Path(args.api_key_file).expanduser().read_text(encoding="utf-8").strip() or None
    if env_key := os.environ.get("GEMINI_API_KEY", "").strip():
        return env_key
    if saved := load_api_key():
        return saved
    if sys.stdin.isatty():
        return _prompt_and_save_api_key()
    return None


def _run_parallel[K, R](
    label: str,
    jobs: list[tuple[K, Callable[[], R]]],
    workers: int,
    on_result: Callable[[K, R], None],
    on_error: Callable[[K, Exception], None],
) -> None:
    """Run jobs on a thread pool with a progress bar; results are handled on the main thread.

    On Ctrl-C, queued jobs are cancelled and KeyboardInterrupt propagates so the
    caller can save partial progress.
    """
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        TimeElapsedColumn(),
        console=console,
    ) as progress:
        task = progress.add_task(label, total=len(jobs))
        pool = ThreadPoolExecutor(max_workers=workers)
        try:
            futures: dict[Future[R], K] = {pool.submit(fn): key for key, fn in jobs}
            for fut in as_completed(futures):
                key = futures[fut]
                try:
                    result = fut.result()
                except Exception as exc:  # one bad cluster must not abort the run
                    on_error(key, exc)
                else:
                    on_result(key, result)
                progress.advance(task)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)


def _fmt_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1000:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1000
    return f"{n:.1f} TB"


def _fmt_duration(seconds: float) -> str:
    total = round(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _parse_selection(raw: str, count: int) -> list[int] | None:
    """Parse '' (all), '2', or '1,3' into 0-based indices; None if invalid."""
    text = raw.strip().lower()
    if text in ("", "all", "a"):
        return list(range(count))
    picked: list[int] = []
    for part in text.replace(" ", ",").split(","):
        if not part:
            continue
        if not part.isdigit() or not 1 <= int(part) <= count:
            return None
        if int(part) - 1 not in picked:
            picked.append(int(part) - 1)
    return sorted(picked) or None


def _select_suffixes(args: argparse.Namespace, inventory: Inventory) -> frozenset[str]:
    """Decide which formats to process. May prompt once; Ctrl-C raises KeyboardInterrupt."""
    if inventory.skipped:
        parts = ", ".join(f"{n} {ext.lstrip('.')}" for ext, n in inventory.skipped.items())
        total = sum(inventory.skipped.values())
        console.print(f"[dim]Skipping {total} unsupported files ({parts}).[/dim]")
    if args.ext:
        return frozenset().union(*args.ext)
    if args.no_review or not sys.stdin.isatty():
        videos = sum(g.count for g in inventory.groups if g.kind == "video")
        if videos:
            console.print(
                f"[dim]Skipping {videos} videos in unattended mode "
                "(pass --ext mov,mp4 to include them).[/dim]"
            )
        return DEFAULT_SUFFIXES
    if len(inventory.groups) <= 1:
        return inventory.suffixes() or DEFAULT_SUFFIXES

    console.print(f"Found {len(inventory.groups)} formats:")
    for i, g in enumerate(inventory.groups, start=1):
        noun = "video" if g.kind == "video" else "photo"
        console.print(
            f"  [bold]{i}[/bold]  {g.label:<5} {g.count:>6} {noun}{'s' if g.count != 1 else ''}"
            f"  {_fmt_bytes(g.size_bytes):>9}"
        )
    while True:
        try:
            raw = input("Select formats [all] > ")
        except EOFError:
            raise KeyboardInterrupt from None
        picked = _parse_selection(raw, len(inventory.groups))
        if picked is not None:
            return frozenset().union(*(inventory.groups[i].suffixes for i in picked))
        console.print(
            f"[yellow]Enter numbers from 1 to {len(inventory.groups)} (e.g. 1 or 1,2), "
            "or press Enter for all.[/yellow]"
        )


def _prepare_videos(
    videos: list[MediaInfo],
    tools: VideoTools | None,
    thumbs_dir: Path,
    frames_dir: Path,
    max_size: int,
) -> tuple[list[list[VisualFeature]], dict[str, str]]:
    """Probe each video, write its poster, and sample frames. Returns (frames, unreadable)."""
    frames: dict[str, list[VisualFeature]] = {}
    unreadable: dict[str, str] = {}
    if tools is not None and videos:

        def prep(v: MediaInfo) -> list[VisualFeature]:
            meta = probe_video(v.path, tools)
            v.duration_s = meta.duration_s
            v.captured_at = meta.captured_at
            make_poster(v, thumbs_dir / v.thumb_name, max_size, tools)
            return sample_features(v, frames_dir, tools)

        def on_error(v: MediaInfo, exc: Exception) -> None:
            unreadable[v.name] = str(exc)
            console.print(f"[yellow]Could not read video {v.name} (kept as-is):[/yellow] {exc}")

        _run_parallel(
            "Reading videos",
            [(v, lambda v=v: prep(v)) for v in videos],
            VIDEO_WORKERS,
            lambda v, feats: frames.__setitem__(v.name, feats),
            on_error,
        )
    return [frames.get(v.name, []) for v in videos], unreadable


def _cmd_run(args: argparse.Namespace) -> int:
    input_dir = Path(args.input_dir).expanduser().resolve()
    if not input_dir.is_dir():
        console.print(f"[red]Error:[/red] Directory not found: {input_dir}")
        return 1

    out_dir = (
        Path(args.out).expanduser().resolve()
        if args.out
        else Path.cwd() / "keepshot_output" / input_dir.name
    )
    thumbs_dir = out_dir / "thumbs"
    proxies_dir = out_dir / "proxies"
    frames_dir = out_dir / "video_frames"
    results_path = out_dir / "results.json"
    try:
        upload_dir, managed_upload = _resolve_dest(args, input_dir, out_dir)
    except ValueError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        return 1

    # One folder walk up front: the format prompt must come before any slow work.
    inventory = inventory_media(
        input_dir,
        recursive=args.recursive,
        exclude=(thumbs_dir, proxies_dir, frames_dir, out_dir / "to_upload", upload_dir),
    )
    try:
        suffixes = _select_suffixes(args, inventory)
    except KeyboardInterrupt:
        console.print("\n[yellow]Cancelled.[/yellow]")
        return 130
    items = scan_photos(input_dir, suffixes=suffixes, files=inventory.files)
    if not items:
        console.print(f"[yellow]No matching photos or videos found in {input_dir}[/yellow]")
        return 0

    valid_photos: list[PhotoInfo] = []
    features: list[VisualFeature] = []
    failures: list[str] = []
    for p in items:
        if p.kind != "photo":
            continue
        try:
            thumb_bytes = make_thumbnail(p.path, thumbs_dir / p.thumb_name, max_size=args.max_size)
            features.append(extract_visual_feature(thumb_bytes))
            valid_photos.append(p)
        except (OSError, ValueError) as exc:
            failures.append(p.name)
            console.print(f"[red]Skipping unreadable image {p.name}:[/red] {exc}")

    photos = valid_photos
    videos = [v for v in items if v.kind == "video"]
    if not photos and not videos:
        console.print(f"[red]Error:[/red] No readable photos found in {input_dir}")
        return 1

    tools = find_tools() if videos else None
    if videos and tools is None:
        console.print(f"[yellow]Warning:[/yellow] {INSTALL_HINT}")
    try:
        video_frames, unreadable = _prepare_videos(
            videos, tools, thumbs_dir, frames_dir, args.max_size
        )
    except KeyboardInterrupt:
        console.print("\n[yellow]Cancelled.[/yellow]")
        return 130

    clusters = (
        cluster_photos(
            photos,
            features,
            session_gap_seconds=args.session_gap,
            sim_threshold=args.sim_threshold,
        )
        if photos
        else []
    )
    video_groups = cluster_videos(videos, video_frames, first_cluster_id=len(clusters))
    multi_clusters = [c for c in clusters if len(c) > 1]
    found = (
        f"Found [bold]{len(photos)}[/bold] photos in [cyan]{input_dir}[/cyan] "
        f"([bold]{len(multi_clusters)}[/bold] visual groups + "
        f"[bold]{len(clusters) - len(multi_clusters)}[/bold] singletons)"
    )
    if videos:
        retakes = sum(1 for g in video_groups if len(g) > 1)
        found += f" and [bold]{len(videos)}[/bold] videos ([bold]{retakes}[/bold] retake groups)"
    console.print(found)

    cached_by_cluster: dict[str, list[dict[str, Any]]] = {}
    prev_input_tokens = 0
    if results_path.exists() and not args.force:
        try:
            loaded_clusters, loaded_tokens, cached_model = _load_cache(results_path)
        except CacheError as exc:
            console.print(
                f"[red]Error:[/red] {exc}\n"
                "Fix or move the file, or pass --force to re-evaluate everything (re-bills the API)."
            )
            return 1
        if cached_model and cached_model != args.model:
            console.print(
                f"[yellow]Cached results used model {cached_model!r}, ignoring cache for {args.model!r}.[/yellow]"
            )
        else:
            cached_by_cluster = loaded_clusters
            prev_input_tokens = loaded_tokens
    prev_by_name = {rec["name"]: rec for group in cached_by_cluster.values() for rec in group}

    records: dict[str, dict[str, Any]] = {}
    cached_names: set[str] = set()

    def from_cache(cluster: list[MediaInfo]) -> bool:
        cached_group = cached_by_cluster.get(cluster_cache_key(p.name for p in cluster))
        if not cached_group or len(cached_group) != len(cluster):
            return False
        by_name = {rec["name"]: dict(rec) for rec in cached_group}
        if not all(p.name in by_name for p in cluster):
            return False
        if any(rec.get("evaluation_status") == "failed" for rec in by_name.values()):
            return False  # retry clips that could not be evaluated last time
        for p in cluster:
            rec = by_name[p.name]
            rec["cluster_id"] = p.cluster_id
            has_thumb = p.kind == "photo" or (thumbs_dir / p.thumb_name).exists()
            rec["thumb_rel"] = f"thumbs/{p.thumb_name}" if has_thumb else ""
            rec["source_path"] = str(p.path)
            if p.kind == "video":
                rec["duration_s"] = p.duration_s
            records[p.name] = rec
            cached_names.add(p.name)
        return True

    def add_manual(cluster: list[MediaInfo], note: str, status: str) -> None:
        for clip in cluster:
            rec = manual_video_record(
                clip, cluster, note, status, (thumbs_dir / clip.thumb_name).exists()
            )
            prev = prev_by_name.get(clip.name)
            if prev and prev.get("evaluation_status") in ("manual_only", "failed"):
                rec["decision"] = "reject" if prev.get("decision") == "reject" else "keep"
            records[clip.name] = rec

    todo_clusters = [c for c in clusters if not from_cache(c)]
    todo_videos: list[list[MediaInfo]] = []
    for group in video_groups:
        if from_cache(group):
            continue
        if tools is None:
            add_manual(group, "Kept (ffmpeg not installed)", "failed")
        elif any(c.name in unreadable for c in group):
            add_manual(group, "Kept (unreadable video)", "failed")
        elif len(group) == 1:
            add_manual(group, "Kept (standalone video)", "manual_only")
        elif any(c.duration_s is None or c.duration_s > MAX_AI_CLIP_SECONDS for c in group):
            add_manual(group, "Kept (over 60s)", "manual_only")
        else:
            todo_videos.append(group)
    if cached_names:
        console.print(
            f"[dim]Loaded {len(cached_names)} cached evaluations from {results_path}[/dim]"
        )

    if args.dry_run:
        est_tokens = sum(
            len(c) * EST_TOKENS_PER_IMAGE + EST_TEXT_TOKENS_PER_CLUSTER for c in todo_clusters
        )
        console.print(
            f"[dim]Dry run: would make {len(todo_clusters)} cluster calls "
            f"({len(clusters) - len(todo_clusters)} cached) "
            f"(~{est_tokens:,} photo input tokens, ~${estimate_cost_usd(est_tokens):.4f} on {args.model}).[/dim]"
        )
        if videos:
            clips = sum(len(g) for g in todo_videos)
            seconds = sum(c.duration_s or 0.0 for g in todo_videos for c in g)
            manual = sum(
                1
                for v in videos
                if v.name in records and records[v.name].get("evaluation_status") != "evaluated"
            )
            console.print(
                f"[dim]Videos: would send {len(todo_videos)} retake groups ({clips} clips, "
                f"{_fmt_duration(seconds)} total) as muted low-res proxies; "
                f"{manual} videos kept for manual review. Video token cost is billed by clip "
                "length and is not estimated here.[/dim]"
            )
        return 0

    usage = UsageStats()
    interrupted = False

    if todo_clusters or todo_videos:
        try:
            client = create_client(api_key=_read_api_key(args))
        except KeyboardInterrupt:
            console.print("\n[yellow]Cancelled.[/yellow]")
            return 130
        except (OSError, RuntimeError) as exc:
            console.print(f"[red]Error:[/red] {exc}")
            return 1

        def on_cluster_done(
            cluster: list[MediaInfo], result: tuple[list[dict[str, Any]], int]
        ) -> None:
            recs, tokens = result
            for rec in recs:
                records[rec["name"]] = rec
            usage.input_tokens += tokens
            usage.api_calls += 1

        def on_cluster_failed(cluster: list[MediaInfo], exc: Exception) -> None:
            label = cluster[0].name if len(cluster) == 1 else f"group #{cluster[0].cluster_id + 1}"
            failures.append(label)
            console.print(f"[red]Failed on {label}:[/red] {exc}")

        def judge_videos(group: list[MediaInfo]) -> tuple[list[dict[str, Any]], int] | str:
            assert tools is not None
            try:
                proxies = [make_proxy(c, proxies_dir, tools) for c in group]
            except (VideoToolError, OSError) as exc:
                return f"proxy failed: {exc}"
            if serialized_size([len(p) for p in proxies]) > REQUEST_BUDGET_BYTES:
                return "over budget"
            return judge_video_cluster(client, group, proxies, args.model)

        def on_video_done(
            group: list[MediaInfo], result: tuple[list[dict[str, Any]], int] | str
        ) -> None:
            if isinstance(result, str):
                status = "failed" if result.startswith("proxy failed") else "manual_only"
                add_manual(group, "Kept (manual review)", status)
                if status == "failed":
                    console.print(f"[yellow]{group[0].name}: {result} (kept for manual review)")
                return
            on_cluster_done(group, result)

        def on_video_failed(group: list[MediaInfo], exc: Exception) -> None:
            on_cluster_failed(group, exc)
            add_manual(group, "Kept (AI review failed)", "failed")

        try:
            if todo_clusters:
                _run_parallel(
                    "Evaluating groups",
                    [
                        (
                            c,
                            lambda c=c: judge_cluster(
                                client, c, thumbs_dir, args.max_size, args.model
                            ),
                        )
                        for c in todo_clusters
                    ],
                    args.workers,
                    on_cluster_done,
                    on_cluster_failed,
                )
            if todo_videos:
                _run_parallel(
                    "Evaluating video retakes",
                    [(g, lambda g=g: judge_videos(g)) for g in todo_videos],
                    min(VIDEO_WORKERS, args.workers),
                    on_video_done,
                    on_video_failed,
                )
        except KeyboardInterrupt:
            interrupted = True
            console.print("[yellow]Interrupted, saving completed evaluations...[/yellow]")

    all_items = sorted([*photos, *videos], key=lambda x: (x.captured_at, x.name.lower()))
    ordered = [records[p.name] for p in all_items if p.name in records]
    if interrupted and usage.api_calls == 0 and results_path.exists():
        console.print(
            "[yellow]No new evaluations completed; kept existing results.json untouched.[/yellow]"
        )
        return 130

    total_input_tokens = prev_input_tokens + usage.input_tokens
    payload = {
        "run_id": f"{input_dir.name}-{len(ordered)}",
        "source_dir": str(input_dir),
        "model": args.model,
        "input_tokens": total_input_tokens,
        "estimated_cost_usd": round(estimate_cost_usd(total_input_tokens), 6),
        "photos": ordered,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_json(results_path, payload)
    html_path = write_review_html(out_dir, payload)

    if interrupted:
        console.print(
            f"Saved {len(ordered)} evaluations to [cyan]{results_path}[/cyan]. Re-run to continue."
        )
        return 130

    def stage() -> int:
        return _stage_keeps(ordered, input_dir, upload_dir, managed_upload, args.symlink)

    if args.no_review:
        try:
            staged = 0 if args.no_stage else stage()
        except InsufficientSpaceError as exc:
            console.print(f"[red]Error:[/red] {exc}")
            return 1
    else:
        try:
            staged = _live_review(
                args, input_dir, out_dir, thumbs_dir, results_path, payload, upload_dir, stage
            )
        except KeyboardInterrupt:
            console.print(
                "[yellow]Review cancelled. Nothing was staged; AI picks are saved in "
                f"{results_path}. Re-run to review again.[/yellow]"
            )
            return 130

    keep_names = [rec["name"] for rec in ordered if rec["decision"] == "keep"]
    reject_names = [rec["name"] for rec in ordered if rec["decision"] != "keep"]

    table = Table(title=f"Cull Summary — {input_dir.name}")
    table.add_column("Bucket", style="bold")
    table.add_column("Count", justify="right")
    table.add_row("[green]Keep[/green]", str(len(keep_names)))
    table.add_row("[red]Reject[/red]", str(len(reject_names)))
    table.add_row("Total", str(len(ordered)))
    console.print(table)

    console.print(
        f"API calls this run: [bold]{usage.api_calls}[/bold] · "
        f"Input tokens: [bold]{usage.input_tokens:,}[/bold] (${usage.estimated_cost_usd:.4f}) · "
        f"Total incl. cache: [bold]${estimate_cost_usd(total_input_tokens):.4f}[/bold]"
    )
    console.print(f"Review gallery: [cyan]{html_path}[/cyan]")
    if not args.no_stage:
        mode = "symlinked" if args.symlink else "copied"
        console.print(f"Ready to upload ({staged} {mode}): [green]{upload_dir}[/green]")

    if args.open and args.no_review:
        webbrowser.open(html_path.as_uri())

    if failures:
        console.print(
            f"[red]{len(failures)} evaluation(s) failed.[/red] Re-run to retry only those."
        )
        return 1
    return 0


def _live_review(
    args: argparse.Namespace,
    input_dir: Path,
    out_dir: Path,
    thumbs_dir: Path,
    results_path: Path,
    payload: dict[str, Any],
    upload_dir: Path,
    stage: Callable[[], int],
) -> int:
    """Serve the gallery on 127.0.0.1, wait for Finish, then persist picks and stage Keeps."""
    photos: list[dict[str, Any]] = payload["photos"]
    staged = 0

    def on_finish(keep: list[str]) -> dict[str, Any]:
        nonlocal staged
        keep_set = set(keep)
        for rec in photos:
            rec["decision"] = "keep" if rec["name"] in keep_set else "reject"
        _write_json(results_path, payload)
        write_review_html(out_dir, payload)
        if args.no_stage:
            return {"saved": len(keep_set), "dest": None}
        staged = stage()
        reveal_folder(upload_dir)
        return {"saved": staged, "dest": str(upload_dir)}

    media = {}
    for rec in photos:
        if rec.get("kind") == "video" and (src := _safe_child(input_dir, rec["name"])):
            media[rec["name"]] = src
    server = ReviewServer(
        lambda live: render_review_html(payload, live),
        thumbs_dir,
        [rec["name"] for rec in photos],
        on_finish,
        media_files=media,
    )
    try:
        server.start()
        console.print(
            f"Review in your browser: [cyan]{server.url}[/cyan]\n"
            "[dim]Click Finish when done, or press Ctrl-C to cancel.[/dim]"
        )
        webbrowser.open(server.url)
        server.wait()
    finally:
        server.close()
    return staged


def _cmd_export(args: argparse.Namespace) -> int:
    picks_path = Path(args.picks_json).expanduser().resolve()
    try:
        data = json.loads(picks_path.read_text(encoding="utf-8"))
        source = args.source_dir or data.get("source_dir")
        if not source:
            raise ValueError("no source_dir in picks.json; pass --source-dir")
        names = [str(n) for n in data.get("keep", [])]
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        console.print(f"[red]Error:[/red] Invalid picks file {picks_path}: {exc}")
        return 1

    source_dir = Path(source).expanduser().resolve()
    if not source_dir.is_dir():
        console.print(f"[red]Error:[/red] Source directory not found: {source_dir}")
        return 1

    dest_dir = Path(args.out).expanduser().resolve()
    if dest_dir == source_dir:
        console.print(
            "[red]Error:[/red] Destination folder cannot be the same as source directory."
        )
        return 1
    try:
        count, skipped = _stage_files(names, source_dir, dest_dir, symlink=args.symlink)
    except InsufficientSpaceError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        return 1
    mode = "symlinked" if args.symlink else "copied"
    console.print(f"[green]Exported {count} files ({mode}) to {dest_dir}[/green]")
    if skipped:
        console.print(
            f"[yellow]Skipped {len(skipped)} missing or invalid names: {', '.join(skipped[:5])}[/yellow]"
        )
        return 1
    return 0


def _cmd_auth(args: argparse.Namespace) -> int:
    if args.clear:
        if clear_api_key():
            console.print("[green]Removed saved Gemini API key.[/green]")
        else:
            console.print("[dim]No saved Gemini API key found.[/dim]")
        return 0

    if args.api_key:
        key = args.api_key.strip()
    elif args.api_key_file:
        try:
            key = Path(args.api_key_file).expanduser().read_text(encoding="utf-8").strip()
        except OSError as exc:
            console.print(f"[red]Error:[/red] {exc}")
            return 1
    elif sys.stdin.isatty():
        console.print("Get a Gemini API key at [link]https://aistudio.google.com/apikey[/link]")
        try:
            key = getpass.getpass("Gemini API key (input hidden): ").strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[yellow]Cancelled.[/yellow]")
            return 130
    else:
        console.print(
            "[red]Error:[/red] Pass --api-key / --api-key-file, or run in an interactive terminal."
        )
        return 1

    if not key:
        console.print("[red]Error:[/red] API key cannot be empty.")
        return 1

    saved = save_api_key(key)
    console.print(f"[green]Saved API key to {saved}[/green]")
    return 0


def _ext_arg(value: str) -> frozenset[str]:
    try:
        return normalize_suffixes([value])
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _positive_int(value: str) -> int:
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return n


def _non_negative_float(value: str) -> float:
    x = float(value)
    if not math.isfinite(x) or x < 0:
        raise argparse.ArgumentTypeError("must be a finite number >= 0")
    return x


def _unit_float(value: str) -> float:
    x = float(value)
    if not math.isfinite(x) or not 0 <= x <= 1:
        raise argparse.ArgumentTypeError("must be between 0 and 1")
    return x


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="keepshot",
        description="Keep-by-default photo and video deduplication powered by Gemini Decision 2.",
    )
    sub = parser.add_subparsers(dest="command")

    p_run = sub.add_parser(
        "run", help="Deduplicate and cull photos and videos in a folder and build a review gallery."
    )
    _add_run_args(p_run)

    p_exp = sub.add_parser("export", help="Copy or symlink Keep picks from an exported picks.json.")
    p_exp.add_argument("picks_json", help="Path to picks.json exported from review.html.")
    p_exp.add_argument("--out", required=True, help="Destination folder for selected photos.")
    p_exp.add_argument("--source-dir", help="Override source_dir recorded in picks.json.")
    p_exp.add_argument("--symlink", action="store_true", help="Symlink instead of copying files.")

    p_auth = sub.add_parser("auth", help="Save or clear your Gemini API key.")
    p_auth.add_argument("--clear", action="store_true", help="Remove the saved API key.")
    p_auth.add_argument("--api-key", help="Gemini API key to save.")
    p_auth.add_argument("--api-key-file", help="Path to file containing Gemini API key to save.")

    return parser


def _add_run_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("input_dir", help="Camera folder to cull (e.g. /Volumes/NO NAME/DCIM/121_FUJI).")
    p.add_argument("--out", help="Output folder (default: ./keepshot_output/<folder_name>).")
    p.add_argument(
        "--model", default=DEFAULT_MODEL, help=f"Gemini Decision model (default: {DEFAULT_MODEL})."
    )
    p.add_argument(
        "--session-gap",
        type=_non_negative_float,
        default=DEFAULT_SESSION_GAP_SECONDS,
        help=f"Max seconds between shots in the same visual session (default: {DEFAULT_SESSION_GAP_SECONDS:g}).",
    )
    p.add_argument(
        "--sim-threshold",
        type=_unit_float,
        default=DEFAULT_SIM_THRESHOLD,
        help=f"Visual similarity threshold (0-1) to group retakes (default: {DEFAULT_SIM_THRESHOLD}).",
    )
    p.add_argument(
        "--max-size",
        type=_positive_int,
        default=1024,
        help="Max thumbnail edge in px sent to API (default: 1024).",
    )
    p.add_argument(
        "--workers", type=_positive_int, default=8, help="Concurrent API requests (default: 8)."
    )
    p.add_argument("--recursive", action="store_true", help="Scan subdirectories too.")
    p.add_argument(
        "--ext",
        action="append",
        type=_ext_arg,
        metavar="EXT",
        help="Only scan specific formats, e.g. --ext jpg or --ext jpg,mov (no prompt). "
        "By default an interactive run asks when several formats are present; "
        "unattended runs scan photos only.",
    )
    p.add_argument(
        "--dest",
        help=f"Stage Keep JPGs into <dest>/<folder_name>/ instead of <out>/to_upload/ "
        f"(default: ${UPLOAD_DIR_ENV}).",
    )
    p.add_argument(
        "--no-review",
        action="store_true",
        help="Skip the browser review and stage the AI picks right away.",
    )
    p.add_argument("--no-stage", action="store_true", help="Do not copy/symlink Keep files.")
    p.add_argument("--symlink", action="store_true", help="Symlink instead of copying Keep files.")
    p.add_argument(
        "--force",
        action="store_true",
        help="Re-evaluate all groups instead of using cached results.json.",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Cluster photos and estimate cost without calling the API.",
    )
    p.add_argument(
        "--open",
        action="store_true",
        help="With --no-review, open the static review.html when done.",
    )
    p.add_argument("--api-key", help="Gemini API key (defaults to GEMINI_API_KEY env var).")
    p.add_argument("--api-key-file", help="Path to file containing Gemini API key.")


def main(argv: list[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] not in ("run", "export", "auth", "-h", "--help"):
        args_list = ["run", *args_list]

    parser = build_parser()
    args = parser.parse_args(args_list)
    if args.command == "run":
        return _cmd_run(args)
    if args.command == "export":
        return _cmd_export(args)
    if args.command == "auth":
        return _cmd_auth(args)
    parser.print_help()
    return 0
