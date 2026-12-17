"""Herramientas de escritorio y sistema Linux para el agente de voz Pipecat."""

from __future__ import annotations

import asyncio
import datetime
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import psutil
from loguru import logger
from pipecat.services.llm_service import FunctionCallParams

from config import AppConfig
from tools.security import PendingActionStore, SafetyVerdict, SecurityPolicy

# Aplicaciones de escritorio conocidas mapeadas a sus binarios habituales en Linux
_APP_ALIASES: dict[str, list[str]] = {
    "navegador": ["xdg-open"],
    "browser": ["xdg-open"],
    "firefox": ["firefox"],
    "chrome": ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser"],
    "chromium": ["chromium", "chromium-browser", "google-chrome"],
    "brave": ["brave-browser", "brave"],
    "vscode": ["code"],
    "code": ["code"],
    "terminal": ["gnome-terminal", "kitty", "alacritty", "konsole", "xfce4-terminal", "x-terminal-emulator"],
    "archivos": ["nautilus", "dolphin", "thunar", "nemo"],
    "files": ["nautilus", "dolphin", "thunar", "nemo"],
    "calculadora": ["gnome-calculator", "kcalc", "galculator"],
    "calculator": ["gnome-calculator", "kcalc", "galculator"],
    "vlc": ["vlc"],
    "spotify": ["spotify"],
    "libreoffice": ["libreoffice"],
}


def _resolve_path(raw_path: str | None, default_workdir: Path) -> Path:
    if not raw_path or not raw_path.strip():
        return default_workdir
    p = Path(raw_path).expanduser()
    if not p.is_absolute():
        p = default_workdir / p
    return p.resolve()


async def _exec_subprocess(
    command: str,
    cwd: Path,
    timeout_secs: int = 20,
) -> dict[str, Any]:
    proc = await asyncio.create_subprocess_shell(
        command,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_secs)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return {
            "ok": False,
            "error": f"El comando excedió el tiempo límite de {timeout_secs} segundos.",
        }

    stdout = stdout_b.decode("utf-8", errors="replace").strip()
    stderr = stderr_b.decode("utf-8", errors="replace").strip()
    max_chars = 2500
    if len(stdout) > max_chars:
        stdout = stdout[:max_chars] + "\n... [salida truncada]"
    if len(stderr) > 1000:
        stderr = stderr[:1000] + "\n... [error truncado]"

    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": stdout,
        "stderr": stderr,
    }


def _query_gpu_summary() -> str | None:
    if not shutil.which("nvidia-smi"):
        return None
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=3,
        ).strip()
        if not out:
            return None
        parts = [p.strip() for p in out.splitlines()[0].split(",")]
        if len(parts) >= 5:
            name, util, mem_used, mem_total, temp = parts[:5]
            return f"{name}: uso {util}%, VRAM {mem_used}/{mem_total} MiB, {temp}°C"
        return out
    except (OSError, subprocess.SubprocessError):
        return None


def build_system_tools(
    config: AppConfig,
    policy: SecurityPolicy,
    pending_store: PendingActionStore,
) -> list[Any]:
    """Crea la lista de funciones directas de Pipecat vinculadas a la sesión actual."""

    async def get_current_datetime(params: FunctionCallParams):
        """Obtiene la fecha, hora actual y día de la semana del equipo."""
        now = datetime.datetime.now().astimezone()
        dias = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
        await params.result_callback(
            {
                "fecha": now.strftime("%Y-%m-%d"),
                "hora": now.strftime("%H:%M:%S"),
                "dia_semana": dias[now.weekday()],
                "zona_horaria": str(now.tzinfo),
            }
        )

    async def get_system_status(params: FunctionCallParams):
        """Consulta el estado actual del equipo: CPU, RAM, disco, GPU y tiempo encendido."""
        cpu_pct = await asyncio.to_thread(psutil.cpu_percent, 0.3)
        mem = psutil.virtual_memory()
        disk = psutil.disk_usage("/")
        boot_ts = psutil.boot_time()
        uptime_secs = int(datetime.datetime.now().timestamp() - boot_ts)
        hours, rem = divmod(uptime_secs, 3600)
        minutes = rem // 60

        result: dict[str, Any] = {
            "cpu_percent": round(cpu_pct, 1),
            "cpu_cores": psutil.cpu_count(logical=True),
            "ram_used_gb": round((mem.total - mem.available) / (1024**3), 1),
            "ram_total_gb": round(mem.total / (1024**3), 1),
            "ram_percent": mem.percent,
            "disk_free_gb": round(disk.free / (1024**3), 1),
            "disk_total_gb": round(disk.total / (1024**3), 1),
            "disk_percent": disk.percent,
            "uptime": f"{hours}h {minutes}m",
        }
        gpu = await asyncio.to_thread(_query_gpu_summary)
        if gpu:
            result["gpu"] = gpu

        battery = psutil.sensors_battery()
        if battery is not None:
            result["battery_percent"] = round(battery.percent, 1)
            result["battery_plugged"] = battery.power_plugged

        policy.audit("get_system_status", "consulta de estado del equipo")
        await params.result_callback(result)

    async def list_directory(params: FunctionCallParams, path: str = "", show_hidden: bool = False):
        """Lista archivos y carpetas de un directorio del equipo.

        Args:
            path: Ruta del directorio (acepta ~ o rutas relativas al directorio por defecto). Si se omite, lista el directorio por defecto.
            show_hidden: Si es true incluye archivos ocultos que empiezan por punto.
        """
        target = _resolve_path(path, config.default_workdir)
        if not target.exists():
            await params.result_callback({"ok": False, "error": f"No existe la ruta: {target}"})
            return
        if not target.is_dir():
            await params.result_callback({"ok": False, "error": f"No es un directorio: {target}"})
            return

        entries = []
        try:
            for item in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
                if not show_hidden and item.name.startswith("."):
                    continue
                entries.append(
                    {
                        "name": item.name,
                        "type": "dir" if item.is_dir() else "file",
                    }
                )
        except PermissionError:
            await params.result_callback({"ok": False, "error": f"Sin permisos para leer: {target}"})
            return

        total = len(entries)
        truncated = total > 60
        policy.audit("list_directory", str(target))
        await params.result_callback(
            {
                "ok": True,
                "path": str(target),
                "total": total,
                "truncated": truncated,
                "entries": entries[:60],
            }
        )

    async def search_files(params: FunctionCallParams, pattern: str, directory: str = ""):
        """Busca archivos o carpetas por nombre dentro de un directorio.

        Args:
            pattern: Patrón de búsqueda (por ejemplo '*.pdf', '*factura*', 'bot.py').
            directory: Directorio raíz donde buscar. Si se omite, busca en el directorio por defecto.
        """
        base = _resolve_path(directory, config.default_workdir)
        if not base.exists() or not base.is_dir():
            await params.result_callback({"ok": False, "error": f"Directorio inválido: {base}"})
            return

        matches: list[str] = []
        glob_pattern = pattern if any(ch in pattern for ch in "*?[]") else f"*{pattern}*"

        def _walk():
            for root, dirs, files in os.walk(base):
                # Saltar directorios muy pesados o ocultos
                dirs[:] = [
                    d
                    for d in dirs
                    if not d.startswith(".") and d not in {"node_modules", ".venv", "__pycache__", "vendor"}
                ]
                root_path = Path(root)
                for name in files + dirs:
                    if Path(name).match(glob_pattern):
                        matches.append(str(root_path / name))
                        if len(matches) >= 30:
                            return

        await asyncio.to_thread(_walk)
        policy.audit("search_files", f"pattern={pattern} dir={base} hits={len(matches)}")
        await params.result_callback(
            {
                "ok": True,
                "directory": str(base),
                "pattern": pattern,
                "count": len(matches),
                "matches": matches,
            }
        )

    async def read_text_file(params: FunctionCallParams, path: str, max_lines: int = 80):
        """Lee el contenido de un archivo de texto del equipo.

        Args:
            path: Ruta del archivo a leer (acepta ~ o ruta relativa).
            max_lines: Número máximo de líneas a devolver (por defecto 80).
        """
        target = _resolve_path(path, config.default_workdir)
        if not target.exists() or not target.is_file():
            await params.result_callback({"ok": False, "error": f"Archivo no encontrado: {target}"})
            return

        try:
            text = target.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            await params.result_callback({"ok": False, "error": str(exc)})
            return

        lines = text.splitlines()
        limit = max(1, min(max_lines, 200))
        snippet = "\n".join(lines[:limit])
        if len(snippet) > 3500:
            snippet = snippet[:3500] + "\n... [contenido truncado]"

        policy.audit("read_text_file", str(target))
        await params.result_callback(
            {
                "ok": True,
                "path": str(target),
                "total_lines": len(lines),
                "truncated": len(lines) > limit,
                "content": snippet,
            }
        )

    async def write_text_file(params: FunctionCallParams, path: str, content: str):
        """Crea un archivo de texto nuevo o solicita confirmación por voz si ya existe y va a sobrescribirlo.

        Args:
            path: Ruta del archivo a crear o escribir.
            content: Texto a guardar en el archivo.
        """
        target = _resolve_path(path, config.default_workdir)
        if target.exists() and config.shell_confirm_destructive:
            pending = pending_store.create(
                kind="write_file",
                summary=f"Sobrescribir el archivo existente {target}",
                payload={"path": str(target), "content": content},
            )
            await params.result_callback(
                {
                    "status": "confirmation_required",
                    "action_id": pending.action_id,
                    "summary": pending.summary,
                    "instruction": "Pide confirmación explícita al usuario en voz alta antes de llamar a confirm_pending_action.",
                }
            )
            return

        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            policy.audit("write_text_file", str(target))
            await params.result_callback({"ok": True, "path": str(target), "bytes": len(content.encode("utf-8"))})
        except OSError as exc:
            await params.result_callback({"ok": False, "error": str(exc)})

    async def open_application_or_url(params: FunctionCallParams, target: str):
        """Abre una URL en el navegador, una carpeta/archivo, o lanza una aplicación de escritorio.

        Args:
            target: URL (por ejemplo 'https://github.com'), ruta de archivo/carpeta, o nombre de app ('firefox', 'chrome', 'vscode', 'terminal', 'archivos', 'calculadora', 'vlc', 'spotify').
        """
        cleaned = target.strip()
        if not cleaned:
            await params.result_callback({"ok": False, "error": "Debes indicar una aplicación, archivo o URL."})
            return

        lower = cleaned.lower()
        cmd: list[str] | None = None

        if lower.startswith(("http://", "https://")):
            cmd = ["xdg-open", cleaned]
        elif lower in _APP_ALIASES:
            for candidate in _APP_ALIASES[lower]:
                if shutil.which(candidate):
                    cmd = [candidate] if candidate != "xdg-open" else ["xdg-open", "https://"]
                    break
        else:
            maybe_path = _resolve_path(cleaned, config.default_workdir)
            if maybe_path.exists():
                cmd = ["xdg-open", str(maybe_path)]
            elif shutil.which(cleaned):
                cmd = [cleaned]

        if not cmd:
            await params.result_callback(
                {"ok": False, "error": f"No encontré la aplicación, archivo o URL '{cleaned}'."}
            )
            return

        try:
            await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )
            policy.audit("open_application_or_url", " ".join(cmd))
            await params.result_callback({"ok": True, "launched": " ".join(cmd)})
        except OSError as exc:
            await params.result_callback({"ok": False, "error": str(exc)})

    async def set_audio_volume(params: FunctionCallParams, action: str, level: int = 50):
        """Consulta o modifica el volumen del sistema (PipeWire/ALSA).

        Args:
            action: Acción a realizar: 'get' (consultar), 'set' (fijar porcentaje 0-100), 'up' (subir 10%), 'down' (bajar 10%), 'mute' (silenciar), 'unmute' (activar sonido).
            level: Porcentaje de volumen (0 a 100), usado solo cuando action es 'set'.
        """
        act = action.strip().lower()
        pct = max(0, min(100, int(level)))

        if shutil.which("wpctl"):
            if act == "get":
                res = await _exec_subprocess("wpctl get-volume @DEFAULT_AUDIO_SINK@", config.default_workdir, 5)
            elif act == "set":
                res = await _exec_subprocess(
                    f"wpctl set-volume @DEFAULT_AUDIO_SINK@ {pct / 100:.2f}", config.default_workdir, 5
                )
            elif act == "up":
                res = await _exec_subprocess("wpctl set-volume -l 1.0 @DEFAULT_AUDIO_SINK@ 10%+", config.default_workdir, 5)
            elif act == "down":
                res = await _exec_subprocess("wpctl set-volume @DEFAULT_AUDIO_SINK@ 10%-", config.default_workdir, 5)
            elif act == "mute":
                res = await _exec_subprocess("wpctl set-mute @DEFAULT_AUDIO_SINK@ 1", config.default_workdir, 5)
            elif act == "unmute":
                res = await _exec_subprocess("wpctl set-mute @DEFAULT_AUDIO_SINK@ 0", config.default_workdir, 5)
            else:
                await params.result_callback({"ok": False, "error": f"Acción de volumen desconocida: {action}"})
                return
            policy.audit("set_audio_volume", f"{act} {pct}")
            await params.result_callback(res)
            return

        await params.result_callback({"ok": False, "error": "No se encontró wpctl para controlar el volumen."})

    async def send_desktop_notification(params: FunctionCallParams, title: str, message: str):
        """Muestra una notificación emergente en el escritorio del usuario.

        Args:
            title: Título breve de la notificación.
            message: Texto del mensaje de la notificación.
        """
        if not shutil.which("notify-send"):
            await params.result_callback({"ok": False, "error": "notify-send no está instalado."})
            return

        proc = await asyncio.create_subprocess_exec("notify-send", title, message)
        await proc.wait()
        policy.audit("send_desktop_notification", f"{title}: {message}")
        await params.result_callback({"ok": proc.returncode == 0, "title": title})

    async def run_shell_command(params: FunctionCallParams, command: str, working_dir: str = ""):
        """Ejecuta un comando en la terminal del equipo bajo política de seguridad.

        Los comandos de solo lectura permitidos se ejecutan al momento.
        Los comandos que modifican el sistema o no están en la lista segura devuelven
        'confirmation_required' y requieren confirmación explícita por voz del usuario
        antes de llamar a confirm_pending_action.

        Args:
            command: Comando shell a ejecutar.
            working_dir: Directorio de trabajo opcional.
        """
        cwd = _resolve_path(working_dir, config.default_workdir)
        if not cwd.exists() or not cwd.is_dir():
            await params.result_callback({"ok": False, "error": f"Directorio de trabajo inválido: {cwd}"})
            return

        evaluation = policy.evaluate_command(command)
        logger.info(f"Evaluación shell [{evaluation.verdict}]: {command!r} ({evaluation.reason})")

        if evaluation.verdict == SafetyVerdict.DENY:
            policy.audit("shell_denied", f"{command} | {evaluation.reason}")
            await params.result_callback(
                {
                    "ok": False,
                    "status": "denied",
                    "reason": evaluation.reason,
                }
            )
            return

        if evaluation.verdict == SafetyVerdict.CONFIRM:
            pending = pending_store.create(
                kind="shell",
                summary=f"Ejecutar comando '{command}' en {cwd}",
                payload={"command": command, "cwd": str(cwd)},
            )
            policy.audit("shell_pending", f"{pending.action_id}: {command}")
            await params.result_callback(
                {
                    "status": "confirmation_required",
                    "action_id": pending.action_id,
                    "command": command,
                    "cwd": str(cwd),
                    "reason": evaluation.reason,
                    "instruction": (
                        "NO ejecutes confirm_pending_action todavía. Explica brevemente el comando al usuario "
                        "en voz alta y pregúntale si confirma ejecutarlo."
                    ),
                }
            )
            return

        policy.audit("shell_exec_safe", f"({cwd}) {command}")
        result = await _exec_subprocess(command, cwd)
        await params.result_callback(result)

    async def confirm_pending_action(params: FunctionCallParams, action_id: str = ""):
        """Ejecuta una acción pendiente ÚNICAMENTE después de que el usuario haya dado su confirmación explícita por voz.

        Args:
            action_id: Identificador de la acción pendiente devuelto previamente (ej. 'act-1'). Si se omite y solo hay una pendiente, ejecuta esa.
        """
        action = pending_store.pop(action_id.strip())
        if action is None:
            await params.result_callback(
                {
                    "ok": False,
                    "error": "No existe ninguna acción pendiente con ese ID o ya expiró.",
                    "pending": pending_store.list_pending(),
                }
            )
            return

        if action.kind == "shell":
            command = action.payload["command"]
            cwd = Path(action.payload["cwd"])
            policy.audit("shell_exec_confirmed", f"{action.action_id} ({cwd}) {command}")
            result = await _exec_subprocess(command, cwd)
            result["action_id"] = action.action_id
            result["confirmed_command"] = command
            await params.result_callback(result)
            return

        if action.kind == "write_file":
            target = Path(action.payload["path"])
            content = action.payload["content"]
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
                policy.audit("write_file_confirmed", f"{action.action_id} {target}")
                await params.result_callback(
                    {
                        "ok": True,
                        "action_id": action.action_id,
                        "path": str(target),
                        "bytes": len(content.encode("utf-8")),
                    }
                )
            except OSError as exc:
                await params.result_callback({"ok": False, "error": str(exc)})
            return

        await params.result_callback({"ok": False, "error": f"Tipo de acción no soportado: {action.kind}"})

    async def cancel_pending_action(params: FunctionCallParams, action_id: str = ""):
        """Cancela una acción pendiente cuando el usuario decide no ejecutarla.

        Args:
            action_id: Identificador de la acción pendiente (ej. 'act-1'). Si se omite y solo hay una pendiente, cancela esa.
        """
        action = pending_store.pop(action_id.strip())
        if action is None:
            await params.result_callback({"ok": False, "error": "No había ninguna acción pendiente para cancelar."})
            return
        policy.audit("action_cancelled", f"{action.action_id}: {action.summary}")
        await params.result_callback({"ok": True, "cancelled": action.action_id, "summary": action.summary})

    return [
        get_current_datetime,
        get_system_status,
        list_directory,
        search_files,
        read_text_file,
        write_text_file,
        open_application_or_url,
        set_audio_volume,
        send_desktop_notification,
        run_shell_command,
        confirm_pending_action,
        cancel_pending_action,
    ]
