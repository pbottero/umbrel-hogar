"""Qué se puede proponer y con cuánta exigencia. Se comprueba al detectar y otra vez antes de enseñar nada."""

import re
import unicodedata

ORDENES = {"encender", "apagar", "cerrar", "poner"}
# Nunca se propone actuar sobre esto: cerraduras, alarma, presencia, sensores, válvulas.
SIN_ACCIONES = {"lock", "alarm_control_panel", "person", "binary_sensor", "sensor", "scene", "valve",
                "device_tracker", "camera"}
# Persianas, clima y agua caliente piden más pruebas.
EXIGENTES = {"cover", "climate", "water_heater", "humidifier"}
_PELIGROSO = re.compile(r"garaj|puerta|porton|cancela|verja|valla|cerradura|alarma|candado|gate|garage|door|lock")
BASE = 0.55
EXTRA_EXIGENTES = 0.15


def plano(t: str | None) -> str:
    t = unicodedata.normalize("NFD", (t or "").lower())
    return "".join(ch for ch in t if unicodedata.category(ch) != "Mn")


def accion(tipo: str | None, clase: str | None, nombre: str | None, valor: str, puede: list | None) -> str | None:
    """La orden que lleva una cosa a `valor`, si se puede proponer. Abrir, desbloquear o quitar la alarma, jamás."""
    tipo = tipo or ""
    if tipo in SIN_ACCIONES or valor in ("open", "unlocked") or tipo == "":
        return None
    if tipo == "cover":
        if valor != "closed" or (clase or "") in ("garage", "door", "gate") or _PELIGROSO.search(plano(nombre)):
            return None
        orden = "cerrar"
    elif valor == "on":
        orden = "encender"
        if tipo == "media_player":
            return None
    elif valor == "off":
        orden = "apagar"
    else:
        return None
    if puede and orden not in puede:
        return None
    return orden


def accion_segura(orden: str, tipo: str | None, clase: str | None, nombre: str | None) -> bool:
    """Última comprobación antes de publicar una sugerencia con acciones."""
    if orden not in ORDENES or (tipo or "") in SIN_ACCIONES:
        return False
    if orden == "poner" and tipo == "cover":
        return False  # poner una persiana a un valor puede abrirla
    if tipo == "cover" and (orden != "cerrar" or _PELIGROSO.search(plano(nombre)) or clase in ("garage", "door", "gate")):
        return False
    return True


def exigencia(tipo: str | None, ajuste: float = 0.0) -> float:
    base = BASE + (EXTRA_EXIGENTES if tipo in EXIGENTES else 0.0)
    return min(0.9, max(0.5, base + ajuste))
