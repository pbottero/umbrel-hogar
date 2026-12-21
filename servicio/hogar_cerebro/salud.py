"""Comprobación de salud para Docker: una petición firmada a /v1/estado por HTTPS, desde dentro del contenedor.

Comprueba también que el certificado que sirve la API es el guardado en `data/tls`.
"""

import hashlib
import http.client
import os
import secrets
import ssl
import sys
import time
from pathlib import Path

from . import claves, firma, tls


def main() -> int:
    puerto = int(os.environ.get("HOGAR_PUERTO_API", "8471"))
    datos = Path(os.environ.get("HOGAR_DATOS", "/data"))
    sal = claves.leer_sal(datos)
    if sal is None:
        return 1
    clave = claves.derivar(os.environ.get("APP_PASSWORD", ""), sal)
    fecha, nonce = str(int(time.time())), secrets.token_hex(16)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE  # se compara la huella, como hace la app
    try:
        esperada = tls.huella(datos / "tls")
        con = http.client.HTTPSConnection("127.0.0.1", puerto, timeout=5, context=ctx)
        con.connect()
        if hashlib.sha256(con.sock.getpeercert(binary_form=True)).hexdigest() != esperada:
            return 1
        con.request("GET", "/v1/estado", headers={
            "X-Hogar-Fecha": fecha, "X-Hogar-Nonce": nonce,
            "X-Hogar-Firma": firma.firmar_peticion(clave, "GET", "/v1/estado", fecha, nonce, b"")})
        r = con.getresponse()
        cuerpo = r.read()
        ok = r.status == 200 and firma.firmar_respuesta(clave, 200, nonce, cuerpo) == r.getheader("X-Hogar-Firma")
        con.close()
    except (OSError, ValueError):
        ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
