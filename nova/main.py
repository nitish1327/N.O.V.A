"""Entry point and main voice/text loop for N.O.V.A. (Neural Offline Virtual Assistant)."""

from __future__ import annotations

import argparse
import importlib.util
import sys
import threading
import urllib.error
import urllib.request
import json
from pathlib import Path

# Ensure sibling modules resolve cleanly regardless of working directory
_BASE_DIR = Path(__file__).resolve().parent
if str(_BASE_DIR) not in sys.path:
    sys.path.insert(0, str(_BASE_DIR))

import config
from memory import MemoryStore
from router import HybridRouter
from tools import TOOL_REGISTRY, bind_memory_store, is_explicit_yes
from tools.system_tools import system_stats


def _banner(mode: str, model: str) -> None:
    gemini_status = (
        f"enabled ({config.GEMINI_MODEL})"
        if config.ENABLE_GEMINI_ROUTER and config.GEMINI_API_KEY
        else "offline-only (no GEMINI_API_KEY)"
    )
    print("=" * 62)
    print("  N.O.V.A. - Neural Offline Virtual Assistant")
    print(f"  Mode       : {mode}")
    print(f"  Local LLM  : {model} @ {config.OLLAMA_HOST}")
    print(f"  Web Router : {gemini_status}")
    print(f"  Workspace  : {config.WORKSPACE_DIR}")
    print(f"  Memory DB  : {config.MEMORY_DB_PATH}")
    print("=" * 62)


def _check_pkg(import_name: str) -> bool:
    return importlib.util.find_spec(import_name) is not None


def _run_doctor(model_name: str) -> int:
    """Print environment readiness diagnostics for Windows setup."""
    config.ensure_directories()
    print("N.O.V.A. Environment Diagnostics")
    print("-" * 44)
    print(f"Python       : {sys.version.split()[0]} ({sys.executable})")
    print(f"Platform     : {sys.platform}")
    print(f"Workspace    : {config.WORKSPACE_DIR}")
    print(f"Memory DB    : {config.MEMORY_DB_PATH}")
    print()

    print("Packages:")
    checks = [
        ("PySide6", "Desktop dark-mode HUD (ui_app.py)"),
        ("ollama", "Core LLM client"),
        ("dotenv", "python-dotenv (.env loading)"),
        ("psutil", "System stats & process control"),
        ("pyautogui", "Cursor & keyboard automation"),
        ("mss", "Screen capture (vision click)"),
        ("PIL", "Pillow image encoding (vision click)"),
        ("pycaw", "Exact Windows volume control"),
        ("comtypes", "Windows COM audio helper"),
        ("google.genai", "Optional Gemini Search router"),
        ("numpy", "Audio buffers (voice mode)"),
        ("sounddevice", "Mic/speaker I/O (voice mode)"),
        ("faster_whisper", "Offline STT (voice mode)"),
        ("pynput", "Global Ctrl+Space hotkey"),
        ("vosk", "Offline 'nova' wake word"),
        ("openwakeword", "Optional ONNX wake word"),
        ("kokoro_onnx", "Offline Kokoro TTS"),
        ("piper_tts", "Offline Piper TTS (Open Home)"),
        ("piper", "Offline Piper TTS (classic)"),
    ]
    for mod, desc in checks:
        try:
            ok = _check_pkg(mod)
        except Exception:
            ok = False
        mark = "OK  " if ok else "MISS"
        print(f"  [{mark}] {mod:<15} - {desc}")

    print()
    print("Ollama:")
    tags_url = config.OLLAMA_HOST.rstrip("/") + "/api/tags"
    try:
        with urllib.request.urlopen(tags_url, timeout=3.0) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        models = [str(m.get("name", "")) for m in payload.get("models", [])]
        print(f"  [OK  ] Reachable at {config.OLLAMA_HOST}")
        if models:
            print(f"  Models installed: {', '.join(models)}")
        else:
            print("  No models pulled yet.")
        if any(m == model_name or m.startswith(model_name + ":") for m in models):
            print(f"  [OK  ] Target model '{model_name}' available.")
        else:
            print(f"  [WARN] Target model '{model_name}' not found. Run: ollama pull {model_name}")
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        print(f"  [MISS] Cannot reach {tags_url}: {exc}")

    print()
    print("Gemini API:")
    if config.GEMINI_API_KEY:
        print(f"  [OK  ] GEMINI_API_KEY is set (model: {config.GEMINI_MODEL})")
    else:
        print("  [INFO] GEMINI_API_KEY not set (running 100% offline via Ollama)")

    print()
    print("Local Voice Models (in nova/models/):")
    items = [
        (config.KOKORO_MODEL_PATH, "Kokoro ONNX model"),
        (config.KOKORO_VOICES_PATH, "Kokoro voices pack"),
        (config.PIPER_MODEL_PATH, "Piper ONNX voice"),
        (config.VOSK_MODEL_PATH, "Vosk wake-word dir"),
    ]
    for path, label in items:
        exists = path.exists()
        print(f"  [{'OK  ' if exists else 'MISS'}] {label:<20} -> {path}")

    if _check_pkg("sounddevice"):
        try:
            from voice_stt import list_input_devices

            mics = list_input_devices()
            print()
            print(f"Microphones detected: {len(mics)}")
            for dev in mics[:8]:
                print(f"  - {dev}")
        except Exception as exc:
            print(f"  [WARN] Could not enumerate microphones: {exc}")

    return 0


def _print_tools() -> None:
    print("Registered N.O.V.A. Tools:")
    for spec in TOOL_REGISTRY.values():
        gated = " [confirmation-gated]" if spec.confirmation_check is not None else ""
        print(f"  - {spec.name}{gated}: {spec.description}")


def _print_help() -> None:
    print(
        "Commands:\n"
        "  /help                 Show this help message\n"
        "  /stats                Show instant CPU/RAM/disk/battery stats\n"
        "  /tools                List registered tools\n"
        "  /prefs                Show saved SQLite preferences\n"
        "  /clear                Clear conversation history (keeps preferences)\n"
        "  /web <query>          Force Gemini Google Search grounding (if configured)\n"
        "  /local <query>        Force local Ollama routing\n"
        "  /gemini-tools <query> Test Gemini calling local tools/ registry\n"
        "  /quit or /exit        Exit N.O.V.A."
    )


def _handle_slash_command(
    raw: str,
    memory: MemoryStore,
) -> tuple[bool, str | None, str | None]:
    """Handle built-in console slash commands.

    Returns (handled, prompt_override, force_mode).
    """
    if not raw.startswith("/"):
        return False, None, None

    parts = raw.split(maxsplit=1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd in {"/quit", "/exit", "/q"}:
        raise SystemExit(0)
    if cmd == "/help":
        _print_help()
        return True, None, None
    if cmd == "/stats":
        print(f"N.O.V.A.: {system_stats()}")
        return True, None, None
    if cmd == "/tools":
        _print_tools()
        return True, None, None
    if cmd == "/prefs":
        prefs = memory.get_all_preferences()
        if not prefs:
            print("No saved preferences yet.")
        else:
            for key, val in prefs.items():
                print(f"  {key} = {val}")
        return True, None, None
    if cmd == "/clear":
        removed = memory.clear_messages()
        print(f"Cleared {removed} stored message(s).")
        return True, None, None
    if cmd == "/web":
        if not arg:
            print("Usage: /web <query>")
            return True, None, None
        return False, arg, "web"
    if cmd == "/local":
        if not arg:
            print("Usage: /local <query>")
            return True, None, None
        return False, arg, "local"
    if cmd == "/gemini-tools":
        if not arg:
            print("Usage: /gemini-tools <query>")
            return True, None, None
        return False, arg, "gemini_tools"

    print(f"Unknown command '{cmd}'. Type /help for options.")
    return True, None, None


def _text_confirm(reason: str) -> bool:
    print(f"\n[SAFETY CHECK] N.O.V.A. requests permission to {reason}.")
    try:
        answer = input("Type 'yes' to confirm (anything else cancels): ").strip()
    except (EOFError, KeyboardInterrupt):
        return False
    return is_explicit_yes(answer)


def _display_result(result_text: str, source: str, model: str, sources: list[str]) -> None:
    print(f"\nN.O.V.A. [{source}:{model}]: {result_text}")
    if sources:
        print(f"  Sources: {', '.join(sources)}")


def _run_text_loop(router: HybridRouter, memory: MemoryStore) -> int:
    _banner("Text-Only", router.ollama_model)
    print("Type a message, or /help for commands. Destructive actions require 'yes'.\n")
    while True:
        try:
            raw = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nShutting down. Good day, sir.")
            return 0

        if not raw:
            continue

        try:
            handled, prompt_override, force_mode = _handle_slash_command(raw, memory)
        except SystemExit:
            print("Shutting down. Good day, sir.")
            return 0

        if handled:
            continue

        prompt = prompt_override if prompt_override is not None else raw
        result = router.respond(
            prompt,
            confirm_callback=_text_confirm,
            force_mode=force_mode,
        )
        _display_result(result.text, result.source, result.model, result.sources)


def _run_voice_loop(
    router: HybridRouter,
    ptt_only: bool,
    no_tts: bool,
) -> int:
    from voice_stt import LocalSTT
    from voice_tts import LocalTTS
    from wake_word import WakeWordDetector

    wake = WakeWordDetector(ptt_only=ptt_only)
    stt = LocalSTT()
    tts = LocalTTS(engine="none" if no_tts else config.TTS_ENGINE)

    wake_engine = wake.initialize()
    tts_engine = tts.initialize()
    mode_desc = f"Voice ({wake_engine} + {config.PTT_HOTKEY}, STT={config.WHISPER_MODEL}, TTS={tts_engine})"
    _banner(mode_desc, router.ollama_model)

    def voice_confirm(reason: str) -> bool:
        question = f"Sir, I need your confirmation before I {reason}. Please say yes to proceed."
        print(f"\n[SAFETY CHECK] {question}")
        if tts_engine != "none":
            tts.speak(question)
        reply = ""
        try:
            reply = stt.listen_and_transcribe(
                prompt_label="Listening for confirmation ('yes' / 'no')...",
                no_speech_timeout=6.0,
            )
        except Exception as exc:
            print(f"[STT] Confirmation capture failed: {exc}")
        if not reply:
            return _text_confirm(reason)
        print(f"You (confirm): {reply}")
        return is_explicit_yes(reply)

    stop_event = threading.Event()
    if tts_engine != "none":
        tts.speak("Online and ready, sir.")

    try:
        while not stop_event.is_set():
            trigger = wake.wait_for_trigger(stop_event=stop_event)
            if trigger is None:
                break

            try:
                transcript = stt.listen_and_transcribe(prompt_label="Listening...")
            except Exception as exc:
                print(f"[STT] Error capturing audio: {exc}")
                continue

            if not transcript:
                print("[STT] No speech detected.")
                continue

            print(f"You ({trigger}): {transcript}")
            norm_exit = transcript.strip().lower().strip(".!?")
            if norm_exit in {"exit nova", "quit nova", "goodbye nova", "shut down nova"}:
                farewell = "Going offline now, sir."
                print(f"\nN.O.V.A.: {farewell}")
                if tts_engine != "none":
                    tts.speak(farewell)
                break

            result = router.respond(transcript, confirm_callback=voice_confirm)
            _display_result(result.text, result.source, result.model, result.sources)
            if tts_engine != "none":
                tts.speak(result.text)
    except KeyboardInterrupt:
        print("\nShutting down. Good day, sir.")
    finally:
        stop_event.set()
        tts.stop()

    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="nova",
        description="N.O.V.A. - Offline-first Windows voice assistant powered by Ollama.",
    )
    parser.add_argument(
        "--ui",
        action="store_true",
        help="Launch the dark-mode PySide6 desktop HUD (ui_app.py).",
    )
    parser.add_argument(
        "--text-only",
        action="store_true",
        help="Run in console text mode without initializing mic, wake word, STT, or TTS.",
    )
    parser.add_argument(
        "--no-tts",
        action="store_true",
        help="Disable audio speech output in voice mode (print replies only).",
    )
    parser.add_argument(
        "--ptt-only",
        action="store_true",
        help="Skip continuous wake-word listening and use push-to-talk hotkey only.",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help=f"Override Ollama model (default: {config.OLLAMA_MODEL}).",
    )
    parser.add_argument(
        "--once",
        type=str,
        default=None,
        help="Execute a single prompt in text mode and exit.",
    )
    parser.add_argument(
        "--clear-memory",
        action="store_true",
        help="Clear stored SQLite conversation history before starting.",
    )
    parser.add_argument(
        "--list-tools",
        action="store_true",
        help="List registered tools and exit.",
    )
    parser.add_argument(
        "--doctor",
        action="store_true",
        help="Run environment diagnostics (packages, Ollama, models, microphones) and exit.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config.ensure_directories()

    if args.list_tools:
        _print_tools()
        return 0

    model_name = args.model or config.OLLAMA_MODEL
    if args.doctor:
        return _run_doctor(model_name)

    if args.ui:
        from ui_app import run_ui

        return run_ui(model_override=model_name, clear_memory=args.clear_memory)

    memory = MemoryStore()
    bind_memory_store(memory)
    if args.clear_memory:
        removed = memory.clear_messages()
        print(f"[MEMORY] Cleared {removed} previous message(s).")

    def log_tool(msg: str) -> None:
        print(f"  [{msg}]")

    router = HybridRouter(
        memory=memory,
        model_override=model_name,
        on_tool_event=log_tool,
    )

    if args.once is not None:
        result = router.respond(args.once, confirm_callback=_text_confirm)
        _display_result(result.text, result.source, result.model, result.sources)
        return 0 if result.source != "error" else 1

    if args.text_only:
        return _run_text_loop(router, memory)

    return _run_voice_loop(router, ptt_only=args.ptt_only, no_tts=args.no_tts)


if __name__ == "__main__":
    raise SystemExit(main())
