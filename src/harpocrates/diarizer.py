from __future__ import annotations

from dataclasses import dataclass
import numpy as np

from .config import SAMPLE_RATE


@dataclass
class VoiceCluster:
    label: str
    centroid: np.ndarray
    count: int = 1


class OnlineVoiceDiarizer:
    """Lightweight online speaker clustering using spectral & pitch-band voiceprints."""

    def __init__(self, similarity_threshold: float = 0.88, max_voices: int = 6) -> None:
        self.similarity_threshold = similarity_threshold
        self.max_voices = max_voices
        self.clusters: list[VoiceCluster] = []

    def identify(self, audio: np.ndarray, channel: str) -> str:
        if channel == "mic":
            return "You"

        if len(audio) < int(SAMPLE_RATE * 0.6):
            return self.clusters[-1].label if self.clusters else "Voice 1"

        emb = self._extract_voiceprint(audio)
        if emb is None:
            return self.clusters[-1].label if self.clusters else "Voice 1"

        best_idx = -1
        best_sim = -1.0
        for idx, cluster in enumerate(self.clusters):
            sim = float(np.dot(emb, cluster.centroid))
            if sim > best_sim:
                best_sim = sim
                best_idx = idx

        if best_idx >= 0 and (
            best_sim >= self.similarity_threshold or len(self.clusters) >= self.max_voices
        ):
            cluster = self.clusters[best_idx]
            updated = cluster.centroid * cluster.count + emb
            norm = float(np.linalg.norm(updated))
            if norm > 0:
                cluster.centroid = updated / norm
            cluster.count += 1
            return cluster.label

        label = f"Voice {len(self.clusters) + 1}"
        self.clusters.append(VoiceCluster(label=label, centroid=emb))
        return label

    @staticmethod
    def _extract_voiceprint(audio: np.ndarray) -> np.ndarray | None:
        win_len = 400  # 25 ms at 16 kHz
        hop_len = 160  # 10 ms
        if len(audio) < win_len:
            return None

        frames = np.lib.stride_tricks.sliding_window_view(audio, win_len)[::hop_len]
        # Keep active frames only
        frame_rms = np.sqrt(np.mean(frames * frames, axis=1))
        active = frames[frame_rms > (np.max(frame_rms) * 0.15)]
        if len(active) < 5:
            return None

        window = np.hanning(win_len).astype(np.float32)
        spec = np.abs(np.fft.rfft(active * window, axis=1)) + 1e-7
        log_spec = np.log(spec)

        # Pool into 24 log-spaced frequency bands up to 6 kHz
        freqs = np.fft.rfftfreq(win_len, d=1.0 / SAMPLE_RATE)
        edges = np.geomspace(80.0, 6000.0, 25)
        bands = []
        for lo, hi in zip(edges[:-1], edges[1:]):
            mask = (freqs >= lo) & (freqs < hi)
            if np.any(mask):
                bands.append(np.mean(log_spec[:, mask], axis=1))
        if not bands:
            return None

        band_mat = np.stack(bands, axis=1)
        feat = np.concatenate([np.mean(band_mat, axis=0), np.std(band_mat, axis=0)])
        feat = feat - np.mean(feat)
        norm = float(np.linalg.norm(feat))
        return (feat / norm).astype(np.float32) if norm > 1e-6 else None
