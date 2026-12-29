"""The robot's own HTTPS certificate (phones allow the microphone only over HTTPS).

A small certificate authority is made once, on the robot, and signs a certificate for the robot's current address.
A phone that installs the authority (``/ca.pem`` on the web page) then trusts the page. The authority may only vouch
for local names and private addresses, so its key is worth nothing outside the home. Uses the ``openssl`` program.
"""
from __future__ import annotations

import ipaddress
import os
import pathlib
import shutil
import ssl
import subprocess
import tempfile
import time
from typing import List, Tuple

CA_CERT = "loona_local_ca.pem"
CA_KEY = "loona_local_ca.key"
SERVER_CERT = "control_https.pem"
SERVER_KEY = "control_https.key"

_CA_DAYS = 3650
_SERVER_DAYS = 820  # iPhones refuse server certificates valid for more than 825 days
_RENEW_BEFORE_S = 30 * 86400
_CLOCK_IS_SET_AFTER = 1735689600  # 2025-01-01: before the first time sync the robot believes it is 1970

_CA_CONF = """[req]
distinguished_name=dn
x509_extensions=v3
prompt=no
[dn]
O=LoonaLocal
CN=Loona Local Root CA
[v3]
basicConstraints=critical,CA:TRUE,pathlen:0
keyUsage=critical,keyCertSign,cRLSign
subjectKeyIdentifier=hash
nameConstraints=critical,@names
[names]
permitted;DNS.1=loona.local
permitted;DNS.2=localhost
permitted;IP.1=127.0.0.0/255.0.0.0
permitted;IP.2=10.0.0.0/255.0.0.0
permitted;IP.3=172.16.0.0/255.240.0.0
permitted;IP.4=192.168.0.0/255.255.0.0
permitted;IP.5=169.254.0.0/255.255.0.0
"""

_SERVER_CONF = """[req]
distinguished_name=dn
prompt=no
[dn]
O=LoonaLocal
CN=loona.local
[v3]
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid
subjectAltName=DNS:loona.local,DNS:localhost,{ips}
"""


def clock_is_set() -> bool:
    return time.time() > _CLOCK_IS_SET_AFTER


def _openssl(*args: str) -> str:
    exe = shutil.which("openssl")
    if not exe:
        raise RuntimeError("openssl is not installed")
    env = {k: v for k, v in os.environ.items() if not k.startswith("LD_")}  # the stock app's libraries are not for it
    proc = subprocess.run([exe, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120, env=env)
    if proc.returncode != 0:
        raise RuntimeError(f"openssl {args[0]} failed: {proc.stderr.decode('utf-8', 'replace').strip()[-300:]}")
    return proc.stdout.decode("utf-8", "replace")


def _covers(cert: pathlib.Path, ca: pathlib.Path, ips: List[str]) -> bool:
    """The certificate is ours, names every address and does not run out soon."""
    try:
        _openssl("x509", "-in", str(cert), "-noout", "-checkend", str(_RENEW_BEFORE_S))
        _openssl("verify", "-CAfile", str(ca), str(cert))
        text = _openssl("x509", "-in", str(cert), "-noout", "-text")
    except RuntimeError:
        return False
    named = {part.strip()[len("IP Address:"):] for line in text.splitlines() for part in line.split(",")
             if part.strip().startswith("IP Address:")}
    return set(ips) <= named


def _is_pair(cert: pathlib.Path, key: pathlib.Path) -> bool:
    """A power cut between the two writes leaves a certificate with somebody else's key."""
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(str(cert), str(key))
        return True
    except (OSError, ValueError):  # ssl.SSLError is an OSError
        return False


def ensure_server_cert(certs_dir: pathlib.Path, lan_ip: str) -> Tuple[pathlib.Path, pathlib.Path, bool]:
    """Certificate and key for this address, made or renewed when needed. The last value: they are new."""
    certs_dir.mkdir(parents=True, exist_ok=True)
    ca, ca_key = certs_dir / CA_CERT, certs_dir / CA_KEY
    cert, key = certs_dir / SERVER_CERT, certs_dir / SERVER_KEY
    ips = ["127.0.0.1"]
    if ipaddress.ip_address(lan_ip).is_private and lan_ip not in ips:
        ips.append(lan_ip)
    if ca.exists() and cert.exists() and key.exists() and _is_pair(cert, key) and (
            not ca_key.exists() or _covers(cert, ca, ips)):
        return cert, key, False

    with tempfile.TemporaryDirectory(dir=str(certs_dir)) as td:  # same disk: the finished files are moved in place
        tmp = pathlib.Path(td)
        conf = tmp / "openssl.cnf"
        if not (ca.exists() and ca_key.exists()):
            conf.write_text(_CA_CONF, encoding="ascii")
            _openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-sha256", "-days", str(_CA_DAYS),
                     "-config", str(conf), "-keyout", str(tmp / CA_KEY), "-out", str(tmp / CA_CERT))
            os.chmod(tmp / CA_KEY, 0o600)
            os.replace(tmp / CA_KEY, ca_key)
            os.replace(tmp / CA_CERT, ca)
        conf.write_text(_SERVER_CONF.format(ips=",".join(f"IP:{ip}" for ip in ips)), encoding="ascii")
        _openssl("req", "-newkey", "rsa:2048", "-nodes", "-sha256", "-config", str(conf),
                 "-keyout", str(tmp / SERVER_KEY), "-out", str(tmp / "server.csr"))
        _openssl("x509", "-req", "-in", str(tmp / "server.csr"), "-CA", str(ca), "-CAkey", str(ca_key),
                 "-set_serial", f"0x{os.urandom(15).hex()}", "-sha256", "-days", str(_SERVER_DAYS),
                 "-extfile", str(conf), "-extensions", "v3", "-out", str(tmp / SERVER_CERT))
        os.chmod(tmp / SERVER_KEY, 0o600)
        os.replace(tmp / SERVER_KEY, key)
        os.replace(tmp / SERVER_CERT, cert)
    return cert, key, True
