"""User configuration storage for keepshot (restricted 0600 file permissions)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any


def config_path() -> Path:
    """Return the user config file path (respects XDG_CONFIG_HOME / APPDATA)."""
    if sys.platform == "win32" and (appdata := os.environ.get("APPDATA")):
        return Path(appdata) / "keepshot" / "config.json"
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".config"
    return root / "keepshot" / "config.json"


def _read_config(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_config(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(path.parent, 0o700)
    payload = (json.dumps(data, indent=2) + "\n").encode("utf-8")
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        if os.name == "posix":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def load_api_key() -> str | None:
    """Return the saved Gemini API key, or None if not configured."""
    key = _read_config(config_path()).get("api_key")
    if isinstance(key, str) and key.strip():
        return key.strip()
    return None


def save_api_key(api_key: str) -> Path:
    """Save the Gemini API key with owner-only permissions and return the config path."""
    cleaned = api_key.strip()
    if not cleaned:
        raise ValueError("API key cannot be empty.")
    path = config_path()
    data = _read_config(path)
    data["api_key"] = cleaned
    _write_config(path, data)
    return path


def clear_api_key() -> bool:
    """Remove the saved Gemini API key. Return True if one was present."""
    path = config_path()
    data = _read_config(path)
    if "api_key" not in data:
        return False
    del data["api_key"]
    if data:
        _write_config(path, data)
    else:
        path.unlink(missing_ok=True)
    return True
