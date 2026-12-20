"""Certificado propio para la API por HTTPS, hecho solo con la biblioteca estándar.

Python no trae nada para crear certificados, y la imagen no lleva el programa `openssl`. Por eso aquí se crea, una
sola vez y al primer arranque, un certificado autofirmado EC P-256 de 10 años:

- La clave privada es un número al azar de `secrets`. La pública se calcula aquí (multiplicación en la curva).
- El certificado se codifica en DER a mano y se firma con ECDSA-SHA256 (también aquí), y la firma se comprueba
  antes de guardarlo.
- Después lo carga OpenSSL (`ssl.load_cert_chain`), que se niega si la clave pública no corresponde a la privada.
  El saludo TLS, el cifrado y todo lo que viaja lo hace OpenSSL, no este código.

La app no se fía de autoridades: fija la huella SHA-256 del certificado, comprobada con la firma HMAC de
`/v1/estado` (ver el contrato). Por eso la firma propia del certificado no protege nada por sí sola.
Las cuentas de la curva no son de tiempo constante; da igual porque se hacen una vez, sin nadie que mida.
"""

import base64
import hashlib
import os
import secrets
import ssl
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Curva P-256 (secp256r1), FIPS 186-4.
_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
_A = _P - 3
_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
_G = (0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296,
      0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5)

DIAS = 3650
NOMBRE = "Memoria de Hogar"
CERTIFICADO, CLAVE = "certificado.pem", "clave.pem"


# ---------------------------------------------------------------- curva
def _suma(p, q):
    if p is None:
        return q
    if q is None:
        return p
    (x1, y1), (x2, y2) = p, q
    if x1 == x2:
        if (y1 + y2) % _P == 0:
            return None
        pendiente = (3 * x1 * x1 + _A) * pow(2 * y1, -1, _P) % _P
    else:
        pendiente = (y2 - y1) * pow(x2 - x1, -1, _P) % _P
    x3 = (pendiente * pendiente - x1 - x2) % _P
    return x3, (pendiente * (x1 - x3) - y1) % _P


def _por(k: int, p):
    r = None
    for bit in bin(k)[2:]:
        r = _suma(r, r)
        if bit == "1":
            r = _suma(r, p)
    return r


def _en_la_curva(p) -> bool:
    x, y = p
    return (y * y - (x * x * x + _A * x + _B)) % _P == 0


def _firmar(d: int, mensaje: bytes) -> tuple[int, int]:
    e = int.from_bytes(hashlib.sha256(mensaje).digest(), "big")
    while True:
        k = secrets.randbelow(_N - 1) + 1
        r = _por(k, _G)[0] % _N
        s = pow(k, -1, _N) * (e + r * d) % _N
        if r and s:
            return r, s


def _firma_valida(q, mensaje: bytes, r: int, s: int) -> bool:
    if not (0 < r < _N and 0 < s < _N):
        return False
    e = int.from_bytes(hashlib.sha256(mensaje).digest(), "big")
    w = pow(s, -1, _N)
    x = _suma(_por(e * w % _N, _G), _por(r * w % _N, q))
    return x is not None and x[0] % _N == r


# ---------------------------------------------------------------- DER
def _tlv(etiqueta: int, contenido: bytes) -> bytes:
    n = len(contenido)
    if n < 0x80:
        largo = bytes([n])
    else:
        b = n.to_bytes((n.bit_length() + 7) // 8, "big")
        largo = bytes([0x80 | len(b)]) + b
    return bytes([etiqueta]) + largo + contenido


def _secuencia(*partes: bytes) -> bytes:
    return _tlv(0x30, b"".join(partes))


def _entero(v: int) -> bytes:
    return _tlv(0x02, v.to_bytes(max(1, (v.bit_length() + 8) // 8), "big"))


def _oid(texto: str) -> bytes:
    numeros = [int(x) for x in texto.split(".")]
    cuerpo = bytearray([40 * numeros[0] + numeros[1]])
    for n in numeros[2:]:
        trozos = [n & 0x7F]
        n >>= 7
        while n:
            trozos.append(0x80 | (n & 0x7F))
            n >>= 7
        cuerpo += bytes(reversed(trozos))
    return _tlv(0x06, bytes(cuerpo))


def _bits(b: bytes, sin_usar: int = 0) -> bytes:
    return _tlv(0x03, bytes([sin_usar]) + b)


def _hora(t: datetime) -> bytes:
    if t.year < 2050:
        return _tlv(0x17, t.strftime("%y%m%d%H%M%SZ").encode())
    return _tlv(0x18, t.strftime("%Y%m%d%H%M%SZ").encode())


def _explicita(n: int, contenido: bytes) -> bytes:
    return _tlv(0xA0 + n, contenido)


_ECDSA_SHA256 = _secuencia(_oid("1.2.840.10045.4.3.2"))
_P256 = _oid("1.2.840.10045.3.1.7")


def _extension(oid: str, valor: bytes, critica: bool = False) -> bytes:
    return _secuencia(_oid(oid), *([_tlv(0x01, b"\xff")] if critica else []), _tlv(0x04, valor))


def crear(ahora: datetime | None = None) -> tuple[bytes, bytes]:
    """Devuelve (certificado DER, clave privada DER SEC1)."""
    ahora = (ahora or datetime.now(timezone.utc)).replace(microsecond=0)
    d = secrets.randbelow(_N - 1) + 1
    q = _por(d, _G)
    if q is None or not _en_la_curva(q):
        raise RuntimeError("clave pública fuera de la curva")
    publica = b"\x04" + q[0].to_bytes(32, "big") + q[1].to_bytes(32, "big")
    nombre = _secuencia(_tlv(0x31, _secuencia(_oid("2.5.4.3"), _tlv(0x0C, NOMBRE.encode()))))
    serie = int.from_bytes(secrets.token_bytes(16), "big") >> 1 | 1
    extensiones = _secuencia(
        _extension("2.5.29.19", _secuencia(), critica=True),                       # no es autoridad
        _extension("2.5.29.15", _bits(b"\x80", 7), critica=True),                  # solo firma digital
        _extension("2.5.29.37", _secuencia(_oid("1.3.6.1.5.5.7.3.1"))),             # servidor TLS
    )
    tbs = _secuencia(
        _explicita(0, _entero(2)), _entero(serie), _ECDSA_SHA256, nombre,
        _secuencia(_hora(ahora - timedelta(days=1)), _hora(ahora + timedelta(days=DIAS))), nombre,
        _secuencia(_secuencia(_oid("1.2.840.10045.2.1"), _P256), _bits(publica)),
        _explicita(3, extensiones),
    )
    r, s = _firmar(d, tbs)
    if not _firma_valida(q, tbs, r, s):
        raise RuntimeError("la firma del certificado no cuadra")
    certificado = _secuencia(tbs, _ECDSA_SHA256, _bits(_secuencia(_entero(r), _entero(s))))
    clave = _secuencia(_entero(1), _tlv(0x04, d.to_bytes(32, "big")), _explicita(0, _P256),
                       _explicita(1, _bits(publica)))
    return certificado, clave


# ---------------------------------------------------------------- ficheros y contexto
def _pem(etiqueta: str, der: bytes) -> str:
    b = base64.b64encode(der).decode()
    lineas = "\n".join(b[i:i + 64] for i in range(0, len(b), 64))
    return f"-----BEGIN {etiqueta}-----\n{lineas}\n-----END {etiqueta}-----\n"


def _escribir_600(ruta: Path, texto: str) -> None:
    temporal = ruta.with_name(f".{ruta.name}.tmp")
    temporal.unlink(missing_ok=True)
    fd = os.open(temporal, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(texto)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temporal, ruta)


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
    certificado, clave = crear()
    _escribir_600(carpeta / CLAVE, _pem("EC PRIVATE KEY", clave))
    _escribir_600(carpeta / CERTIFICADO, _pem("CERTIFICATE", certificado))
    return _contexto(carpeta)
