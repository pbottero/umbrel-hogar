"""Clave de la API: sale de la contraseña de Umbrel y de una sal al azar, y se puede cambiar desde la página.

clave = hex(HMAC-SHA256(APP_PASSWORD, "hogar-memoria|" + sal)), con la sal (32 bytes, en hexadecimal) en
`data/sal` con permisos 600. Cambiar la sal cambia la clave y la anterior deja de valer en el acto.
La clave del motor del modelo sale solo de la contraseña de Umbrel (`firma.derivar`), así que no cambia con esto.
"""

import hashlib
import hmac
import os
import re
import secrets
import threading
from pathlib import Path

_SAL = re.compile(r"^[0-9a-f]{64}$")


def derivar(maestra: str, sal: str) -> str:
    return hmac.new(maestra.encode(), f"hogar-memoria|{sal}".encode(), hashlib.sha256).hexdigest()


def leer_sal(carpeta: Path) -> str | None:
    try:
        sal = (carpeta / "sal").read_text().strip()
    except OSError:
        return None
    return sal if _SAL.match(sal) else None


def _escribir_sal(carpeta: Path, sal: str) -> None:
    temporal = carpeta / ".sal.tmp"
    temporal.unlink(missing_ok=True)
    fd = os.open(temporal, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(sal + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(temporal, carpeta / "sal")


class ClaveApi:
    def __init__(self, maestra: str, carpeta: Path):
        self._maestra, self._carpeta = maestra, carpeta
        self._cerrojo = threading.Lock()
        sal = leer_sal(carpeta)
        if sal is None:
            sal = secrets.token_hex(32)
            _escribir_sal(carpeta, sal)
        self._clave = derivar(maestra, sal)

    def actual(self) -> str:
        return self._clave

    def cambiar(self) -> str:
        with self._cerrojo:
            sal = secrets.token_hex(32)
            _escribir_sal(self._carpeta, sal)
            self._clave = derivar(self._maestra, sal)
            return self._clave
