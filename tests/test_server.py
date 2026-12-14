"""HTTP Range streaming of original videos via opaque /media/<id> URLs."""

import http.client
import json
import os
import pathlib
import socket

import pytest

from keepshot import server as server_mod
from keepshot.server import ReviewServer, parse_range

SIZE = 300 * 1024 + 7


@pytest.fixture
def media(tmp_path):
    clip = tmp_path / "DSCF0001.MOV"
    clip.write_bytes(os.urandom(SIZE))
    pages = []

    def render(live):
        pages.append(live)
        return "<html>" + json.dumps(live) + "</html>"

    srv = ReviewServer(
        render, tmp_path / "thumbs", ["DSCF0001.MOV"], lambda keep: {}, {"DSCF0001.MOV": clip}
    )
    srv.start()
    yield srv, clip, pages[0]
    srv.close()


def _req(srv, method, path, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
    conn.request(method, path, headers=headers or {})
    resp = conn.getresponse()
    body = resp.read()
    conn.close()
    return resp, body


def test_page_gets_opaque_media_ids_not_paths(media):
    srv, clip, live = media
    media_id = live["media"]["DSCF0001.MOV"]
    assert str(clip) not in json.dumps(live)
    assert "MOV" not in media_id and "/" not in media_id
    assert srv.media == {media_id: clip}


def test_full_get_and_head_advertise_ranges(media):
    srv, clip, live = media
    url = "/media/" + live["media"]["DSCF0001.MOV"]

    resp, body = _req(srv, "GET", url)
    assert resp.status == 200
    assert resp.getheader("Accept-Ranges") == "bytes"
    assert resp.getheader("Content-Type") == "video/mp4"
    assert body == clip.read_bytes()

    resp, body = _req(srv, "HEAD", url)
    assert resp.status == 200 and body == b""
    assert resp.getheader("Content-Length") == str(SIZE)


@pytest.mark.parametrize(
    ("header", "start", "end"),
    [
        ("bytes=0-99", 0, 99),
        ("bytes=1000-", 1000, SIZE - 1),
        ("bytes=-10", SIZE - 10, SIZE - 1),
        (f"bytes=100-{SIZE * 2}", 100, SIZE - 1),
    ],
)
def test_single_byte_range_returns_206(media, header, start, end):
    srv, clip, live = media
    resp, body = _req(srv, "GET", "/media/" + live["media"]["DSCF0001.MOV"], {"Range": header})
    assert resp.status == 206
    assert resp.getheader("Content-Range") == f"bytes {start}-{end}/{SIZE}"
    assert resp.getheader("Content-Length") == str(end - start + 1)
    assert body == clip.read_bytes()[start : end + 1]


def test_unsatisfiable_range_returns_416(media):
    srv, _, live = media
    resp, body = _req(
        srv, "GET", "/media/" + live["media"]["DSCF0001.MOV"], {"Range": f"bytes={SIZE}-"}
    )
    assert resp.status == 416
    assert resp.getheader("Content-Range") == f"bytes */{SIZE}"
    assert body == b""


def test_parse_range_ignores_multi_and_malformed_ranges():
    assert parse_range(None, 10) is None
    assert parse_range("bytes=0-1,4-5", 10) is None
    assert parse_range("items=0-1", 10) is None
    assert parse_range("bytes=5-2", 10) is None
    assert parse_range("bytes=-0", 10) is False
    assert parse_range("bytes=0-", 0) is False


def test_unknown_ids_and_paths_are_404_and_host_is_checked(media, tmp_path):
    srv, _, live = media
    for path in ("/media/nope", "/media/", "/media/../DSCF0001.MOV", "/media/" + str(tmp_path)):
        assert _req(srv, "GET", path)[0].status == 404, path
    resp, _ = _req(srv, "GET", "/media/" + live["media"]["DSCF0001.MOV"], {"Host": "evil.example"})
    assert resp.status == 403


def test_media_is_streamed_in_bounded_chunks(media, monkeypatch):
    srv, clip, live = media
    expected = clip.read_bytes()
    reads: list[int] = []
    real_open = pathlib.Path.open

    def spy_open(self, mode="r", *args, **kwargs):
        fh = real_open(self, mode, *args, **kwargs)
        if self == clip:
            real_read = fh.read

            def read(n=-1):
                reads.append(n)
                return real_read(n)

            fh.read = read
        return fh

    monkeypatch.setattr(pathlib.Path, "open", spy_open)
    _, body = _req(srv, "GET", "/media/" + live["media"]["DSCF0001.MOV"])
    assert body == expected
    assert reads and all(0 < n <= server_mod.STREAM_CHUNK_BYTES for n in reads)
    assert len(reads) >= SIZE // server_mod.STREAM_CHUNK_BYTES


def test_client_abort_mid_stream_does_not_break_server(media):
    srv, clip, live = media
    sock = socket.create_connection(("127.0.0.1", srv.port), timeout=5)
    sock.sendall(
        f"GET /media/{live['media']['DSCF0001.MOV']} HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{srv.port}\r\n\r\n".encode()
    )
    sock.recv(1024)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")
    sock.close()  # abort like a browser scrubbing away

    resp, body = _req(srv, "GET", "/media/" + live["media"]["DSCF0001.MOV"], {"Range": "bytes=0-9"})
    assert resp.status == 206 and body == clip.read_bytes()[:10]
