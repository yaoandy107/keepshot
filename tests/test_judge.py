from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from conftest import FakeClient, FakeDecisions, make_jpg

from keepshot.exif import scan_photos
from keepshot.judge import DEFAULT_MODEL, judge_cluster

T0 = datetime(2026, 11, 22, 10, 0, 0)


def test_judge_cluster_singleton_sends_single_keep_or_bad_question(tmp_path):
    make_jpg(tmp_path / "src" / "A.JPG", T0)
    (photo,) = scan_photos(tmp_path / "src")
    photo.cluster_id = 0
    client = FakeClient()

    recs, tokens = judge_cluster(client, [photo], tmp_path / "thumbs", max_size=32)

    call = client.decisions.calls[0]
    assert call["model"] == DEFAULT_MODEL
    assert set(call["questions"]) == {"photo_1"}
    assert set(call["questions"]["photo_1"]["criteria"]) == {"keep", "drop_bad"}
    assert tokens == 1000
    assert recs[0]["name"] == "A.JPG"
    assert recs[0]["decision"] == "keep"
    assert (tmp_path / "thumbs" / "A.JPG.jpg").exists()


def test_judge_cluster_multi_evaluates_each_index_independently(tmp_path):
    make_jpg(tmp_path / "src" / "A.JPG", T0)
    make_jpg(tmp_path / "src" / "B.JPG", T0 + timedelta(seconds=2))
    photos = scan_photos(tmp_path / "src")
    for p in photos:
        p.cluster_id = 0
    client = FakeClient()

    recs, _ = judge_cluster(client, photos, tmp_path / "thumbs")

    call = client.decisions.calls[0]
    assert set(call["questions"]) == {"photo_1", "photo_2"}
    assert {r["name"]: r["decision"] for r in recs} == {"A.JPG": "reject", "B.JPG": "keep"}
    images = [c for c in call["input"] if c["type"] == "image"]
    assert len(images) == 2


def test_borderline_keep_prob_defaults_to_keep(tmp_path):
    make_jpg(tmp_path / "src" / "A.JPG", T0)
    make_jpg(tmp_path / "src" / "B.JPG", T0 + timedelta(seconds=1))
    photos = scan_photos(tmp_path / "src")
    client = FakeClient(
        FakeDecisions(
            choices={
                "photo_1": (
                    "drop_duplicate",
                    {"keep": 0.45, "drop_duplicate": 0.50, "drop_bad": 0.05},
                ),
                "photo_2": ("keep", {"keep": 0.80, "drop_duplicate": 0.15, "drop_bad": 0.05}),
            }
        )
    )

    recs, _ = judge_cluster(client, photos, tmp_path / "thumbs")
    assert {r["name"]: r["decision"] for r in recs} == {"A.JPG": "keep", "B.JPG": "keep"}


def test_symmetry_safety_net_rescues_best_frame_when_all_marked_duplicate(tmp_path):
    make_jpg(tmp_path / "src" / "A.JPG", T0)
    make_jpg(tmp_path / "src" / "B.JPG", T0 + timedelta(seconds=1))
    photos = scan_photos(tmp_path / "src")
    client = FakeClient(
        FakeDecisions(
            choices={
                "photo_1": (
                    "drop_duplicate",
                    {"keep": 0.15, "drop_duplicate": 0.80, "drop_bad": 0.05},
                ),
                "photo_2": (
                    "drop_duplicate",
                    {"keep": 0.30, "drop_duplicate": 0.65, "drop_bad": 0.05},
                ),
            }
        )
    )

    recs, _ = judge_cluster(client, photos, tmp_path / "thumbs")
    assert {r["name"]: r["decision"] for r in recs} == {"A.JPG": "reject", "B.JPG": "keep"}
    assert "best frame" in recs[1]["note"]


def test_symmetry_safety_net_prefers_later_duplicate_over_drop_bad(tmp_path):
    make_jpg(tmp_path / "src" / "A.JPG", T0)
    make_jpg(tmp_path / "src" / "B.JPG", T0 + timedelta(seconds=1))
    make_jpg(tmp_path / "src" / "C.JPG", T0 + timedelta(seconds=2))
    photos = scan_photos(tmp_path / "src")
    client = FakeClient(
        FakeDecisions(
            choices={
                "photo_1": ("drop_bad", {"keep": 0.35, "drop_duplicate": 0.05, "drop_bad": 0.60}),
                "photo_2": (
                    "drop_duplicate",
                    {"keep": 0.25, "drop_duplicate": 0.70, "drop_bad": 0.05},
                ),
                "photo_3": (
                    "drop_duplicate",
                    {"keep": 0.25, "drop_duplicate": 0.70, "drop_bad": 0.05},
                ),
            }
        )
    )

    recs, _ = judge_cluster(client, photos, tmp_path / "thumbs")
    assert {r["name"]: r["decision"] for r in recs} == {
        "A.JPG": "reject",
        "B.JPG": "reject",
        "C.JPG": "keep",
    }


def test_symmetry_safety_net_does_not_rescue_when_all_drop_bad(tmp_path):
    make_jpg(tmp_path / "src" / "A.JPG", T0)
    make_jpg(tmp_path / "src" / "B.JPG", T0 + timedelta(seconds=1))
    photos = scan_photos(tmp_path / "src")
    client = FakeClient(
        FakeDecisions(
            choices={
                "photo_1": ("drop_bad", {"keep": 0.05, "drop_duplicate": 0.05, "drop_bad": 0.90}),
                "photo_2": ("drop_bad", {"keep": 0.10, "drop_duplicate": 0.05, "drop_bad": 0.85}),
            }
        )
    )

    recs, _ = judge_cluster(client, photos, tmp_path / "thumbs")
    assert {r["name"]: r["decision"] for r in recs} == {"A.JPG": "reject", "B.JPG": "reject"}


def test_judge_cluster_reports_missing_answers(tmp_path):
    make_jpg(tmp_path / "src" / "A.JPG", T0)
    (photo,) = scan_photos(tmp_path / "src")
    client = FakeClient()
    client.decisions.create = lambda **kw: SimpleNamespace(
        answers={}, prompt_feedback="BLOCKED", usage=None
    )

    with pytest.raises(ValueError, match=r"missing answers.*BLOCKED"):
        judge_cluster(client, [photo], tmp_path / "thumbs")
