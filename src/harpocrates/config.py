from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

Mode = Literal["meeting", "video"]


def _default_output_dir() -> Path:
    env = os.environ.get("HARPOCRATES_OUTPUT_DIR")
    if env:
        return Path(env).expanduser()
    obsidian_dir = (
        Path.home()
        / "GoogleDrive"
        / "Obsidian"
        / "Vault"
        / "05 - Fleeting"
        / "voice notes"
    )
    if obsidian_dir.exists():
        return obsidian_dir
    return Path.home() / "Documents" / "harpocrates-notes"


DEFAULT_OUTPUT_DIR = _default_output_dir()
STATE_DIR = Path.home() / ".local" / "state" / "harpocrates"
STATUS_FILE = STATE_DIR / "status.json"
LIVE_JSONL_FILE = STATE_DIR / "live.jsonl"
PID_FILE = STATE_DIR / "daemon.pid"
LOG_FILE = STATE_DIR / "daemon.log"

SAMPLE_RATE = 16000
CHANNELS = 1
BYTES_PER_SAMPLE = 2  # s16le


@dataclass(frozen=True)
class SessionConfig:
    mode: Mode = "meeting"
    language: str | None = None
    model_size: str = "small"
    output_dir: Path = DEFAULT_OUTPUT_DIR
    max_voices: int = 6
    summarize: bool = False
    ollama_model: str = "qwen2.5:3b"

    def resolved_language(self) -> str | None:
        if self.language == "auto":
            return None
        if self.language:
            return self.language
        return "pt" if self.mode == "meeting" else "en"
