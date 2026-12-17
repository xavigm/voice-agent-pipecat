"""Agente de voz local con Pipecat (SmallWebRTC + Faster-Whisper + Piper TTS + LLM local).

Ejecución:
    uv run python bot.py -t webrtc
    # o mediante ./start.sh
"""

from __future__ import annotations

import sys

from loguru import logger
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import (
    Frame,
    LLMRunFrame,
    TranscriptionFrame,
    TTSSpeakFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker, ProcessorUnusablePolicy
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.runner.types import RunnerArguments
from pipecat.runner.utils import create_transport
from pipecat.transports.base_transport import BaseTransport
from pipecat.workers.runner import WorkerRunner

from config import PROJECT_ROOT, AppConfig
from llm_service import LocalOpenAILLMService, resolve_llm_model
from local_voice import (
    CachedPiperTTSService,
    CachedWhisperSTTService,
    preload_local_voice_models,
    resolve_pipecat_language,
)
from tls_utils import detect_lan_ip, ensure_self_signed_cert
from tools import PendingActionStore, SecurityPolicy, build_system_tools

CONFIG = AppConfig.from_env()

SYSTEM_INSTRUCTION = """Eres un asistente de voz local que corre directamente en el ordenador Linux del usuario.
Hablas en español de forma natural, clara, directa y concisa.

Reglas de estilo para voz:
- Tus respuestas se leen en voz alta mediante síntesis de voz (TTS).
- NO uses markdown, asteriscos, listas con viñetas, bloques de código, tablas ni emojis.
- Resume salidas largas de terminal en frases naturales y breves (por ejemplo, en lugar de leer 50 líneas, indica el resumen y los datos clave).

Reglas para acciones y herramientas en el equipo:
- Usa las herramientas disponibles cuando el usuario pida consultar información del equipo, gestionar archivos, abrir aplicaciones o URLs, ajustar volumen, enviar notificaciones o ejecutar comandos.
- Si una herramienta devuelve status="confirmation_required", NUNCA llames a confirm_pending_action por tu cuenta. Explica brevemente en voz alta qué comando o cambio se va a realizar y pregunta al usuario si confirma.
- Solo llama a confirm_pending_action cuando el usuario responda afirmativamente en su siguiente turno. Si el usuario dice que no, llama a cancel_pending_action.
- Si una acción está bloqueada (status="denied"), informa brevemente del motivo y no intentes rodear la restricción.
"""

SLOW_TOOLS = frozenset({"search_files", "run_shell_command", "get_system_status"})


class ConversationLogger(FrameProcessor):
    """Registra en consola las transcripciones del usuario para seguimiento en vivo."""

    def __init__(self, label: str = "Usuario"):
        super().__init__()
        self._label = label

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame) and frame.text.strip():
            logger.info(f"[{self._label}] {frame.text.strip()}")
        await self.push_frame(frame, direction)


async def run_bot(transport: BaseTransport, runner_args: RunnerArguments):
    cfg = AppConfig.from_env()
    model_name = resolve_llm_model(cfg.llm_base_url, cfg.llm_model, cfg.llm_api_key)
    language = resolve_pipecat_language(cfg.whisper_language)

    logger.info(
        f"Iniciando sesión de voz | LLM={model_name} ({cfg.llm_base_url}) | "
        f"STT=faster-whisper/{cfg.whisper_model} ({cfg.whisper_device}/{cfg.whisper_compute_type}) | "
        f"TTS=piper/{cfg.piper_voice} (CPU)"
    )

    stt = CachedWhisperSTTService(
        device=cfg.whisper_device,
        compute_type=cfg.whisper_compute_type,
        settings=CachedWhisperSTTService.Settings(
            model=cfg.whisper_model,
            language=language,
            no_speech_prob=0.5,
        ),
    )

    tts = CachedPiperTTSService(
        download_dir=cfg.piper_models_dir,
        use_cuda=False,
        settings=CachedPiperTTSService.Settings(
            voice=cfg.piper_voice,
            length_scale=cfg.piper_length_scale,
        ),
    )

    llm = LocalOpenAILLMService(
        base_url=cfg.llm_base_url,
        api_key=cfg.llm_api_key,
        disable_thinking=cfg.llm_disable_thinking,
        settings=LocalOpenAILLMService.Settings(
            model=model_name,
            system_instruction=SYSTEM_INSTRUCTION,
            temperature=cfg.llm_temperature,
            max_tokens=cfg.llm_max_tokens,
        ),
    )

    policy = SecurityPolicy(
        confirm_destructive=cfg.shell_confirm_destructive,
        extra_safe_commands=cfg.extra_safe_commands,
        audit_log_path=PROJECT_ROOT / "logs" / "actions.log",
    )
    pending_store = PendingActionStore(ttl_secs=cfg.pending_action_ttl_secs)
    system_tools = build_system_tools(cfg, policy, pending_store)

    @llm.event_handler("on_function_calls_started")
    async def on_function_calls_started(service, function_calls):
        names = [fc.function_name for fc in function_calls]
        logger.info(f"[Herramientas] Ejecutando: {', '.join(names)}")
        if any(name in SLOW_TOOLS for name in names):
            await tts.queue_frame(TTSSpeakFrame("Un momento."))

    vad_analyzer = SileroVADAnalyzer(
        params=VADParams(
            confidence=cfg.vad_confidence,
            start_secs=cfg.vad_start_secs,
            stop_secs=cfg.vad_stop_secs,
        )
    )

    context = LLMContext(tools=system_tools)
    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(vad_analyzer=vad_analyzer),
    )

    transcript_logger = ConversationLogger(label="Usuario")

    pipeline = Pipeline(
        [
            transport.input(),
            stt,
            transcript_logger,
            user_aggregator,
            llm,
            tts,
            transport.output(),
            assistant_aggregator,
        ]
    )

    worker = PipelineWorker(
        pipeline,
        idle_timeout_secs=runner_args.pipeline_idle_timeout_secs,
        processor_unusable_policy=ProcessorUnusablePolicy.END,
    )

    runner = WorkerRunner(handle_sigint=runner_args.handle_sigint)
    await runner.add_workers(worker)

    @transport.event_handler("on_client_connected")
    async def on_client_connected(transport, client):
        logger.info("Cliente WebRTC conectado")
        context.add_message(
            {
                "role": "user",
                "content": (
                    "Saluda brevemente al usuario en español en una sola frase natural y dile que "
                    "estás listo para ayudarle en su equipo."
                ),
            }
        )
        await worker.queue_frames([LLMRunFrame()])

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(transport, client):
        logger.info("Cliente WebRTC desconectado")
        await runner.cancel()

    await runner.run()


async def bot(runner_args: RunnerArguments):
    """Punto de entrada principal compatible con el runner de Pipecat."""
    transport = await create_transport(runner_args)
    await run_bot(transport, runner_args)


def _apply_default_cli_args() -> None:
    """Si el usuario lanza `python bot.py` sin argumentos, aplica WebRTC + HOST/PORT del .env."""
    if len(sys.argv) == 1:
        sys.argv.extend(
            [
                "-t",
                "webrtc",
                "--host",
                CONFIG.host,
                "--port",
                str(CONFIG.port),
            ]
        )


def _configure_https_for_runner(cfg: AppConfig) -> None:
    """Inyecta certificado TLS autofirmado en uvicorn para permitir micrófono WebRTC en LAN."""
    if not cfg.enable_https:
        lan_ip = detect_lan_ip()
        if lan_ip and cfg.host in ("0.0.0.0", "::", lan_ip):
            logger.warning(
                f"HTTPS desactivado. Los navegadores bloquean el micrófono en http://{lan_ip}:{cfg.port}. "
                "Activa ENABLE_HTTPS=true en .env para acceder desde otros dispositivos."
            )
        return

    cert_path, key_path, lan_ip = ensure_self_signed_cert(
        cfg.tls_cert_dir,
        extra_hosts=cfg.tls_extra_hosts,
    )

    import uvicorn

    original_run = uvicorn.run

    def _run_with_tls(*args, **kwargs):
        kwargs.setdefault("ssl_certfile", str(cert_path))
        kwargs.setdefault("ssl_keyfile", str(key_path))
        host = kwargs.get("host", cfg.host)
        port = kwargs.get("port", cfg.port)
        print()
        print("🔒 HTTPS habilitado (certificado autofirmado para WebRTC en red local):")
        print(f"   → Este equipo: https://localhost:{port}/client/")
        if lan_ip and host in ("0.0.0.0", "::", lan_ip):
            print(f"   → Red local:   https://{lan_ip}:{port}/client/")
        print("   (La primera vez acepta el aviso de certificado autofirmado en el navegador)")
        print()
        return original_run(*args, **kwargs)

    uvicorn.run = _run_with_tls


if __name__ == "__main__":
    _apply_default_cli_args()
    logger.info("Precargando modelos locales de STT (Faster-Whisper) y TTS (Piper) en CPU...")
    preload_local_voice_models(CONFIG)
    _configure_https_for_runner(CONFIG)

    from pipecat.runner.run import main

    main()
