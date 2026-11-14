# Harpocrates

Local, real-time voice, meeting, and video transcriber that streams speaker-labeled Markdown notes straight into your Obsidian vault (or any folder), paired with a sticky always-on-top **Omarchy** desktop bar plugin.

Everything runs **100% locally** using small models (`faster-whisper` on CUDA/CPU + PipeWire + local Ollama).

---

## Features

- **Dual Capture Modes:**
  - **Meeting mode (`meeting`):** Captures both your **microphone** (`You`) and **PipeWire system audio** (`Voice 1`, `Voice 2`, ...), defaulting to Portuguese (`pt`) with natural handling of mixed English technical terms.
  - **Video mode (`video`):** Captures PipeWire system/browser audio only (ideal for lectures, reels, YouTube, or recorded talks), defaulting to English (`en`).
- **Live Markdown Streaming:** Appends timestamped lines with `fsync` to a `.md` file in real time so Obsidian updates live while you watch or talk.
- **Speaker Separation:** Separates `You` (mic channel) from remote speakers (`Voice 1..N`) via online spectral voiceprint clustering.
- **Resume Existing Notes:** Pick up any previous note (`--note-path`) and keep appending under a `### Resumed HH:MM:SS` heading if a session stopped early.
- **On-Demand AI Summary:** Click **Summarize** at any time (during or after recording) to extract **Core Idea**, **Key Points**, and **Takeaways & Action Items** using a local Ollama model (`qwen2.5:3b` by default) into `## Summary` at the top of the note.
- **Offline Video / URL Transcription:** Transcribe local video/audio files or URLs directly via `yt-dlp` + `ffmpeg`.
- **Sticky Omarchy Bar Plugin:** An always-on-top `PanelWindow` (`WlrLayer.Overlay`, `WlrKeyboardFocus.None`, `mask: Region { item: card }`) that stays pinned across workspaces and apps without stealing focus or closing on outside clicks—only closing when you click the bar icon or `✕`.

---

## Architecture

```text
PipeWire (Mic + System Monitor via parec)
   │
   ▼
Energy + Hangover VAD Chunker (audio.py)
   │
   ├──▶ OnlineVoiceDiarizer (diarizer.py) ──▶ You / Voice 1..N
   └──▶ LocalTranscriber (transcriber.py) ─▶ faster-whisper (CUDA float16 / CPU int8)
          │
          ▼
     NoteWriter (writer.py)
       ├──▶ <OutputDir>/YYYY-MM-DD HH-MM-SS <mode>.md
       └──▶ ~/.local/state/harpocrates/{status.json,live.jsonl}
              │
              ▼
        Omarchy Shell Plugin (omarchy-plugin/)
```

---

## Requirements

- **Linux with PipeWire** (`pactl`, `parec`)
- **Python 3.11+** and [`uv`](https://docs.astral.sh/uv/)
- **Optional GPU acceleration:** NVIDIA GPU (includes `nvidia-cublas-cu12` preloading for CUDA 13 systems, with automatic CPU `int8` fallback)
- **Optional AI summaries:** [Ollama](https://ollama.com/) running locally with a small model (e.g., `ollama pull qwen2.5:3b`)
- **Optional URL transcription:** `ffmpeg` and `yt-dlp`

---

## Installation

```bash
git clone https://github.com/zatzk/harpocrates.git
cd harpocrates
uv sync
ln -sf "$(pwd)/.venv/bin/harpocrates" ~/.local/bin/harpocrates
```

### Output Folder Configuration

By default, notes are saved to:
1. `$HARPOCRATES_OUTPUT_DIR` (if set)
2. `~/GoogleDrive/Obsidian/Vault/05 - Fleeting/voice notes` (if that directory exists)
3. `~/Documents/harpocrates-notes` (fallback)

You can also pass `--output-dir /path/to/folder` on CLI commands or configure `outputDir` in the Omarchy widget settings.

### Omarchy Shell Plugin Setup

```bash
mkdir -p ~/.config/omarchy/plugins/ozymandias.harpocrates
cp omarchy-plugin/* ~/.config/omarchy/plugins/ozymandias.harpocrates/
omarchy bar put ozymandias.harpocrates --section right
omarchy restart shell
```

---

## CLI Usage

```bash
# Start live meeting recording (mic + system audio, Portuguese/mixed)
harpocrates start --mode meeting --lang pt

# Start live video audio capture (system audio only, English)
harpocrates start --mode video --lang en

# Run in background (used by the Omarchy UI)
harpocrates start --background --mode meeting --lang pt

# Resume / append to an existing note
harpocrates start --background --mode meeting --note-path "/path/to/note.md"

# Stop active recording
harpocrates stop

# Check JSON status and last N lines
harpocrates status --tail 20

# List saved notes as JSON
harpocrates notes --limit 25

# Summarize any note on demand via local Ollama
harpocrates summarize "/path/to/note.md"

# Transcribe a local video file or YouTube URL
harpocrates video "https://youtu.be/..." --lang en
```

---

## Should This Be Dockerized?

**No — Docker is unnecessary (and counterproductive) for desktop live capture.**

Live capture depends directly on the host's PipeWire socket (`parec`), local GPU/CUDA drivers, localhost Ollama, and the Wayland/Quickshell desktop session. Running it via `uv` already isolates Python dependencies and CUDA 12 `libcublas` cleanly inside `.venv/` with zero host audio/GPU passthrough friction. Docker would only make sense if you later split out a headless remote worker for batch-transcribing uploaded video files.
