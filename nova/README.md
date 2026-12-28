# N.O.V.A. — Neural Offline Virtual Assistant

A modular, offline-first Windows voice assistant in Python inspired by J.A.R.V.I.S. Everyday OS control, app launching, cursor automation, file notes, and conversation run locally through **Ollama** (`qwen3.5:2b` by default), with an optional **Gemini API** Google Search grounding path triggered only when you explicitly ask for live web information or deep research.

## Project Layout

```text
nova/
├── ui_app.py            # Dark-mode J.A.R.V.I.S. desktop HUD (PySide6)
├── main.py              # Entry point, CLI flags (--ui, --text-only), diagnostics
├── config.py            # Env settings, paths, persona prompt, defaults
├── router.py            # Offline Ollama default + optional Gemini Search router
├── voice_stt.py         # Mic recording (energy VAD) + Faster-Whisper STT
├── voice_tts.py         # Sentence-streaming Kokoro ONNX / Piper TTS playback
├── wake_word.py         # Vosk ('nova') / openWakeWord + Ctrl+Space fallback
├── memory.py            # SQLite history and preferences (memory.db)
├── tools/
│   ├── __init__.py      # Shared registry, JSON schemas, Gemini declarations, safety gate
│   ├── system_tools.py  # open_app, open_url, system_stats, media_and_volume, file_action, power/shell
│   └── cursor_tools.py  # PyAutoGUI controls (FAILSAFE=True) + mss Ollama vision click
├── requirements.txt
├── .env.example
└── README.md
```

## Prerequisites (Windows)

1. **Python 3.10 – 3.13** (recommended: **Python 3.12**, since `onnxruntime`, `kokoro-onnx`, and `openwakeword` publish reliable Windows wheels for 3.10–3.13).
   ```powershell
   winget install Python.Python.3.12
   ```
2. **Ollama for Windows** (from [ollama.com](https://ollama.com/download/windows)):
   ```powershell
   ollama pull qwen3.5:2b
   ```
   *(Optional)* Pull a vision-capable model for `screen_vision_click` if your main model does not locate UI elements accurately:
   ```powershell
   ollama pull qwen2.5vl:3b
   ```

## Quick Setup (PowerShell)

From `c:\N.O.V.A`:

```powershell
# 1. Move into the nova package directory
cd c:\N.O.V.A\nova

# 2. Create and activate a virtual environment
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1

# If PowerShell blocks activation scripts, run this once for the current user:
# Set-ExecutionPolicy -Scope CurrentUser RemoteSigned

# 3. Upgrade packaging tools
python -m pip install --upgrade pip setuptools wheel

# 4. Install dependencies
pip install -r requirements.txt

# 5. Copy environment template
Copy-Item .env.example .env
```

> **Tip for fast text-only testing first:** You can install just the lightweight core packages before pulling audio/ML libraries:
> ```powershell
> pip install ollama python-dotenv psutil pyautogui mss Pillow pycaw comtypes
> ```

## Verify & Test Immediately (`--text-only`)

1. Run the environment doctor:
   ```powershell
   python main.py --doctor
   ```
2. Start N.O.V.A. in text-only mode (no microphone or TTS models required):
   ```powershell
   python main.py --text-only
   ```
3. Run a single prompt directly:
   ```powershell
   python main.py --once "Check my system stats"
   ```

Useful built-in text commands:
- `/help` — list slash commands
- `/stats` — instant CPU, RAM, disk, and battery report
- `/tools` — show registered tools and which ones require confirmation
- `/prefs` — inspect saved SQLite preferences
- `/clear` — clear conversation turns (keeps preferences)
- `/web <query>` — force Gemini Google Search grounding (if `GEMINI_API_KEY` is set)
- `/local <query>` — force local Ollama routing
- `/gemini-tools <query>` — test Gemini invoking the shared `tools/` registry
- `/quit` — exit

Example prompts to test:
- `"What are my CPU, RAM, and battery stats?"`
- `"Open Notepad"`
- `"Open YouTube in Chrome"` *(uses `open_url` to launch the URL directly in Chrome)*
- `"Mute the volume"` / `"Set volume to 40"`
- `"Create a note called todo.txt with buy milk and call Alex"`
- `"Move the mouse to 500, 500"` / `"What is my cursor position?"`
- `"Delete todo.txt"` *(triggers explicit `yes` safety confirmation)*
- `"Remember that my preferred editor is VS Code"`
- `"Search the web for today's top tech news"` *(uses Gemini if configured, else falls back to Ollama)*

## Desktop HUD Mode (`ui_app.py`)

Install `PySide6` (already included in `requirements.txt`):

```powershell
pip install PySide6
```

Launch the dark-mode J.A.R.V.I.S. HUD either directly or via `main.py`:

```powershell
python ui_app.py
# or
python main.py --ui
```

HUD controls:
- **Offline · Ollama / Web · Gemini** header toggle switches between local-first routing and forced Gemini Search grounding (falls back gracefully if `GEMINI_API_KEY` is unset).
- **MIC button** supports both **click-to-talk** (tap to start, tap `STOP` or pause speaking to send) and **press-and-hold**. The global `Ctrl+Space` hotkey also triggers voice input.
- **`"Nova"` OFF/ON** toggle activates continuous background wake-word listening once a Vosk or custom `openWakeWord` model is placed in `nova\models\`.
- **Confirmation Banner** appears automatically for sensitive/destructive actions with **Confirm** / **Cancel** buttons while also accepting verbal `"yes"` or typed `"yes"`.

## Offline Voice Setup

All optional voice models live in `nova\models\`. Run these commands inside `c:\N.O.V.A\nova`:

```powershell
mkdir models -Force
```

### 1. Text-to-Speech (Choose Kokoro or Piper)

**Option A — Kokoro ONNX (recommended default, British male `bm_george`):**
```powershell
curl.exe -L -o models\kokoro-v1.0.onnx https://huggingface.co/fastrtc/kokoro-onnx/resolve/main/kokoro-v1.0.onnx
curl.exe -L -o models\voices-v1.0.bin https://huggingface.co/fastrtc/kokoro-onnx/resolve/main/voices-v1.0.bin
```
Alternative British male voices for a J.A.R.V.I.S. tone: `bm_daniel`, `bm_lewis`, `bm_fable` (set `KOKORO_VOICE` in `.env`).

**Option B — Piper TTS fallback:**
```powershell
pip install piper-tts
python -m piper_tts.download_voices en_GB-northern_english_male-medium --download-dir models
```
Then set `TTS_ENGINE=piper` and `PIPER_MODEL_PATH=./models/en_GB-northern_english_male-medium.onnx` in `.env`.

### 2. Wake Word (`"Nova"`) + Hotkey Fallback

`Ctrl+Space` push-to-talk always works automatically alongside wake-word detection.

- **Exact `"Nova"` wake word via Vosk (recommended out of the box):**
  Download `vosk-model-small-en-us-0.15` from [alphacephei.com/vosk/models](https://alphacephei.com/vosk/models) and extract it to:
  ```text
  nova\models\vosk-model-small-en-us-0.15\
  ```
  `wake_word.py` restricts Vosk's grammar strictly to `["nova", "[unk]"]` for low CPU usage and high precision.

- **Custom `openWakeWord` `.onnx` model (optional):**
  `openWakeWord` does not ship a pre-trained `"nova"` model by default. If you train one, place it in `models\nova.onnx` and set:
  ```env
  WAKE_WORD_ENGINE=openwakeword
  OPENWAKEWORD_MODEL=./models/nova.onnx
  ```
  (You can also test bundled models such as `OPENWAKEWORD_MODEL=hey_jarvis`.)

### 3. Speech-to-Text (`faster-whisper`)

`faster-whisper` automatically downloads `base.en` on first voice run and selects CUDA (`float16`) if available, or CPU (`int8`) otherwise.

### 4. Run Voice Mode

```powershell
# Full voice loop (wake word + Ctrl+Space fallback + Faster-Whisper + Kokoro/Piper)
python main.py

# Push-to-talk only (skip continuous wake word)
python main.py --ptt-only

# Voice input without TTS playback
python main.py --no-tts
```

Say **"exit nova"** / **"quit nova"** or press `Ctrl+C` to stop.

## Optional Gemini Web Search Router

1. Create an API key in Google AI Studio.
2. Set `GEMINI_API_KEY=...` in `nova\.env`.
3. N.O.V.A. still runs locally on Ollama for all normal commands and only calls Gemini with Google Search grounding when you explicitly ask for live web data, current events, weather, stock prices, or deep research (or prefix with `/web`). If the key is blank or you are offline, it gracefully falls back to local Ollama.

## Safety Guardrails

- **PyAutoGUI Failsafe:** `pyautogui.FAILSAFE = True` is enforced at import and before every cursor call. Slamming your mouse into any screen corner aborts automation immediately.
- **Sandboxed File Actions:** `file_action` resolves paths strictly inside `nova\nova_workspace\` and blocks `..` traversal or paths outside that folder.
- **Confirmation Gate:** Deleting workspace files, killing processes, shutting down/restarting/sleeping Windows, and running PowerShell commands require an explicit verbal or typed **`yes`** before execution. Critical Windows system processes are also protected.

## Troubleshooting

- **Ollama connection error:** Verify Ollama is running (`ollama serve` or check the system tray icon) and `qwen3.5:2b` is listed in `ollama list`.
- **Microphone / audio errors:** Check Windows *Settings → Privacy & security → Microphone* and run `python main.py --doctor` to verify detected input devices.
- **`Ctrl+Space` hotkey conflict:** Change `PTT_HOTKEY` in `.env` (for example, `PTT_HOTKEY=ctrl+alt+n`).
- **Slow responses on CPU:** Confirm `OLLAMA_THINK=false` in `.env` so `qwen3.5:2b` skips hidden chain-of-thought reasoning overhead.
