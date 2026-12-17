# Local Pipecat Voice Agent

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)
[![Pipecat](https://img.shields.io/badge/powered%20by-Pipecat-7c3aed.svg)](https://github.com/pipecat-ai/pipecat)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

[![Blog](https://blog.xavigonzalez.net/content/images/2026/12/pipecat-1.jpg)](https://blog.xavigonzalez.net/)

Asistente de voz **100% local en español** construido con [Pipecat](https://github.com/pipecat-ai/pipecat), diseñado para hablar en tiempo real desde cualquier dispositivo de tu red local con tu propio LLM OpenAI-compatible (como **Qwen4-35B-A3B** en una **RTX 3060 de 12 GB**) y ejecutar acciones controladas en tu equipo Linux.

## Por qué este proyecto

La mayoría de pipelines de voz asumen APIs en la nube (OpenAI, Deepgram, Cartesia, Daily) o consumen VRAM adicional para el STT/TTS. Este proyecto resuelve cuatro problemas reales al desplegar un agente de voz doméstico:

- **0 MiB de VRAM para audio**: `Silero VAD`, `Faster-Whisper` (STT) y `Piper TTS` corren íntegramente en CPU (con caché en memoria), dejando toda la GPU libre para el LLM local.
- **Baja latencia con modelos razonadores**: desactiva opcionalmente el modo *thinking* (`enable_thinking=false`) en modelos como Qwen4 para bajar el tiempo de respuesta por debajo del segundo (~50 tok/s en RTX 3060 12 GB).
- **WebRTC en toda tu red local con HTTPS automático**: genera automáticamente un certificado TLS autofirmado con SAN para `localhost`, tu hostname y tu IP LAN para que Chrome, Safari o Firefox permitan el micrófono (`getUserMedia`) desde móviles, tablets u otros PCs.
- **Acciones reales en el equipo sin perder el control**: lista segura de comandos de solo lectura, cola de **confirmación explícita por voz** para comandos que modifican estado o sobrescriben archivos, bloqueo duro de patrones catastróficos y registro de auditoría en `logs/actions.log`.

## Arquitectura

```mermaid
flowchart LR
    B["Navegador / Móvil en LAN<br/>(WebRTC + Cancelación de Eco + HTTPS)"] <--> T["SmallWebRTCTransport<br/>(Pipecat 1.18)"]
    T --> VAD["Silero VAD<br/>(CPU ONNX)"]
    VAD --> STT["Faster-Whisper<br/>(CPU int8, español)"]
    STT --> LLM["LLM Local OpenAI API<br/>(ej. Qwen4-35B-A3B en RTX 3060)"]
    LLM <--> TOOLS["Herramientas del Sistema<br/>+ Política de Seguridad<br/>+ Confirmación por Voz"]
    LLM --> TTS["Piper TTS<br/>(CPU ONNX, es_ES-davefx)"]
    TTS --> T
```

## Rendimiento real medido (RTX 3060 12 GB + CPU 12 hilos)

| Componente | Motor / Modelo | Dispositivo | Uso VRAM | Latencia típica |
|---|---|---|---|---|
| **LLM** | `qwen4-35b-a3b-compact` (API OpenAI local) | RTX 3060 (12 GB) | ~11,1 GiB | ~0,5 s (50 tok/s, `enable_thinking=false`) |
| **VAD** | Silero VAD (ONNX) | CPU | 0 MiB | Tiempo real |
| **STT** | Faster-Whisper `small` (`int8`) | CPU | 0 MiB | ~1,2–1,5 s por frase (~0,9 s carga) |
| **TTS** | Piper `es_ES-davefx-medium` (ONNX) | CPU | 0 MiB | ~0,3 s por frase (>10x tiempo real) |

## Requisitos

- Linux (probado en Ubuntu con PipeWire/PulseAudio)
- Python 3.11+ y [`uv`](https://docs.astral.sh/uv/)
- Un servidor LLM local compatible con la API de OpenAI (`llama.cpp`, `llama-swap`, `strata`, `vLLM`, `Ollama`, `LM Studio`, etc.)

## Instalación y arranque rápido

```bash
git clone https://github.com/xavigm/voice-agent-pipecat.git
cd <tu-repo>

# 1. Crear entorno e instalar dependencias
uv sync --python 3.12

# 2. Copiar y ajustar configuración
cp .env.example .env
# Edita .env si tu LLM no está en http://127.0.0.1:8080/v1

# 3. Arrancar el servidor WebRTC (precarga Whisper y Piper en CPU)
./start.sh
```

> La primera vez que arranque descargará automáticamente el modelo `Faster-Whisper` elegido y la voz `Piper` en `models/piper/`.

### Conectar desde este equipo u otro dispositivo en tu LAN

Abre en el navegador:

- **En el mismo equipo**: `https://localhost:7860/client/`
- **Desde otro dispositivo en tu red local** (móvil, tablet, portátil): `https://<IP-LAN-DEL-SERVIDOR>:7860/client/`

Al usar certificado autofirmado para habilitar el micrófono en LAN, la primera vez acepta la advertencia de seguridad del navegador (*Avanzado → Continuar*), concede el permiso de micrófono y pulsa **Connect**.

> **Nota sobre cortafuegos (UFW)**: si tienes UFW activo y otro dispositivo no consigue abrir la página, permite el puerto TCP `7860` en tu red local:
> ```bash
> sudo ufw allow from 192.168.0.0/16 to any port 7860 proto tcp
> ```

## Herramientas integradas y modelo de seguridad

| Herramienta | Qué hace | Política |
|---|---|---|
| `get_current_datetime` | Fecha, hora y día de la semana | Directa |
| `get_system_status` | CPU, RAM, disco, GPU (`nvidia-smi`), uptime y batería | Directa |
| `list_directory` | Lista archivos y carpetas de una ruta | Directa |
| `search_files` | Busca archivos por patrón | Directa |
| `read_text_file` | Lee archivos de texto | Directa |
| `write_text_file` | Crea archivos nuevos; sobrescrituras requieren confirmación | Controlada |
| `open_application_or_url` | Abre URLs, carpetas o apps (`firefox`, `chrome`, `vscode`, `terminal`, `archivos`, `calculadora`, `vlc`, `spotify`) | Directa |
| `set_audio_volume` | Consulta, sube, baja o silencia el volumen (`wpctl`) | Directa |
| `send_desktop_notification` | Muestra notificaciones emergentes (`notify-send`) | Directa |
| `run_shell_command` | Ejecuta comandos en bash bajo lista segura / confirmación | Controlada |
| `confirm_pending_action` | Ejecuta una acción pendiente tras confirmación explícita por voz | Confirmación |
| `cancel_pending_action` | Cancela una acción pendiente | Directa |

### Flujo de confirmación por voz

1. **Solo lectura (`allow`)**: comandos como `ls`, `pwd`, `df`, `free`, `ps`, `nvidia-smi`, `git status/log/diff`, `docker ps`, `systemctl status` y tuberías simples de solo lectura se ejecutan al momento.
2. **Mutación o fuera de lista (`confirm`)**: comandos como `rm`, `mv`, `mkdir`, `touch`, `kill`, `git commit`, redirecciones `>` o sobrescribir archivos existentes **no se ejecutan automáticamente**. El agente los registra en una cola temporal (`PendingActionStore`), te lee en voz alta qué va a hacer y solo ejecuta `confirm_pending_action` si respondes afirmativamente en el siguiente turno.
3. **Bloqueo duro (`deny`)**: patrones catastróficos (`rm -rf /`, `mkfs`, `dd of=/dev/...`, fork bombs, `chmod -R 777 /`) quedan siempre rechazados aunque desactives la confirmación.
4. **Auditoría**: cada ejecución, confirmación, cancelación o bloqueo se guarda en `logs/actions.log`.

## Configuración (`.env`)

| Variable | Valor por defecto | Descripción |
|---|---|---|
| `LLM_BASE_URL` | `http://127.0.0.1:8080/v1` | Endpoint OpenAI-compatible de tu LLM local |
| `LLM_MODEL` | `auto` | Nombre del modelo o `auto` para detectarlo desde `/v1/models` |
| `LLM_DISABLE_THINKING` | `true` | Envía `chat_template_kwargs.enable_thinking=false` para respuestas de voz rápidas |
| `WHISPER_MODEL` | `small` | Modelo Faster-Whisper (`base` para menos latencia, `small` para mejor español) |
| `WHISPER_DEVICE` | `cpu` | Dispositivo para STT (`cpu` o `cuda`) |
| `PIPER_VOICE` | `es_ES-davefx-medium` | Voz Piper (`es_ES-sharvard-medium`, `es_MX-ald-medium`, etc.) |
| `HOST` / `PORT` | `0.0.0.0` / `7860` | Interfaz y puerto del servidor WebRTC |
| `ENABLE_HTTPS` | `true` | Certificado TLS autofirmado automático para acceso LAN |
| `SHELL_CONFIRM_DESTRUCTIVE` | `true` | Exige confirmación por voz para comandos no incluidos en la lista de solo lectura |
| `EXTRA_SAFE_COMMANDS` | *(vacío)* | Comandos extra permitidos sin confirmación (separados por coma) |

## Desarrollo y tests

```bash
uv run ruff check .
uv run pytest -v
```

## Estructura del proyecto

```text
├── bot.py                 # Pipeline Pipecat, SmallWebRTC runner y entrada principal
├── config.py              # Carga tipada de configuración desde .env
├── llm_service.py         # Adaptador OpenAI-compatible para LLMs locales (Qwen/Ollama/vLLM/llama.cpp)
├── local_voice.py         # Faster-Whisper y Piper TTS en CPU con caché en memoria
├── tls_utils.py           # Generador de certificados TLS autofirmados con SAN para LAN
├── start.sh               # Script de arranque con comprobación del LLM local
├── tools/
│   ├── security.py        # Política allow/confirm/deny, cola de confirmación y auditoría
│   └── system_tools.py    # 12 herramientas Linux de escritorio y sistema
└── tests/
    └── test_agent.py      # Suite de pruebas unitarias (pytest)
```

## Licencia

El código de este repositorio se distribuye bajo licencia [MIT](LICENSE).

> **Nota sobre dependencias de terceros**: la integración local en proceso de Piper (`pipecat-ai[piper]` / `piper-tts`) está bajo licencia **GPL-3.0**. Si necesitas redistribuir una aplicación cerrada sin dependencias GPL, puedes sustituir `CachedPiperTTSService` por `PiperHttpTTSService` hablando con un servidor Piper HTTP independiente.
