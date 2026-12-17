"""Tests unitarios del agente de voz local (política de seguridad, herramientas, TLS y LLM)."""

from __future__ import annotations

import datetime
import time
from pathlib import Path

import pytest
from cryptography import x509

from config import AppConfig
from llm_service import LocalOpenAILLMService
from tls_utils import ensure_self_signed_cert
from tools import PendingActionStore, SecurityPolicy, build_system_tools
from tools.security import SafetyVerdict


class FakeParams:
    def __init__(self):
        self.result = None

    async def result_callback(self, res):
        self.result = res


# ---------------------------------------------------------------------------
# SecurityPolicy
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "cmd",
    [
        "ls -la",
        "pwd",
        "df -h",
        "free -h",
        "ps aux | grep python",
        "git status",
        "git log -n 5",
        "docker ps",
        "systemctl status ssh",
        "find . -name '*.py'",
    ],
)
def test_safe_commands_allowed(cmd: str):
    policy = SecurityPolicy(confirm_destructive=True)
    res = policy.evaluate_command(cmd)
    assert res.verdict == SafetyVerdict.ALLOW


@pytest.mark.parametrize(
    "cmd",
    [
        "rm archivo.txt",
        "mv a.txt b.txt",
        "touch nuevo.txt",
        "git commit -m 'test'",
        "echo hola > salida.txt",
        "ls && rm foo",
        "find . -name '*.tmp' -delete",
        "docker restart app",
    ],
)
def test_mutating_commands_require_confirmation(cmd: str):
    policy = SecurityPolicy(confirm_destructive=True)
    res = policy.evaluate_command(cmd)
    assert res.verdict == SafetyVerdict.CONFIRM


@pytest.mark.parametrize(
    "cmd",
    [
        "",
        "rm -rf /",
        "rm -fr ~",
        "mkfs.ext4 /dev/sda1",
        "dd if=/dev/zero of=/dev/sda",
        ":(){ :|:& };:",
        "chmod -R 777 /",
    ],
)
def test_catastrophic_commands_always_denied(cmd: str):
    policy_strict = SecurityPolicy(confirm_destructive=True)
    policy_open = SecurityPolicy(confirm_destructive=False)
    assert policy_strict.evaluate_command(cmd).verdict == SafetyVerdict.DENY
    assert policy_open.evaluate_command(cmd).verdict == SafetyVerdict.DENY


def test_extra_safe_commands():
    policy = SecurityPolicy(confirm_destructive=True, extra_safe_commands=("htop",))
    assert policy.evaluate_command("htop").verdict == SafetyVerdict.ALLOW


# ---------------------------------------------------------------------------
# PendingActionStore
# ---------------------------------------------------------------------------


def test_pending_action_store_pop_and_ttl():
    store = PendingActionStore(ttl_secs=1)
    action = store.create("shell", "test", {"command": "touch a"})
    assert action.action_id == "act-1"
    # Pop sin ID cuando solo hay una acción pendiente
    popped = store.pop("")
    assert popped is not None and popped.action_id == "act-1"

    store.create("shell", "expira", {"command": "touch b"})
    time.sleep(1.1)
    assert store.list_pending() == []


# ---------------------------------------------------------------------------
# System tools
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_datetime_and_system_status(tmp_path: Path):
    cfg = AppConfig(default_workdir=tmp_path)
    policy = SecurityPolicy(confirm_destructive=True, audit_log_path=tmp_path / "audit.log")
    store = PendingActionStore()
    tools = {fn.__name__: fn for fn in build_system_tools(cfg, policy, store)}

    p1 = FakeParams()
    await tools["get_current_datetime"](p1)
    assert "fecha" in p1.result and "hora" in p1.result

    p2 = FakeParams()
    await tools["get_system_status"](p2)
    assert "cpu_percent" in p2.result and "ram_total_gb" in p2.result


@pytest.mark.asyncio
async def test_file_tools_and_overwrite_confirmation(tmp_path: Path):
    cfg = AppConfig(default_workdir=tmp_path, shell_confirm_destructive=True)
    policy = SecurityPolicy(confirm_destructive=True, audit_log_path=tmp_path / "audit.log")
    store = PendingActionStore()
    tools = {fn.__name__: fn for fn in build_system_tools(cfg, policy, store)}

    # Crear archivo nuevo: directo
    p = FakeParams()
    await tools["write_text_file"](p, path="notas.txt", content="primera versión")
    assert p.result["ok"] is True
    assert (tmp_path / "notas.txt").read_text(encoding="utf-8") == "primera versión"

    # Leer y listar
    p_read = FakeParams()
    await tools["read_text_file"](p_read, path="notas.txt")
    assert p_read.result["ok"] is True and "primera versión" in p_read.result["content"]

    p_list = FakeParams()
    await tools["list_directory"](p_list)
    assert any(e["name"] == "notas.txt" for e in p_list.result["entries"])

    # Sobrescribir archivo existente: pide confirmación
    p_over = FakeParams()
    await tools["write_text_file"](p_over, path="notas.txt", content="segunda versión")
    assert p_over.result["status"] == "confirmation_required"
    assert (tmp_path / "notas.txt").read_text(encoding="utf-8") == "primera versión"

    # Confirmar sobrescritura
    p_conf = FakeParams()
    await tools["confirm_pending_action"](p_conf, action_id=p_over.result["action_id"])
    assert p_conf.result["ok"] is True
    assert (tmp_path / "notas.txt").read_text(encoding="utf-8") == "segunda versión"


@pytest.mark.asyncio
async def test_shell_confirmation_and_cancel_flow(tmp_path: Path):
    cfg = AppConfig(default_workdir=tmp_path, shell_confirm_destructive=True)
    policy = SecurityPolicy(confirm_destructive=True, audit_log_path=tmp_path / "audit.log")
    store = PendingActionStore()
    tools = {fn.__name__: fn for fn in build_system_tools(cfg, policy, store)}

    # Seguro -> inmediato
    p_safe = FakeParams()
    await tools["run_shell_command"](p_safe, command="pwd")
    assert p_safe.result["ok"] is True

    # Mutación -> pendiente -> cancelar
    target = tmp_path / "cancelado.txt"
    p_req = FakeParams()
    await tools["run_shell_command"](p_req, command=f"touch {target}")
    assert p_req.result["status"] == "confirmation_required"
    assert not target.exists()

    p_cancel = FakeParams()
    await tools["cancel_pending_action"](p_cancel, action_id=p_req.result["action_id"])
    assert p_cancel.result["ok"] is True
    assert not target.exists()


# ---------------------------------------------------------------------------
# TLS & LLM params
# ---------------------------------------------------------------------------


def test_self_signed_tls_generation_and_reuse(tmp_path: Path):
    cert_path, key_path, _ = ensure_self_signed_cert(tmp_path, extra_hosts=("mi-pc.local",))
    assert cert_path.exists() and key_path.exists()

    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    assert cert.not_valid_after_utc > datetime.datetime.now(datetime.UTC)
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    dns_names = san.get_values_for_type(x509.DNSName)
    assert "localhost" in dns_names
    assert "mi-pc.local" in dns_names

    # Segunda llamada reutiliza el mismo certificado sin regenerarlo
    mtime_before = cert_path.stat().st_mtime_ns
    ensure_self_signed_cert(tmp_path, extra_hosts=("mi-pc.local",))
    assert cert_path.stat().st_mtime_ns == mtime_before


def test_local_llm_service_disables_thinking_and_developer_role():
    llm = LocalOpenAILLMService(
        base_url="http://127.0.0.1:8080/v1",
        api_key="test",
        disable_thinking=True,
        settings=LocalOpenAILLMService.Settings(model="qwen4-35b-a3b-compact", max_tokens=256),
    )
    assert llm.supports_developer_role is False
    params = llm.build_chat_completion_params({"messages": [{"role": "user", "content": "hola"}]})
    assert "max_completion_tokens" not in params
    assert params["extra_body"]["chat_template_kwargs"]["enable_thinking"] is False
