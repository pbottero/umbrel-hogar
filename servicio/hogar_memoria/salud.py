"""Comprobación de salud para Docker: una petición firmada a /v1/estado, desde dentro del contenedor."""

import http.client
import os
import secrets
import sys
import time

from . import firma


def main() -> int:
    clave = os.environ.get("APP_PASSWORD", "")
    puerto = int(os.environ.get("HOGAR_PUERTO_API", "8471"))
    fecha, nonce = str(int(time.time())), secrets.token_hex(16)
    try:
        con = http.client.HTTPConnection("127.0.0.1", puerto, timeout=5)
        con.request("GET", "/v1/estado", headers={
            "X-Hogar-Fecha": fecha, "X-Hogar-Nonce": nonce,
            "X-Hogar-Firma": firma.firmar_peticion(clave, "GET", "/v1/estado", fecha, nonce, b"")})
        r = con.getresponse()
        cuerpo = r.read()
        ok = r.status == 200 and firma.firmar_respuesta(clave, 200, nonce, cuerpo) == r.getheader("X-Hogar-Firma")
    except OSError:
        ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
