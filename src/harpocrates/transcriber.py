from __future__ import annotations

import ctypes
import glob
from dataclasses import dataclass
from pathlib import Path
import numpy as np


def _preload_cuda_libs() -> None:
    """Preload pip-bundled CUDA 12 cuBLAS libs if present (for CUDA 13 systems)."""
    try:
        import nvidia.cublas

        lib_dir = Path(nvidia.cublas.__file__).resolve().parent / "lib"
        for lib_path in sorted(glob.glob(str(lib_dir / "libcublas*.so.*"))):
            ctypes.CDLL(lib_path, mode=ctypes.RTLD_GLOBAL)
    except Exception:
        pass


_preload_cuda_libs()

import ctranslate2  # noqa: E402
from faster_whisper import WhisperModel  # noqa: E402


@dataclass(frozen=True)
class TranscriptSegment:
    text: str
    language: str
    start: float
    end: float


def _detect_device() -> tuple[str, str]:
    try:
        if ctranslate2.get_cuda_device_count() > 0:
            return "cuda", "float16"
    except Exception:
        pass
    return "cpu", "int8"


class LocalTranscriber:
    """Thin wrapper around faster-whisper with CUDA preloading and CPU fallback."""

    def __init__(self, model_size: str = "small") -> None:
        self.model_size = model_size
        device, compute_type = _detect_device()
        self.device = device
        self.compute_type = compute_type
        self.model = WhisperModel(model_size, device=device, compute_type=compute_type)

    def _fallback_to_cpu(self) -> None:
        self.device = "cpu"
        self.compute_type = "int8"
        self.model = WhisperModel(self.model_size, device="cpu", compute_type="int8")

    def transcribe_array(
        self, audio: np.ndarray, language: str | None = None
    ) -> list[TranscriptSegment]:
        try:
            return self._transcribe_array_once(audio, language)
        except RuntimeError:
            if self.device != "cpu":
                self._fallback_to_cpu()
                return self._transcribe_array_once(audio, language)
            raise

    def _transcribe_array_once(
        self, audio: np.ndarray, language: str | None
    ) -> list[TranscriptSegment]:
        segments, info = self.model.transcribe(
            audio,
            language=language,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 400},
            beam_size=3,
            condition_on_previous_text=False,
        )
        return [
            TranscriptSegment(
                text=seg.text.strip(),
                language=info.language,
                start=seg.start,
                end=seg.end,
            )
            for seg in segments
            if seg.text.strip()
        ]

    def transcribe_file(
        self, audio_path: Path, language: str | None = None
    ) -> list[TranscriptSegment]:
        try:
            return self._transcribe_file_once(audio_path, language)
        except RuntimeError:
            if self.device != "cpu":
                self._fallback_to_cpu()
                return self._transcribe_file_once(audio_path, language)
            raise

    def _transcribe_file_once(
        self, audio_path: Path, language: str | None
    ) -> list[TranscriptSegment]:
        segments, info = self.model.transcribe(
            str(audio_path),
            language=language,
            vad_filter=True,
            beam_size=5,
        )
        return [
            TranscriptSegment(
                text=seg.text.strip(),
                language=info.language,
                start=seg.start,
                end=seg.end,
            )
            for seg in segments
            if seg.text.strip()
        ]
