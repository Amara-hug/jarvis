"""Lazy, local Sherpa-ONNX wake-word, VAD, and streaming ASR runtime."""

from __future__ import annotations

import importlib.util
import logging
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path

from jarvis.config import PROJECT_ROOT


logger = logging.getLogger(__name__)
SAMPLE_RATE = 16000
MODEL_ROOT = Path(os.getenv(
    "JARVIS_SPEECH_MODEL_DIR", str(PROJECT_ROOT / "models" / "speech")
))
KWS_DIR = MODEL_ROOT / "sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20"
ASR_DIR = MODEL_ROOT / "sherpa-onnx-streaming-zipformer-small-ctc-zh-int8-2025-04-01"
VAD_MODEL = MODEL_ROOT / "silero_vad.onnx"
KEYWORDS_FILE = Path(__file__).parent / "assets" / "speech" / "keywords.txt"

KWS_FILES = {
    "tokens": KWS_DIR / "tokens.txt",
    "encoder": KWS_DIR / "encoder-epoch-13-avg-2-chunk-8-left-64.int8.onnx",
    "decoder": KWS_DIR / "decoder-epoch-13-avg-2-chunk-8-left-64.onnx",
    "joiner": KWS_DIR / "joiner-epoch-13-avg-2-chunk-8-left-64.int8.onnx",
}
ASR_FILES = {
    "tokens": ASR_DIR / "tokens.txt",
    "model": ASR_DIR / "model.int8.onnx",
}

# ── Offline TTS (VITS MeloTTS zh_en) ─────────────────────

TTS_DIR = MODEL_ROOT / "vits-melo-tts-zh_en"
TTS_DICT_DIR = TTS_DIR / "dict"

TTS_FILES = {
    "model": TTS_DIR / "model.onnx",
    "tokens": TTS_DIR / "tokens.txt",
    "lexicon": TTS_DIR / "lexicon.txt",
}

TTS_RULE_FSTS = {
    "phone": TTS_DIR / "phone.fst",
    "date": TTS_DIR / "date.fst",
    "number": TTS_DIR / "number.fst",
}


def _runtime_model_file(source: Path, relative: Path) -> Path:
    """Mirror a model to an ASCII-only path for Sherpa's Windows readers."""
    runtime_dir = Path(tempfile.gettempdir()) / "jarvis-speech" / "models"
    destination = runtime_dir / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    source_stat = source.stat()
    try:
        destination_stat = destination.stat()
        current = (
            destination_stat.st_size == source_stat.st_size
            and destination_stat.st_mtime_ns == source_stat.st_mtime_ns
        )
    except OSError:
        current = False
    if not current:
        partial = destination.with_name(destination.name + ".part")
        shutil.copy2(source, partial)
        partial.replace(destination)
    return destination


def _runtime_keywords_file() -> Path:
    return _runtime_model_file(KEYWORDS_FILE, Path("keywords.txt"))


def local_speech_status() -> dict:
    required = [*KWS_FILES.values(), *ASR_FILES.values(), VAD_MODEL, KEYWORDS_FILE]
    missing = []
    for path in required:
        try:
            exists = path.is_file()
        except OSError:
            exists = False
        if not exists:
            try:
                display_path = path.relative_to(PROJECT_ROOT)
            except ValueError:
                display_path = path
            missing.append(str(display_path))
    package_ready = importlib.util.find_spec("sherpa_onnx") is not None
    ready = package_ready and not missing
    return {
        "available": ready,
        "engine": "sherpa-onnx",
        "sample_rate": SAMPLE_RATE,
        "package_ready": package_ready,
        "models_ready": not missing,
        "missing": missing,
        "fallback": "web-speech",
    }


def local_tts_status() -> dict:
    """Report whether the local Sherpa-ONNX TTS engine can be loaded."""
    required = list(TTS_FILES.values())
    dict_dir_ok = TTS_DICT_DIR.is_dir() and any(TTS_DICT_DIR.iterdir())
    missing = []
    for path in required:
        try:
            exists = path.is_file()
        except OSError:
            exists = False
        if not exists:
            try:
                display_path = path.relative_to(PROJECT_ROOT)
            except ValueError:
                display_path = path
            missing.append(str(display_path))
    if not dict_dir_ok:
        try:
            display_path = TTS_DICT_DIR.relative_to(PROJECT_ROOT)
        except ValueError:
            display_path = TTS_DICT_DIR
        missing.append(str(display_path))
    package_ready = importlib.util.find_spec("sherpa_onnx") is not None
    ready = package_ready and not missing
    return {
        "available": ready,
        "engine": "sherpa-onnx-vits-melo",
        "sample_rate": 44100,
        "package_ready": package_ready,
        "models_ready": not missing,
        "missing": missing,
        "fallback": "edge-tts",
    }


class LocalSpeechEngine:
    def __init__(self):
        self._load_lock = threading.RLock()
        self.decode_lock = threading.Lock()
        self.loaded = False
        self.load_error: str | None = None
        self.np = None
        self.sherpa = None
        self.keyword_spotter = None
        self.recognizer = None
        self.vad_model = None

    def ensure_loaded(self):
        if self.loaded:
            return
        with self._load_lock:
            if self.loaded:
                return
            status = local_speech_status()
            if not status["available"]:
                raise RuntimeError(
                    "Local speech runtime is not installed: "
                    + ", ".join(status["missing"][:4])
                )
            started = time.perf_counter()
            try:
                import numpy as np
                import sherpa_onnx

                self.np = np
                self.sherpa = sherpa_onnx
                runtime_kws = {
                    key: _runtime_model_file(
                        path, Path("kws") / path.name
                    )
                    for key, path in KWS_FILES.items()
                }
                runtime_asr = {
                    key: _runtime_model_file(
                        path, Path("asr") / path.name
                    )
                    for key, path in ASR_FILES.items()
                }
                self.vad_model = _runtime_model_file(
                    VAD_MODEL, Path("vad") / VAD_MODEL.name
                )
                self.keyword_spotter = sherpa_onnx.KeywordSpotter(
                    tokens=str(runtime_kws["tokens"]),
                    encoder=str(runtime_kws["encoder"]),
                    decoder=str(runtime_kws["decoder"]),
                    joiner=str(runtime_kws["joiner"]),
                    num_threads=max(1, min(2, (os.cpu_count() or 2) // 2)),
                    keywords_file=str(_runtime_keywords_file()),
                    keywords_score=1.8,
                    keywords_threshold=0.22,
                    provider="cpu",
                )
                self.recognizer = sherpa_onnx.OnlineRecognizer.from_zipformer2_ctc(
                    tokens=str(runtime_asr["tokens"]),
                    model=str(runtime_asr["model"]),
                    num_threads=max(1, min(2, (os.cpu_count() or 2) // 2)),
                    provider="cpu",
                    sample_rate=SAMPLE_RATE,
                    feature_dim=80,
                    enable_endpoint_detection=True,
                    rule1_min_trailing_silence=1.6,
                    rule2_min_trailing_silence=0.65,
                    rule3_min_utterance_length=15.0,
                )
                self.loaded = True
                self.load_error = None
                logger.info("Local speech models loaded in %.1fms",
                            (time.perf_counter() - started) * 1000)
            except Exception as exc:
                self.load_error = str(exc)
                logger.exception("Failed to load local speech models")
                raise

    def create_vad(self):
        config = self.sherpa.VadModelConfig()
        config.silero_vad.model = str(self.vad_model)
        config.silero_vad.threshold = 0.42
        config.silero_vad.min_silence_duration = 0.6
        config.silero_vad.min_speech_duration = 0.15
        config.silero_vad.max_speech_duration = 15.0
        config.sample_rate = SAMPLE_RATE
        return (
            self.sherpa.VoiceActivityDetector(config, buffer_size_in_seconds=30),
            int(config.silero_vad.window_size),
        )

    def create_session(self, mode: str):
        self.ensure_loaded()
        return LocalSpeechSession(self, mode)


class LocalSpeechSession:
    def __init__(self, engine: LocalSpeechEngine, mode: str):
        if mode not in {"wake", "command"}:
            raise ValueError("mode must be wake or command")
        self.engine = engine
        self.mode = mode
        self.closed = False
        self.last_partial = ""
        self.samples_received = 0
        self.kws_stream = None
        self.asr_stream = None
        self.vad = None
        self.vad_window_size = 0
        self.vad_buffer = engine.np.empty(0, dtype=engine.np.float32)
        if mode == "wake":
            self.kws_stream = engine.keyword_spotter.create_stream()
        else:
            self.asr_stream = engine.recognizer.create_stream()
            self.vad, self.vad_window_size = engine.create_vad()

    @staticmethod
    def _result_text(result) -> str:
        if result is None:
            return ""
        if hasattr(result, "text"):
            return str(result.text).strip()
        return str(result).strip()

    def accept_audio(self, raw: bytes) -> list[dict]:
        if self.closed or not raw:
            return []
        if len(raw) % 4:
            raise ValueError("audio frame must contain float32 samples")
        samples = self.engine.np.frombuffer(raw, dtype=self.engine.np.float32).copy()
        if not samples.size:
            return []
        samples = self.engine.np.clip(samples, -1.0, 1.0)
        self.samples_received += int(samples.size)
        with self.engine.decode_lock:
            if self.mode == "wake":
                return self._accept_wake(samples)
            return self._accept_command(samples)

    def _accept_wake(self, samples) -> list[dict]:
        kws = self.engine.keyword_spotter
        self.kws_stream.accept_waveform(SAMPLE_RATE, samples)
        while kws.is_ready(self.kws_stream):
            kws.decode_stream(self.kws_stream)
        result = self._result_text(kws.get_result(self.kws_stream))
        if not result:
            return []
        kws.reset_stream(self.kws_stream)
        return [{"type": "wake", "text": result}]

    def _accept_command(self, samples) -> list[dict]:
        events = []
        recognizer = self.engine.recognizer
        self.asr_stream.accept_waveform(SAMPLE_RATE, samples)
        while recognizer.is_ready(self.asr_stream):
            recognizer.decode_stream(self.asr_stream)

        result_getter = getattr(recognizer, "get_result_all", recognizer.get_result)
        text = self._result_text(result_getter(self.asr_stream))
        if text and text != self.last_partial:
            self.last_partial = text
            events.append({"type": "partial", "text": text})

        self.vad_buffer = self.engine.np.concatenate((self.vad_buffer, samples))
        while self.vad_buffer.size >= self.vad_window_size:
            self.vad.accept_waveform(self.vad_buffer[:self.vad_window_size])
            self.vad_buffer = self.vad_buffer[self.vad_window_size:]

        vad_finished = not self.vad.empty()
        endpoint = bool(text) and recognizer.is_endpoint(self.asr_stream)
        if vad_finished or endpoint:
            events.extend(self._finish(0.35))
        return events

    def finish(self) -> list[dict]:
        # Explicit finish may arrive immediately after the final syllable,
        # without the trailing silence supplied by endpoint detection.
        with self.engine.decode_lock:
            return self._finish(0.85)

    def _finish(self, tail_seconds: float) -> list[dict]:
        if self.closed:
            return []
        self.closed = True
        if self.mode == "wake":
            return []
        recognizer = self.engine.recognizer
        tail = self.engine.np.zeros(int(tail_seconds * SAMPLE_RATE), dtype=self.engine.np.float32)
        self.asr_stream.accept_waveform(SAMPLE_RATE, tail)
        self.asr_stream.input_finished()
        while recognizer.is_ready(self.asr_stream):
            recognizer.decode_stream(self.asr_stream)
        result_getter = getattr(recognizer, "get_result_all", recognizer.get_result)
        # Only the recognizer's final text can authorize sending the command.
        # Clients already have the last partial for review when this is empty.
        text = self._result_text(result_getter(self.asr_stream))
        return [{"type": "final", "text": text}]


# ── Local TTS Engine ──────────────────────────────────────

class LocalTTSEngine:
    """Lazy-loaded Sherpa-ONNX offline TTS (VITS MeloTTS zh_en)."""

    def __init__(self):
        self._load_lock = threading.RLock()
        self.loaded = False
        self.load_error: str | None = None
        self._tts = None
        self._sample_rate = 44100

    def ensure_loaded(self):
        if self.loaded:
            return
        with self._load_lock:
            if self.loaded:
                return
            status = local_tts_status()
            if not status["available"]:
                raise RuntimeError(
                    "Local TTS runtime is not installed: "
                    + ", ".join(status["missing"][:4])
                )
            started = time.perf_counter()
            try:
                import sherpa_onnx

                runtime_model = _runtime_model_file(
                    TTS_FILES["model"], Path("tts") / TTS_FILES["model"].name,
                )
                runtime_tokens = _runtime_model_file(
                    TTS_FILES["tokens"], Path("tts") / TTS_FILES["tokens"].name,
                )
                runtime_lexicon = _runtime_model_file(
                    TTS_FILES["lexicon"], Path("tts") / TTS_FILES["lexicon"].name,
                )
                runtime_dict_dir = (
                    Path(tempfile.gettempdir())
                    / "jarvis-speech" / "models" / "tts" / "dict"
                )
                runtime_dict_dir.mkdir(parents=True, exist_ok=True)
                for entry in TTS_DICT_DIR.iterdir():
                    if entry.is_file():
                        dest = runtime_dict_dir / entry.name
                        source_stat = entry.stat()
                        try:
                            dest_stat = dest.stat()
                            current = (
                                dest_stat.st_size == source_stat.st_size
                                and dest_stat.st_mtime_ns == source_stat.st_mtime_ns
                            )
                        except OSError:
                            current = False
                        if not current:
                            partial = dest.with_name(dest.name + ".part")
                            shutil.copy2(entry, partial)
                            partial.replace(dest)

                rule_fsts_parts = []
                for name, fst_path in TTS_RULE_FSTS.items():
                    if fst_path.is_file():
                        runtime_fst = _runtime_model_file(
                            fst_path, Path("tts") / fst_path.name,
                        )
                        rule_fsts_parts.append(str(runtime_fst))
                rule_fsts = ",".join(rule_fsts_parts) if rule_fsts_parts else ""

                vits_config = sherpa_onnx.OfflineTtsVitsModelConfig(
                    model=str(runtime_model),
                    tokens=str(runtime_tokens),
                    lexicon=str(runtime_lexicon),
                    dict_dir=str(runtime_dict_dir),
                )
                model_config = sherpa_onnx.OfflineTtsModelConfig(
                    vits=vits_config,
                    num_threads=max(1, min(2, (os.cpu_count() or 2) // 2)),
                )
                tts_config = sherpa_onnx.OfflineTtsConfig(model=model_config)
                if rule_fsts:
                    tts_config.rule_fsts = rule_fsts

                self._tts = sherpa_onnx.OfflineTts(tts_config)
                self.loaded = True
                self.load_error = None
                logger.info("Local TTS engine loaded in %.1fms",
                            (time.perf_counter() - started) * 1000)
            except Exception as exc:
                self.load_error = str(exc)
                logger.exception("Failed to load local TTS engine")
                raise

    def synthesize(self, text: str, speed: float = 1.0) -> bytes:
        """Generate WAV audio bytes from text (PCM 16-bit, 44100 Hz, mono)."""
        import io
        import wave

        self.ensure_loaded()
        audio = self._tts.generate(text, sid=0, speed=speed)
        import numpy as np
        samples = np.array(audio.samples, dtype=np.float32)
        int_samples = np.clip(samples * 32767, -32768, 32767).astype(np.int16)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(audio.sample_rate)
            wf.writeframes(int_samples.tobytes())
        return buf.getvalue()


local_tts_engine = LocalTTSEngine()


def warm_local_tts():
    """Preload the local TTS engine during startup if models are present."""
    status = local_tts_status()
    if not status["available"]:
        return status
    try:
        local_tts_engine.ensure_loaded()
    except Exception:
        status["available"] = False
        status["load_error"] = local_tts_engine.load_error
    return status


local_speech_engine = LocalSpeechEngine()


def warm_local_speech():
    status = local_speech_status()
    if not status["available"]:
        return status
    try:
        local_speech_engine.ensure_loaded()
    except Exception:
        status["available"] = False
        status["load_error"] = local_speech_engine.load_error
    return status
