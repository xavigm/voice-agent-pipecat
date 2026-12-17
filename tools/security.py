"""Política de seguridad y cola de confirmación por voz para acciones del sistema."""

from __future__ import annotations

import re
import shlex
import time
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from loguru import logger


class SafetyVerdict(StrEnum):
    ALLOW = "allow"
    CONFIRM = "confirm"
    DENY = "deny"


@dataclass(frozen=True)
class CommandEvaluation:
    verdict: SafetyVerdict
    reason: str


@dataclass
class PendingAction:
    action_id: str
    kind: str  # "shell" | "write_file" | "delete_path"
    summary: str
    payload: dict[str, Any]
    created_at: float = field(default_factory=time.monotonic)


# Patrones catastróficos siempre bloqueados
_DENY_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*\s+(/|\*|~|/home\s*$|/etc\b|/usr\b|/var\b)"), "Eliminación recursiva crítica bloqueada."),
    (re.compile(r"\brm\s+-[a-zA-Z]*f[a-zA-Z]*r[a-zA-Z]*\s+(/|\*|~|/home\s*$|/etc\b|/usr\b|/var\b)"), "Eliminación recursiva crítica bloqueada."),
    (re.compile(r"\bmkfs(\.[a-z0-9]+)?\b"), "Formateo de sistemas de archivos bloqueado."),
    (re.compile(r"\bdd\b.*\bof=/dev/"), "Escritura directa sobre dispositivos de bloque bloqueada."),
    (re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"), "Fork bomb bloqueada."),
    (re.compile(r"\bchmod\s+-R\s+777\s+/"), "Cambio masivo de permisos en la raíz bloqueado."),
    (re.compile(r">\s*/dev/(sd|nvme|hd|vd|loop)"), "Redirección directa a dispositivo de bloque bloqueada."),
)

# Comandos estrictamente de solo lectura / consulta
_BASE_SAFE_COMMANDS: frozenset[str] = frozenset(
    {
        "ls",
        "pwd",
        "whoami",
        "id",
        "hostname",
        "uname",
        "uptime",
        "date",
        "cal",
        "df",
        "du",
        "free",
        "ps",
        "pgrep",
        "lscpu",
        "lsblk",
        "lsusb",
        "lspci",
        "nvidia-smi",
        "sensors",
        "cat",
        "head",
        "tail",
        "wc",
        "file",
        "stat",
        "which",
        "whereis",
        "realpath",
        "readlink",
        "rg",
        "grep",
        "egrep",
        "fgrep",
        "fd",
        "tree",
        "ss",
        "ip",
        "echo",
        "printf",
        "sort",
        "uniq",
        "cut",
        "tr",
        "journalctl",
        "lsb_release",
    }
)

_SAFE_SUBCOMMANDS: dict[str, frozenset[str]] = {
    "git": frozenset({"status", "log", "diff", "show", "rev-parse", "remote"}),
    "docker": frozenset({"ps", "images", "logs", "inspect", "version", "info", "stats"}),
    "systemctl": frozenset({"status", "is-active", "is-enabled", "list-units", "list-timers"}),
}

_UNSAFE_SHELL_METACHARS = re.compile(r"(;|&&|\|\||`|\$\(|>>?|<|\n)")


class SecurityPolicy:
    """Evalúa comandos shell antes de ejecutarlos en el equipo."""

    def __init__(
        self,
        *,
        confirm_destructive: bool = True,
        extra_safe_commands: tuple[str, ...] = (),
        audit_log_path: Path | None = None,
    ):
        self.confirm_destructive = confirm_destructive
        self.safe_commands = _BASE_SAFE_COMMANDS | frozenset(extra_safe_commands)
        self.audit_log_path = audit_log_path
        if self.audit_log_path:
            self.audit_log_path.parent.mkdir(parents=True, exist_ok=True)

    def evaluate_command(self, command: str) -> CommandEvaluation:
        cleaned = command.strip()
        if not cleaned:
            return CommandEvaluation(SafetyVerdict.DENY, "El comando está vacío.")

        for pattern, reason in _DENY_PATTERNS:
            if pattern.search(cleaned):
                return CommandEvaluation(SafetyVerdict.DENY, reason)

        if _UNSAFE_SHELL_METACHARS.search(cleaned):
            verdict = SafetyVerdict.CONFIRM if self.confirm_destructive else SafetyVerdict.ALLOW
            return CommandEvaluation(
                verdict,
                "El comando encadena instrucciones o usa redirecciones/subshells.",
            )

        # Permitir pipelines simples únicamente si TODOS los segmentos son de solo lectura
        segments = [seg.strip() for seg in cleaned.split("|")]
        for seg in segments:
            if not seg:
                return CommandEvaluation(
                    SafetyVerdict.CONFIRM if self.confirm_destructive else SafetyVerdict.ALLOW,
                    "Sintaxis de pipeline no trivial.",
                )
            try:
                tokens = shlex.split(seg)
            except ValueError:
                return CommandEvaluation(
                    SafetyVerdict.CONFIRM if self.confirm_destructive else SafetyVerdict.ALLOW,
                    "No se pudieron analizar las comillas del comando con seguridad.",
                )

            if not tokens:
                continue

            exe = Path(tokens[0]).name
            if exe in self.safe_commands:
                continue

            if exe in _SAFE_SUBCOMMANDS:
                sub = tokens[1] if len(tokens) > 1 else ""
                if sub in _SAFE_SUBCOMMANDS[exe]:
                    continue
                verdict = SafetyVerdict.CONFIRM if self.confirm_destructive else SafetyVerdict.ALLOW
                return CommandEvaluation(
                    verdict,
                    f"El subcomando '{exe} {sub}' puede modificar estado y requiere confirmación.",
                )

            if exe == "find":
                # Permitir find solo sin -delete / -exec / -execdir
                dangerous_find = {"-delete", "-exec", "-execdir", "-ok", "-okdir"}
                if not any(tok in dangerous_find for tok in tokens[1:]):
                    continue

            verdict = SafetyVerdict.CONFIRM if self.confirm_destructive else SafetyVerdict.ALLOW
            return CommandEvaluation(
                verdict,
                f"El comando '{exe}' no está en la lista de solo lectura y requiere confirmación.",
            )

        return CommandEvaluation(SafetyVerdict.ALLOW, "Comando de solo lectura permitido.")

    def audit(self, event: str, detail: str) -> None:
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{timestamp}] {event}: {detail}"
        logger.info(f"[AUDIT] {event}: {detail}")
        if self.audit_log_path:
            try:
                with self.audit_log_path.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            except OSError as exc:
                logger.warning(f"No se pudo escribir el log de auditoría: {exc}")


class PendingActionStore:
    """Almacena temporalmente acciones que esperan confirmación explícita por voz."""

    def __init__(self, ttl_secs: int = 120):
        self._ttl_secs = ttl_secs
        self._counter = 0
        self._actions: dict[str, PendingAction] = {}

    def _purge_expired(self) -> None:
        now = time.monotonic()
        expired = [
            aid
            for aid, action in self._actions.items()
            if now - action.created_at > self._ttl_secs
        ]
        for aid in expired:
            self._actions.pop(aid, None)

    def create(self, kind: str, summary: str, payload: dict[str, Any]) -> PendingAction:
        self._purge_expired()
        self._counter += 1
        action_id = f"act-{self._counter}"
        action = PendingAction(action_id=action_id, kind=kind, summary=summary, payload=payload)
        self._actions[action_id] = action
        return action

    def pop(self, action_id: str) -> PendingAction | None:
        self._purge_expired()
        if not action_id and len(self._actions) == 1:
            only_id = next(iter(self._actions))
            return self._actions.pop(only_id)
        return self._actions.pop(action_id, None)

    def list_pending(self) -> list[dict[str, str]]:
        self._purge_expired()
        return [
            {"action_id": a.action_id, "kind": a.kind, "summary": a.summary}
            for a in self._actions.values()
        ]
