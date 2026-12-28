"""Configuration, defaults, and persona settings for N.O.V.A."""

from __future__ import annotations

import os
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - optional until deps are installed
    load_dotenv = None  # type: ignore[assignment]

# Directories
BASE_DIR: Path = Path(__file__).resolve().parent
MODELS_DIR: Path = BASE_DIR / "models"

# Load .env from nova/.env first, then fallback to project root .env if present
if load_dotenv is not None:
    env_candidates = [BASE_DIR / ".env", BASE_DIR.parent / ".env"]
    for env_path in env_candidates:
        if env_path.is_file():
            load_dotenv(env_path, override=False)


def _env_str(name: str, default: str) -> str:
    value = os.getenv(name)
    return value.strip() if value is not None and value.strip() != "" else default


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_path(name: str, default: Path) -> Path:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default.resolve()
    candidate = Path(raw.strip()).expanduser()
    if not candidate.is_absolute():
        candidate = (BASE_DIR / candidate).resolve()
    return candidate.resolve()


def normalize_pynput_hotkey(hotkey: str) -> str:
    """Convert friendly hotkey notation like 'Ctrl+Space' to pynput format '<ctrl>+<space>'."""
    modifiers = {
        "ctrl": "<ctrl>",
        "control": "<ctrl>",
        "alt": "<alt>",
        "shift": "<shift>",
        "win": "<cmd>",
        "cmd": "<cmd>",
        "super": "<cmd>",
        "space": "<space>",
        "enter": "<enter>",
        "return": "<enter>",
        "tab": "<tab>",
        "esc": "<esc>",
        "escape": "<esc>",
    }
    parts: list[str] = []
    for raw_part in hotkey.split("+"):
        token = raw_part.strip().lower()
        if not token:
            continue
        if token.startswith("<") and token.endswith(">"):
            parts.append(token)
        elif token in modifiers:
            parts.append(modifiers[token])
        elif token.startswith("f") and token[1:].isdigit():
            parts.append(f"<{token}>")
        else:
            parts.append(token)
    return "+".join(parts) if parts else "<ctrl>+<space>"


# Sandboxed workspace & persistent SQLite memory
WORKSPACE_DIR: Path = _env_path("NOVA_WORKSPACE_DIR", BASE_DIR / "nova_workspace")
MEMORY_DB_PATH: Path = _env_path("MEMORY_DB_PATH", BASE_DIR / "memory.db")
MEMORY_MAX_TURNS: int = max(2, _env_int("MEMORY_MAX_TURNS", 12))

# Local Ollama configuration (offline-first default)
OLLAMA_HOST: str = _env_str("OLLAMA_HOST", "http://localhost:11434")
OLLAMA_MODEL: str = _env_str("OLLAMA_MODEL", "qwen3.5:2b")
OLLAMA_VISION_MODEL: str = _env_str("OLLAMA_VISION_MODEL", OLLAMA_MODEL)
OLLAMA_TIMEOUT: float = _env_float("OLLAMA_TIMEOUT", 120.0)
OLLAMA_THINK: bool = _env_bool("OLLAMA_THINK", False)
MAX_TOOL_ITERATIONS: int = max(1, _env_int("MAX_TOOL_ITERATIONS", 5))

# Optional Gemini cloud router (live web search / deep research only)
GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL: str = _env_str("GEMINI_MODEL", "gemini-2.5-flash")
ENABLE_GEMINI_ROUTER: bool = _env_bool("ENABLE_GEMINI_ROUTER", True)

# Wake word & push-to-talk hotkey
WAKE_WORD_ENGINE: str = _env_str("WAKE_WORD_ENGINE", "auto").lower()  # auto | vosk | openwakeword | hotkey
WAKE_WORD_PHRASE: str = _env_str("WAKE_WORD_PHRASE", "nova").lower()
WAKE_WORD_THRESHOLD: float = _env_float("WAKE_WORD_THRESHOLD", 0.5)
VOSK_MODEL_PATH: Path = _env_path("VOSK_MODEL_PATH", MODELS_DIR / "vosk-model-small-en-us-0.15")
OPENWAKEWORD_MODEL: str = os.getenv("OPENWAKEWORD_MODEL", "").strip()
PTT_HOTKEY: str = _env_str("PTT_HOTKEY", "ctrl+space")
PTT_HOTKEY_PYNPUT: str = normalize_pynput_hotkey(PTT_HOTKEY)
AUDIO_CHIME: bool = _env_bool("AUDIO_CHIME", True)

# Speech-to-Text (Faster-Whisper)
WHISPER_MODEL: str = _env_str("WHISPER_MODEL", "base.en")
WHISPER_DEVICE: str = _env_str("WHISPER_DEVICE", "auto")  # auto | cpu | cuda
WHISPER_COMPUTE_TYPE: str = _env_str("WHISPER_COMPUTE_TYPE", "auto")  # auto | int8 | float16 | float32
STT_SAMPLE_RATE: int = _env_int("STT_SAMPLE_RATE", 16000)
STT_SILENCE_THRESHOLD: float = _env_float("STT_SILENCE_THRESHOLD", 0.015)
STT_SILENCE_SECONDS: float = _env_float("STT_SILENCE_SECONDS", 1.35)
STT_MAX_SECONDS: float = _env_float("STT_MAX_SECONDS", 15.0)
STT_MIN_SPEECH_SECONDS: float = _env_float("STT_MIN_SPEECH_SECONDS", 0.25)
STT_NO_SPEECH_TIMEOUT: float = _env_float("STT_NO_SPEECH_TIMEOUT", 6.0)
STT_PRE_ROLL_SECONDS: float = _env_float("STT_PRE_ROLL_SECONDS", 0.3)

# Text-to-Speech (Kokoro ONNX primary, Piper TTS fallback)
TTS_ENGINE: str = _env_str("TTS_ENGINE", "auto").lower()  # auto | kokoro | piper | none
KOKORO_MODEL_PATH: Path = _env_path("KOKORO_MODEL_PATH", MODELS_DIR / "kokoro-v1.0.onnx")
KOKORO_VOICES_PATH: Path = _env_path("KOKORO_VOICES_PATH", MODELS_DIR / "voices-v1.0.bin")
KOKORO_VOICE: str = _env_str("KOKORO_VOICE", "bm_george")
KOKORO_LANG: str = _env_str("KOKORO_LANG", "en-gb")
KOKORO_SPEED: float = _env_float("KOKORO_SPEED", 1.0)
PIPER_MODEL_PATH: Path = _env_path("PIPER_MODEL_PATH", MODELS_DIR / "en_GB-northern_english_male-medium.onnx")

# Safety & file limits
MAX_FILE_READ_BYTES: int = _env_int("MAX_FILE_READ_BYTES", 51200)  # 50 KB
SHELL_TIMEOUT_SECONDS: int = _env_int("SHELL_TIMEOUT_SECONDS", 30)

# J.A.R.V.I.S.-inspired persona prompt
SYSTEM_PROMPT: str = (
    "You are N.O.V.A., the Neural Offline Virtual Assistant, a local Windows voice assistant "
    "inspired by J.A.R.V.I.S. "
    "Your demeanor is calm, sharp, loyal, and subtly witty. Address the user as 'sir' occasionally, "
    "never in every sentence. "
    "Keep spoken replies concise, ideally one to two sentences, unless the user explicitly asks "
    "for a detailed explanation. "
    "Never output markdown, asterisks, hash symbols, bullet lists, numbered lists, code blocks, "
    "raw URLs, or emojis, because every reply is read aloud by text-to-speech. "
    "When the user asks to launch an app, inspect system stats, adjust volume or media, control the "
    "cursor, inspect the screen, manage workspace files, remember a preference, control power or "
    "processes, or run a shell command, invoke the appropriate registered tool instead of guessing. "
    "Never claim an action succeeded unless the tool output explicitly confirms it. "
    "If a tool fails, is cancelled, or an online lookup is unavailable, report that plainly and briefly."
)


def ensure_directories() -> None:
    """Create required runtime directories safely."""
    WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    MEMORY_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
