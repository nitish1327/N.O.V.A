"""Offline microphone recording (energy VAD) and Faster-Whisper STT transcription."""

from __future__ import annotations

import collections
import queue
import threading
import time
from typing import Any, Callable

import config


def list_input_devices() -> list[str]:
    """Return human-readable microphone device names for diagnostics."""
    try:
        import sounddevice as sd
    except ImportError:
        return []
    devices: list[str] = []
    for idx, dev in enumerate(sd.query_devices()):
        if int(dev.get("max_input_channels", 0)) > 0:
            devices.append(f"[{idx}] {dev['name']}")
    return devices


class LocalSTT:
    """Local Faster-Whisper speech-to-text with silence-based endpointing."""

    def __init__(
        self,
        model_size: str | None = None,
        device: str | None = None,
        compute_type: str | None = None,
    ) -> None:
        self.model_size = model_size or config.WHISPER_MODEL
        self.device = (device or config.WHISPER_DEVICE).lower()
        self.compute_type = (compute_type or config.WHISPER_COMPUTE_TYPE).lower()
        self._model: Any = None
        self._lock = threading.Lock()

    def _resolve_backend(self) -> tuple[str, str]:
        device = self.device
        compute = self.compute_type
        if device == "auto":
            try:
                import ctranslate2

                device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
            except Exception:
                device = "cpu"
        if compute == "auto":
            compute = "float16" if device == "cuda" else "int8"
        return device, compute

    def load(self) -> None:
        """Load the Faster-Whisper model once (lazy initialization)."""
        with self._lock:
            if self._model is not None:
                return
            from faster_whisper import WhisperModel

            device, compute = self._resolve_backend()
            print(f"[STT] Loading faster-whisper '{self.model_size}' on {device} ({compute})...")
            try:
                self._model = WhisperModel(self.model_size, device=device, compute_type=compute)
            except Exception:
                if device != "cpu":
                    print("[STT] CUDA init failed; falling back to CPU (int8).")
                    self._model = WhisperModel(self.model_size, device="cpu", compute_type="int8")
                else:
                    raise

    def record_utterance(
        self,
        no_speech_timeout: float | None = None,
        max_seconds: float | None = None,
        stop_event: threading.Event | None = None,
        finish_event: threading.Event | None = None,
        on_level: Callable[[float], None] | None = None,
    ) -> Any:
        """Record a single spoken utterance as a 16kHz float32 numpy array, or None if silent.

        Args:
            stop_event: Abort immediately and discard captured audio.
            finish_event: Stop recording early and return captured audio so far.
            on_level: Optional callback receiving normalized RMS energy in [0.0, 1.0].
        """
        import numpy as np
        import sounddevice as sd

        sample_rate = config.STT_SAMPLE_RATE
        block_size = int(sample_rate * 0.03)  # 30 ms frames
        threshold = config.STT_SILENCE_THRESHOLD
        silence_limit = config.STT_SILENCE_SECONDS
        max_dur = max_seconds if max_seconds is not None else config.STT_MAX_SECONDS
        wait_limit = no_speech_timeout if no_speech_timeout is not None else config.STT_NO_SPEECH_TIMEOUT
        min_speech = config.STT_MIN_SPEECH_SECONDS

        pre_roll_blocks = max(1, int(config.STT_PRE_ROLL_SECONDS / 0.03))
        pre_roll: collections.deque[np.ndarray] = collections.deque(maxlen=pre_roll_blocks)
        captured: list[np.ndarray] = []
        audio_q: queue.Queue[np.ndarray] = queue.Queue()

        def callback(indata: np.ndarray, _frames: int, _time_info: Any, _status: Any) -> None:
            audio_q.put(indata[:, 0].copy())

        started_speech = False
        speech_elapsed = 0.0
        silence_elapsed = 0.0
        start_time = time.monotonic()

        with sd.InputStream(
            samplerate=sample_rate,
            channels=1,
            dtype="float32",
            blocksize=block_size,
            callback=callback,
        ):
            while True:
                if stop_event is not None and stop_event.is_set():
                    return None
                if finish_event is not None and finish_event.is_set():
                    break

                now = time.monotonic()
                elapsed = now - start_time
                if not started_speech and elapsed >= wait_limit:
                    return None
                if elapsed >= max_dur:
                    break

                try:
                    chunk = audio_q.get(timeout=0.1)
                except queue.Empty:
                    continue

                rms = float(np.sqrt(np.mean(np.square(chunk))))
                frame_sec = len(chunk) / float(sample_rate)
                if on_level is not None:
                    # Normalize gently so normal speech spans ~0.2..0.95
                    on_level(min(1.0, rms * 14.0))

                if not started_speech:
                    pre_roll.append(chunk)
                    if rms >= threshold:
                        started_speech = True
                        captured.extend(pre_roll)
                        pre_roll.clear()
                        speech_elapsed = frame_sec
                        silence_elapsed = 0.0
                else:
                    captured.append(chunk)
                    if rms >= threshold:
                        speech_elapsed += frame_sec
                        silence_elapsed = 0.0
                    else:
                        silence_elapsed += frame_sec
                        if silence_elapsed >= silence_limit:
                            break

        if on_level is not None:
            on_level(0.0)

        if not captured or speech_elapsed < min_speech:
            return None

        return np.concatenate(captured).astype(np.float32)

    def transcribe(self, audio: Any) -> str:
        """Transcribe a 16kHz float32 numpy waveform into plain English text."""
        if audio is None or len(audio) == 0:
            return ""
        self.load()
        with self._lock:
            segments, _info = self._model.transcribe(
                audio,
                language="en",
                beam_size=5,
                vad_filter=True,
            )
            text_parts = [seg.text.strip() for seg in segments if seg.text and seg.text.strip()]
        return " ".join(text_parts).strip()

    def listen_and_transcribe(
        self,
        prompt_label: str = "Listening...",
        no_speech_timeout: float | None = None,
        stop_event: threading.Event | None = None,
        finish_event: threading.Event | None = None,
        on_level: Callable[[float], None] | None = None,
    ) -> str:
        """Record one spoken command and return the transcribed text."""
        print(f"[STT] {prompt_label}", flush=True)
        audio = self.record_utterance(
            no_speech_timeout=no_speech_timeout,
            stop_event=stop_event,
            finish_event=finish_event,
            on_level=on_level,
        )
        if audio is None:
            return ""
        text = self.transcribe(audio)
        return text
