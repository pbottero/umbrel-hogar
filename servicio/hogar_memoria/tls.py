"""Certificado propio para la API por HTTPS.

Se crea una sola vez, al primer arranque: autofirmado, EC P-256, 10 años. Lo hace el programa `openssl` que ya trae
la imagen base (paquete `openssl` de Debian), sin criptografía escrita aquí. Después lo carga OpenSSL
(`ssl.load_cert_chain`), que se niega si la clave no corresponde al certificado.

La app no se fía de autoridades: fija la huella SHA-256 del certificado, comprobada con la firma HMAC de
`/v1/estado` (ver el contrato).
"""

import hashlib
import os
import shutil
import ssl
import subprocess
import tempfile
from pathlib import Path

DIAS = 3650
NOMBRE = "Memoria de Hogar"
CERTIFICADO, CLAVE = "certificado.pem", "clave.pem"


def _crear(carpeta: Path) -> None:
    """Crea clave y certificado en una carpeta 700 de paso y los pone en su sitio, con permisos 600."""
    programa = shutil.which("openssl")
    if not programa:
        raise RuntimeError("falta el programa openssl para crear el certificado")
    with tempfile.TemporaryDirectory(dir=carpeta, prefix=".nuevo-") as paso:   # mkdtemp ya la crea 700
        clave, certificado = Path(paso) / CLAVE, Path(paso) / CERTIFICADO
        subprocess.run(
            [programa, "req", "-x509", "-new", "-newkey", "EC", "-pkeyopt", "ec_paramgen_curve:P-256",
             "-noenc", "-sha256", "-days", str(DIAS), "-subj", f"/CN={NOMBRE}",
             "-addext", "basicConstraints=critical,CA:FALSE",
             "-addext", "keyUsage=critical,digitalSignature",
             "-addext", "extendedKeyUsage=serverAuth",
             "-keyout", str(clave), "-out", str(certificado)],
            check=True, capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
        for f in (clave, certificado):
            os.chmod(f, 0o600)
        os.replace(clave, carpeta / CLAVE)          # primero la clave: un certificado sin su clave no se usa
        os.replace(certificado, carpeta / CERTIFICADO)


# ---------------------------------------------------------------- ficheros y contexto
def _contexto(carpeta: Path) -> tuple[ssl.SSLContext, str]:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.set_ciphers("ECDHE+AESGCM:ECDHE+CHACHA20")  # TLS 1.2 solo con secreto hacia delante
    ctx.options |= ssl.OP_NO_COMPRESSION | ssl.OP_NO_TICKET | getattr(ssl, "OP_NO_RENEGOTIATION", 0)
    ctx.load_cert_chain(carpeta / CERTIFICADO, carpeta / CLAVE)  # falla si no casan
    der = ssl.PEM_cert_to_DER_cert((carpeta / CERTIFICADO).read_text())
    return ctx, hashlib.sha256(der).hexdigest()


def huella(carpeta: Path) -> str:
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert((carpeta / CERTIFICADO).read_text())).hexdigest()


def preparar(carpeta: Path) -> tuple[ssl.SSLContext, str]:
    """Contexto TLS del servidor y huella (SHA-256 del DER) del certificado. Lo crea la primera vez."""
    carpeta.mkdir(mode=0o700, exist_ok=True)
    os.chmod(carpeta, 0o700)
    if (carpeta / CERTIFICADO).exists() and (carpeta / CLAVE).exists():
        try:
            return _contexto(carpeta)
        except (OSError, ValueError, ssl.SSLError):
            print("tls: el certificado guardado no vale; se crea otro", flush=True)
    _crear(carpeta)
    return _contexto(carpeta)
