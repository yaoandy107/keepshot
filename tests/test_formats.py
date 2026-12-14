"""Multi-format inventory, the format prompt, thumbnail keys, and staging safety."""

import json
from collections import namedtuple
from datetime import datetime, timedelta

import pytest
from conftest import make_jpg

from keepshot import cli
from keepshot.cli import main
from keepshot.exif import inventory_media, scan_photos
from keepshot.video import proxy_name

T0 = datetime(2026, 11, 22, 10, 0, 0)


@pytest.fixture
def mixed(tmp_path):
    src = tmp_path / "121_FUJI"
    make_jpg(src / "A.JPG", T0, pattern="stripes_h")
    make_jpg(src / "B.jpeg", T0 + timedelta(seconds=30), pattern="stripes_v")
    (src / "C.MOV").write_bytes(b"\0" * 2048)
    (src / "D.RAF").write_bytes(b"raw")
    (src / "E.dng").write_bytes(b"raw")
    return src


@pytest.fixture
def no_ffmpeg(monkeypatch):
    monkeypatch.setattr(cli, "find_tools", lambda: None)


@pytest.fixture
def stage_on_review(monkeypatch):
    """Skip the browser in interactive runs: act as if Finish was clicked on the AI picks."""
    monkeypatch.setattr(cli, "_live_review", lambda *a: a[-1]())


def _names(out):
    return [p["name"] for p in json.loads((out / "results.json").read_text())["photos"]]


def test_inventory_groups_true_aliases_and_counts_skipped(tmp_path):
    for name in ("a.jpg", "b.JPEG", "c.tif", "d.TIFF", "e.png", "f.MOV", "g.mp4", "h.m4v"):
        (tmp_path / name).write_bytes(b"x" * 10)
    (tmp_path / "x.RAF").write_bytes(b"r")
    (tmp_path / "y.ARW").write_bytes(b"r")
    (tmp_path / "z.raf").write_bytes(b"r")
    (tmp_path / "._a.jpg").write_bytes(b"resource fork")

    inv = inventory_media(tmp_path)

    assert [(g.label, g.count, g.size_bytes) for g in inv.groups] == [
        ("JPEG", 2, 20),
        ("PNG", 1, 10),
        ("TIFF", 2, 20),
        ("MOV", 1, 10),
        ("MP4", 2, 20),
    ]
    assert inv.skipped == {".ARW": 1, ".RAF": 2}


def test_mixed_formats_prompt_reprompts_on_invalid_input_then_selects_subset(
    mixed, tmp_path, fake_client, tty, stage_on_review, capsys
):
    tty.answers.extend(["9", "one", "1"])
    out = tmp_path / "out"

    assert main([str(mixed), "--out", str(out), "--workers", "1"]) == 0

    assert tty.prompts == ["Select formats [all] > "] * 3
    text = capsys.readouterr().out
    assert "JPEG" in text and "MOV" in text and "2 photos" in text and "1 video" in text
    assert "Skipping 2 unsupported files (1 DNG, 1 RAF)" in text
    assert "Enter numbers from 1 to 2" in text
    assert _names(out) == ["A.JPG", "B.jpeg"]


def test_enter_selects_all_formats_and_keeps_videos_without_ffmpeg(
    mixed, tmp_path, fake_client, tty, stage_on_review, no_ffmpeg, capsys
):
    tty.answers.append("")
    out = tmp_path / "out"

    assert main([str(mixed), "--out", str(out), "--workers", "1"]) == 0

    results = {p["name"]: p for p in json.loads((out / "results.json").read_text())["photos"]}
    assert set(results) == {"A.JPG", "B.jpeg", "C.MOV"}
    video = results["C.MOV"]
    assert video["kind"] == "video" and video["decision"] == "keep"
    assert video["evaluation_status"] == "failed" and video["thumb_rel"] == ""
    assert video["note"] == "Kept (ffmpeg not installed)"
    assert results["A.JPG"]["kind"] == "photo"
    assert (out / "to_upload" / "C.MOV").read_bytes() == (mixed / "C.MOV").read_bytes()
    assert capsys.readouterr().out.count("ffmpeg/ffprobe not found") == 1


def test_single_format_proceeds_without_prompt(tmp_path, fake_client, tty, stage_on_review, capsys):
    src = tmp_path / "card"
    make_jpg(src / "A.JPG", T0)
    make_jpg(src / "B.jpeg", T0 + timedelta(seconds=30), pattern="checker")
    (src / "C.RAF").write_bytes(b"raw")
    out = tmp_path / "out"

    assert main([str(src), "--out", str(out), "--workers", "1"]) == 0

    assert tty.prompts == []  # .jpg + .jpeg are one format group
    assert "Skipping 1 unsupported files (1 RAF)" in capsys.readouterr().out
    assert _names(out) == ["A.JPG", "B.jpeg"]


def test_ctrl_c_at_format_prompt_exits_130_before_any_work(mixed, tmp_path, no_client, tty):
    tty.answers.append(KeyboardInterrupt())
    out = tmp_path / "out"

    assert main([str(mixed), "--out", str(out)]) == 130
    assert not out.exists()


def test_explicit_ext_never_prompts(mixed, tmp_path, fake_client, tty, stage_on_review, no_ffmpeg):
    out = tmp_path / "out"
    assert main([str(mixed), "--out", str(out), "--workers", "1", "--ext", "mov"]) == 0
    assert tty.prompts == []
    assert _names(out) == ["C.MOV"]
    assert fake_client.decisions.calls == []  # a standalone video is never sent to Gemini


def test_unattended_runs_default_to_photos_only(mixed, tmp_path, fake_client, capsys):
    out = tmp_path / "out"  # stdin is not a TTY under pytest
    assert main([str(mixed), "--out", str(out), "--workers", "1", "--no-review"]) == 0
    assert _names(out) == ["A.JPG", "B.jpeg"]
    assert "Skipping 1 videos in unattended mode" in capsys.readouterr().out


def test_no_review_never_prompts_even_in_a_terminal(mixed, tmp_path, fake_client, tty):
    out = tmp_path / "out"
    assert main([str(mixed), "--out", str(out), "--workers", "1", "--no-review"]) == 0
    assert tty.prompts == []
    assert _names(out) == ["A.JPG", "B.jpeg"]


def test_same_stem_photo_and_video_never_share_thumbnail_or_proxy(tmp_path):
    make_jpg(tmp_path / "DSCF1234.JPG", T0)
    (tmp_path / "DSCF1234.MOV").write_bytes(b"\0")

    both = {p.name: p for p in scan_photos(tmp_path, suffixes={".jpg", ".mov"})}
    (jpg_only,) = scan_photos(tmp_path, suffixes={".jpg"})
    (mov_only,) = scan_photos(tmp_path, suffixes={".mov"})

    assert both["DSCF1234.JPG"].thumb_name == jpg_only.thumb_name == "DSCF1234.JPG.jpg"
    assert both["DSCF1234.MOV"].thumb_name == mov_only.thumb_name == "DSCF1234.MOV.jpg"
    assert both["DSCF1234.MOV"].kind == "video"
    assert proxy_name(both["DSCF1234.MOV"]) == "DSCF1234.MOV.mp4"


def test_case_only_twins_get_distinct_thumbnails(tmp_path):
    make_jpg(tmp_path / "IMG.JPG", T0)
    try:
        make_jpg(tmp_path / "img.jpg", T0 + timedelta(seconds=1))
    except OSError:
        pytest.skip("filesystem cannot hold case-only twins")
    photos = scan_photos(tmp_path)
    if len(photos) < 2:
        pytest.skip("case-insensitive filesystem")
    assert len({p.thumb_name.lower() for p in photos}) == 2


DiskUsage = namedtuple("DiskUsage", "total used free")


def test_staging_checks_free_space_before_clearing(
    mixed, tmp_path, fake_client, monkeypatch, capsys
):
    out = tmp_path / "out"
    (out / "to_upload").mkdir(parents=True)
    (out / "to_upload" / "earlier.JPG").write_bytes(b"x")
    monkeypatch.setattr(cli.shutil, "disk_usage", lambda p: DiskUsage(10**9, 10**9, 1024))

    assert main([str(mixed), "--out", str(out), "--workers", "1", "--no-review"]) == 1

    assert "Not enough free space" in capsys.readouterr().out
    assert [p.name for p in (out / "to_upload").iterdir()] == ["earlier.JPG"]
    assert (out / "results.json").exists()  # AI picks are still saved

    # Symlinks take no space, so they skip the check.
    assert main([str(mixed), "--out", str(out), "--no-review", "--symlink"]) == 0


def test_export_checks_free_space(mixed, tmp_path, monkeypatch, capsys):
    picks = tmp_path / "picks.json"
    picks.write_text(json.dumps({"source_dir": str(mixed), "keep": ["A.JPG", "C.MOV"]}))
    monkeypatch.setattr(cli.shutil, "disk_usage", lambda p: DiskUsage(10**9, 10**9, 0))

    assert main(["export", str(picks), "--out", str(tmp_path / "final")]) == 1
    assert "Not enough free space" in capsys.readouterr().out
    assert not (tmp_path / "final").exists()
