import json
from datetime import datetime, timedelta

import pytest
from conftest import make_jpg

from keepshot.cli import main

T0 = datetime(2026, 11, 22, 10, 0, 0)


@pytest.fixture
def shoot(tmp_path):
    """Two identical retakes plus a visually distinct dish."""
    src = tmp_path / "121_FUJI"
    make_jpg(src / "A.JPG", T0, pattern="stripes_h")
    make_jpg(src / "B.JPG", T0 + timedelta(seconds=3), pattern="stripes_h")
    make_jpg(src / "C.JPG", T0 + timedelta(seconds=10), pattern="stripes_v")
    return src


def _run(src, out, *extra):
    return main([str(src), "--out", str(out), "--workers", "1", "--no-review", *extra])


def test_run_then_rerun_uses_cache(shoot, tmp_path, fake_client, monkeypatch):
    out = tmp_path / "out"

    assert _run(shoot, out) == 0

    assert len(fake_client.decisions.calls) == 2  # 1 visual group (A,B) + 1 singleton (C)
    results = json.loads((out / "results.json").read_text())
    assert [p["name"] for p in results["photos"]] == ["A.JPG", "B.JPG", "C.JPG"]
    assert results["input_tokens"] == 2000
    assert {p["name"]: p["decision"] for p in results["photos"]} == {
        "A.JPG": "reject",
        "B.JPG": "keep",
        "C.JPG": "keep",
    }
    assert sorted(p.name for p in (out / "to_upload").iterdir()) == ["B.JPG", "C.JPG"]
    assert (out / "review.html").exists()

    def _boom(api_key=None):
        raise AssertionError("cached re-run must not create an API client")

    monkeypatch.setattr("keepshot.cli.create_client", _boom)
    assert _run(shoot, out) == 0
    assert json.loads((out / "results.json").read_text()) == results


def test_dry_run_reports_without_api_calls(shoot, tmp_path, no_client, capsys):
    out = tmp_path / "out"
    assert _run(shoot, out, "--dry-run") == 0
    assert "would make 2 cluster calls (0 cached)" in capsys.readouterr().out
    assert not (out / "results.json").exists()


def test_corrupt_cache_is_not_overwritten(shoot, tmp_path, no_client):
    out = tmp_path / "out"
    out.mkdir()
    (out / "results.json").write_text("{not json")

    assert _run(shoot, out) == 1
    assert (out / "results.json").read_text() == "{not json"


def test_failed_cluster_is_retried_on_next_run(shoot, tmp_path, fake_client):
    out = tmp_path / "out"
    fake_client.decisions.raise_on_call = RuntimeError("boom")

    assert _run(shoot, out) == 1
    saved = json.loads((out / "results.json").read_text())["photos"]
    assert len(saved) in (1, 2)  # one cluster failed, the other was saved

    calls_before = len(fake_client.decisions.calls)
    assert _run(shoot, out) == 0
    assert len(fake_client.decisions.calls) - calls_before == 1
    assert len(json.loads((out / "results.json").read_text())["photos"]) == 3


def test_ctrl_c_saves_completed_work_and_preserves_existing_cache(shoot, tmp_path, fake_client):
    out = tmp_path / "out"
    orig_create = fake_client.decisions.create
    call_num = 0

    def _interrupt_on_second(**kw):
        nonlocal call_num
        call_num += 1
        if call_num == 2:
            raise KeyboardInterrupt()
        return orig_create(**kw)

    fake_client.decisions.create = _interrupt_on_second
    assert _run(shoot, out) == 130
    saved_photos = json.loads((out / "results.json").read_text())["photos"]
    assert len(saved_photos) in (1, 2)

    # An interrupted --force run that completes nothing must not wipe results.json.
    def _interrupt_first(**kw):
        raise KeyboardInterrupt()

    fake_client.decisions.create = _interrupt_first
    assert _run(shoot, out, "--force") == 130
    assert json.loads((out / "results.json").read_text())["photos"] == saved_photos


def test_missing_api_key_is_a_clean_error(shoot, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert _run(shoot, tmp_path / "out", "--api-key-file", str(tmp_path / "nope.txt")) == 1
    assert "Error" in capsys.readouterr().out


def test_invalid_numeric_flags_are_rejected(shoot):
    for flag, bad in (("--workers", "0"), ("--session-gap", "nan"), ("--sim-threshold", "1.5")):
        with pytest.raises(SystemExit) as exc:
            main([str(shoot), flag, bad])
        assert exc.value.code == 2


def test_export_rejects_same_source_and_dest_without_deleting_originals(shoot, tmp_path):
    picks = tmp_path / "picks.json"
    picks.write_text(json.dumps({"source_dir": str(shoot), "keep": ["A.JPG"]}))

    assert main(["export", str(picks), "--out", str(shoot)]) == 1
    assert (shoot / "A.JPG").exists()


def test_out_as_ancestor_of_input_still_scans_photos(shoot, fake_client):
    assert _run(shoot, shoot.parent) == 0
    results = json.loads((shoot.parent / "results.json").read_text())
    assert len(results["photos"]) == 3


def test_recursive_symlink_does_not_reingest_staged_files(shoot, fake_client):
    out = shoot / "cull_out"
    assert _run(shoot, out, "--recursive", "--symlink") == 0
    assert len(json.loads((out / "results.json").read_text())["photos"]) == 3

    # Symlinks inside cull_out/to_upload/ must not be ingested on re-run.
    assert _run(shoot, out, "--recursive", "--symlink") == 0
    assert len(json.loads((out / "results.json").read_text())["photos"]) == 3


def test_corrupt_jpg_is_skipped_without_aborting_run(shoot, tmp_path, fake_client):
    (shoot / "corrupt.JPG").write_bytes(b"not a valid jpeg")
    out = tmp_path / "out"

    assert _run(shoot, out) == 1
    results = json.loads((out / "results.json").read_text())
    assert sorted(p["name"] for p in results["photos"]) == ["A.JPG", "B.JPG", "C.JPG"]


def test_model_change_ignores_previous_model_cache(shoot, tmp_path, fake_client):
    out = tmp_path / "out"
    assert _run(shoot, out, "--model", "model-a") == 0
    calls_after_first = len(fake_client.decisions.calls)

    assert _run(shoot, out, "--model", "model-b") == 0
    assert len(fake_client.decisions.calls) > calls_after_first
    assert json.loads((out / "results.json").read_text())["model"] == "model-b"


def test_export_keeps_existing_files_and_rejects_escaping_names(shoot, tmp_path):
    dest = tmp_path / "final"
    dest.mkdir()
    (dest / "precious.txt").write_text("do not delete")
    picks = tmp_path / "picks.json"
    picks.write_text(
        json.dumps(
            {
                "source_dir": str(shoot),
                "keep": ["A.JPG", "B.JPG", "../outside.JPG", "/etc/passwd"],
            }
        )
    )

    assert main(["export", str(picks), "--out", str(dest)]) == 1  # skipped invalid names
    assert sorted(p.name for p in dest.iterdir()) == ["A.JPG", "B.JPG", "precious.txt"]


def test_export_symlinks(shoot, tmp_path):
    picks = tmp_path / "picks.json"
    picks.write_text(json.dumps({"source_dir": str(shoot), "keep": ["A.JPG"]}))
    dest = tmp_path / "final"

    assert main(["export", str(picks), "--out", str(dest), "--symlink"]) == 0
    assert (dest / "A.JPG").resolve() == (shoot / "A.JPG").resolve()


def test_ext_filters_formats_and_default_scans_common_images(tmp_path, fake_client):
    from PIL import Image

    src = tmp_path / "mixed"
    make_jpg(src / "A.JPG", T0)
    Image.new("RGBA", (32, 32), (10, 200, 10, 255)).save(src / "B.png", format="PNG")
    Image.new("RGB", (32, 32), (200, 10, 10)).save(src / "C.webp", format="WEBP")
    (src / "D.RAF").write_bytes(b"raw")

    out_all = tmp_path / "out_all"
    assert _run(src, out_all) == 0
    assert sorted(
        p["name"] for p in json.loads((out_all / "results.json").read_text())["photos"]
    ) == [
        "A.JPG",
        "B.png",
        "C.webp",
    ]

    out_png = tmp_path / "out_png"
    assert _run(src, out_png, "--ext", "png") == 0
    assert [p["name"] for p in json.loads((out_png / "results.json").read_text())["photos"]] == [
        "B.png"
    ]

    out_pair = tmp_path / "out_pair"
    assert _run(src, out_pair, "--ext", "jpg,webp") == 0
    assert sorted(
        p["name"] for p in json.loads((out_pair / "results.json").read_text())["photos"]
    ) == ["A.JPG", "C.webp"]

    with pytest.raises(SystemExit) as exc:
        main([str(src), "--ext", ",,,"])
    assert exc.value.code == 2
