"""Cliente de prueba que hace lo mismo que la app: HTTPS con el certificado fijado y cada petición firmada.

Sigue el flujo de fijado del contrato (v1.1):
  1. Sin certificado fijado, o si el servidor enseña otro: solo `GET /v1/estado`, aceptando de forma provisional
     el certificado de esa conexión.
  2. Comprueba la firma de la respuesta y que su campo `certificado` es el SHA-256 del certificado que vio en esa
     misma conexión. Si cuadra, lo fija. Si no, error y no manda nada más.
  3. Todo lo demás va solo por el certificado fijado; con otro, corta antes de enviar nada y vuelve al paso 1.

Uso (la clave se lee de un fichero, nunca de la línea de órdenes):
  python -m pruebas.cliente_prueba --host 192.168.1.20 --clave-fichero ~/.config/hogar/clave \
      --huella-fichero ~/.config/hogar/huella estado
"""

import argparse
import hashlib
import http.client
import json
import secrets
import ssl
import sys
import time
from pathlib import Path

from hogar_memoria import firma


class ErrorDeFijado(Exception):
    """El servidor no ha demostrado que el certificado es suyo: no se manda nada."""


class ClienteFijado:
    def __init__(self, host: str, puerto: int, clave: str, huella: str | None = None,
                 guardar_huella=None, plazo: float = 20):
        self.host, self.puerto, self.clave, self.huella, self.plazo = host, puerto, clave, huella, plazo
        self._guardar = guardar_huella

    # ---------------------------------------------------------------- conexión
    def _contexto(self) -> ssl.SSLContext:
        # Sin autoridades: lo que vale es la huella fijada (o la firma, mientras se fija).
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        return ctx

    def _abrir(self) -> tuple[http.client.HTTPSConnection, str]:
        con = http.client.HTTPSConnection(self.host, self.puerto, timeout=self.plazo, context=self._contexto())
        con.connect()
        der = con.sock.getpeercert(binary_form=True)
        return con, hashlib.sha256(der).hexdigest()

    def _enviar(self, con, metodo: str, ruta: str, cuerpo: bytes):
        fecha, nonce = str(int(time.time())), secrets.token_hex(16)
        con.request(metodo, ruta, body=cuerpo or None, headers={
            "X-Hogar-Fecha": fecha, "X-Hogar-Nonce": nonce, "Content-Type": "application/json",
            "X-Hogar-Firma": firma.firmar_peticion(self.clave, metodo, ruta, fecha, nonce, cuerpo)})
        r = con.getresponse()
        texto = r.read()
        firmada = r.getheader("X-Hogar-Firma")
        valida = firmada is not None and firma.firmar_respuesta(self.clave, r.status, nonce, texto) == firmada
        return r.status, texto, valida

    # ---------------------------------------------------------------- pasos 1 y 2
    def fijar(self) -> str:
        con, vista = self._abrir()
        try:
            codigo, texto, valida = self._enviar(con, "GET", "/v1/estado", b"")
        finally:
            con.close()
        if codigo != 200 or not valida:
            raise ErrorDeFijado("la respuesta no viene firmada con la clave")
        try:
            dicho = json.loads(texto).get("certificado")
        except (ValueError, AttributeError):
            dicho = None
        if dicho != vista:
            raise ErrorDeFijado("el certificado de la conexión no es el que dice el servidor")
        self.huella = vista
        if self._guardar:
            self._guardar(vista)
        return vista

    # ---------------------------------------------------------------- paso 3
    def pedir(self, metodo: str, ruta: str, datos=None):
        if self.huella is None:
            self.fijar()
        cuerpo = json.dumps(datos).encode() if datos is not None else b""
        con, vista = self._abrir()
        try:
            if vista != self.huella:
                # Otro certificado: se corta antes de mandar nada y se vuelve a fijar (paso 1).
                con.close()
                self.huella = None
                self.fijar()
                con, vista = self._abrir()
                if vista != self.huella:
                    raise ErrorDeFijado("el certificado ha vuelto a cambiar")
            codigo, texto, valida = self._enviar(con, metodo, ruta, cuerpo)
        finally:
            con.close()
        if codigo != 401 and codigo != 429 and not valida:
            raise ErrorDeFijado("respuesta sin firma válida")
        return codigo, (json.loads(texto) if texto else None)


def main(argumentos=None) -> int:
    a = argparse.ArgumentParser(description="Cliente de prueba de Memoria de Hogar (HTTPS con certificado fijado)")
    a.add_argument("--host", required=True)
    a.add_argument("--puerto", type=int, default=8471)
    a.add_argument("--clave-fichero", required=True, type=Path)
    a.add_argument("--huella-fichero", type=Path)
    a.add_argument("orden", choices=["estado", "resumen", "sugerencias"])
    o = a.parse_args(argumentos)
    clave = o.clave_fichero.expanduser().read_text().strip()
    fichero = o.huella_fichero.expanduser() if o.huella_fichero else None
    huella = fichero.read_text().strip() if fichero and fichero.exists() else None

    def guardar(h):
        if fichero:
            fichero.write_text(h + "\n")
            fichero.chmod(0o600)
    c = ClienteFijado(o.host, o.puerto, clave, huella, guardar)
    ruta = {"estado": "/v1/estado", "resumen": "/v1/resumen?dias=7", "sugerencias": "/v1/sugerencias"}[o.orden]
    try:
        codigo, datos = c.pedir("GET", ruta)
    except (ErrorDeFijado, OSError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    print(codigo, json.dumps(datos, ensure_ascii=False)[:2000])
    return 0 if codigo == 200 else 1


if __name__ == "__main__":
    sys.exit(main())
