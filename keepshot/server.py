"""Tiny localhost server for the live review flow: serve the gallery, accept Finish."""

from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import threading
from collections.abc import Callable, Collection, Mapping
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote, urlsplit

TOKEN_HEADER = "X-Keepshot-Token"
MAX_BODY_BYTES = 8 * 1024 * 1024
STREAM_CHUNK_BYTES = 64 * 1024
# .mov is served as video/mp4: same ISO media container, and far more browsers will play it.
VIDEO_TYPES = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/mp4"}
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def parse_range(header: str | None, size: int) -> tuple[int, int] | bool | None:
    """Parse a single `Range: bytes=...` header against a file of `size` bytes.

    Returns (start, end) inclusive, None to serve the whole file (no/ignored header,
    e.g. multiple ranges), or False when the range cannot be satisfied (416).
    """
    if not header:
        return None
    m = _RANGE_RE.match(header.strip())
    if not m:
        return None
    first, last = m.groups()
    if not first and not last:
        return None
    if not first:  # suffix range: last N bytes
        n = int(last)
        if n == 0 or size == 0:
            return False
        return max(0, size - n), size - 1
    start = int(first)
    end = int(last) if last else size - 1
    if last and end < start:
        return None
    if start >= size:
        return False
    return start, min(end, size - 1)


# (keep_names) -> JSON-able result shown to the user, e.g. {"saved": 3, "dest": "/x"}.
FinishHandler = Callable[[list[str]], dict[str, Any]]


def reveal_folder(path: Path) -> None:
    """Best-effort: open `path` in the OS file manager. Never raises."""
    try:
        if sys.platform == "darwin":
            cmd = ["open", str(path)]
        elif sys.platform == "win32":
            os.startfile(path)  # type: ignore[attr-defined]
            return
        else:
            cmd = ["xdg-open", str(path)]
        subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
    except Exception:
        pass


def validate_picks(data: Any, names: Collection[str]) -> list[str]:
    """Return keep names if `data` is {"keep": [...], "reject": [...]} covering exactly `names`."""
    if not isinstance(data, dict):
        raise ValueError("body must be a JSON object")
    keep, reject = data.get("keep"), data.get("reject")
    if not isinstance(keep, list) or not isinstance(reject, list):
        raise ValueError("keep and reject must be lists")
    if not all(isinstance(n, str) for n in (*keep, *reject)):
        raise ValueError("photo names must be strings")
    keep_set, reject_set = set(keep), set(reject)
    if len(keep_set) != len(keep) or len(reject_set) != len(reject) or keep_set & reject_set:
        raise ValueError("each photo must appear exactly once")
    if keep_set | reject_set != set(names):
        raise ValueError("picks do not match the photos in this review")
    return keep


class ReviewServer:
    """Serves one review session on 127.0.0.1 until Finish succeeds or `close()` is called."""

    def __init__(
        self,
        render_page: Callable[[dict[str, Any]], str],
        thumbs_dir: Path,
        photo_names: Collection[str],
        on_finish: FinishHandler,
        media_files: Mapping[str, Path] | None = None,
    ):
        self.token = secrets.token_urlsafe(32)
        self.thumbs_dir = thumbs_dir.resolve()
        self.photo_names = frozenset(photo_names)
        self.on_finish = on_finish
        self.finished = threading.Event()
        self.result: dict[str, Any] | None = None
        self._finish_lock = threading.Lock()
        # Opaque per-session IDs: the browser never sends a filesystem path.
        self.media: dict[str, Path] = {}
        media_ids: dict[str, str] = {}
        for name, path in (media_files or {}).items():
            media_id = secrets.token_urlsafe(12)
            self.media[media_id] = Path(path)
            media_ids[name] = media_id
        self.media_ids = media_ids
        self._page = render_page({"token": self.token, "media": media_ids}).encode("utf-8")
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), self._handler_class())
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/"
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        if self._thread.is_alive():
            self.httpd.shutdown()
        self.httpd.server_close()

    def wait(self, poll: float = 0.2) -> dict[str, Any]:
        """Block until Finish succeeds; Ctrl-C propagates as KeyboardInterrupt."""
        while not self.finished.wait(poll):
            pass
        assert self.result is not None
        return self.result

    def _finish(self, keep: list[str]) -> tuple[HTTPStatus, dict[str, Any]]:
        with self._finish_lock:
            if self.finished.is_set():
                return HTTPStatus.CONFLICT, {"error": "Review already finished."}
            try:
                self.result = self.on_finish(keep)
            except Exception as exc:
                return HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Could not save: {exc}"}
            return HTTPStatus.OK, self.result

    def _handler_class(self) -> type[BaseHTTPRequestHandler]:
        server = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "keepshot"
            sys_version = ""

            def log_message(self, format: str, *args: Any) -> None:
                pass

            def _send(self, status: HTTPStatus, body: bytes, content_type: str) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def _json(self, status: HTTPStatus, data: dict[str, Any]) -> None:
                self._send(status, json.dumps(data).encode("utf-8"), "application/json")

            def _host_ok(self) -> bool:
                # Reject DNS-rebinding requests (Host: evil.example) that resolve to 127.0.0.1.
                allowed = (f"127.0.0.1:{server.port}", f"localhost:{server.port}")
                if self.headers.get("Host", "") in allowed:
                    return True
                self._json(HTTPStatus.FORBIDDEN, {"error": "Forbidden host."})
                return False

            def do_GET(self) -> None:
                if not self._host_ok():
                    return
                path = urlsplit(self.path).path
                if path == "/":
                    self._send(HTTPStatus.OK, server._page, "text/html; charset=utf-8")
                    return
                if path.startswith("/media/"):
                    self._media(path[len("/media/") :])
                    return
                thumb = self._thumb_path(path)
                if thumb is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "Not found."})
                    return
                self._send(HTTPStatus.OK, thumb.read_bytes(), "image/jpeg")

            do_HEAD = do_GET

            def _media(self, media_id: str) -> None:
                path = server.media.get(media_id)
                try:
                    size = path.stat().st_size if path is not None and path.is_file() else -1
                except OSError:
                    size = -1
                if path is None or size < 0:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "Not found."})
                    return
                rng = parse_range(self.headers.get("Range"), size)
                if rng is False:
                    self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.send_header("Accept-Ranges", "bytes")
                    self.end_headers()
                    return
                start, end = rng if rng else (0, size - 1)
                length = max(0, end - start + 1)
                try:
                    self.send_response(HTTPStatus.PARTIAL_CONTENT if rng else HTTPStatus.OK)
                    content_type = VIDEO_TYPES.get(path.suffix.lower(), "application/octet-stream")
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(length))
                    self.send_header("Accept-Ranges", "bytes")
                    if rng:
                        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    if self.command == "HEAD" or not length:
                        return
                    with path.open("rb") as fh:
                        fh.seek(start)
                        remaining = length
                        while remaining > 0:
                            chunk = fh.read(min(STREAM_CHUNK_BYTES, remaining))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            remaining -= len(chunk)
                except OSError:
                    # Browsers abort media requests constantly while scrubbing
                    # (broken pipe / reset); just drop the connection quietly.
                    self.close_connection = True

            def _thumb_path(self, path: str) -> Path | None:
                if not path.startswith("/thumbs/"):
                    return None
                rel = PurePosixPath(unquote(path[len("/thumbs/") :]))
                if not rel.parts or rel.is_absolute() or ".." in rel.parts or "\\" in str(rel):
                    return None
                candidate = server.thumbs_dir.joinpath(*rel.parts).resolve()
                if not candidate.is_relative_to(server.thumbs_dir) or not candidate.is_file():
                    return None
                return candidate

            def do_POST(self) -> None:
                if not self._host_ok():
                    return
                if urlsplit(self.path).path != "/api/finish":
                    self._json(HTTPStatus.NOT_FOUND, {"error": "Not found."})
                    return
                token = self.headers.get(TOKEN_HEADER, "")
                if not hmac.compare_digest(token.encode(), server.token.encode()):
                    self._json(HTTPStatus.FORBIDDEN, {"error": "Invalid session token."})
                    return
                try:
                    length = int(self.headers.get("Content-Length", ""))
                    if not 0 < length <= MAX_BODY_BYTES:
                        raise ValueError("bad Content-Length")
                    keep = validate_picks(json.loads(self.rfile.read(length)), server.photo_names)
                except (ValueError, UnicodeDecodeError) as exc:
                    self._json(HTTPStatus.BAD_REQUEST, {"error": f"Malformed request: {exc}"})
                    return
                status, data = server._finish(keep)
                self._json(status, data)
                if status == HTTPStatus.OK:
                    server.finished.set()

        return Handler
