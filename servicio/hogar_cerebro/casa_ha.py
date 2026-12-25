"""Qué se guarda de Home Assistant y cómo: estados útiles como registros de `casa` y medidas que cambian de verdad.

Funciones puras: reciben estados de Home Assistant (diccionarios) y devuelven lo que hay que guardar.
"""

import json
import re
from collections import OrderedDict

from . import almacen, tiempo

ON_OFF = {"light", "switch", "fan", "input_boolean", "humidifier"}
PUERTAS = {"door", "window", "opening", "garage_door"}
MOVIMIENTO = {"motion", "occupancy", "presence"}
SEGURIDAD = {"moisture", "smoke", "gas", "carbon_monoxide", "safety", "tamper"}
ALARMA = {"disarmed": "off", "armed_home": "stay", "armed_away": "away", "armed_night": "night",
          "armed_vacation": "away", "armed_custom_bypass": "stay", "triggered": "triggered"}
SENSORES = {"temperature", "humidity", "power", "energy", "battery"}
# Cuánto tiene que cambiar una medida para guardarla antes de que pase una hora.
UMBRAL = {"temperature": 0.2, "humidity": 1.0, "power": 5.0, "energy": 0.05, "battery": 1.0,
          "target": 0.1, "brightness": 1.0}
HORA_MS = 3_600_000
# Ruido de red y de equipos que no dice nada de cómo se vive en casa.
_RUIDO = re.compile(r"adguard|router|fritz|unifi|speedtest|uptime|netbird|tailscale|_wan_|_lan_|_ping|_rx_|_tx_|"
                    r"_download|_upload|_throughput|_signal|_rssi|_linkquality")


def _dominio(entidad: str) -> str:
    return entidad.split(".", 1)[0]


def valor(estado: dict | None) -> str | None:
    """Estado de Home Assistant → valor del contrato (on/off, open/closed, home/not_home, stay/away…)."""
    if not estado:
        return None
    entidad, s = estado.get("entity_id", ""), estado.get("state")
    if not isinstance(s, str) or s in ("unavailable", "unknown", "") or _RUIDO.search(entidad):
        return None
    dominio = _dominio(entidad)
    clase = (estado.get("attributes") or {}).get("device_class")
    if dominio in ON_OFF:
        return s if s in ("on", "off") else None
    if dominio in ("cover", "valve"):
        return s if s in ("open", "closed") else None
    if dominio in ("climate", "water_heater"):
        return "off" if s == "off" else "on"
    if dominio == "alarm_control_panel":
        return ALARMA.get(s)
    if dominio == "lock":
        return {"locked": "closed", "unlocked": "open"}.get(s)
    if dominio == "person":
        return s[:60]
    if dominio == "media_player":
        return "on" if s == "playing" else "off"
    if dominio == "vacuum":
        return "on" if s == "cleaning" else ("error" if s == "error" else "off")
    if dominio == "binary_sensor" and s in ("on", "off"):
        if clase in PUERTAS:
            return "open" if s == "on" else "closed"
        if clase in MOVIMIENTO or clase in SEGURIDAD:
            return s
    if dominio == "scene":
        return "on"
    return None


DOMINIOS = ON_OFF | {"cover", "valve", "climate", "water_heater", "alarm_control_panel", "lock", "person",
                     "media_player", "vacuum", "scene"}


def util(entidad: str, atributos: dict | None) -> bool:
    """Si merece la pena seguir esta entidad (para pedir su historial)."""
    if _RUIDO.search(entidad):
        return False
    dominio, clase = _dominio(entidad), (atributos or {}).get("device_class")
    if dominio == "sensor":
        return clase in SENSORES
    if dominio == "binary_sensor":
        return clase in PUERTAS | MOVIMIENTO | SEGURIDAD
    return dominio in DOMINIOS


def callado(estado: dict) -> bool:
    """Si ha dejado de dar señales. Un mando (interruptor, luz, aire por infrarrojos…) puede estar siempre en «unknown»:
    manda la orden y no sabe qué pasó. Eso no es quedarse sin pila; en un sensor, sí."""
    s = estado.get("state")
    return s == "unavailable" or s == "unknown" and _dominio(estado.get("entity_id", "")) in ("sensor", "binary_sensor")


def sujeto(estado: dict) -> dict:
    a = estado.get("attributes") or {}
    entidad = estado["entity_id"]
    nombre = a.get("friendly_name")
    return {"clave": entidad, "entidad": entidad, "tipo": _dominio(entidad),
            "nombre": nombre[:80] if isinstance(nombre, str) else None,
            "clase": a.get("device_class") if isinstance(a.get("device_class"), str) else None}


def _numero(x):
    if isinstance(x, bool):
        return None
    try:
        n = float(x)
    except (TypeError, ValueError):
        return None
    return n if n == n and abs(n) < 1e7 else None


def medidas(estado: dict) -> list[tuple[str, float]]:
    """Medidas de un estado: sensores (con conversión de unidades) y atributos de clima y luces."""
    entidad = estado.get("entity_id", "")
    if _RUIDO.search(entidad):
        return []
    a = estado.get("attributes") or {}
    dominio, salida = _dominio(entidad), []
    if dominio == "sensor" and a.get("device_class") in SENSORES:
        n = _numero(estado.get("state"))
        if n is not None:
            clase, unidad = a["device_class"], a.get("unit_of_measurement")
            if clase == "temperature" and unidad == "°F":
                n = (n - 32) * 5 / 9
            elif clase == "power" and unidad == "kW":
                n *= 1000
            elif clase == "energy" and unidad == "Wh":
                n /= 1000
            elif clase == "energy" and unidad == "MWh":
                n *= 1000
            salida.append((clase, round(n, 3)))
    elif dominio in ("climate", "water_heater"):
        for atributo, metrica in (("current_temperature", "temperature"), ("temperature", "target")):
            n = _numero(a.get(atributo))
            if n is not None:
                salida.append((metrica, n))
    elif dominio == "light" and estado.get("state") == "on":
        n = _numero(a.get("brightness"))
        if n is not None:
            salida.append(("brightness", round(n / 2.55)))
    return salida


class Filtro:
    """Recuerda la última medida guardada de cada cosa para no guardar lo que no cambia."""

    def __init__(self, maximo: int = 5000):
        self._ultima: OrderedDict = OrderedDict()
        self.maximo = maximo

    def pasa(self, entidad: str, metrica: str, hora: int, valor_: float) -> bool:
        k = (entidad, metrica)
        previa = self._ultima.get(k)
        if previa and abs(valor_ - previa[1]) < _umbral(metrica, previa[1]) and hora - previa[0] < HORA_MS:
            return False
        if previa and hora <= previa[0]:
            return False
        self._ultima[k] = (hora, valor_)
        self._ultima.move_to_end(k)
        while len(self._ultima) > self.maximo:
            self._ultima.popitem(last=False)
        return True


def _umbral(metrica: str, previo: float) -> float:
    if metrica == "power":
        return max(UMBRAL["power"], abs(previo) * 0.05)
    return UMBRAL.get(metrica, 0.1)


class Contextos:
    """Qué contextos de Home Assistant vienen de una automatización o de un guion (memoria acotada)."""

    def __init__(self, maximo: int = 4000):
        self._mapa: OrderedDict = OrderedDict()
        self.maximo = maximo

    def apuntar(self, contexto_id: str, origen: str, nombre: str | None) -> None:
        if isinstance(contexto_id, str) and len(contexto_id) <= 64:
            self._mapa[contexto_id] = (origen, nombre[:80] if isinstance(nombre, str) else None)
            self._mapa.move_to_end(contexto_id)
            while len(self._mapa) > self.maximo:
                self._mapa.popitem(last=False)

    def origen(self, contexto: dict | None) -> tuple[str, str | None]:
        contexto = contexto or {}
        conocido = self._mapa.get(contexto.get("id"))
        if conocido:
            return conocido
        if contexto.get("parent_id"):
            return "automatizacion", None
        if contexto.get("user_id"):
            return "mano", None
        return "desconocido", None


def registro(entidad: str, nuevo_valor: str, hora: int, origen: str = "desconocido",
             contexto: str | None = None, extra: dict | None = None) -> dict:
    """Registro de `casa` con id determinista: lo mismo en directo y desde el historial da el mismo id."""
    datos = json.dumps(extra, ensure_ascii=False) if extra else None
    return {"id": almacen.id_determinista("ha", entidad, nuevo_valor, hora), "hora": hora, "zona": None,
            "aparato": None, "persona": None, "grupo": "casa", "accion": "cambiar", "sujeto": None,
            "valor": nuevo_valor, "antes": None, "origen": origen, "causa": None,
            "contexto": contexto if isinstance(contexto, str) and 8 <= len(contexto) <= 64 else None,
            "ok": None, "ms": None, "datos": datos}


def hora_estado(estado: dict) -> int | None:
    return tiempo.leer_iso(estado.get("last_changed") or estado.get("last_updated") or "")
