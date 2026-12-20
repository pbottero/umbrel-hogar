"""Firmas HMAC de peticiones y respuestas, nonces de un solo uso y freno por IP."""

import hashlib
import hmac
import re
import threading
import time
from collections import OrderedDict

MARGEN_S = 300
_NONCE = re.compile(r"^[0-9a-f]{32}$")
_FIRMA = re.compile(r"^[0-9a-f]{64}$")


def sha256_hex(datos: bytes) -> str:
    return hashlib.sha256(datos).hexdigest()


def firmar_peticion(clave: str, metodo: str, ruta: str, fecha: str, nonce: str, cuerpo: bytes) -> str:
    mensaje = f"{metodo}\n{ruta}\n{fecha}\n{nonce}\n{sha256_hex(cuerpo)}"
    return hmac.new(clave.encode(), mensaje.encode(), hashlib.sha256).hexdigest()


def firmar_respuesta(clave: str, codigo: int, nonce: str, cuerpo: bytes) -> str:
    mensaje = f"{codigo}\n{nonce}\n{sha256_hex(cuerpo)}"
    return hmac.new(clave.encode(), mensaje.encode(), hashlib.sha256).hexdigest()


def derivar(clave: str, uso: str) -> str:
    """Clave distinta para otro uso (p. ej. el motor del modelo), sin revelar la principal."""
    return hmac.new(clave.encode(), f"hogar-memoria/{uso}/v1".encode(), hashlib.sha256).hexdigest()


def cabeceras_validas(fecha: str | None, nonce: str | None, firma: str | None, ahora: float | None = None) -> bool:
    """Comprobación barata antes de leer el cuerpo: formato y hora."""
    if not (fecha and nonce and firma) or not fecha.isascii() or not fecha.isdecimal() or len(fecha) > 12:
        return False
    if not _NONCE.match(nonce) or not _FIRMA.match(firma):
        return False
    return abs(int(fecha) - (time.time() if ahora is None else ahora)) <= MARGEN_S


def firma_correcta(clave: str, metodo: str, ruta: str, fecha: str, nonce: str, cuerpo: bytes, firma: str) -> bool:
    return hmac.compare_digest(firmar_peticion(clave, metodo, ruta, fecha, nonce, cuerpo), firma)


class Freno:
    """Cuenta fallos por IP en una ventana. Memoria acotada: olvida las IP más antiguas."""

    def __init__(self, fallos: int = 10, ventana_s: int = 300, maximo_ips: int = 4096):
        self.fallos, self.ventana, self.maximo = fallos, ventana_s, maximo_ips
        self._ips: OrderedDict[str, list] = OrderedDict()
        self._cerrojo = threading.Lock()

    def frenada(self, ip: str) -> bool:
        with self._cerrojo:
            e = self._ips.get(ip)
            if e is None or time.monotonic() - e[1] > self.ventana:
                return False
            return e[0] >= self.fallos

    def fallo(self, ip: str) -> None:
        ahora = time.monotonic()
        with self._cerrojo:
            e = self._ips.get(ip)
            if e is None or ahora - e[1] > self.ventana:
                e = [0, ahora]
            e[0] += 1
            self._ips[ip] = e
            self._ips.move_to_end(ip)
            while len(self._ips) > self.maximo:
                self._ips.popitem(last=False)
