"""El historial preparado para buscar costumbres: cambios por cosa, quién los hizo, presencia y días con datos."""

import bisect
import json
from dataclasses import dataclass, field
from datetime import date

from . import almacen, tiempo

DESHACER_MS = 120_000
REBOTE_PRESENCIA_MS = 10 * 60_000


@dataclass
class Cambio:
    hora: int
    valor: str
    quien: str                 # persona | auto | desconocido
    origen: str
    automatizacion: str | None = None
    deshecho: bool = False


@dataclass
class Cosa:
    sid: int
    clave: str
    nombre: str
    habitacion: str | None
    entidad: str | None
    tipo: str | None
    clase: str | None
    puede: list
    en_catalogo: bool
    callado_desde: int | None = None


@dataclass
class Historial:
    zona: object
    ahora: int
    cosas: dict = field(default_factory=dict)
    cambios: dict = field(default_factory=dict)      # sid -> [Cambio]
    horas: dict = field(default_factory=dict)        # sid -> [hora] (para buscar rápido)
    con_datos: set = field(default_factory=set)      # horas (índice hora Unix) con algo guardado
    salidas: list = field(default_factory=list)      # momentos en que se queda la casa vacía
    llegadas: list = field(default_factory=list)     # momentos en que llega alguien a casa vacía
    presencia: list = field(default_factory=list)    # [(hora, alguien_en_casa)]
    primero: int | None = None

    def estado_en(self, sid: int, t: int) -> str | None:
        horas = self.horas.get(sid)
        if not horas:
            return None
        i = bisect.bisect_right(horas, t) - 1
        return self.cambios[sid][i].valor if i >= 0 else None

    def entre(self, sid: int, desde: int, hasta: int) -> list[Cambio]:
        horas = self.horas.get(sid, [])
        return self.cambios[sid][bisect.bisect_left(horas, desde):bisect.bisect_right(horas, hasta)] if horas else []

    def alguien(self, t: int) -> bool | None:
        if not self.presencia:
            return None
        i = bisect.bisect_right(self.presencia, (t, True)) - 1
        return self.presencia[i][1] if i >= 0 else None

    def cubierto(self, t: int, margen_h: int = 2) -> bool:
        """Si el servicio estaba recibiendo datos alrededor de esa hora (no estaba apagado)."""
        h = t // 3_600_000
        return any(h + d in self.con_datos for d in range(-margen_h, margen_h + 1))

    def dias_observados(self, maximo: int = 42) -> list[date]:
        """Días de costumbres ya acabados con datos en al menos 4 horas distintas."""
        cuenta: dict[date, int] = {}
        for h in self.con_datos:
            d, _ = tiempo.dia_logico(h * 3_600_000, self.zona)
            cuenta[d] = cuenta.get(d, 0) + 1
        hoy, _ = tiempo.dia_logico(self.ahora, self.zona)
        return sorted(d for d, n in cuenta.items() if n >= 4 and d < hoy)[-maximo:]


def cargar(base, zona, dias: int = 90, ahora: int | None = None) -> Historial:
    ahora = ahora or tiempo.ahora_ms()
    desde = ahora - dias * tiempo.DIA_MS
    h = Historial(zona=zona, ahora=ahora)
    with base.leer() as c:
        for fila in c.execute("SELECT id, clave, nombre, habitacion, entidad, tipo, clase, puede, en_catalogo, "
                              "callado_desde FROM sujetos"):
            h.cosas[fila[0]] = Cosa(fila[0], fila[1], fila[2] or fila[1], fila[3], fila[4],
                                    fila[5] or (fila[4] or "").split(".")[0] or None, fila[6],
                                    json.loads(fila[7]) if fila[7] else [], bool(fila[8]), fila[9])
        filas = c.execute("""SELECT id, sujeto, hora, valor, origen, grupo, causa, accion, datos FROM registros
                             WHERE grupo IN ('casa', 'orden') AND sujeto IS NOT NULL AND hora >= ?
                             ORDER BY hora""", (desde,)).fetchall()
        for consulta in ("SELECT DISTINCT hora / 3600000 FROM registros WHERE hora >= ?",
                         "SELECT DISTINCT hora / 3600000 FROM medidas WHERE hora >= ?"):
            h.con_datos.update(x for x, in c.execute(consulta, (desde,)))
        fila = c.execute("SELECT MIN(hora) FROM registros").fetchone()
        h.primero = fila[0] if fila else None
    con_efecto = {f[6] for f in filas if f[5] == "casa" and f[6]}
    for rid, sid, hora, valor, origen, grupo, _, accion, datos in filas:
        if grupo == "orden":
            # Órdenes cuyo efecto no se ha visto (cosas que solo conoce Apple Home y nadie reporta).
            if rid in con_efecto:
                continue
            posibles = almacen.equivalentes(valor, accion)
            if not posibles:
                continue
            tipo = h.cosas[sid].tipo if sid in h.cosas else None
            valor = "closed" if tipo == "cover" and "closed" in posibles else posibles[0]
        auto = None
        if datos and origen == "automatizacion":
            try:
                auto = (json.loads(datos) or {}).get("automatizacion")
            except ValueError:
                auto = None
        lista = h.cambios.setdefault(sid, [])
        if lista and lista[-1].valor == valor:
            continue  # el mismo estado repetido no es un cambio
        lista.append(Cambio(hora, valor, almacen.quien(origen), origen, auto))
    for sid, lista in h.cambios.items():
        _marcar_deshechos(lista, h.cosas.get(sid))
        h.horas[sid] = [x.hora for x in lista]
    _presencia(h)
    return h


def _marcar_deshechos(lista: list[Cambio], cosa: Cosa | None) -> None:
    """Una orden deshecha en menos de 2 minutos no era lo que se quería: no cuenta (y cuenta en contra)."""
    if cosa and cosa.tipo in ("binary_sensor", "person", "sensor"):
        return
    for i in range(1, len(lista)):
        a, b = lista[i - 1], lista[i]
        previo = lista[i - 2].valor if i >= 2 else None
        if b.hora - a.hora <= DESHACER_MS and b.quien != "auto" and (previo is None or b.valor == previo):
            a.deshecho = b.deshecho = True


def _presencia(h: Historial) -> None:
    personas = [s for s, c in h.cosas.items() if c.tipo == "person" or (c.entidad or "").startswith("person.")]
    eventos = sorted((x.hora, s, x.valor == "home") for s in personas for x in h.cambios.get(s, []))
    if not eventos:
        return
    # Fuera ausencias de menos de 10 minutos (el GPS a veces salta).
    limpios = []
    for i, (hora, s, en_casa) in enumerate(eventos):
        if not en_casa:
            vuelve = next((e for e in eventos[i + 1:] if e[1] == s), None)
            if vuelve and vuelve[2] and vuelve[0] - hora < REBOTE_PRESENCIA_MS:
                continue
        elif limpios and any(l[1] == s for l in limpios):
            ultimo = next(l for l in reversed(limpios) if l[1] == s)
            if ultimo[2]:
                continue
        limpios.append((hora, s, en_casa))
    dentro: dict[int, bool] = {}
    antes = None
    for hora, s, en_casa in limpios:
        dentro[s] = en_casa
        ahora_alguien = any(dentro.values())
        if len(dentro) == len(personas) and antes is not None and antes != ahora_alguien:
            (h.llegadas if ahora_alguien else h.salidas).append(hora)
        if len(dentro) == len(personas):
            h.presencia.append((hora, ahora_alguien))
            antes = ahora_alguien
