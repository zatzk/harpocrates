from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
import httpx

from .config import LIVE_JSONL_FILE, STATE_DIR, STATUS_FILE, SessionConfig

_LINE_RE = re.compile(r"^- \*\*(\d{2}:\d{2}:\d{2}) — ([^:*]+):\*\* (.*)$")
_OLLAMA_BASE = "http://127.0.0.1:11434"


class NoteWriter:
    """Streams transcript lines to an Obsidian Markdown file and live state files."""

    def __init__(
        self,
        config: SessionConfig,
        title: str | None = None,
        resume_path: Path | None = None,
    ) -> None:
        self.config = config
        self.started_at = datetime.now()
        self.started_ts = time.time()
        self.config.output_dir.mkdir(parents=True, exist_ok=True)
        STATE_DIR.mkdir(parents=True, exist_ok=True)

        if resume_path is not None:
            self.note_path = resume_path
            self.lines_count = self._prepare_resumed_note()
        else:
            stamp = self.started_at.strftime("%Y-%m-%d %H-%M-%S")
            safe_title = f"{stamp} {title}" if title else f"{stamp} {config.mode}"
            self.note_path = self.config.output_dir / f"{safe_title}.md"
            self.lines_count = 0

            lang_label = config.resolved_language() or "auto"
            header = (
                "---\n"
                f"date: {self.started_at.isoformat(timespec='seconds')}\n"
                f"mode: {config.mode}\n"
                f"language: {lang_label}\n"
                "status: recording\n"
                "tags:\n"
                "  - voice-note\n"
                f"  - {config.mode}\n"
                "---\n\n"
                f"# {safe_title}\n\n"
                "## Transcript\n\n"
            )
            self.note_path.write_text(header, encoding="utf-8")
            LIVE_JSONL_FILE.write_text("", encoding="utf-8")

        self.update_status(recording=True)

    def _prepare_resumed_note(self) -> int:
        content = self.note_path.read_text(encoding="utf-8")
        content = content.replace("status: completed\n", "status: recording\n", 1)
        resume_stamp = self.started_at.strftime("%H:%M:%S")
        if not content.endswith("\n"):
            content += "\n"
        content += f"\n### Resumed {resume_stamp}\n\n"
        self.note_path.write_text(content, encoding="utf-8")

        existing_entries = parse_note_lines(self.note_path)
        LIVE_JSONL_FILE.write_text(
            "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in existing_entries),
            encoding="utf-8",
        )
        return len(existing_entries)

    def append_line(self, speaker: str, text: str, ts: float | None = None) -> None:
        dt = datetime.fromtimestamp(ts) if ts else datetime.now()
        time_str = dt.strftime("%H:%M:%S")
        md_line = f"- **{time_str} — {speaker}:** {text}\n"

        with self.note_path.open("a", encoding="utf-8") as fh:
            fh.write(md_line)
            fh.flush()
            os.fsync(fh.fileno())

        entry = {
            "time": time_str,
            "speaker": speaker,
            "text": text,
        }
        with LIVE_JSONL_FILE.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            fh.flush()

        self.lines_count += 1
        self.update_status(recording=True)

    def update_status(self, recording: bool, phase: str = "recording") -> None:
        payload = {
            "recording": recording,
            "phase": phase,
            "mode": self.config.mode,
            "language": self.config.resolved_language() or "auto",
            "note_path": str(self.note_path),
            "started_at": self.started_ts,
            "lines": self.lines_count,
            "pid": os.getpid() if recording else None,
        }
        STATUS_FILE.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def finalize(self) -> None:
        if self.config.summarize and self.lines_count > 0:
            self.update_status(recording=True, phase="summarizing")
            summarize_note(self.note_path, model=self.config.ollama_model)

        content = self.note_path.read_text(encoding="utf-8")
        content = content.replace("status: recording\n", "status: completed\n", 1)
        self.note_path.write_text(content, encoding="utf-8")
        self.update_status(recording=False, phase="idle")


def _resolve_ollama_model(preferred: str | None) -> tuple[str | None, str | None]:
    try:
        resp = httpx.get(f"{_OLLAMA_BASE}/api/tags", timeout=5.0)
        resp.raise_for_status()
        installed = [m["name"] for m in resp.json().get("models", []) if m.get("name")]
    except Exception as exc:
        return None, f"Could not reach Ollama at {_OLLAMA_BASE}: {exc}"

    if not installed:
        return None, "No Ollama model installed. Run: ollama pull qwen2.5:3b"

    if preferred and preferred in installed:
        return preferred, None
    return installed[0], None


def _extract_transcript_section(content: str) -> str:
    marker = "## Transcript"
    if marker in content:
        return content.split(marker, 1)[1].strip()
    return content.strip()


def _upsert_summary_section(content: str, summary: str) -> str:
    summary_block = f"## Summary\n\n{summary.strip()}\n\n"
    if "## Summary\n" in content and "## Transcript\n" in content:
        before = content.split("## Summary\n", 1)[0]
        after = "## Transcript\n" + content.split("## Transcript\n", 1)[1]
        return f"{before}{summary_block}{after}"
    if "## Transcript\n" in content:
        before, after = content.split("## Transcript\n", 1)
        return f"{before}{summary_block}## Transcript\n{after}"
    return f"{content.rstrip()}\n\n{summary_block}"


def summarize_note(note_path: Path, model: str | None = None) -> dict[str, object]:
    if not note_path.exists():
        return {"ok": False, "error": f"Note not found: {note_path}"}

    content = note_path.read_text(encoding="utf-8")
    transcript = _extract_transcript_section(content)
    if not transcript:
        return {"ok": False, "error": "Note has no transcript content yet."}

    chosen_model, err = _resolve_ollama_model(model)
    if err or not chosen_model:
        return {"ok": False, "error": err or "No Ollama model available."}

    prompt = (
        "You are turning a raw speech-to-text transcript into clear, understandable notes.\n"
        "Write in the primary language of the transcript (Portuguese if mostly Portuguese, English if mostly English).\n"
        "Fix obvious speech-to-text typos from context without inventing facts.\n"
        "Format the output in Markdown using these exact sections:\n"
        "### Core Idea\n"
        "(1-2 crisp sentences explaining what this recording is about and its central point.)\n\n"
        "### Key Points\n"
        "- (Clear, structured bullet points explaining the main ideas discussed.)\n\n"
        "### Takeaways & Action Items\n"
        "- (Concrete conclusions, lessons, or next steps; write 'None' if purely informational.)\n\n"
        f"Transcript:\n{transcript}"
    )

    try:
        resp = httpx.post(
            f"{_OLLAMA_BASE}/api/generate",
            json={
                "model": chosen_model,
                "prompt": prompt,
                "stream": False,
            },
            timeout=120.0,
        )
        resp.raise_for_status()
        summary = (resp.json().get("response") or "").strip()
    except Exception as exc:
        return {"ok": False, "error": f"Ollama generation failed: {exc}"}

    if not summary:
        return {"ok": False, "error": "Ollama returned an empty summary."}

    updated = _upsert_summary_section(content, summary)
    note_path.write_text(updated, encoding="utf-8")
    return {
        "ok": True,
        "model": chosen_model,
        "note_path": str(note_path),
        "summary": summary,
    }


def parse_note_lines(note_path: Path) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    if not note_path.exists():
        return entries
    for line in note_path.read_text(encoding="utf-8").splitlines():
        m = _LINE_RE.match(line.strip())
        if m:
            entries.append(
                {"time": m.group(1), "speaker": m.group(2), "text": m.group(3)}
            )
    return entries


def _extract_summary_section(content: str) -> str:
    if "## Summary\n" not in content:
        return ""
    after = content.split("## Summary\n", 1)[1]
    if "\n## Transcript" in after:
        after = after.split("\n## Transcript", 1)[0]
    return after.strip()


def list_notes(output_dir: Path, limit: int = 30) -> list[dict[str, object]]:
    if not output_dir.exists():
        return []
    files = sorted(
        output_dir.glob("*.md"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )[:limit]

    notes: list[dict[str, object]] = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        mode = "video" if "\nmode: video\n" in text else "meeting"
        status = "recording" if "\nstatus: recording\n" in text else "completed"
        entries = parse_note_lines(path)
        summary = _extract_summary_section(text)
        notes.append(
            {
                "name": path.name,
                "stem": path.stem,
                "path": str(path),
                "mode": mode,
                "status": status,
                "lines": len(entries),
                "has_summary": bool(summary),
                "summary": summary,
                "preview": entries[-8:],
            }
        )
    return notes
