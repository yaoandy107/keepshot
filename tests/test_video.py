"""Video metadata, retake grouping, Gemini video payloads, and the end-to-end video path."""

import base64
import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import FakeClient, FakeDecisions, make_jpg, make_video, needs_ffmpeg

from keepshot import cli
from keepshot.cli import main
from keepshot.exif import PhotoInfo, cluster_videos
from keepshot.judge import judge_video_cluster
from keepshot.video import _parse_probe, parse_creation_time

T0 = datetime(2026, 11, 22, 10, 0, 0)


def _local(dt_utc: datetime) -> datetime:
    return dt_utc.replace(tzinfo=UTC).astimezone().replace(tzinfo=None)


def test_creation_time_is_normalized_to_naive_local_time():
    assert parse_creation_time("2026-11-22T02:00:00.000000Z") == _local(datetime(2026, 11, 22, 2))
    with_offset = parse_creation_time("2026-11-22T10:00:00+0800")
    assert with_offset == _local(datetime(2026, 11, 22, 2))
    assert parse_creation_time("2026-11-22T10:00:00") == datetime(2026, 11, 22, 10)
    assert parse_creation_time("1904-01-01T00:00:00Z") is None  # QuickTime epoch placeholder
    assert parse_creation_time("garbage") is None
    assert parse_creation_time(None) is None


def test_probe_parsing_prefers_apple_local_date_and_falls_back_to_mtime(tmp_path):
    clip = tmp_path / "A.MOV"
    clip.write_bytes(b"x")
    meta = _parse_probe(
        {
            "format": {
                "duration": "12.5",
                "tags": {
                    "creation_time": "2026-11-22T02:00:05.000000Z",
                    "com.apple.quicktime.creationdate": "2026-11-22T10:00:00+0800",
                },
            }
        },
        clip,
    )
    assert meta.duration_s == 12.5
    assert meta.captured_at == _local(datetime(2026, 11, 22, 2))
    assert meta.has_creation_time

    bare = _parse_probe({"format": {}, "streams": [{"duration": "3.0"}]}, clip)
    assert bare.duration_s == 3.0
    assert not bare.has_creation_time
    assert bare.captured_at == datetime.fromtimestamp(clip.stat().st_mtime)


def _clip(name, start_s, duration):
    return PhotoInfo(
        path=Path(name),
        name=name,
        captured_at=T0 + timedelta(seconds=start_s),
        size_bytes=1,
        kind="video",
        duration_s=duration,
    )


def _feat(*weights):
    vec = list(weights) + [0.0] * (768 - len(weights))
    norm = math.sqrt(sum(v * v for v in vec))
    return ([v / norm for v in vec], [0] * 64)


A, C = _feat(1, 0), _feat(0, 1)
MIX = _feat(1, 1)  # looks like both A and C


def test_video_grouping_uses_end_to_start_gap():
    # B starts 130s after A starts, but only 80s after A ends: still a retake.
    clips = [_clip("A.MOV", 0, 50), _clip("B.MOV", 130, 30), _clip("C.MOV", 300, 10)]
    groups = cluster_videos(clips, [[A] * 3, [A] * 3, [A] * 3])
    assert [[c.name for c in g] for g in groups] == [["A.MOV", "B.MOV"], ["C.MOV"]]


def test_video_grouping_compares_against_anchor_so_scenes_do_not_chain():
    clips = [_clip("A.MOV", 0, 5), _clip("B.MOV", 10, 5), _clip("C.MOV", 20, 5)]
    groups = cluster_videos(clips, [[A] * 3, [MIX] * 3, [C] * 3], first_cluster_id=7)
    assert [[c.name for c in g] for g in groups] == [["A.MOV", "B.MOV"], ["C.MOV"]]
    assert [c.cluster_id for c in clips] == [7, 7, 8]


def test_video_grouping_caps_group_size_and_isolates_unknown_duration():
    clips = [_clip(f"V{i}.MOV", i * 10, 5) for i in range(6)]
    clips.append(_clip("X.MOV", 65, None))
    groups = cluster_videos(clips, [[A] * 3] * 7)
    assert [len(g) for g in groups] == [4, 2, 1]
    assert [c.name for c in groups[-1]] == ["X.MOV"]


def _videos(n):
    return [_clip(f"V{i}.MOV", i * 10, 4.0 + i) for i in range(1, n + 1)]


def test_judge_video_cluster_sends_native_low_res_video_blocks():
    clips = _videos(2)
    client = FakeClient()

    recs, tokens = judge_video_cluster(client, clips, [b"proxy-1", b"proxy-2"])

    call = client.decisions.calls[0]
    videos = [c for c in call["input"] if c["type"] == "video"]
    assert videos == [
        {
            "type": "video",
            "mime_type": "video/mp4",
            "data": base64.b64encode(p).decode("ascii"),
            "resolution": "low",
        }
        for p in (b"proxy-1", b"proxy-2")
    ]
    context = call["input"][0]["text"]
    assert "NO audio" in context
    assert "Do NOT prefer a clip because it was recorded later" in context
    assert "keep a clip whenever you are uncertain" in context
    labels = [c["text"] for c in call["input"][1:] if c["type"] == "text"]
    assert labels == ["Clip 1 (5.0s):", "Clip 2 (6.0s):"]  # no timestamps to anchor on
    assert set(call["questions"]) == {"clip_1", "clip_2"}
    assert set(call["questions"]["clip_1"]["criteria"]) == {"keep", "drop_duplicate", "drop_bad"}
    assert tokens == 1000
    assert [(r["kind"], r["evaluation_status"], r["duration_s"]) for r in recs] == [
        ("video", "evaluated", 5.0),
        ("video", "evaluated", 6.0),
    ]


def _dup(keep):
    return ("drop_duplicate", {"keep": keep, "drop_duplicate": 0.9 - keep, "drop_bad": 0.1})


@pytest.mark.parametrize(
    ("keep_probs", "rescued"),
    [((0.2, 0.2, 0.2), "V1.MOV"), ((0.1, 0.3, 0.2), "V2.MOV")],
)
def test_video_symmetry_rescue_never_favors_later_takes(keep_probs, rescued):
    choices = {f"clip_{i}": _dup(k) for i, k in enumerate(keep_probs, start=1)}
    client = FakeClient(FakeDecisions(choices=choices))

    recs, _ = judge_video_cluster(client, _videos(3), [b"a", b"b", b"c"])

    assert [r["name"] for r in recs if r["decision"] == "keep"] == [rescued]
    assert next(r for r in recs if r["name"] == rescued)["note"] == "Kept (best take in group)"


def test_video_symmetry_rescue_skips_when_every_take_is_unusable():
    bad = ("drop_bad", {"keep": 0.05, "drop_duplicate": 0.05, "drop_bad": 0.9})
    client = FakeClient(FakeDecisions(choices={"clip_1": bad, "clip_2": bad}))
    recs, _ = judge_video_cluster(client, _videos(2), [b"a", b"b"])
    assert [r["decision"] for r in recs] == ["reject", "reject"]


def test_photo_prompt_is_general_and_criteria_are_concise(tmp_path):
    from keepshot.exif import scan_photos
    from keepshot.judge import judge_cluster

    make_jpg(tmp_path / "src" / "A.JPG", T0)
    make_jpg(tmp_path / "src" / "B.JPG", T0 + timedelta(seconds=1))
    client = FakeClient()
    judge_cluster(client, scan_photos(tmp_path / "src"), tmp_path / "thumbs", max_size=32)

    call = client.decisions.calls[0]
    text = " ".join(
        [c["text"] for c in call["input"] if c["type"] == "text"]
        + [json.dumps(q) for q in call["questions"].values()]
    ).lower()
    for narrow in ("dish", "product", "package", "pet", "charm"):
        assert narrow not in text
    criteria = call["questions"]["photo_1"]["criteria"]
    assert "motion blur" in criteria["drop_bad"] and "focus" in criteria["drop_bad"]
    assert "near-identical" in criteria["drop_duplicate"].lower()


# ---- end-to-end with real ffmpeg -------------------------------------------------------


@pytest.fixture
def clips(tmp_path):
    src = tmp_path / "100_FUJI"
    make_jpg(src / "DSCF0001.JPG", T0, pattern="stripes_h")
    make_video(src / "DSCF0002.MOV", T0 + timedelta(seconds=60), duration=2)
    make_video(src / "DSCF0003.MOV", T0 + timedelta(seconds=75), duration=2)
    make_video(
        src / "DSCF0004.MOV",
        T0 + timedelta(seconds=90),
        duration=2,
        source="color=c=red:size=320x180:rate=12",
    )
    return src


def _run_videos(src, out, *extra):
    return main(
        [str(src), "--out", str(out), "--workers", "4", "--no-review", "--ext", "jpg,mov", *extra]
    )


@needs_ffmpeg
def test_video_retakes_are_judged_from_proxies_and_originals_are_staged(
    clips, tmp_path, fake_client
):
    out = tmp_path / "out"
    assert _run_videos(clips, out) == 0

    video_calls = [
        c for c in fake_client.decisions.calls if any(b["type"] == "video" for b in c["input"])
    ]
    assert len(video_calls) == 1
    assert set(video_calls[0]["questions"]) == {"clip_1", "clip_2"}

    recs = {r["name"]: r for r in json.loads((out / "results.json").read_text())["photos"]}
    assert list(recs) == ["DSCF0001.JPG", "DSCF0002.MOV", "DSCF0003.MOV", "DSCF0004.MOV"]
    assert recs["DSCF0002.MOV"]["cluster_members"] == ["DSCF0002.MOV", "DSCF0003.MOV"]
    assert recs["DSCF0002.MOV"]["decision"] == "reject"  # fake model: first take duplicate
    assert recs["DSCF0003.MOV"]["evaluation_status"] == "evaluated"
    assert recs["DSCF0003.MOV"]["duration_s"] == pytest.approx(2.0, abs=0.2)
    assert recs["DSCF0004.MOV"]["note"] == "Kept (standalone video)"
    assert recs["DSCF0004.MOV"]["evaluation_status"] == "manual_only"
    assert recs["DSCF0004.MOV"]["thumb_rel"] == "thumbs/DSCF0004.MOV.jpg"
    assert (out / "thumbs" / "DSCF0004.MOV.jpg").read_bytes()[:2] == b"\xff\xd8"
    assert sorted(p.name for p in (out / "proxies").iterdir()) == [
        "DSCF0002.MOV.mp4",
        "DSCF0003.MOV.mp4",
    ]
    staged = sorted(p.name for p in (out / "to_upload").iterdir())
    assert staged == ["DSCF0001.JPG", "DSCF0003.MOV", "DSCF0004.MOV"]
    for name in ("DSCF0003.MOV", "DSCF0004.MOV"):
        assert (out / "to_upload" / name).read_bytes() == (clips / name).read_bytes()

    calls = len(fake_client.decisions.calls)
    assert _run_videos(clips, out) == 0  # everything cached
    assert len(fake_client.decisions.calls) == calls


@needs_ffmpeg
def test_video_group_over_request_budget_is_kept_for_manual_review(
    clips, tmp_path, fake_client, monkeypatch
):
    monkeypatch.setattr(cli, "REQUEST_BUDGET_BYTES", 1)
    out = tmp_path / "out"
    assert _run_videos(clips, out) == 0
    assert not any(b["type"] == "video" for c in fake_client.decisions.calls for b in c["input"])
    recs = {r["name"]: r for r in json.loads((out / "results.json").read_text())["photos"]}
    assert recs["DSCF0002.MOV"]["note"] == recs["DSCF0003.MOV"]["note"] == "Kept (manual review)"
    assert recs["DSCF0002.MOV"]["decision"] == "keep"


@needs_ffmpeg
def test_long_clips_are_not_sent_to_gemini(clips, tmp_path, fake_client, monkeypatch):
    monkeypatch.setattr(cli, "MAX_AI_CLIP_SECONDS", 1.0)
    out = tmp_path / "out"
    assert _run_videos(clips, out) == 0
    recs = {r["name"]: r for r in json.loads((out / "results.json").read_text())["photos"]}
    assert recs["DSCF0002.MOV"]["note"] == "Kept (over 60s)"
    assert len(fake_client.decisions.calls) == 1  # just the photo


@needs_ffmpeg
def test_dry_run_reports_video_groups_without_token_estimates(clips, tmp_path, no_client, capsys):
    out = tmp_path / "out"
    assert _run_videos(clips, out, "--dry-run") == 0
    text = capsys.readouterr().out
    assert "would make 1 cluster calls (0 cached)" in text
    assert "would send 1 retake groups (2 clips, 0:04 total)" in text
    assert "1 videos kept for manual review" in text
    assert not (out / "proxies").exists()


def test_missing_ffmpeg_keeps_videos_and_retries_them_next_run(
    tmp_path, fake_client, monkeypatch, capsys
):
    monkeypatch.setattr(cli, "find_tools", lambda: None)
    src = tmp_path / "card"
    make_jpg(src / "A.JPG", T0)
    (src / "B.MOV").write_bytes(b"\0" * 10)
    (src / "C.mp4").write_bytes(b"\0" * 10)
    out = tmp_path / "out"

    assert _run_videos(src, out, "--ext", "mp4") == 0
    assert capsys.readouterr().out.count("Install ffmpeg") == 1
    assert len(fake_client.decisions.calls) == 1

    results = json.loads((out / "results.json").read_text())
    videos = [r for r in results["photos"] if r["kind"] == "video"]
    assert [(r["name"], r["decision"], r["evaluation_status"]) for r in videos] == [
        ("B.MOV", "keep", "failed"),
        ("C.mp4", "keep", "failed"),
    ]
    # The user rejects one in review; a re-run (still no ffmpeg) must keep that choice.
    videos[0]["decision"] = "reject"
    (out / "results.json").write_text(json.dumps(results))
    assert _run_videos(src, out, "--ext", "mp4") == 0
    decisions = {
        r["name"]: r["decision"] for r in json.loads((out / "results.json").read_text())["photos"]
    }
    assert decisions == {"A.JPG": "keep", "B.MOV": "reject", "C.mp4": "keep"}
    assert sorted(p.name for p in (out / "to_upload").iterdir()) == ["A.JPG", "C.mp4"]
