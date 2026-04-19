from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

CONFIG_DIR = Path.home() / ".config" / "manhwa-dl"
CONFIG_FILE = CONFIG_DIR / "config.json"

DEFAULT_OUTPUT_DIR = Path.home() / "manhwa"

_KEY_MAP = {
    "output-dir": "output_dir",
    "timeout": "timeout",
    "retries": "retries",
}


@dataclass
class Config:
    output_dir: str = str(DEFAULT_OUTPUT_DIR)
    timeout: int = 30
    retries: int = 3

    @classmethod
    def is_configured(cls) -> bool:
        return CONFIG_FILE.exists()

    @classmethod
    def load(cls) -> Config:
        if not CONFIG_FILE.exists():
            return cls()
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})

    def save(self) -> None:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")

    def set(self, key: str, value: str) -> None:
        attr = _KEY_MAP.get(key, key.replace("-", "_"))
        if not hasattr(self, attr):
            raise ValueError(f"Unknown config key: {key!r}")
        field_type = type(getattr(self, attr))
        setattr(self, attr, field_type(value))
