"""Offline local TTS playback using Kokoro ONNX (primary) or Piper TTS (fallback)."""

from __future__ import annotations

import queue
import re
import threading
from pathlib import Path
from typing import Any, Callable

import config

# Abbreviations that should not trigger sentence splits
_ABBREV_RE = re.compile(r"\b(?:Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|vs|etc|e\.g|i\.e|U\.S|U\.K|N\.O\.V\.A)\.$", re.I)


def split_sentences(text: str) -> list[str]:
    """Split text into concise spoken sentences for low-latency sentence-by-sentence playback."""
    cleaned = re.sub(r"\s+", " ", text.strip())
    if not cleaned:
        return []

    raw_parts = re.split(r"(?<=[.!?])\s+", cleaned)
    merged: list[str] = []
    for part in raw_parts:
        chunk = part.strip()
        if not chunk:
            continue
        if merged and _ABBREV_RE.search(merged[-1]):
            merged[-1] = f"{merged[-1]} {chunk}"
        else:
            merged.append(chunk)
    return merged


class LocalTTS:
    """Sentence-streaming offline TTS engine supporting Kokoro ONNX and Piper TTS."""

    def __init__(self, engine: str | None = None) -> None:
        self.requested_engine = (engine or config.TTS_ENGINE).lower()
        self.active_engine: str = "none"
        self._kokoro: Any = None
        self._piper: Any = None
        self._piper_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._initialized = False
        self._warned_missing = False

    def initialize(self) -> str:
        """Select and load the best available local TTS engine."""
        if self._initialized:
            return self.active_engine
        self._initialized = True

        if self.requested_engine == "none":
            self.active_engine = "none"
            return self.active_engine

        if self.requested_engine in {"auto", "kokoro"}:
            if self._try_load_kokoro():
                self.active_engine = "kokoro"
                return self.active_engine

        if self.requested_engine in {"auto", "piper"}:
            if self._try_load_piper():
                self.active_engine = "piper"
                return self.active_engine

        self.active_engine = "none"
        if not self._warned_missing:
            self._warned_missing = True
            print(
                "[TTS] No local TTS model ready (text output only). "
                "Place Kokoro models in nova/models/ (kokoro-v1.0.onnx + voices-v1.0.bin) "
                "or a Piper .onnx voice model; see README.md."
            )
        return self.active_engine

    def _try_load_kokoro(self) -> bool:
        model_path: Path = config.KOKORO_MODEL_PATH
        voices_path: Path = config.KOKORO_VOICES_PATH
        if not (model_path.is_file() and voices_path.is_file()):
            return False
        try:
            from kokoro_onnx import Kokoro

            print(f"[TTS] Loading Kokoro ONNX voice '{config.KOKORO_VOICE}'...")
            self._kokoro = Kokoro(str(model_path), str(voices_path))
            return True
        except Exception as exc:
            print(f"[TTS] Kokoro init failed: {exc}")
            return False

    def _try_load_piper(self) -> bool:
        model_path: Path = config.PIPER_MODEL_PATH
        if not model_path.is_file():
            return False
        try:
            try:
                from piper_tts import PiperVoice  # Open Home Foundation package name
            except ImportError:
                from piper import PiperVoice  # Classic package namespace

            print(f"[TTS] Loading Piper voice '{model_path.name}'...")
            self._piper = PiperVoice.load(str(model_path))
            return True
        except Exception as exc:
            print(f"[TTS] Piper init failed: {exc}")
            return False

    def _synthesize_sentence(self, sentence: str) -> tuple[Any, int] | None:
        """Synthesize a single sentence into (float32 mono numpy array, sample_rate)."""
        import numpy as np

        if self.active_engine == "kokoro" and self._kokoro is not None:
            samples, sr = self._kokoro.create(
                sentence,
                voice=config.KOKORO_VOICE,
                speed=config.KOKORO_SPEED,
                lang=config.KOKORO_LANG,
            )
            return np.asarray(samples, dtype=np.float32), int(sr)

        if self.active_engine == "piper" and self._piper is not None:
            # Guard Piper/espeak-ng phonemization because it is not thread-safe.
            with self._piper_lock:
                sample_rate = int(self._piper.config.sample_rate)
                pcm_chunks: list[bytes] = []
                if hasattr(self._piper, "synthesize_stream_raw"):
                    for raw_bytes in self._piper.synthesize_stream_raw(sentence):
                        pcm_chunks.append(raw_bytes)
                else:
                    for chunk in self._piper.synthesize(sentence):
                        if hasattr(chunk, "audio_int16_bytes"):
                            pcm_chunks.append(chunk.audio_int16_bytes)
                            sample_rate = int(getattr(chunk, "sample_rate", sample_rate))
                        elif isinstance(chunk, (bytes, bytearray)):
                            pcm_chunks.append(bytes(chunk))
            if not pcm_chunks:
                return None
            int16_audio = np.frombuffer(b"".join(pcm_chunks), dtype=np.int16)
            float_audio = int16_audio.astype(np.float32) / 32768.0
            return float_audio, sample_rate

        return None

    def get_missing_model_hint(self) -> str | None:
        """Return a short setup hint if no local TTS model is available."""
        engine = self.initialize()
        if engine != "none" or self.requested_engine == "none":
            return None
        return (
            "No local TTS voice model found in nova/models/. "
            "Download kokoro-v1.0.onnx and voices-v1.0.bin (or a Piper .onnx voice) "
            "to enable spoken replies (see README.md)."
        )

    def _play_waveform(
        self,
        samples: Any,
        sample_rate: int,
        on_level: Callable[[float], None] | None = None,
    ) -> None:
        import numpy as np
        import sounddevice as sd

        if len(samples) == 0 or self._stop_event.is_set():
            return
        chunk_len = max(256, int(sample_rate * 0.08))  # ~80 ms chunks for responsive stop()
        try:
            with sd.OutputStream(samplerate=sample_rate, channels=1, dtype="float32") as stream:
                for idx in range(0, len(samples), chunk_len):
                    if self._stop_event.is_set():
                        break
                    chunk = samples[idx : idx + chunk_len]
                    if on_level is not None and len(chunk) > 0:
                        rms = float(np.sqrt(np.mean(np.square(chunk))))
                        on_level(min(1.0, rms * 6.0))
                    stream.write(chunk.reshape(-1, 1))
        finally:
            if on_level is not None:
                on_level(0.0)

    def stop(self) -> None:
        """Interrupt active playback promptly."""
        self._stop_event.set()

    def speak(
        self,
        text: str,
        on_level: Callable[[float], None] | None = None,
    ) -> None:
        """Synthesize and play text sentence-by-sentence with pipelined prefetching."""
        engine = self.initialize()
        if engine == "none":
            return

        sentences = split_sentences(text)
        if not sentences:
            return

        self._stop_event.clear()
        audio_queue: queue.Queue[tuple[Any, int] | None] = queue.Queue(maxsize=2)
        synth_errors: list[Exception] = []

        def producer() -> None:
            try:
                for sent in sentences:
                    if self._stop_event.is_set():
                        break
                    result = self._synthesize_sentence(sent)
                    if result is not None and not self._stop_event.is_set():
                        audio_queue.put(result)
            except Exception as exc:
                synth_errors.append(exc)
            finally:
                audio_queue.put(None)

        worker = threading.Thread(target=producer, daemon=True)
        worker.start()

        try:
            while True:
                item = audio_queue.get()
                if item is None:
                    break
                samples, sr = item
                if not self._stop_event.is_set():
                    self._play_waveform(samples, sr, on_level=on_level)
        except Exception as exc:
            print(f"[TTS] Playback error: {exc}")
        finally:
            if on_level is not None:
                on_level(0.0)
            worker.join(timeout=1.0)
            if synth_errors:
                print(f"[TTS] Synthesis error: {synth_errors[0]}")
