"""End-to-end tests for the live review server (`keepshot <folder>` -> Finish)."""

import http.client
import json
import queue
import re
import threading
from datetime import datetime, timedelta
from urllib.parse import urlsplit

import pytest
from conftest import make_jpg

from keepshot import cli
from keepshot.cli import main

T0 = datetime(2026, 11, 22, 10, 0, 0)


@pytest.fixture
def shoot(tmp_path):
    src = tmp_path / "121_FUJI"
    make_jpg(src / "A.JPG", T0, pattern="stripes_h")
    make_jpg(src / "B.JPG", T0 + timedelta(seconds=3), pattern="stripes_h")
    make_jpg(src / "C.JPG", T0 + timedelta(seconds=10), pattern="stripes_v")
    return src  # AI picks with the fake client: A reject, B keep, C keep


class Live:
    """Runs `keepshot <shoot>` in a thread and talks to its review server."""

    def __init__(self, args):
        self.urls: queue.Queue[str] = queue.Queue()
        self.code: int | None = None
        self.thread = threading.Thread(target=self._run, args=(args,), daemon=True)

    def _run(self, args):
        self.code = main(args)

    def start(self):
        self.thread.start()
        self.port = urlsplit(self.urls.get(timeout=20)).port
        status, page = self.request("GET", "/")
        assert status == 200
        self.page = page.decode()
        self.token = re.search(r'const LIVE = \{"token": "([^"]+)"', self.page).group(1)
        return self

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data

    def finish(self, keep, reject, token=None, headers=None):
        hdrs = {"Content-Type": "application/json", "X-Keepshot-Token": token or self.token}
        hdrs.update(headers or {})
        body = json.dumps({"keep": keep, "reject": reject})
        status, data = self.request("POST", "/api/finish", body, hdrs)
        return status, json.loads(data)

    def join(self):
        self.thread.join(timeout=20)
        assert not self.thread.is_alive()
        return self.code


@pytest.fixture
def live(shoot, tmp_path, fake_client, monkeypatch):
    monkeypatch.delenv(cli.UPLOAD_DIR_ENV, raising=False)
    revealed = []
    monkeypatch.setattr(cli, "reveal_folder", revealed.append)
    runs = []

    def start(*extra):
        run = Live([str(shoot), "--out", str(tmp_path / "out"), "--workers", "1", *extra])
        monkeypatch.setattr(cli.webbrowser, "open", run.urls.put)
        runs.append(run)
        return run.start()

    start.revealed = revealed
    yield start
    for run in runs:  # never leave a server thread blocking the test session
        if run.thread.is_alive():
            run.finish(["A.JPG", "B.JPG", "C.JPG"], [])
            run.join()


def test_finish_persists_edits_stages_and_reveals(live, tmp_path):
    out = tmp_path / "out"
    run = live()

    assert run.token not in (out / "review.html").read_text()
    assert "const LIVE = null;" in (out / "review.html").read_text()
    assert not (out / "to_upload").exists()  # nothing staged before Finish

    status, data = run.finish(keep=["A.JPG", "C.JPG"], reject=["B.JPG"])  # override AI picks
    assert status == 200
    assert data == {"saved": 2, "dest": str(out / "to_upload")}
    assert run.join() == 0

    results = json.loads((out / "results.json").read_text())
    assert {p["name"]: p["decision"] for p in results["photos"]} == {
        "A.JPG": "keep",
        "B.JPG": "reject",
        "C.JPG": "keep",
    }
    assert sorted(p.name for p in (out / "to_upload").iterdir()) == ["A.JPG", "C.JPG"]
    assert live.revealed == [out / "to_upload"]
    html = (out / "review.html").read_text()
    assert run.token not in html
    assert '"name": "B.JPG"' in html and '"decision": "reject"' in html


def test_finish_requires_token_valid_host_and_well_formed_picks(live, tmp_path):
    run = live()
    names = (["A.JPG", "B.JPG"], ["C.JPG"])

    assert run.finish(*names, token="wrong")[0] == 403
    status, _ = run.request(
        "POST", "/api/finish", json.dumps({"keep": [], "reject": []}), {"Content-Type": "json"}
    )
    assert status == 403
    assert run.finish(*names, headers={"Host": f"evil.example:{run.port}"})[0] == 403
    assert run.request("GET", "/", headers={"Host": "evil.example"})[0] == 403

    for keep, reject in (
        (["A.JPG"], ["C.JPG"]),  # B missing
        (["A.JPG", "B.JPG", "Z.JPG"], ["C.JPG"]),  # unknown name
        (["A.JPG", "B.JPG"], ["B.JPG", "C.JPG"]),  # both keep and reject
        (["A.JPG", "B.JPG", "C.JPG"], "nope"),
    ):
        assert run.finish(keep, reject)[0] == 400
    status, _ = run.request("POST", "/api/finish", b"{not json", {"X-Keepshot-Token": run.token})
    assert status == 400

    assert not (tmp_path / "out" / "to_upload").exists()
    assert run.thread.is_alive()
    assert run.finish(*names)[0] == 200
    assert run.join() == 0


def test_thumbs_are_served_without_path_traversal(live, tmp_path):
    out = tmp_path / "out"
    (tmp_path / "secret.jpg").write_bytes(b"secret")
    (out / "thumbs").mkdir(parents=True)
    (out / "thumbs" / "link.jpg").symlink_to(tmp_path / "secret.jpg")
    run = live()

    thumb = json.loads((out / "results.json").read_text())["photos"][0]["thumb_rel"]
    status, body = run.request("GET", "/" + thumb)
    assert status == 200 and body.startswith(b"\xff\xd8")

    for path in (
        "/thumbs/../results.json",
        "/thumbs/%2e%2e/results.json",
        "/thumbs/..%2f..%2fsecret.jpg",
        "/thumbs/link.jpg",
        "/thumbs/",
        "/results.json",
    ):
        status, body = run.request("GET", path)
        assert status == 404, path
        assert b"secret" not in body and b"photos" not in body


def test_ctrl_c_during_review_stages_nothing(shoot, tmp_path, fake_client, monkeypatch):
    def _interrupt(self, poll=0.2):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.webbrowser, "open", lambda url: True)
    monkeypatch.setattr(cli.ReviewServer, "wait", _interrupt)
    out = tmp_path / "out"
    assert main([str(shoot), "--out", str(out), "--workers", "1"]) == 130
    assert (out / "results.json").exists()
    assert not (out / "to_upload").exists()


def _no_browser(url):
    raise AssertionError("--no-review must not open a browser")


def test_upload_dir_env_and_dest_flag_stage_into_folder_subdir(
    shoot, tmp_path, fake_client, monkeypatch
):
    monkeypatch.setattr(cli.webbrowser, "open", _no_browser)
    drive = tmp_path / "drive"
    (drive / "121_FUJI").mkdir(parents=True)
    (drive / "other.txt").write_text("keep me")
    (drive / "121_FUJI" / "old.txt").write_text("keep me too")
    (drive / "121_FUJI" / "A.JPG").write_text("stale copy of a photo now rejected")
    monkeypatch.setenv(cli.UPLOAD_DIR_ENV, str(drive))

    out = tmp_path / "out"
    assert main([str(shoot), "--out", str(out), "--workers", "1", "--no-review"]) == 0
    assert sorted(p.name for p in (drive / "121_FUJI").iterdir()) == ["B.JPG", "C.JPG", "old.txt"]
    assert (drive / "other.txt").read_text() == "keep me"
    assert not (out / "to_upload").exists()

    flag_dest = tmp_path / "flag"
    assert main([str(shoot), "--out", str(out), "--no-review", "--dest", str(flag_dest)]) == 0
    assert sorted(p.name for p in (flag_dest / "121_FUJI").iterdir()) == ["B.JPG", "C.JPG"]


@pytest.mark.parametrize("dest", ["parent", "source"])
def test_dest_that_is_or_contains_source_is_rejected(shoot, no_client, dest):
    target = shoot.parent if dest == "parent" else shoot
    assert main([str(shoot), "--no-review", "--dest", str(target)]) == 1
    assert sorted(p.name for p in shoot.iterdir()) == ["A.JPG", "B.JPG", "C.JPG"]


def test_live_review_streams_original_videos_by_opaque_id(
    shoot, tmp_path, fake_client, monkeypatch
):
    monkeypatch.setattr(cli, "find_tools", lambda: None)
    monkeypatch.setattr(cli, "reveal_folder", lambda path: None)
    (shoot / "D.MOV").write_bytes(bytes(range(256)) * 4)
    run = Live([str(shoot), "--out", str(tmp_path / "out"), "--workers", "1", "--ext", "jpg,mov"])
    monkeypatch.setattr(cli.webbrowser, "open", run.urls.put)
    run.start()

    media = json.loads(re.search(r'"media": (\{[^}]*\})', run.page).group(1))
    assert list(media) == ["D.MOV"]
    status, body = run.request("GET", f"/media/{media['D.MOV']}", headers={"Range": "bytes=4-7"})
    assert status == 206 and body == bytes([4, 5, 6, 7])

    assert run.finish(["A.JPG", "B.JPG", "C.JPG"], ["D.MOV"])[0] == 200
    assert run.join() == 0
    staged = sorted(p.name for p in (tmp_path / "out" / "to_upload").iterdir())
    assert staged == ["A.JPG", "B.JPG", "C.JPG"]
