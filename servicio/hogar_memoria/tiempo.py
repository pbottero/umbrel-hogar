"""Horas: todo se guarda en milisegundos Unix y se interpreta en la zona horaria de la casa."""

import re
import time
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

UTC = timezone.utc
DIA_MS = 86_400_000
# Un «día» de costumbres empieza a las 4: lo de las 00:30 cuenta para la noche anterior.
INICIO_DIA_MIN = 240
_NOMBRE_ZONA = re.compile(r"^[A-Za-z][A-Za-z_]{0,30}(/[A-Za-z0-9_+-]{1,30}){0,2}$")


def ahora_ms() -> int:
    return time.time_ns() // 1_000_000


@lru_cache(maxsize=64)
def zona(nombre: str | None) -> ZoneInfo | None:
    """Devuelve la zona si el nombre es válido; None si no."""
    if not nombre or not _NOMBRE_ZONA.match(nombre):
        return None
    try:
        return ZoneInfo(nombre)
    except (ValueError, OSError, KeyError):
        return None


def local(ms: int, z: ZoneInfo) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=z)


def dia_numero(d: date) -> int:
    return d.year * 10000 + d.month * 100 + d.day


def dia_de_numero(n: int) -> date:
    return date(n // 10000, n // 100 % 100, n % 100)


def dia_y_franja(ms: int, z: ZoneInfo) -> tuple[int, int]:
    """Día civil (20261220) y franja de la semana (0 = lunes 0 h … 167 = domingo 23 h)."""
    t = local(ms, z)
    return dia_numero(t.date()), t.weekday() * 24 + t.hour


def dia_logico(ms: int, z: ZoneInfo) -> tuple[date, int]:
    """Día de costumbres y minuto dentro de él (240 … 1679)."""
    t = local(ms, z)
    minuto = t.hour * 60 + t.minute
    d = t.date()
    if minuto < INICIO_DIA_MIN:
        d -= timedelta(days=1)
        minuto += 1440
    return d, minuto


def ms_de(d: date, minuto: int, z: ZoneInfo) -> int:
    """Hora de pared → ms. Si la hora no existe o se repite (cambio de hora), se toma la primera."""
    pared = datetime(d.year, d.month, d.day) + timedelta(minutes=minuto)
    return int(pared.replace(tzinfo=z, fold=0).timestamp() * 1000)


def inicio_dia_ms(d: date, z: ZoneInfo) -> int:
    return int(datetime(d.year, d.month, d.day, tzinfo=z).timestamp() * 1000)


def reloj(minuto: int) -> str:
    minuto %= 1440
    return f"{minuto // 60}:{minuto % 60:02d}"


def iso_utc(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "+00:00"


def leer_iso(texto: str) -> int | None:
    """Fecha ISO de Home Assistant → ms."""
    try:
        t = datetime.fromisoformat(texto)
    except (TypeError, ValueError):
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=UTC)
    return int(t.timestamp() * 1000)
