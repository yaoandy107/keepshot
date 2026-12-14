import os
import stat
from datetime import datetime

from conftest import make_jpg

from keepshot import cli
from keepshot.config import clear_api_key, config_path, load_api_key, save_api_key


def test_save_load_and_clear_api_key_with_restricted_permissions():
    assert load_api_key() is None

    path = save_api_key("  secret-key-123  ")
    assert path == config_path()
    assert load_api_key() == "secret-key-123"
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700

    assert clear_api_key() is True
    assert load_api_key() is None
    assert not path.exists()
    assert clear_api_key() is False


def test_env_key_takes_priority_over_saved_key(tmp_path, monkeypatch):
    src = tmp_path / "shoot"
    make_jpg(src / "A.JPG", datetime(2026, 11, 22, 10, 0, 0))
    save_api_key("saved-key")

    seen: list[str | None] = []

    def _capture(api_key=None):
        seen.append(api_key)
        raise RuntimeError("stop after capture")

    monkeypatch.setattr(cli, "create_client", _capture)
    monkeypatch.setenv("GEMINI_API_KEY", "env-key")
    assert cli.main([str(src), "--out", str(tmp_path / "o1"), "--no-review"]) == 1
    assert seen[-1] == "env-key"

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert cli.main([str(src), "--out", str(tmp_path / "o2"), "--no-review"]) == 1
    assert seen[-1] == "saved-key"


def test_interactive_prompt_saves_key_and_continues(tmp_path, fake_client, monkeypatch):
    src = tmp_path / "shoot"
    make_jpg(src / "A.JPG", datetime(2026, 11, 22, 10, 0, 0))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli.getpass, "getpass", lambda _prompt: "prompted-key")

    seen: list[str | None] = []

    def _capture(api_key=None):
        seen.append(api_key)
        return fake_client

    monkeypatch.setattr(cli, "create_client", _capture)

    assert cli.main([str(src), "--out", str(tmp_path / "out"), "--no-review"]) == 0
    assert seen == ["prompted-key"]
    assert load_api_key() == "prompted-key"


def test_auth_subcommand_saves_and_clears(monkeypatch):
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli.getpass, "getpass", lambda _prompt: "auth-key")

    assert cli.main(["auth"]) == 0
    assert load_api_key() == "auth-key"

    assert cli.main(["auth", "--clear"]) == 0
    assert load_api_key() is None
