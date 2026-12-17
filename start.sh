#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

LLM_BASE_URL="${LLM_BASE_URL:-http://127.0.0.1:8080/v1}"
HOST="${HOST:-0.0.0.0}"
PORT="${PORT:-7860}"
ENABLE_HTTPS="${ENABLE_HTTPS:-true}"
SCHEME="http"
if [[ "${ENABLE_HTTPS,,}" =~ ^(1|true|yes|si|sí|on)$ ]]; then
  SCHEME="https"
fi

LAN_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"

echo "==> Comprobando servidor LLM local en ${LLM_BASE_URL}/models ..."
if ! curl -sf --max-time 3 "${LLM_BASE_URL}/models" > /dev/null; then
  echo "AVISO: No se pudo contactar con ${LLM_BASE_URL}/models."
  echo "Asegúrate de que tu servidor OpenAI-compatible esté levantado antes de conectar."
fi

echo "==> Arrancando agente de voz Pipecat (SmallWebRTC) en ${HOST}:${PORT}"
echo "    Local:     ${SCHEME}://localhost:${PORT}/client/"
if [ -n "${LAN_IP}" ] && [ "${HOST}" = "0.0.0.0" ]; then
  echo "    Red local: ${SCHEME}://${LAN_IP}:${PORT}/client/"
fi

exec uv run python bot.py -t webrtc --host "${HOST}" --port "${PORT}" "$@"
