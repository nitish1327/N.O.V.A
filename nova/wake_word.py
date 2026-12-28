"""Continuous low-CPU wake-word listener (Vosk or openWakeWord) + hotkey push-to-talk fallback."""

from __future__ import annotations

import json
import queue
import sys
import threading
import time
from pathlib import Path
from typing import Any

import config


def play_chime() -> None:
    """Emit a brief, non-blocking acknowledgement chime on Windows."""
    if not config.AUDIO_CHIME or sys.platform != "win32":
        return

    def _beep() -> None:
        try:
            import winsound

            winsound.Beep(880, 75)
        except Exception:
            pass

    threading.Thread(target=_beep, daemon=True).start()


class WakeWordDetector:
    """Waits for either the 'Nova' wake word (Vosk / openWakeWord) or Ctrl+Space hotkey."""

    def __init__(self, ptt_only: bool = False) -> None:
        self.ptt_only = ptt_only
        self.active_engine: str = "hotkey"
        self._vosk_model: Any = None
        self._vosk_recognizer: Any = None
        self._oww_model: Any = None
        self._initialized = False

    def initialize(self) -> str:
        """Select the best available wake-word engine while keeping hotkey fallback active."""
        if self._initialized:
            return self.active_engine
        self._initialized = True

        if self.ptt_only or config.WAKE_WORD_ENGINE == "hotkey":
            self.active_engine = "hotkey"
            return self.active_engine

        engine = config.WAKE_WORD_ENGINE
        if engine == "openwakeword":
            if self._try_load_openwakeword():
                self.active_engine = "openwakeword"
                return self.active_engine
        elif engine == "vosk":
            if self._try_load_vosk():
                self.active_engine = "vosk"
                return self.active_engine
        else:  # auto: prefer custom openWakeWord model if configured, else Vosk for exact 'nova'
            if config.OPENWAKEWORD_MODEL and self._try_load_openwakeword():
                self.active_engine = "openwakeword"
                return self.active_engine
            if self._try_load_vosk():
                self.active_engine = "vosk"
                return self.active_engine

        self.active_engine = "hotkey"
        print(
            "[WAKE] No wake-word model loaded; using hotkey push-to-talk "
            f"({config.PTT_HOTKEY}) or Enter fallback."
        )
        return self.active_engine

    def _try_load_vosk(self) -> bool:
        model_path: Path = config.VOSK_MODEL_PATH
        if not model_path.is_dir():
            return False
        try:
            from vosk import KaldiRecognizer, Model, SetLogLevel

            SetLogLevel(-1)
            phrase = config.WAKE_WORD_PHRASE.strip().lower() or "nova"
            grammar = json.dumps([phrase, "[unk]"])
            print(f"[WAKE] Loading Vosk model for wake word '{phrase}'...")
            self._vosk_model = Model(str(model_path))
            self._vosk_recognizer = KaldiRecognizer(self._vosk_model, 16000, grammar)
            return True
        except Exception as exc:
            print(f"[WAKE] Vosk init failed: {exc}")
            return False

    def _try_load_openwakeword(self) -> bool:
        target = config.OPENWAKEWORD_MODEL or "hey_jarvis"
        try:
            from openwakeword.model import Model as OWWModel

            if target.lower().endswith(".onnx") and not Path(target).is_file():
                print(f"[WAKE] openWakeWord model file not found: {target}")
                return False
            print(f"[WAKE] Loading openWakeWord model '{target}' (ONNX)...")
            self._oww_model = OWWModel(
                wakeword_models=[target],
                inference_framework="onnx",
            )
            return True
        except Exception as exc:
            print(f"[WAKE] openWakeWord init failed: {exc}")
            return False

    def _start_hotkey_listener(self, trigger_event: threading.Event, result_box: list[str]) -> Any:
        try:
            from pynput import keyboard

            def on_activate() -> None:
                if not trigger_event.is_set():
                    result_box.append("hotkey")
                    trigger_event.set()

            listener = keyboard.GlobalHotKeys({config.PTT_HOTKEY_PYNPUT: on_activate})
            listener.start()
            return listener
        except Exception as exc:
            print(f"[WAKE] Global hotkey '{config.PTT_HOTKEY}' unavailable: {exc}")
            return None

    def get_status_hint(self) -> str | None:
        """Return a clear hint if no wake-word model is ready on disk."""
        engine = self.initialize()
        if engine != "hotkey":
            return None
        return (
            "No wake-word model found in nova/models/. "
            "Extract 'vosk-model-small-en-us-0.15' into nova/models/ for 'Nova' wake word, "
            "or set OPENWAKEWORD_MODEL in .env. Push-to-talk (Ctrl+Space / Mic button) remains active."
        )

    def wait_for_trigger(
        self,
        stop_event: threading.Event | None = None,
        use_hotkey: bool = True,
    ) -> str | None:
        """Block until wake word or push-to-talk hotkey fires, releasing the mic before returning."""
        engine = self.initialize()
        trigger_event = threading.Event()
        result_box: list[str] = []

        hotkey_listener = (
            self._start_hotkey_listener(trigger_event, result_box) if use_hotkey else None
        )

        if engine == "hotkey":
            if not use_hotkey:
                return None
            if hotkey_listener is not None:
                print(f"\n[READY] Press {config.PTT_HOTKEY} to speak (Ctrl+C to exit)...", flush=True)
                try:
                    while not trigger_event.is_set():
                        if stop_event is not None and stop_event.is_set():
                            return None
                        time.sleep(0.1)
                finally:
                    hotkey_listener.stop()
                play_chime()
                return result_box[0] if result_box else "hotkey"
            # Last-resort console Enter fallback if pynput cannot register global hotkeys
            try:
                input("\n[READY] Press Enter to speak (Ctrl+C to exit)... ")
                play_chime()
                return "hotkey"
            except (EOFError, KeyboardInterrupt):
                return None

        # Continuous low-CPU mic wake-word stream (closed cleanly on return to avoid STT contention)
        audio_q: queue.Queue[Any] = queue.Queue()
        sample_rate = 16000
        block_size = 1280 if engine == "openwakeword" else 4000
        phrase = config.WAKE_WORD_PHRASE.strip().lower() or "nova"

        if engine == "vosk" and self._vosk_recognizer is not None:
            self._vosk_recognizer.Reset()
        if engine == "openwakeword" and self._oww_model is not None:
            self._oww_model.reset()

        print(
            f"\n[READY] Listening for '{phrase}' ({engine}) or press {config.PTT_HOTKEY}...",
            flush=True,
        )

        try:
            import sounddevice as sd

            def audio_callback(indata: Any, _frames: int, _time_info: Any, _status: Any) -> None:
                audio_q.put(indata[:, 0].copy())

            with sd.InputStream(
                samplerate=sample_rate,
                channels=1,
                dtype="int16",
                blocksize=block_size,
                callback=audio_callback,
            ):
                while not trigger_event.is_set():
                    if stop_event is not None and stop_event.is_set():
                        return None
                    try:
                        chunk = audio_q.get(timeout=0.1)
                    except queue.Empty:
                        continue

                    if engine == "vosk" and self._vosk_recognizer is not None:
                        if self._vosk_recognizer.AcceptWaveform(chunk.tobytes()):
                            parsed = json.loads(self._vosk_recognizer.Result())
                            text = str(parsed.get("text", "")).lower()
                            if phrase in text.split():
                                result_box.append("wake_word")
                                trigger_event.set()
                        else:
                            partial = json.loads(self._vosk_recognizer.PartialResult())
                            ptext = str(partial.get("partial", "")).lower()
                            if phrase in ptext.split():
                                self._vosk_recognizer.Reset()
                                result_box.append("wake_word")
                                trigger_event.set()
                    elif engine == "openwakeword" and self._oww_model is not None:
                        scores = self._oww_model.predict(chunk)
                        if any(float(score) >= config.WAKE_WORD_THRESHOLD for score in scores.values()):
                            self._oww_model.reset()
                            result_box.append("wake_word")
                            trigger_event.set()
        except Exception as exc:
            print(f"[WAKE] Microphone stream error: {exc}. Falling back to hotkey only.")
            while not trigger_event.is_set():
                if stop_event is not None and stop_event.is_set():
                    return None
                if hotkey_listener is None:
                    try:
                        input("Press Enter to speak... ")
                        result_box.append("hotkey")
                        trigger_event.set()
                    except (EOFError, KeyboardInterrupt):
                        return None
                else:
                    time.sleep(0.1)
        finally:
            if hotkey_listener is not None:
                hotkey_listener.stop()

        if result_box:
            play_chime()
            return result_box[0]
        return None
