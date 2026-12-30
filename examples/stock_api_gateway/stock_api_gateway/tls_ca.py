"""Private Root CA & SNI certificate manager for the Stock API Gateway PoC.

Dual-backend design with zero mandatory pip dependencies:
  - Uses ``cryptography`` when installed for fast in-memory X.509 generation.
  - Automatically falls back to the ``openssl`` CLI (present on Raspberry Pi,
    Linux, macOS, and the robot itself).
"""
from __future__ import annotations

import datetime
import ipaddress
import os
import pathlib
import shutil
import ssl
import subprocess
import tempfile
import threading
from typing import Dict, Iterable, List, Optional, Tuple

try:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    HAS_CRYPTOGRAPHY = True
except ImportError:
    HAS_CRYPTOGRAPHY = False


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _chmod_private(path: pathlib.Path) -> None:
    try:
        os.chmod(str(path), 0o600)
    except OSError:
        pass


def _san_entries(domains: Iterable[str], ips: Iterable[str]) -> Tuple[List[str], List[str]]:
    seen_d = set()
    clean_d: List[str] = []
    for d in domains:
        d = d.strip().lower().rstrip(".")
        if d and d not in seen_d:
            seen_d.add(d)
            clean_d.append(d)
    seen_ip = set()
    clean_ip: List[str] = []
    for ip_s in ips:
        ip_s = ip_s.strip()
        if not ip_s or ip_s in seen_ip:
            continue
        try:
            ipaddress.ip_address(ip_s)
        except ValueError:
            continue
        seen_ip.add(ip_s)
        clean_ip.append(ip_s)
    return clean_d, clean_ip


def _openssl_bin() -> str:
    return shutil.which("openssl") or "/usr/bin/openssl"


def _run_openssl(args: List[str]) -> None:
    cmd = [_openssl_bin()] + args
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        raise RuntimeError(
            "openssl failed (%s): %s" % (" ".join(cmd), proc.stderr.decode("utf-8", "replace"))
        )


def _ensure_ca_openssl(
    ca_cert_path: pathlib.Path,
    ca_key_path: pathlib.Path,
    common_name: str,
    validity_days: int,
) -> None:
    if ca_cert_path.exists() and ca_key_path.exists():
        return
    ca_cert_path.parent.mkdir(parents=True, exist_ok=True)
    ca_key_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        cnf = pathlib.Path(td) / "ca.cnf"
        cnf.write_text(
            "[req]\n"
            "distinguished_name=dn\n"
            "x509_extensions=v3_ca\n"
            "prompt=no\n"
            "[dn]\n"
            "O=LoonaLocalPoC\n"
            "CN=%s\n"
            "[v3_ca]\n"
            "basicConstraints=critical,CA:TRUE,pathlen:1\n"
            "keyUsage=critical,keyCertSign,cRLSign,digitalSignature\n"
            "subjectKeyIdentifier=hash\n"
            "authorityKeyIdentifier=keyid:always,issuer\n" % common_name,
            encoding="utf-8",
        )
        _run_openssl(["genrsa", "-out", str(ca_key_path), "2048"])
        _chmod_private(ca_key_path)
        _run_openssl(
            [
                "req",
                "-x509",
                "-new",
                "-nodes",
                "-key",
                str(ca_key_path),
                "-sha256",
                "-days",
                str(validity_days),
                "-out",
                str(ca_cert_path),
                "-config",
                str(cnf),
            ]
        )


def _sign_leaf_openssl(
    ca_cert_path: pathlib.Path,
    ca_key_path: pathlib.Path,
    common_name: str,
    domains: Iterable[str],
    ips: Iterable[str],
    cert_path: pathlib.Path,
    key_path: pathlib.Path,
    validity_days: int,
) -> Tuple[bytes, bytes]:
    cert_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.parent.mkdir(parents=True, exist_ok=True)
    clean_d, clean_ip = _san_entries(domains, ips)
    san_lines = ["DNS.%d=%s" % (i + 1, d) for i, d in enumerate(clean_d)] + [
        "IP.%d=%s" % (i + 1, ip) for i, ip in enumerate(clean_ip)
    ]
    with tempfile.TemporaryDirectory() as td:
        tdp = pathlib.Path(td)
        csr = tdp / "leaf.csr"
        req_cnf = tdp / "req.cnf"
        ext = tdp / "ext.cnf"
        serial = tdp / "ca.srl"
        req_cnf.write_text(
            "[req]\n"
            "distinguished_name=dn\n"
            "prompt=no\n"
            "[dn]\n"
            "O=LoonaLocalPoC\n"
            "CN=%s\n" % common_name,
            encoding="utf-8",
        )
        ext_txt = (
            "basicConstraints=critical,CA:FALSE\n"
            "keyUsage=critical,digitalSignature,keyEncipherment\n"
            "extendedKeyUsage=serverAuth\n"
            "subjectKeyIdentifier=hash\n"
            "authorityKeyIdentifier=keyid,issuer\n"
        )
        if san_lines:
            ext_txt += "subjectAltName=@alt_names\n[alt_names]\n" + "\n".join(san_lines) + "\n"
        ext.write_text(ext_txt, encoding="utf-8")

        _run_openssl(["genrsa", "-out", str(key_path), "2048"])
        _chmod_private(key_path)
        _run_openssl(
            [
                "req",
                "-new",
                "-key",
                str(key_path),
                "-config",
                str(req_cnf),
                "-out",
                str(csr),
            ]
        )
        _run_openssl(
            [
                "x509",
                "-req",
                "-in",
                str(csr),
                "-CA",
                str(ca_cert_path),
                "-CAkey",
                str(ca_key_path),
                "-CAcreateserial",
                "-CAserial",
                str(serial),
                "-out",
                str(cert_path),
                "-days",
                str(validity_days),
                "-sha256",
                "-extfile",
                str(ext),
            ]
        )
    return cert_path.read_bytes(), key_path.read_bytes()


def ensure_root_ca(
    ca_cert_path: pathlib.Path,
    ca_key_path: pathlib.Path,
    common_name: str = "Loona Local API Root CA",
    validity_days: int = 3650,
    force: bool = False,
):
    """Load an existing Private Root CA or generate one if missing."""
    if force:
        for p in (ca_cert_path, ca_key_path):
            if p.exists():
                p.unlink()

    if not HAS_CRYPTOGRAPHY:
        _ensure_ca_openssl(ca_cert_path, ca_key_path, common_name, validity_days)
        return None, None

    if ca_cert_path.exists() and ca_key_path.exists():
        cert = x509.load_pem_x509_certificate(ca_cert_path.read_bytes())
        key = serialization.load_pem_private_key(ca_key_path.read_bytes(), password=None)
        return cert, key

    ca_cert_path.parent.mkdir(parents=True, exist_ok=True)
    ca_key_path.parent.mkdir(parents=True, exist_ok=True)

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "LoonaLocalPoC"),
            x509.NameAttribute(NameOID.COMMON_NAME, common_name),
        ]
    )
    now = _utc_now()
    ski = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=365))
        .not_valid_after(now + datetime.timedelta(days=validity_days))
        .add_extension(x509.BasicConstraints(ca=True, path_length=1), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(ski, critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ski),
            critical=False,
        )
        .sign(private_key=key, algorithm=hashes.SHA256())
    )

    ca_key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    _chmod_private(ca_key_path)
    ca_cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert, key


def sign_server_cert(
    ca_cert,
    ca_key,
    domains: Iterable[str],
    ips: Iterable[str] = ("127.0.0.1",),
    cert_path: Optional[pathlib.Path] = None,
    key_path: Optional[pathlib.Path] = None,
    validity_days: int = 1825,
    ca_cert_path: Optional[pathlib.Path] = None,
    ca_key_path: Optional[pathlib.Path] = None,
) -> Tuple[bytes, bytes]:
    """Mint a leaf TLS server certificate signed by our Private Root CA."""
    clean_d, clean_ip = _san_entries(domains, ips)
    cn = clean_d[0] if clean_d else "euloona.keyirobot.cn"

    if not HAS_CRYPTOGRAPHY or ca_cert is None or ca_key is None:
        if not (ca_cert_path and ca_key_path and cert_path and key_path):
            raise RuntimeError("OpenSSL fallback requires ca_cert_path, ca_key_path, cert_path, key_path")
        return _sign_leaf_openssl(
            ca_cert_path, ca_key_path, cn, clean_d, clean_ip, cert_path, key_path, validity_days
        )

    san_items = [x509.DNSName(d) for d in clean_d] + [
        x509.IPAddress(ipaddress.ip_address(ip)) for ip in clean_ip
    ]
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "LoonaLocalPoC"),
            x509.NameAttribute(NameOID.COMMON_NAME, cn),
        ]
    )
    now = _utc_now()
    ski = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
    aki = x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key())
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=365))
        .not_valid_after(now + datetime.timedelta(days=validity_days))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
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
        .add_extension(x509.SubjectAlternativeName(san_items), critical=False)
        .add_extension(ski, critical=False)
        .add_extension(aki, critical=False)
        .sign(private_key=ca_key, algorithm=hashes.SHA256())
    )

    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    key_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    )
    if cert_path and key_path:
        cert_path.parent.mkdir(parents=True, exist_ok=True)
        key_path.parent.mkdir(parents=True, exist_ok=True)
        cert_path.write_bytes(cert_pem)
        key_path.write_bytes(key_pem)
        _chmod_private(key_path)
    return cert_pem, key_pem


class SNICertManager:
    """Thread-safe TLS context cache supporting static multi-SAN + dynamic SNI minting."""

    def __init__(
        self,
        ca_cert_path: pathlib.Path,
        ca_key_path: pathlib.Path,
        server_cert_path: pathlib.Path,
        server_key_path: pathlib.Path,
        domains: Iterable[str],
        extra_ips: Iterable[str] = ("127.0.0.1",),
        validity_days: int = 3650,
    ):
        self.ca_cert_path = ca_cert_path
        self.ca_key_path = ca_key_path
        self.server_cert_path = server_cert_path
        self.server_key_path = server_key_path
        self.known_domains = {d.lower().strip(".") for d in domains if d}
        self.extra_ips = list(extra_ips)
        self.validity_days = validity_days

        self.ca_cert, self.ca_key = ensure_root_ca(
            ca_cert_path, ca_key_path, validity_days=validity_days
        )
        if not (server_cert_path.exists() and server_key_path.exists()):
            sign_server_cert(
                self.ca_cert,
                self.ca_key,
                domains=sorted(self.known_domains) or ["euloona.keyirobot.cn"],
                ips=self.extra_ips,
                cert_path=server_cert_path,
                key_path=server_key_path,
                validity_days=min(validity_days, 1825),
                ca_cert_path=ca_cert_path,
                ca_key_path=ca_key_path,
            )

        self._lock = threading.Lock()
        self._ctx_cache: Dict[str, ssl.SSLContext] = {}
        self.default_ctx = self._build_ssl_ctx(server_cert_path, server_key_path)
        self.default_ctx.sni_callback = self._on_sni

    def _build_ssl_ctx(self, cert_path: pathlib.Path, key_path: pathlib.Path) -> ssl.SSLContext:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
        # Terminate locally without requiring KEYI's hardware FM1230 client cert
        ctx.verify_mode = ssl.CERT_NONE
        return ctx

    def _on_sni(
        self,
        ssl_sock: ssl.SSLSocket,
        server_name: Optional[str],
        _initial_ctx: ssl.SSLContext,
    ):
        if not server_name:
            return None
        host = server_name.lower().strip(".")
        if host in self.known_domains:
            return None
        with self._lock:
            cached = self._ctx_cache.get(host)
            if cached is None:
                safe = "".join(c if c.isalnum() or c in ".-_" else "_" for c in host)[:80]
                c_path = self.server_cert_path.parent / ("sni_%s.pem" % safe)
                k_path = self.server_cert_path.parent / ("sni_%s.key" % safe)
                if not (c_path.exists() and k_path.exists()):
                    sign_server_cert(
                        self.ca_cert,
                        self.ca_key,
                        domains=[host],
                        ips=self.extra_ips,
                        cert_path=c_path,
                        key_path=k_path,
                        validity_days=min(self.validity_days, 825),
                        ca_cert_path=self.ca_cert_path,
                        ca_key_path=self.ca_key_path,
                    )
                cached = self._build_ssl_ctx(c_path, k_path)
                self._ctx_cache[host] = cached
            ssl_sock.context = cached
        return None
