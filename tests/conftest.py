"""Shared fixtures: synthetic JPGs and a fake Gemini Decision client (no network)."""

from __future__ import annotations

import shutil
import subprocess
import threading
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image, ImageDraw

from keepshot import cli


def make_jpg(
    path: Path,
    taken: datetime | None = None,
    size: tuple[int, int] = (64, 48),
    orientation: int | None = None,
    pattern: str = "solid",
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    exif = Image.Exif()
    if taken:
        exif.get_ifd(0x8769)[36867] = taken.strftime("%Y:%m:%d %H:%M:%S")
    if orientation:
        exif[274] = orientation

    img = Image.new("RGB", size, (120, 80, 40))
    draw = ImageDraw.Draw(img)
    w, h = size
    if pattern == "stripes_h":
        for y in range(0, h, 8):
            draw.rectangle([0, y, w, y + 3], fill=(240, 220, 40))
    elif pattern == "stripes_v":
        for x in range(0, w, 8):
            draw.rectangle([x, 0, x + 3, h], fill=(30, 180, 240))
    elif pattern == "checker":
        for y in range(0, h, 8):
            for x in range(0, w, 8):
                if ((x // 8) + (y // 8)) % 2 == 0:
                    draw.rectangle([x, y, x + 7, y + 7], fill=(230, 40, 90))
    elif pattern == "circle":
        draw.ellipse([w // 6, h // 6, 5 * w // 6, 5 * h // 6], fill=(40, 210, 120))
    img.save(path, format="JPEG", exif=exif)
    return path


class FakeDecisions:
    """Stands in for `client.decisions`; records every cluster request."""

    def __init__(
        self,
        choices: dict[str, tuple[str, dict[str, float]]] | None = None,
        raise_on_call: BaseException | None = None,
    ):
        self.calls: list[dict[str, Any]] = []
        self.choices = choices or {}
        self.raise_on_call = raise_on_call
        self._lock = threading.Lock()

    def create(self, *, model: str, input: Any, questions: dict[str, Any]) -> SimpleNamespace:
        with self._lock:
            self.calls.append({"model": model, "input": input, "questions": questions})
            exc, self.raise_on_call = self.raise_on_call, None
        if exc is not None:
            raise exc

        usage = SimpleNamespace(total_input_tokens=1000)
        answers: dict[str, Any] = {}
        keys = list(questions.keys())
        for idx, key in enumerate(keys):
            if key in self.choices:
                choice, probs = self.choices[key]
            elif len(keys) > 1 and idx == 0:
                # Default for multi-photo clusters: drop first as duplicate, keep rest
                choice = "drop_duplicate"
                probs = {"keep": 0.1, "drop_duplicate": 0.85, "drop_bad": 0.05}
            else:
                choice = "keep"
                probs = {"keep": 0.9, "drop_duplicate": 0.05, "drop_bad": 0.05}
            answers[key] = SimpleNamespace(
                choice=choice,
                probabilities=probs,
                confidence=max(probs.values()),
            )
        return SimpleNamespace(answers=answers, usage=usage)


class FakeClient:
    def __init__(self, decisions: FakeDecisions | None = None):
        self.decisions = decisions or FakeDecisions()


@pytest.fixture(autouse=True)
def isolated_config_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep tests isolated from the user's real ~/.config/keepshot/config.json."""
    cfg = tmp_path / ".config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg))
    return cfg


@pytest.fixture
def fake_client(monkeypatch: pytest.MonkeyPatch) -> FakeClient:
    client = FakeClient()
    monkeypatch.setattr(cli, "create_client", lambda api_key=None: client)
    return client


@pytest.fixture
def no_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the test if the CLI tries to reach the API."""

    def _boom(api_key: str | None = None) -> None:
        raise AssertionError("API client must not be created")

    monkeypatch.setattr(cli, "create_client", _boom)


FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")
needs_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="ffmpeg/ffprobe not installed")


def make_video(
    path: Path,
    created: datetime | None = None,
    duration: float = 2.0,
    source: str = "testsrc=size=320x180:rate=12",
) -> Path:
    """Render a tiny H.264 clip with ffmpeg; `created` is a naive local time."""
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", source, "-t", str(duration)]
    if created:
        utc = created.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000000Z")
        cmd += ["-metadata", f"creation_time={utc}"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(cmd, check=True, capture_output=True)
    return path


class FakeTTY:
    def isatty(self) -> bool:
        return True


@pytest.fixture
def tty(monkeypatch: pytest.MonkeyPatch):
    """Pretend stdin is a terminal and feed scripted answers to input()."""
    answers: list[str | BaseException] = []
    prompts: list[str] = []

    def fake_input(prompt: str = "") -> str:
        prompts.append(prompt)
        if not answers:
            raise AssertionError(f"unexpected prompt: {prompt!r}")
        nxt = answers.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        return nxt

    monkeypatch.setattr(cli.sys, "stdin", FakeTTY())
    monkeypatch.setattr("builtins.input", fake_input)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    return SimpleNamespace(answers=answers, prompts=prompts)
