"""Generación automática de certificado TLS autofirmado para acceso WebRTC por LAN (HTTPS)."""

from __future__ import annotations

import datetime
import ipaddress
import socket
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from loguru import logger


def detect_lan_ip() -> str | None:
    """Detecta la IP privada principal del equipo en la red local."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    return None


def _build_san_entries(lan_ip: str | None, extra_hosts: tuple[str, ...]) -> tuple[list[str], list[str]]:
    dns_names: set[str] = {"localhost"}
    ip_addrs: set[str] = {"127.0.0.1", "::1"}

    hostname = socket.gethostname()
    if hostname:
        dns_names.add(hostname)
        if not hostname.endswith(".local"):
            dns_names.add(f"{hostname}.local")

    if lan_ip:
        ip_addrs.add(lan_ip)

    for entry in extra_hosts:
        val = entry.strip()
        if not val:
            continue
        try:
            ipaddress.ip_address(val)
            ip_addrs.add(val)
        except ValueError:
            dns_names.add(val)

    return sorted(dns_names), sorted(ip_addrs)


def _cert_covers_hosts(cert_path: Path, expected_dns: list[str], expected_ips: list[str]) -> bool:
    if not cert_path.exists():
        return False
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        now = datetime.datetime.now(datetime.UTC)
        if cert.not_valid_after_utc <= now + datetime.timedelta(days=7):
            return False
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        existing_dns = set(san.get_values_for_type(x509.DNSName))
        existing_ips = {str(ip) for ip in san.get_values_for_type(x509.IPAddress)}
        return set(expected_dns).issubset(existing_dns) and set(expected_ips).issubset(existing_ips)
    except (OSError, ValueError, x509.ExtensionNotFound):
        return False


def ensure_self_signed_cert(
    cert_dir: Path,
    extra_hosts: tuple[str, ...] = (),
) -> tuple[Path, Path, str | None]:
    """Devuelve (cert_path, key_path, lan_ip), generando/actualizando el certificado si hace falta."""
    cert_dir.mkdir(parents=True, exist_ok=True)
    cert_path = cert_dir / "server.crt"
    key_path = cert_dir / "server.key"

    lan_ip = detect_lan_ip()
    dns_names, ip_addrs = _build_san_entries(lan_ip, extra_hosts)

    if cert_path.exists() and key_path.exists() and _cert_covers_hosts(cert_path, dns_names, ip_addrs):
        return cert_path, key_path, lan_ip

    logger.info(
        f"Generando certificado TLS autofirmado en {cert_dir} para DNS={dns_names} IPs={ip_addrs}..."
    )

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    cn = lan_ip or "localhost"
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])

    san_items: list[x509.GeneralName] = [x509.DNSName(d) for d in dns_names]
    san_items.extend(x509.IPAddress(ipaddress.ip_address(ip)) for ip in ip_addrs)

    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=365))
        .add_extension(x509.SubjectAlternativeName(san_items), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_encipherment=True,
                content_commitment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )

    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    key_path.chmod(0o600)
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))

    logger.info(f"Certificado TLS generado correctamente: {cert_path}")
    return cert_path, key_path, lan_ip
