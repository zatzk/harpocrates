from __future__ import annotations

import argparse
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from .audio import (
    AudioUtterance,
    PipeWireStreamReader,
    get_default_mic_source,
    get_default_monitor_source,
    with_temp_wav,
)
from .config import (
    DEFAULT_OUTPUT_DIR,
    LIVE_JSONL_FILE,
    LOG_FILE,
    PID_FILE,
    STATE_DIR,
    STATUS_FILE,
    SessionConfig,
)
from .diarizer import OnlineVoiceDiarizer
from .transcriber import LocalTranscriber
from .writer import NoteWriter, list_notes, summarize_note


def _is_pid_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _read_running_pid() -> int | None:
    if not PID_FILE.exists():
        return None
    try:
        pid = int(PID_FILE.read_text(encoding="utf-8").strip())
        if pid == os.getpid():
            return None
        return pid if _is_pid_running(pid) else None
    except ValueError:
        return None


def cmd_start(args: argparse.Namespace) -> int:
    existing_pid = _read_running_pid()
    if existing_pid:
        print(f"Harpocrates is already running (PID {existing_pid}).", file=sys.stderr)
        return 1

    if args.background:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("w", encoding="utf-8") as log_fh:
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "harpocrates.cli",
                    "start",
                    "--mode",
                    args.mode,
                    "--model",
                    args.model,
                    "--output-dir",
                    args.output_dir,
                    *(["--lang", args.lang] if args.lang else []),
                    *(["--note-path", args.note_path] if args.note_path else []),
                    *(["--summarize"] if args.summarize else []),
                ],
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        STATUS_FILE.write_text(
            json.dumps(
                {
                    "recording": True,
                    "phase": "starting",
                    "mode": args.mode,
                    "language": args.lang or ("pt" if args.mode == "meeting" else "en"),
                    "note_path": args.note_path or "",
                    "started_at": time.time(),
                    "lines": 0,
                    "pid": proc.pid,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(json.dumps({"started": True, "pid": proc.pid}))
        return 0

    config = SessionConfig(
        mode=args.mode,
        language=args.lang,
        model_size=args.model,
        output_dir=Path(args.output_dir),
        summarize=args.summarize,
    )

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")

    stop_event = threading.Event()

    def _handle_sig(_signum: int, _frame: object) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    resume_path = Path(args.note_path) if args.note_path else None
    if resume_path is not None and not resume_path.exists():
        print(f"Note not found: {resume_path}", file=sys.stderr)
        PID_FILE.unlink(missing_ok=True)
        return 1

    writer = NoteWriter(config, resume_path=resume_path)
    writer.update_status(recording=True, phase="loading model")
    transcriber = LocalTranscriber(model_size=config.model_size)
    diarizer = OnlineVoiceDiarizer(max_voices=config.max_voices)
    writer.update_status(recording=True, phase="recording")

    utterance_queue: queue.Queue[AudioUtterance] = queue.Queue()
    readers: list[PipeWireStreamReader] = []

    monitor_source = get_default_monitor_source()
    if monitor_source:
        readers.append(
            PipeWireStreamReader(
                source_name=monitor_source,
                channel_label="system",
                out_queue=utterance_queue,
                stop_event=stop_event,
            )
        )

    if config.mode == "meeting":
        mic_source = get_default_mic_source()
        if mic_source:
            readers.append(
                PipeWireStreamReader(
                    source_name=mic_source,
                    channel_label="mic",
                    out_queue=utterance_queue,
                    stop_event=stop_event,
                )
            )

    if not readers:
        print("No PipeWire audio sources found.", file=sys.stderr)
        writer.finalize()
        PID_FILE.unlink(missing_ok=True)
        return 1

    for reader in readers:
        reader.start()

    print(
        f"Harpocrates listening ({config.mode}, lang={config.resolved_language() or 'auto'}, "
        f"device={transcriber.device}) -> {writer.note_path}",
        flush=True,
    )

    try:
        while not stop_event.is_set() or not utterance_queue.empty():
            try:
                item = utterance_queue.get(timeout=0.3)
            except queue.Empty:
                continue

            segments = transcriber.transcribe_array(
                item.audio,
                language=config.resolved_language(),
            )
            if not segments:
                continue

            speaker = diarizer.identify(item.audio, item.speaker_channel)
            text = " ".join(seg.text for seg in segments).strip()
            if text:
                writer.append_line(speaker=speaker, text=text, ts=item.timestamp)
    finally:
        stop_event.set()
        for reader in readers:
            reader.stop()
        writer.finalize()
        PID_FILE.unlink(missing_ok=True)

    return 0


def cmd_stop(_args: argparse.Namespace) -> int:
    pid = _read_running_pid()
    if not pid:
        STATUS_FILE.write_text(
            json.dumps({"recording": False, "phase": "idle"}),
            encoding="utf-8",
        )
        print(json.dumps({"stopped": False, "reason": "not running"}))
        return 0

    os.kill(pid, signal.SIGTERM)
    for _ in range(40):
        if not _is_pid_running(pid):
            break
        time.sleep(0.25)

    print(json.dumps({"stopped": True, "pid": pid}))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    pid = _read_running_pid()
    status: dict[str, object] = {"recording": False, "phase": "idle"}
    if STATUS_FILE.exists():
        try:
            status = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass

    if status.get("recording") and not pid:
        bg_pid = status.get("pid")
        if not (
            status.get("phase") == "starting"
            and isinstance(bg_pid, int)
            and _is_pid_running(bg_pid)
        ):
            status["recording"] = False
            status["phase"] = "idle"

    if args.tail > 0 and LIVE_JSONL_FILE.exists():
        lines = LIVE_JSONL_FILE.read_text(encoding="utf-8").splitlines()
        recent = []
        for raw in lines[-args.tail :]:
            try:
                recent.append(json.loads(raw))
            except json.JSONDecodeError:
                pass
        status["recent"] = recent

    print(json.dumps(status, ensure_ascii=False))
    return 0


def cmd_video(args: argparse.Namespace) -> int:
    config = SessionConfig(
        mode="video",
        language=args.lang,
        model_size=args.model,
        output_dir=Path(args.output_dir),
        summarize=args.summarize,
    )
    transcriber = LocalTranscriber(model_size=config.model_size)
    writer = NoteWriter(config, title=args.title or "video-transcript")

    def _process(wav_path: Path) -> None:
        segments = transcriber.transcribe_file(
            wav_path,
            language=config.resolved_language(),
        )
        for seg in segments:
            writer.append_line(speaker="Speaker", text=seg.text)

    try:
        with_temp_wav(args.source, _process)
    finally:
        writer.finalize()

    print(f"Saved note: {writer.note_path}")
    return 0


def cmd_notes(args: argparse.Namespace) -> int:
    notes = list_notes(Path(args.output_dir), limit=args.limit)
    print(json.dumps(notes, ensure_ascii=False))
    return 0


def cmd_summarize(args: argparse.Namespace) -> int:
    result = summarize_note(Path(args.note_path), model=args.model)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="harpocrates",
        description="Local real-time voice, meeting, and video notes for Obsidian.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_start = sub.add_parser("start", help="Start live recording & transcription")
    p_start.add_argument("--mode", choices=["meeting", "video"], default="meeting")
    p_start.add_argument("--lang", default=None, help="pt, en, or auto")
    p_start.add_argument("--model", default="small", help="faster-whisper model size")
    p_start.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR))
    p_start.add_argument("--note-path", default=None, help="Existing note to resume/append")
    p_start.add_argument("--summarize", action="store_true")
    p_start.add_argument("--background", action="store_true")
    p_start.set_defaults(func=cmd_start)

    p_stop = sub.add_parser("stop", help="Stop active recording")
    p_stop.set_defaults(func=cmd_stop)

    p_status = sub.add_parser("status", help="Show JSON status and recent lines")
    p_status.add_argument("--tail", type=int, default=20)
    p_status.set_defaults(func=cmd_status)

    p_notes = sub.add_parser("notes", help="List existing voice notes as JSON")
    p_notes.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR))
    p_notes.add_argument("--limit", type=int, default=30)
    p_notes.set_defaults(func=cmd_notes)

    p_sum = sub.add_parser("summarize", help="Summarize a note with local Ollama")
    p_sum.add_argument("note_path", help="Path to the .md note file")
    p_sum.add_argument("--model", default="qwen2.5:3b")
    p_sum.set_defaults(func=cmd_summarize)

    p_video = sub.add_parser("video", help="Transcribe a video file or URL")
    p_video.add_argument("source", help="Local file path or YouTube/video URL")
    p_video.add_argument("--lang", default="en", help="en, pt, or auto")
    p_video.add_argument("--model", default="small")
    p_video.add_argument("--title", default=None)
    p_video.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR))
    p_video.add_argument("--summarize", action="store_true")
    p_video.set_defaults(func=cmd_video)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    raise SystemExit(args.func(args))


if __name__ == "__main__":
    main()
