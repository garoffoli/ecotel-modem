"""Per-application settings stored as JSON in the user's profile."""
from __future__ import annotations

import json
import os
from pathlib import Path


def settings_dir(app: str) -> Path:
    root = os.environ.get("TTYLIB_SETTINGS") or os.environ.get("APPDATA") or str(Path.home() / ".config")
    return Path(root) / app


class Settings:
    def __init__(self, app: str, defaults: dict):
        self.path = settings_dir(app) / "settings.json"
        self.data = dict(defaults)
        self.problem = ""
        try:
            loaded = json.loads(self.path.read_text("utf-8"))
            self.data.update({k: v for k, v in loaded.items() if type(v) is type(defaults.get(k))})
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError) as exc:
            self.problem = f"Settings could not be read, defaults are used: {exc}"

    def __getitem__(self, key):
        return self.data[key]

    def __setitem__(self, key, value):
        self.data[key] = value

    def save(self) -> str:
        """Returns an error message, or ''."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=2), "utf-8")
            tmp.replace(self.path)
            return ""
        except OSError as exc:
            return f"Settings could not be saved: {exc}"
