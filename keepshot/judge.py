"""Gemini Decision 1 keep-by-default photo deduplication and culling logic."""

from __future__ import annotations

import base64
import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from google import genai

from .exif import PhotoInfo, make_thumbnail

DEFAULT_MODEL = "gemini-decision-1"
USD_PER_MILLION_INPUT_TOKENS = 0.10  # gemini-decision-1; output tokens are free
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


def judge_cluster(
    client: genai.Client,
    cluster: list[PhotoInfo],
    thumbs_dir: Path,
    max_size: int = 1024,
    model: str = DEFAULT_MODEL,
) -> tuple[list[dict[str, Any]], int]:
    """Evaluate a 1..N visual cluster in a single Gemini Decision 1 call.

    Each photo gets its own independent `choice` question conditioned on the entire
    cluster, so distinct dishes/products can all be kept while redundant retakes of
    the exact same subject are dropped.
    """
    is_multi = len(cluster) > 1
    content: list[dict[str, Any]] = []
    questions: dict[str, dict[str, Any]] = {}

    if is_multi:
        content.append(
            {
                "type": "text",
                "text": (
                    f"These {len(cluster)} photos were taken in the same session and may contain "
                    "retakes of the same subject OR different dishes/products/moments.\n"
                    "User's culling philosophy: KEEP BY DEFAULT. Only drop redundant near-duplicates "
                    "or genuinely unusable mistakes.\n"
                    "- Keep EVERY distinct dish, product, package, label, angle, or meal progression. "
                    "Different items on the same table or counter are NEVER duplicates.\n"
                    "- Keep interesting, funny, or intentional candid moments (e.g. a pet entering the frame).\n"
                    "- For near-identical retakes of the EXACT same subject and framing, KEEP ONLY the single "
                    "best-composed, sharpest frame (tie-break if visually equal: prefer the later/higher-numbered shot) "
                    "and mark the redundant retakes drop_duplicate."
                ),
            }
        )
    else:
        content.append(
            {
                "type": "text",
                "text": (
                    "User's culling philosophy: KEEP BY DEFAULT for a personal Google Photos library. "
                    "Keep every decent, distinct, or interesting/funny/candid photo (including pets entering the frame). "
                    "Only drop genuinely unusable technical mistakes (severe unintentional blur with no charm, "
                    "accidental floor/pocket shot, or completely ruined exposure)."
                ),
            }
        )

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
        if is_multi:
            questions[f"photo_{idx}"] = {
                "type": "choice",
                "instructions": (
                    f"For Photo {idx} ({photo.name}) in this group, should it be kept, dropped as a redundant duplicate "
                    "of another better/later photo of the exact same subject in this group, or dropped as unusable?"
                ),
                "criteria": {
                    "keep": (
                        "Keep: distinct dish/product/package/angle, interesting/funny/pet candid moment, "
                        "OR the single best-framed, sharpest frame (prefer latest on tie) among near-identical retakes."
                    ),
                    "drop_duplicate": (
                        "Drop duplicate: redundant near-identical retake of the EXACT same subject and framing "
                        "as another sharper, better-framed, or later photo in this group (with no new interesting element)."
                    ),
                    "drop_bad": (
                        "Drop unusable: severe unintentional blur/missed focus with no charm, "
                        "accidental pocket/floor shot, or completely ruined exposure."
                    ),
                },
            }
        else:
            questions[f"photo_{idx}"] = {
                "type": "choice",
                "instructions": f"Should Photo {idx} ({photo.name}) be kept or dropped as genuinely unusable?",
                "criteria": {
                    "keep": "Keep by default: usable personal photo, food/product shot, or interesting/funny/pet candid.",
                    "drop_bad": (
                        "Drop unusable: severe unintentional blur with no charm, "
                        "accidental floor/pocket shot, or completely ruined exposure."
                    ),
                },
            }

    response = client.decisions.create(model=model, input=content, questions=questions)
    tokens = _extract_input_tokens(response)
    keys = [f"photo_{i}" for i in range(1, len(cluster) + 1)]
    answers = _answers(response, *keys)

    records: list[dict[str, Any]] = []
    for photo, ans in zip(cluster, answers, strict=True):
        probs = {k: round(float(v), 4) for k, v in (ans.probabilities or {}).items()}
        choice = str(ans.choice)
        keep_prob = probs.get("keep", 0.0)
        decision = "keep" if (choice == "keep" or keep_prob >= BORDERLINE_KEEP_PROB) else "reject"
        records.append(
            {
                "name": photo.name,
                "source_path": str(photo.path),
                "thumb_rel": f"thumbs/{photo.thumb_name}",
                "captured_at": photo.captured_at.isoformat(timespec="seconds"),
                "size_bytes": photo.size_bytes,
                "cluster_id": photo.cluster_id,
                "cluster_members": [p.name for p in cluster],
                "choice": choice,
                "keep_prob": keep_prob,
                "dup_prob": probs.get("drop_duplicate", 0.0),
                "bad_prob": probs.get("drop_bad", 0.0),
                "confidence": round(float(ans.confidence or 0.0), 4),
                "decision": decision,
                "note": _format_note(choice if decision == "reject" else "keep", probs),
            }
        )

    # Symmetry safety net: never drop EVERY frame of a multi-photo cluster as duplicate
    # unless every frame is genuinely unusable (`drop_bad`).
    if is_multi and not any(r["decision"] == "keep" for r in records):
        candidates = [r for r in records if r["choice"] != "drop_bad"]
        if candidates:
            _, best = max(enumerate(candidates), key=lambda x: (x[1]["keep_prob"], x[0]))
            best["decision"] = "keep"
            best["note"] = "Kept (best frame in group)"

    return records, tokens
