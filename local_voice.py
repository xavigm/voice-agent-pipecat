"""Servicios STT (Faster-Whisper) y TTS (Piper) locales en CPU con caché en memoria."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from faster_whisper import WhisperModel
from loguru import logger
from pipecat.services.piper.tts import PIPER_CACHE_DIR, PiperTTSService
from pipecat.services.tts_service import TTSService
from pipecat.services.whisper.stt import WhisperSTTService
from pipecat.transcriptions.language import Language
from pipecat.utils.text.transforms import strip_markdown
from pipecat.utils.types import require_given
from piper_tts import PiperVoice
from piper_tts.download_voices import download_voice

from config import AppConfig

_WHISPER_CACHE: dict[tuple[str, str, str, int], WhisperModel] = {}
_PIPER_CACHE: dict[tuple[str, str, bool], PiperVoice] = {}


def _default_cpu_threads() -> int:
    cpus = os.cpu_count() or 4
    return max(2, min(8, cpus - 2))


def get_cached_whisper_model(
    model_name: str,
    device: str = "cpu",
    compute_type: str = "int8",
    cpu_threads: int | None = None,
) -> WhisperModel:
    threads = cpu_threads or _default_cpu_threads()
    key = (model_name, device, compute_type, threads)
    if key not in _WHISPER_CACHE:
        logger.info(
            f"Cargando Faster-Whisper '{model_name}' (device={device}, compute_type={compute_type}, threads={threads})..."
        )
        _WHISPER_CACHE[key] = WhisperModel(
            model_name,
            device=device,
            compute_type=compute_type,
            cpu_threads=threads,
        )
        logger.info(f"Faster-Whisper '{model_name}' listo en memoria.")
    return _WHISPER_CACHE[key]


def get_cached_piper_voice(
    voice_name: str,
    download_dir: Path | None = None,
    use_cuda: bool = False,
) -> PiperVoice:
    target_dir = (download_dir or PIPER_CACHE_DIR).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    key = (voice_name, str(target_dir), use_cuda)
    if key not in _PIPER_CACHE:
        model_path = target_dir / f"{voice_name}.onnx"
        if not model_path.exists():
            logger.info(f"Descargando voz Piper '{voice_name}' en {target_dir}...")
            download_voice(voice_name, target_dir)
        logger.info(f"Cargando Piper TTS '{voice_name}' desde {model_path}...")
        _PIPER_CACHE[key] = PiperVoice.load(model_path, use_cuda=use_cuda)
        logger.info(f"Piper TTS '{voice_name}' listo en memoria.")
    return _PIPER_CACHE[key]


def resolve_pipecat_language(code: str) -> Language | None:
    """Convierte códigos ISO como 'es' o 'en' al enum Language de Pipecat."""
    normalized = (code or "").strip().lower()
    if not normalized or normalized == "auto":
        return None
    mapping = {
        "es": Language.ES,
        "en": Language.EN,
        "fr": Language.FR,
        "de": Language.DE,
        "it": Language.IT,
        "pt": Language.PT,
        "ca": Language.CA,
    }
    return mapping.get(normalized, Language.ES)


class CachedWhisperSTTService(WhisperSTTService):
    """WhisperSTTService que reutiliza el modelo Faster-Whisper ya cargado en memoria."""

    def _load(self):
        model_name = require_given(self._settings.model, "Whisper model")
        self._model = get_cached_whisper_model(
            model_name=model_name,
            device=self._device,
            compute_type=self._compute_type,
        )
        unsupported = self._unsupported_language()
        if unsupported:
            raise ValueError(unsupported)


class CachedPiperTTSService(PiperTTSService):
    """PiperTTSService que reutiliza el objeto PiperVoice ya cargado en memoria."""

    def __init__(
        self,
        *,
        download_dir: Path | None = None,
        use_cuda: bool = False,
        settings: PiperTTSService.Settings | None = None,
        **kwargs: Any,
    ):
        default_settings = self.Settings(
            model=None,
            voice=None,
            language=None,
            speaker_id=None,
            length_scale=None,
            noise_scale=None,
            noise_w_scale=None,
        )
        if settings is not None:
            default_settings.apply_update(settings)

        kwargs.setdefault("text_transforms", [("*", strip_markdown)])

        TTSService.__init__(
            self,
            push_start_frame=True,
            push_stop_frames=True,
            settings=default_settings,
            **kwargs,
        )

        voice_name = require_given(self._settings.voice, "Piper TTS voice")
        self._voice = get_cached_piper_voice(
            voice_name=voice_name,
            download_dir=download_dir,
            use_cuda=use_cuda,
        )


def preload_local_voice_models(config: AppConfig) -> None:
    """Precarga Faster-Whisper y Piper en CPU para que la primera conexión WebRTC sea instantánea."""
    get_cached_whisper_model(
        model_name=config.whisper_model,
        device=config.whisper_device,
        compute_type=config.whisper_compute_type,
    )
    get_cached_piper_voice(
        voice_name=config.piper_voice,
        download_dir=config.piper_models_dir,
        use_cuda=False,
    )
