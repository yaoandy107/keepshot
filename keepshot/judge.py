"""Gemini Decision 2 keep-by-default photo deduplication and culling logic."""

from __future__ import annotations

import base64
import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from google import genai

from .exif import PhotoInfo, make_thumbnail

DEFAULT_MODEL = "gemini-decision-2"
USD_PER_MILLION_INPUT_TOKENS = 0.10  # gemini-decision-2; output tokens are free
API_ATTEMPTS = 5  # SDK-level retries (incl. first call) on 408/409/429/5xx and network errors

# Borderline photos default to Keep so the user never loses a photo they might want.
BORDERLINE_KEEP_PROB = 0.40


@dataclass
class UsageStats:
    input_tokens: int = 0
    api_calls: int = 0

    @property
    def estimated_cost_usd(self) -> float:
        return estimate_cost_usd(self.input_tokens)


def estimate_cost_usd(input_tokens: int) -> float:
    return (input_tokens / 1_000_000) * USD_PER_MILLION_INPUT_TOKENS


def create_client(api_key: str | None = None) -> genai.Client:
    key = api_key or os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError(
            "GEMINI_API_KEY is not set. Run 'keepshot auth', export GEMINI_API_KEY, "
            "or pass --api-key / --api-key-file."
        )
    return genai.Client(
        api_key=key,
        http_options={
            "api_version": "v1beta",
            "timeout": 60_000,
            "retry_options": {"attempts": API_ATTEMPTS},
        },
    )


def _extract_input_tokens(response: Any) -> int:
    usage = getattr(response, "usage", None)
    if not usage:
        return 0
    for attr in ("total_input_tokens", "input_tokens", "prompt_token_count", "total_tokens"):
        val = getattr(usage, attr, None)
        if isinstance(val, int) and val > 0:
            return val
    return 0


def _answers(response: Any, *keys: str) -> list[Any]:
    """Return the requested answers or raise a readable error (e.g. a blocked prompt)."""
    answers = getattr(response, "answers", None) or {}
    missing = [k for k in keys if answers.get(k) is None]
    if missing:
        feedback = getattr(response, "prompt_feedback", None)
        detail = f" (prompt_feedback: {feedback})" if feedback else ""
        raise ValueError(f"Response missing answers for {', '.join(missing)}{detail}")
    return [answers[k] for k in keys]


def cluster_cache_key(names: Iterable[str]) -> str:
    """Order-independent results.json cache key for a cluster's member names."""
    return "\0".join(sorted(names))


def _format_note(choice: str, probs: dict[str, float]) -> str:
    if choice == "drop_duplicate":
        return f"Duplicate ({probs.get('drop_duplicate', 0.0):.0%})"
    if choice == "drop_bad":
        return f"Unusable ({probs.get('drop_bad', 0.0):.0%})"
    return f"Keep ({probs.get('keep', 0.0):.0%})"


# Shared, general visual criteria (any camera roll: travel, people, street, food, pets, daily life).
KEEP_CRITERION = (
    "Shows a distinct subject, composition, angle, expression, or moment not covered by "
    "another item in the group, or is the best version among near-identical retakes."
)
DUPLICATE_CRITERION = (
    "Near-identical retake of the same subject and framing as another item in the group "
    "that is sharper or better composed, and adds nothing new."
)
BAD_CRITERION = (
    "Obvious technical failure: severe unintentional motion blur, missed focus on the main "
    "subject, accidental floor/pocket/lens-cap framing, or severely over/underexposed."
)

PHOTO_GROUP_CONTEXT = (
    "These {n} photos were taken close together in time and look similar. Some may be "
    "retakes of the same shot; others may show different subjects or moments.\n"
    "Policy: keep by default. Drop only redundant retakes or obvious technical failures. "
    "Judge each photo only by what is visible. If retakes are equally good, keep the later one."
)
PHOTO_SINGLE_CONTEXT = (
    "Policy: keep by default. Drop this photo only if it is an obvious technical failure. "
    "Judge only by what is visible."
)

VIDEO_GROUP_CONTEXT = (
    "These {n} short video clips were recorded close together in time and look similar. "
    "Some may be retakes of the same shot; others may show different moments.\n"
    "The clips are low-resolution, low-frame-rate previews with NO audio track: do not "
    "judge or assume anything about speech, sound, or audio quality.\n"
    "Compare camera steadiness, framing, focus, whether the action is complete, and "
    "interruptions (people walking through, obstructions, abrupt cuts).\n"
    "Do NOT prefer a clip because it was recorded later; a later take can be worse.\n"
    "Policy: keep by default. Keep every clip that shows a distinct moment, and keep a clip "
    "whenever you are uncertain."
)
VIDEO_BAD_CRITERION = (
    "Obvious technical failure: accidental recording (floor, pocket, or covered lens), "
    "badly out of focus throughout, severely over/underexposed, or so shaky the subject "
    "cannot be followed."
)


def _photo_questions(name: str, idx: int, is_multi: bool) -> dict[str, Any]:
    if is_multi:
        return {
            "type": "choice",
            "instructions": f"Decide what to do with Photo {idx} ({name}).",
            "criteria": {
                "keep": KEEP_CRITERION,
                "drop_duplicate": DUPLICATE_CRITERION,
                "drop_bad": BAD_CRITERION,
            },
        }
    return {
        "type": "choice",
        "instructions": f"Decide what to do with Photo {idx} ({name}).",
        "criteria": {
            "keep": "Usable photo with no obvious technical failure.",
            "drop_bad": BAD_CRITERION,
        },
    }


def _make_records(
    items: list[PhotoInfo],
    answers: list[Any],
    prefer_later_on_tie: bool,
    extra: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Turn per-item answers into results.json records and apply the keep-by-default rules."""
    records: list[dict[str, Any]] = []
    for item, ans in zip(items, answers, strict=True):
        probs = {k: round(float(v), 4) for k, v in (ans.probabilities or {}).items()}
        choice = str(ans.choice)
        keep_prob = probs.get("keep", 0.0)
        decision = "keep" if (choice == "keep" or keep_prob >= BORDERLINE_KEEP_PROB) else "reject"
        rec = {
            "name": item.name,
            "source_path": str(item.path),
            "thumb_rel": f"thumbs/{item.thumb_name}",
            "captured_at": item.captured_at.isoformat(timespec="seconds"),
            "size_bytes": item.size_bytes,
            "cluster_id": item.cluster_id,
            "cluster_members": [p.name for p in items],
            "choice": choice,
            "keep_prob": keep_prob,
            "dup_prob": probs.get("drop_duplicate", 0.0),
            "bad_prob": probs.get("drop_bad", 0.0),
            "confidence": round(float(ans.confidence or 0.0), 4),
            "decision": decision,
            "note": _format_note(choice if decision == "reject" else "keep", probs),
        }
        rec.update(extra or {})
        records.append(rec)

    # Symmetry safety net: never drop EVERY item of a multi-item group as duplicate
    # unless every item is genuinely unusable (`drop_bad`).
    if len(items) > 1 and not any(r["decision"] == "keep" for r in records):
        candidates = [r for r in records if r["choice"] != "drop_bad"]
        if candidates:
            if prefer_later_on_tie:
                _, best = max(enumerate(candidates), key=lambda x: (x[1]["keep_prob"], x[0]))
            else:  # highest keep_prob, first on tie
                best = max(candidates, key=lambda r: r["keep_prob"])
            best["decision"] = "keep"
            best["note"] = (
                "Kept (best frame in group)"
                if prefer_later_on_tie
                else ("Kept (best take in group)")
            )
    return records


def judge_cluster(
    client: genai.Client,
    cluster: list[PhotoInfo],
    thumbs_dir: Path,
    max_size: int = 1024,
    model: str = DEFAULT_MODEL,
) -> tuple[list[dict[str, Any]], int]:
    """Evaluate a 1..N visual photo cluster in a single Gemini Decision 2 call.

    Each photo gets its own independent `choice` question conditioned on the entire
    cluster, so distinct subjects can all be kept while redundant retakes are dropped.
    """
    is_multi = len(cluster) > 1
    context = PHOTO_GROUP_CONTEXT.format(n=len(cluster)) if is_multi else PHOTO_SINGLE_CONTEXT
    content: list[dict[str, Any]] = [{"type": "text", "text": context}]
    questions: dict[str, dict[str, Any]] = {}

    for idx, photo in enumerate(cluster, start=1):
        thumb_bytes = make_thumbnail(photo.path, thumbs_dir / photo.thumb_name, max_size=max_size)
        ts = photo.captured_at.isoformat(timespec="seconds")
        content.append({"type": "text", "text": f"Photo {idx} ({photo.name}, {ts}):"})
        content.append(
            {
                "type": "image",
                "data": base64.b64encode(thumb_bytes).decode("ascii"),
                "mime_type": "image/jpeg",
            }
        )
        questions[f"photo_{idx}"] = _photo_questions(photo.name, idx, is_multi)

    response = client.decisions.create(model=model, input=content, questions=questions)
    tokens = _extract_input_tokens(response)
    answers = _answers(response, *questions)
    records = _make_records(cluster, answers, prefer_later_on_tie=True)
    for rec in records:
        rec["kind"] = "photo"
        rec["evaluation_status"] = "evaluated"
    return records, tokens


def judge_video_cluster(
    client: genai.Client,
    cluster: list[PhotoInfo],
    proxies: list[bytes],
    model: str = DEFAULT_MODEL,
) -> tuple[list[dict[str, Any]], int]:
    """Evaluate a group of 2..N short video retakes from their muted MP4 proxies in one call.

    Clips are labelled by position only (no timestamps) so the model cannot favor later takes.
    """
    if len(cluster) < 2 or len(cluster) != len(proxies):
        raise ValueError("judge_video_cluster needs >= 2 clips with one proxy each")
    content: list[dict[str, Any]] = [
        {"type": "text", "text": VIDEO_GROUP_CONTEXT.format(n=len(cluster))}
    ]
    questions: dict[str, dict[str, Any]] = {}
    for idx, (clip, proxy) in enumerate(zip(cluster, proxies, strict=True), start=1):
        dur = f"{clip.duration_s:.1f}s" if clip.duration_s else "unknown length"
        content.append({"type": "text", "text": f"Clip {idx} ({dur}):"})
        content.append(
            {
                "type": "video",
                "mime_type": "video/mp4",
                "data": base64.b64encode(proxy).decode("ascii"),
                "resolution": "low",
            }
        )
        questions[f"clip_{idx}"] = {
            "type": "choice",
            "instructions": f"Decide what to do with Clip {idx}.",
            "criteria": {
                "keep": (
                    "Shows a distinct moment or action not covered by another clip, is the "
                    "best take among near-identical retakes, or the choice is uncertain."
                ),
                "drop_duplicate": (
                    "Clearly redundant retake of the same moment and framing as another clip "
                    "in the group that is steadier, better framed, sharper, or more complete."
                ),
                "drop_bad": VIDEO_BAD_CRITERION,
            },
        }

    response = client.decisions.create(model=model, input=content, questions=questions)
    tokens = _extract_input_tokens(response)
    answers = _answers(response, *questions)
    extra = {"kind": "video", "evaluation_status": "evaluated"}
    records = _make_records(cluster, answers, prefer_later_on_tie=False, extra=extra)
    for rec, clip in zip(records, cluster, strict=True):
        rec["duration_s"] = clip.duration_s
    return records, tokens


def manual_video_record(
    clip: PhotoInfo,
    cluster: list[PhotoInfo],
    note: str,
    status: str,
    has_poster: bool,
) -> dict[str, Any]:
    """A Keep record for a video that was not sent to Gemini (still playable and rejectable)."""
    return {
        "name": clip.name,
        "source_path": str(clip.path),
        "thumb_rel": f"thumbs/{clip.thumb_name}" if has_poster else "",
        "captured_at": clip.captured_at.isoformat(timespec="seconds"),
        "size_bytes": clip.size_bytes,
        "cluster_id": clip.cluster_id,
        "cluster_members": [c.name for c in cluster],
        "choice": "keep",
        "keep_prob": None,
        "dup_prob": None,
        "bad_prob": None,
        "confidence": None,
        "decision": "keep",
        "note": note,
        "kind": "video",
        "duration_s": clip.duration_s,
        "evaluation_status": status,
    }
