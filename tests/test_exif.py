from datetime import datetime, timedelta

from conftest import make_jpg
from PIL import Image

from keepshot.exif import (
    cluster_photos,
    extract_visual_feature,
    make_thumbnail,
    scan_photos,
)

T0 = datetime(2026, 11, 22, 10, 0, 0)


def test_scan_sorts_by_exif_time_and_ignores_non_jpgs(tmp_path):
    make_jpg(tmp_path / "C.JPG", T0)
    make_jpg(tmp_path / "A.JPG", T0 + timedelta(seconds=5))
    make_jpg(tmp_path / "B.jpeg", T0 + timedelta(seconds=120))
    make_jpg(tmp_path / "._A.JPG", T0)  # macOS resource fork
    (tmp_path / "C.RAF").write_bytes(b"raw")

    photos = scan_photos(tmp_path)

    assert [p.name for p in photos] == ["C.JPG", "A.JPG", "B.jpeg"]
    assert photos[0].captured_at == T0
    assert photos[0].thumb_name == "C.JPG.jpg"


def test_recursive_scan_uses_relative_names_and_skips_output_dir(tmp_path):
    make_jpg(tmp_path / "day1" / "IMG.JPG", T0)
    make_jpg(tmp_path / "day2" / "IMG.JPG", T0 + timedelta(hours=1))
    out = tmp_path / "cull_output"
    make_jpg(out / "thumbs" / "IMG.jpg", T0)

    photos = scan_photos(tmp_path, recursive=True, exclude=(out,))

    assert [p.name for p in photos] == ["day1/IMG.JPG", "day2/IMG.JPG"]
    assert [p.thumb_name for p in photos] == ["day1__IMG.JPG.jpg", "day2__IMG.JPG.jpg"]


def test_same_stem_different_extension_gets_distinct_thumbnails(tmp_path):
    make_jpg(tmp_path / "IMG.JPG", T0)
    make_jpg(tmp_path / "IMG.jpeg", T0 + timedelta(seconds=1))

    photos = scan_photos(tmp_path)

    assert len({p.thumb_name for p in photos}) == 2


def test_missing_exif_falls_back_to_mtime(tmp_path):
    path = make_jpg(tmp_path / "noexif.JPG")
    photos = scan_photos(tmp_path)
    assert photos[0].captured_at == datetime.fromtimestamp(path.stat().st_mtime)


def test_make_thumbnail_applies_orientation_resizes_and_reuses(tmp_path):
    src = make_jpg(tmp_path / "rot.JPG", T0, size=(400, 200), orientation=6)
    dest = tmp_path / "thumbs" / "rot.jpg"

    data = make_thumbnail(src, dest, max_size=100)

    with Image.open(dest) as img:
        assert img.size == (50, 100)
    assert make_thumbnail(src, dest, max_size=999) == data
    assert [p.name for p in dest.parent.iterdir()] == ["rot.jpg"]


def test_visual_clustering_separates_different_dishes_and_groups_retakes(tmp_path):
    # Dish A taken twice 60s apart, Dish B taken 5s after Dish A's first shot
    make_jpg(tmp_path / "dishA_1.JPG", T0, pattern="stripes_h")
    make_jpg(tmp_path / "dishB.JPG", T0 + timedelta(seconds=5), pattern="stripes_v")
    make_jpg(tmp_path / "dishA_2.JPG", T0 + timedelta(seconds=60), pattern="stripes_h")
    make_jpg(tmp_path / "later.JPG", T0 + timedelta(hours=2), pattern="stripes_h")

    photos = scan_photos(tmp_path)
    feats = [extract_visual_feature(p.path.read_bytes()) for p in photos]
    clusters = cluster_photos(photos, feats, session_gap_seconds=600, sim_threshold=0.68)

    groups = [[p.name for p in c] for c in clusters]
    assert ["dishA_1.JPG", "dishA_2.JPG"] in groups
    assert ["dishB.JPG"] in groups
    assert ["later.JPG"] in groups


def test_visual_clustering_splits_oversized_clusters(tmp_path):
    for i in range(10):
        make_jpg(tmp_path / f"P{i:02d}.JPG", T0 + timedelta(seconds=i), pattern="circle")
    photos = scan_photos(tmp_path)
    feats = [extract_visual_feature(p.path.read_bytes()) for p in photos]
    clusters = cluster_photos(photos, feats, max_cluster_size=4)

    assert all(len(c) <= 4 for c in clusters)
    assert sum(len(c) for c in clusters) == 10
