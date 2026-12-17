"""Servicio LLM compatible con servidores locales OpenAI (llama.cpp, vLLM, Ollama, LM Studio)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx
from loguru import logger
from pipecat.adapters.llm.services.open_ai_adapter import OpenAILLMInvocationParams
from pipecat.services.openai.base_llm import BaseOpenAILLMService
from pipecat.services.openai.llm import OpenAILLMService


def resolve_llm_model(base_url: str, configured_model: str, api_key: str = "not-needed") -> str:
    """Resuelve el nombre del modelo; si es 'auto', consulta GET {base_url}/models."""
    if configured_model and configured_model.lower() != "auto":
        return configured_model

    url = f"{base_url.rstrip('/')}/models"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        resp = httpx.get(url, headers=headers, timeout=5.0)
        resp.raise_for_status()
        data = resp.json().get("data", [])
        if data:
            model_id = data[0]["id"]
            logger.info(f"Modelo local detectado automáticamente: {model_id}")
            return model_id
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        logger.warning(f"No se pudo autodetectar el modelo desde {url}: {exc}")

    raise RuntimeError(
        f"No se pudo determinar LLM_MODEL desde {url}. Define LLM_MODEL explícitamente en .env."
    )


@dataclass
class LocalOpenAILLMSettings(BaseOpenAILLMService.Settings):
    """Settings para LocalOpenAILLMService."""



class LocalOpenAILLMService(OpenAILLMService):
    """Adaptador de OpenAILLMService para servidores locales OpenAI-compatible.

    - Convierte mensajes con rol ``developer`` a ``user`` para máxima compatibilidad
      con llama.cpp, strata, Ollama, vLLM y LM Studio.
    - Usa ``max_tokens`` en lugar de ``max_completion_tokens``.
    - Opcionalmente desactiva el modo de razonamiento (``enable_thinking=False``)
      para reducir la latencia de respuesta en voz.
    """

    supports_developer_role = False

    Settings = LocalOpenAILLMSettings
    _settings: Settings

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str = "not-needed",
        disable_thinking: bool = True,
        settings: Settings | None = None,
        **kwargs: Any,
    ):
        self._disable_thinking = disable_thinking
        super().__init__(
            base_url=base_url,
            api_key=api_key,
            settings=settings,
            **kwargs,
        )

    def build_chat_completion_params(self, params_from_context: OpenAILLMInvocationParams) -> dict:
        params = super().build_chat_completion_params(params_from_context)
        params.pop("max_completion_tokens", None)

        if self._disable_thinking:
            extra_body = dict(params.get("extra_body") or {})
            chat_kwargs = dict(extra_body.get("chat_template_kwargs") or {})
            chat_kwargs.setdefault("enable_thinking", False)
            extra_body["chat_template_kwargs"] = chat_kwargs
            params["extra_body"] = extra_body

        return params
