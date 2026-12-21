"""Utilidades de las pruebas: ajustes temporales, un cliente que firma y datos inventados."""

import http.client
import json
import secrets
import time
import uuid
from pathlib import Path

from hogar_cerebro import config, firma, tiempo

CLAVE = "0123456789abcdef" * 4
ZONA = "Europe/Madrid"


def ajustes(carpeta: Path, **cambios) -> config.Ajustes:
    base = dict(clave=CLAVE, datos=carpeta, puerto_api=0, puerto_panel=0, zona=ZONA, modelo=False,
                modelo_servidor="127.0.0.1:9", panel_permitidos="127.0.0.1")
    base.update(cambios)
    return config.Ajustes(**base)


class Cliente:
    """Como la app: firma cada petición y comprueba la firma de la respuesta."""

    def __init__(self, puerto: int, clave: str = CLAVE, host: str = "127.0.0.1"):
        self.puerto, self.clave, self.host = puerto, clave, host

    def pedir(self, metodo: str, ruta: str, datos=None, cuerpo: bytes | None = None, fecha: int | None = None,
              nonce: str | None = None, cabeceras: dict | None = None):
        if cuerpo is None:
            cuerpo = json.dumps(datos).encode() if datos is not None else b""
        fecha_t = str(int(time.time()) if fecha is None else fecha)
        nonce = nonce or secrets.token_hex(16)
        h = {"X-Hogar-Fecha": fecha_t, "X-Hogar-Nonce": nonce,
             "X-Hogar-Firma": firma.firmar_peticion(self.clave, metodo, ruta, fecha_t, nonce, cuerpo),
             "Content-Type": "application/json", **(cabeceras or {})}
        con = http.client.HTTPConnection(self.host, self.puerto, timeout=20)
        try:
            con.request(metodo, ruta, body=cuerpo or None, headers=h)
            r = con.getresponse()
            texto = r.read()
            firma_r = r.getheader("X-Hogar-Firma")
        finally:
            con.close()
        valida = firma_r is not None and firma.firmar_respuesta(self.clave, r.status, nonce, texto) == firma_r
        return r.status, (json.loads(texto) if texto else None), valida


def registro_casa(clave: str, valor: str, hora: int, origen: str = "mano", entidad: str | None = None,
                  tipo: str = "light", **extra) -> dict:
    return {"id": str(uuid.uuid4()), "v": 1, "hora": hora, "zona": ZONA, "grupo": "casa", "accion": "cambiar",
            "sujeto": {"clave": clave, "nombre": extra.pop("nombre", clave), "entidad": entidad, "tipo": tipo},
            "valor": valor, "origen": origen, **extra}


def meter(memoria, eventos: list[dict]) -> dict:
    """Guarda registros como si llegaran de la app (en lotes de 500)."""
    resultado = {"recibidos": [], "rechazados": []}
    for i in range(0, len(eventos), 500):
        r = memoria.registros({"registros": eventos[i:i + 500]})
        resultado["recibidos"] += r["recibidos"]
        resultado["rechazados"] += r["rechazados"]
    return resultado


def catalogo(memoria, cosas: list[tuple], personas: list[str] = (), automatizaciones: list = (), rutinas: list = ()):
    """cosas: (clave, nombre, tipo[, entidad])."""
    cat = {"aparato": {"id": "aparato-de-prueba-1", "nombre": "iPad de prueba", "tipo": "ipad"},
           "cosas": [{"clave": c[0], "nombre": c[1], "tipo": c[2], "habitacion": "Salón",
                      "entidad": c[3] if len(c) > 3 else None, "puede": []} for c in cosas],
           "personas": [{"clave": p, "nombre": p.split(".")[-1].capitalize()} for p in personas],
           "automatizaciones": [{"nombre": a[0], "resumen": a[1]} for a in automatizaciones],
           "rutinas": [{"clave": r[0], "nombre": r[1]} for r in rutinas], "escenas": []}
    from hogar_cerebro import validacion
    memoria.catalogo(validacion.catalogo(cat))


def ms(dia, hora: int, minuto: int = 0, segundo: int = 0) -> int:
    """Hora local de Madrid → ms."""
    z = tiempo.zona(ZONA)
    return tiempo.ms_de(dia, hora * 60 + minuto, z) + segundo * 1000

