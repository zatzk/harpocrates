from __future__ import annotations

import queue
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

from .config import BYTES_PER_SAMPLE, SAMPLE_RATE


@dataclass(frozen=True)
class AudioUtterance:
    speaker_channel: str  # "mic" or "system"
    audio: np.ndarray  # float32 mono 16kHz in [-1, 1]
    timestamp: float


def _run_pactl(args: list[str]) -> str:
    res = subprocess.run(
        ["pactl", *args],
        capture_output=True,
        text=True,
        check=False,
    )
    return res.stdout.strip()


def get_default_mic_source() -> str:
    return _run_pactl(["get-default-source"])


def get_default_monitor_source() -> str:
    sink = _run_pactl(["get-default-sink"])
    return f"{sink}.monitor" if sink else ""


class PipeWireStreamReader:
    """Captures a PipeWire source via parec and segments speech via energy+hangover VAD."""

    def __init__(
        self,
        source_name: str,
        channel_label: str,
        out_queue: queue.Queue[AudioUtterance],
        stop_event: threading.Event,
        energy_threshold: float = 0.012,
        hangover_sec: float = 0.75,
        min_speech_sec: float = 0.8,
        max_chunk_sec: float = 12.0,
    ) -> None:
        self.source_name = source_name
        self.channel_label = channel_label
        self.out_queue = out_queue
        self.stop_event = stop_event
        self.energy_threshold = energy_threshold
        self.hangover_sec = hangover_sec
        self.min_speech_sec = min_speech_sec
        self.max_chunk_sec = max_chunk_sec
        self._proc: subprocess.Popen[bytes] | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        cmd = [
            "parec",
            f"--format=s16le",
            f"--rate={SAMPLE_RATE}",
            "--channels=1",
            "--latency-msec=100",
        ]
        if self.source_name:
            cmd.extend(["-d", self.source_name])

        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        self._thread = threading.Thread(
            target=self._read_loop,
            name=f"pw-{self.channel_label}",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2)

    def _read_loop(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        frame_samples = int(SAMPLE_RATE * 0.1)  # 100 ms frames
        frame_bytes = frame_samples * BYTES_PER_SAMPLE

        speech_frames: list[np.ndarray] = []
        in_speech = False
        silence_duration = 0.0
        speech_duration = 0.0
        utterance_start = 0.0

        def flush_speech() -> None:
            nonlocal speech_frames, in_speech, silence_duration, speech_duration
            if speech_frames and speech_duration >= self.min_speech_sec:
                audio = np.concatenate(speech_frames)
                self.out_queue.put(
                    AudioUtterance(
                        speaker_channel=self.channel_label,
                        audio=audio,
                        timestamp=utterance_start,
                    )
                )
            speech_frames = []
            in_speech = False
            silence_duration = 0.0
            speech_duration = 0.0

        while not self.stop_event.is_set():
            raw = self._proc.stdout.read(frame_bytes)
            if not raw:
                break
            samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            rms = float(np.sqrt(np.mean(samples * samples)))

            if rms >= self.energy_threshold:
                if not in_speech:
                    in_speech = True
                    utterance_start = time.time()
                speech_frames.append(samples)
                speech_duration += len(samples) / SAMPLE_RATE
                silence_duration = 0.0
                if speech_duration >= self.max_chunk_sec:
                    flush_speech()
            elif in_speech:
                speech_frames.append(samples)
                silence_duration += len(samples) / SAMPLE_RATE
                speech_duration += len(samples) / SAMPLE_RATE
                if silence_duration >= self.hangover_sec:
                    flush_speech()

        flush_speech()


def extract_audio_to_wav(source: str, work_dir: Path) -> Path:
    """Downloads (if URL) or extracts 16kHz mono WAV from a video/audio file."""
    wav_path = work_dir / "audio.wav"
    is_url = source.startswith("http://") or source.startswith("https://")

    if is_url:
        if not shutil.which("yt-dlp"):
            raise RuntimeError("yt-dlp is required to transcribe video URLs.")
        dl_template = str(work_dir / "source.%(ext)s")
        subprocess.run(
            ["yt-dlp", "-x", "--audio-format", "wav", "-o", dl_template, source],
            check=True,
        )
        candidates = list(work_dir.glob("source.*"))
        if not candidates:
            raise RuntimeError("yt-dlp did not produce an audio file.")
        input_path = str(candidates[0])
    else:
        input_path = source

    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            input_path,
            "-ac",
            "1",
            "-ar",
            str(SAMPLE_RATE),
            "-vn",
            str(wav_path),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return wav_path


def with_temp_wav(source: str, callback: Callable[[Path], None]) -> None:
    with tempfile.TemporaryDirectory(prefix="harpocrates_") as tmp:
        wav_path = extract_audio_to_wav(source, Path(tmp))
        callback(wav_path)
