"""Configuración centralizada del asistente de voz local con Pipecat."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "si", "sí", "on"}


def _parse_csv(value: str | None) -> tuple[str, ...]:
    if not value:
        return ()
    return tuple(item.strip() for item in value.split(",") if item.strip())


@dataclass(frozen=True)
class AppConfig:
    # LLM local (OpenAI-compatible)
    llm_base_url: str = "http://127.0.0.1:8080/v1"
    llm_model: str = "auto"
    llm_api_key: str = "not-needed"
    llm_disable_thinking: bool = True
    llm_temperature: float = 0.4
    llm_max_tokens: int = 512

    # STT (Faster-Whisper)
    whisper_model: str = "small"
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"
    whisper_language: str = "es"

    # TTS (Piper)
    piper_voice: str = "es_ES-davefx-medium"
    piper_models_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "models" / "piper")
    piper_length_scale: float = 1.0

    # VAD
    vad_confidence: float = 0.7
    vad_start_secs: float = 0.2
    vad_stop_secs: float = 0.7

    # WebRTC server
    host: str = "0.0.0.0"
    port: int = 7860
    enable_https: bool = True
    tls_cert_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "certs")
    tls_extra_hosts: tuple[str, ...] = ()

    # Seguridad y herramientas
    default_workdir: Path = field(default_factory=lambda: Path.home())
    shell_confirm_destructive: bool = True
    extra_safe_commands: tuple[str, ...] = ()
    pending_action_ttl_secs: int = 120

    @classmethod
    def from_env(cls) -> AppConfig:
        load_dotenv(PROJECT_ROOT / ".env", override=False)

        models_dir_raw = os.getenv("PIPER_MODELS_DIR", "models/piper")
        models_dir = Path(models_dir_raw)
        if not models_dir.is_absolute():
            models_dir = (PROJECT_ROOT / models_dir).resolve()

        cert_dir_raw = os.getenv("TLS_CERT_DIR", "certs")
        cert_dir = Path(cert_dir_raw)
        if not cert_dir.is_absolute():
            cert_dir = (PROJECT_ROOT / cert_dir).resolve()

        workdir = Path(os.getenv("DEFAULT_WORKDIR", str(Path.home()))).expanduser().resolve()

        return cls(
            llm_base_url=os.getenv("LLM_BASE_URL", "http://127.0.0.1:8080/v1").rstrip("/"),
            llm_model=os.getenv("LLM_MODEL", "auto").strip(),
            llm_api_key=os.getenv("LLM_API_KEY", "not-needed"),
            llm_disable_thinking=_parse_bool(os.getenv("LLM_DISABLE_THINKING"), True),
            llm_temperature=float(os.getenv("LLM_TEMPERATURE", "0.4")),
            llm_max_tokens=int(os.getenv("LLM_MAX_TOKENS", "512")),
            whisper_model=os.getenv("WHISPER_MODEL", "small").strip(),
            whisper_device=os.getenv("WHISPER_DEVICE", "cpu").strip(),
            whisper_compute_type=os.getenv("WHISPER_COMPUTE_TYPE", "int8").strip(),
            whisper_language=os.getenv("WHISPER_LANGUAGE", "es").strip().lower(),
            piper_voice=os.getenv("PIPER_VOICE", "es_ES-davefx-medium").strip(),
            piper_models_dir=models_dir,
            piper_length_scale=float(os.getenv("PIPER_LENGTH_SCALE", "1.0")),
            vad_confidence=float(os.getenv("VAD_CONFIDENCE", "0.7")),
            vad_start_secs=float(os.getenv("VAD_START_SECS", "0.2")),
            vad_stop_secs=float(os.getenv("VAD_STOP_SECS", "0.7")),
            host=os.getenv("HOST", "0.0.0.0").strip(),
            port=int(os.getenv("PORT", "7860")),
            enable_https=_parse_bool(os.getenv("ENABLE_HTTPS"), True),
            tls_cert_dir=cert_dir,
            tls_extra_hosts=_parse_csv(os.getenv("TLS_EXTRA_HOSTS")),
            default_workdir=workdir,
            shell_confirm_destructive=_parse_bool(os.getenv("SHELL_CONFIRM_DESTRUCTIVE"), True),
            extra_safe_commands=_parse_csv(os.getenv("EXTRA_SAFE_COMMANDS")),
            pending_action_ttl_secs=int(os.getenv("PENDING_ACTION_TTL_SECS", "120")),
        )
