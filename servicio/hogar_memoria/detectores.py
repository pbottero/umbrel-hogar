"""Detectores de costumbres y rarezas. Estadística pura sobre el historial: cada candidato se prueba antes.

Reglas comunes:
- Lo que hace una automatización no cuenta como costumbre, y si ya lo hace una, no se propone.
- Una orden deshecha en menos de 2 minutos cuenta en contra.
- Los umbrales son prudentes y suben con pocos datos (límite inferior de Wilson), y para persianas, clima y agua.
- Si no hay datos bastantes, no se dice nada.
"""

import math
import statistics
from dataclasses import dataclass, field

from . import reglas, tiempo
from .historial import Historial

Z = 1.28                       # confianza de una cola del 90 %
VENTANA_MIN = 25               # para buscar la hora típica
PRUEBA_MIN = 45                # margen al probar una hora contra el historial
CONJUNTOS = {"todos": range(7), "laborables": range(5), "finde": (5, 6), **{f"d{i}": (i,) for i in range(7)}}
MINIMO_DIAS = {"todos": 10, "laborables": 7, "finde": 4}
HORA_MS = 3_600_000
MIN_MS = 60_000


@dataclass
class Candidato:
    tipo: str                  # ahora | rutina | raro | cambio
    clase: str                 # hora | salir | llegar | tras | duracion | valor | callado | seguridad | correccion | sin_uso
    partes: list               # claves de cada idea suelta (para recordar los «no» y «nunca»)
    sujetos: list              # sid de las cosas
    accion: str | None = None
    valor: str | None = None
    veces: int = 0
    de: int = 0
    desde: int | None = None
    fuerza: float = 0.0
    importancia: int = 1
    datos: dict = field(default_factory=dict)
    rutina: dict | None = None

    @property
    def clave(self) -> str:
        return self.partes[0] if len(self.partes) == 1 else f"{self.clase}|" + "+".join(sorted(self.partes))


def wilson(aciertos: int, total: int, z: float = Z) -> float:
    if total <= 0:
        return 0.0
    p = aciertos / total
    d = 1 + z * z / total
    centro = p + z * z / (2 * total)
    margen = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total))
    return (centro - margen) / d


def _accion(h: Historial, sid: int, valor: str) -> str | None:
    c = h.cosas.get(sid)
    if not c or not c.en_catalogo:
        return None  # solo se nombran cosas que la app conoce
    return reglas.accion(c.tipo, c.clase, c.nombre, valor, c.puede)


def _maquina(minutos_exactos: list[float]) -> bool:
    """Demasiado puntual para ser una persona: lo hace ya algo automático que no vemos (p. ej. Apple Home)."""
    if len(minutos_exactos) < 5:
        return False
    m = statistics.median(minutos_exactos)
    dispersion = statistics.median(abs(x - m) for x in minutos_exactos)
    seguidos = statistics.median(abs(a - b) for a, b in zip(minutos_exactos, minutos_exactos[1:]))
    return dispersion < 1.0 or seguidos < 2.0


# ---------------------------------------------------------------- horas fijas

def horas_fijas(h: Historial, exigencia) -> list[Candidato]:
    dias = h.dias_observados(42)
    if len(dias) < MINIMO_DIAS["todos"]:
        return []
    salida = []
    for sid, cambios in h.cambios.items():
        valores = {c.valor for c in cambios}
        for valor in valores:
            if not _accion(h, sid, valor):
                continue
            eventos = []
            for c in cambios:
                if c.valor == valor and c.quien != "auto" and not c.deshecho:
                    d, minuto = tiempo.dia_logico(c.hora, h.zona)
                    eventos.append((d, minuto, c))
            restantes = eventos
            for _ in range(2):  # hasta dos costumbres al día con la misma cosa y el mismo valor
                hab = _mejor_hora(h, sid, valor, restantes, dias, exigencia(h.cosas[sid].tipo, "rutina"))
                if not hab:
                    break
                salida.append(hab)
                restantes = [e for e in restantes if abs(e[1] - hab.datos["minuto"]) > 90]
    return agrupar_horas(h, salida)


def _centro(eventos: list, dias: set) -> int | None:
    por_dia: dict = {}
    for d, minuto, _ in eventos:
        if d in dias:
            por_dia.setdefault(d, []).append(minuto)
    mejor, cuantos = None, 0
    for m in sorted({x for v in por_dia.values() for x in v}):
        n = sum(1 for v in por_dia.values() if any(abs(x - m) <= VENTANA_MIN for x in v))
        if n > cuantos:
            mejor, cuantos = m, n
    if mejor is None or cuantos < 3:
        return None
    cercanos = [min(v, key=lambda x: abs(x - mejor)) for v in por_dia.values()
                if any(abs(x - mejor) <= VENTANA_MIN for x in v)]
    return int(round(statistics.median(cercanos) / 5) * 5)


def probar_hora(h: Historial, sid: int, valor: str, minuto: int, dias) -> dict:
    """Simula la rutina en cada día: acierto si se hizo a mano cerca de esa hora; falsa alarma si no."""
    r = {"aciertos": 0, "falsos": 0, "neutros": 0, "auto": 0, "personas": 0, "exactos": [], "dias": []}
    for d in dias:
        t = tiempo.ms_de(d, minuto, h.zona)
        if not h.cubierto(t):
            continue
        cerca = [c for c in h.entre(sid, t - PRUEBA_MIN * MIN_MS, t + PRUEBA_MIN * MIN_MS) if c.valor == valor]
        if any(c.quien == "auto" for c in cerca):
            r["auto"] += 1
            continue
        hechos = [c for c in cerca if not c.deshecho]
        if hechos:
            c = min(hechos, key=lambda x: abs(x.hora - t))
            r["aciertos"] += 1
            r["dias"].append(d)
            r["personas"] += c.quien == "persona"
            if c.quien == "desconocido":
                local = tiempo.local(c.hora, h.zona)
                r["exactos"].append(local.hour * 60 + local.minute + local.second / 60)
            continue
        antes = h.estado_en(sid, t - PRUEBA_MIN * MIN_MS)
        if antes is None or antes == valor or (valor in ("on", "open") and h.alguien(t) is False):
            r["neutros"] += 1  # ya estaba así, o no había nadie: la rutina no habría hecho nada
            continue
        r["falsos"] += 1
    return r


def _mejor_hora(h: Historial, sid: int, valor: str, eventos: list, dias: list, exigencia: float):
    cosa = h.cosas[sid]
    estricto = cosa.tipo in reglas.EXIGENTES
    por_dia = len([e for e in eventos if e[2].quien == "persona" or e[2].quien == "desconocido"]) / max(1, len(dias))
    mejores = []
    for nombre, semana in CONJUNTOS.items():
        dias_c = [d for d in dias if d.weekday() in semana]
        minimo = MINIMO_DIAS.get(nombre, 4)
        if len(dias_c) < minimo:
            continue
        corte = max(1, int(len(dias_c) * 0.6))
        entreno, prueba = dias_c[:corte], dias_c[corte:]
        minuto = _centro(eventos, set(entreno))
        if minuto is None:
            continue
        todo = probar_hora(h, sid, valor, minuto, dias_c)
        reciente = probar_hora(h, sid, valor, minuto, prueba)
        a, f = todo["aciertos"], todo["falsos"]
        minimo_aciertos = 8 if estricto else (5 if nombre in ("todos", "laborables") else 4)
        if a < minimo_aciertos or todo["auto"] > max(1, a // 5):
            continue
        fuerza = wilson(a, a + f)
        azar = 1 - math.exp(-por_dia * 2 * PRUEBA_MIN / (16 * 60))  # acertar por casualidad
        ar, fr = reciente["aciertos"], reciente["falsos"]
        if fuerza < exigencia or a / (a + f) < azar + 0.25:
            continue
        if ar < 2 or ar / max(1, ar + fr) < exigencia - 0.1:
            continue  # no se mantiene en los días recientes
        if len(todo["exactos"]) >= 0.8 * a and _maquina(todo["exactos"]):
            continue
        if estricto and todo["personas"] < a / 2:
            continue
        # Entre varios conjuntos de días gana el que acierta sin días «vacíos» (p. ej. laborables antes que todos).
        cobertura = a / (a + f + todo["neutros"])
        mejores.append((fuerza * (0.5 + 0.5 * cobertura) + 0.01 * len(semana), nombre, minuto, todo))
    if not mejores:
        return None
    # Si «todos los días» vale casi lo mismo que una parte, se queda la regla más sencilla.
    mejores.sort(key=lambda x: x[0], reverse=True)
    _, nombre, minuto, todo = mejores[0]
    a, f = todo["aciertos"], todo["falsos"]
    semana = CONJUNTOS[nombre]
    orden = _accion(h, sid, valor)
    clave = f"hora|{cosa.clave}|{valor}|{minuto // 180}"
    return Candidato(
        tipo="rutina", clase="hora", partes=[clave], sujetos=[sid], accion=orden, valor=valor, veces=a, de=a + f,
        desde=tiempo.inicio_dia_ms(todo["dias"][0], h.zona) if todo["dias"] else None, fuerza=wilson(a, a + f),
        datos={"minuto": minuto, "conjunto": nombre, "nombres": [cosa.nombre]},
        rutina={"disparador": {"tipo": "hora", "hora": tiempo.reloj(minuto), "dias": [d + 1 for d in semana]},
                **({"condicion": "alguien"} if valor == "on" else {})})


def agrupar_horas(h: Historial, cands: list[Candidato]) -> list[Candidato]:
    """Varias cosas a la misma hora, los mismos días y con el mismo verbo → una sola propuesta."""
    usados, salida = set(), []
    for i, c in enumerate(cands):
        if i in usados:
            continue
        grupo = [c]
        for j in range(i + 1, len(cands)):
            o = cands[j]
            if j not in usados and o.accion == c.accion and o.datos["conjunto"] == c.datos["conjunto"] \
                    and abs(o.datos["minuto"] - c.datos["minuto"]) <= 15:
                grupo.append(o)
                usados.add(j)
        if len(grupo) == 1:
            salida.append(c)
            continue
        minuto = sorted(g.datos["minuto"] for g in grupo)[len(grupo) // 2]
        salida.append(Candidato(
            tipo=c.tipo, clase="hora", partes=[p for g in grupo for p in g.partes], sujetos=[g.sujetos[0] for g in grupo],
            accion=c.accion, valor=c.valor, veces=min(g.veces for g in grupo), de=max(g.de for g in grupo),
            desde=min((g.desde for g in grupo if g.desde), default=None), fuerza=min(g.fuerza for g in grupo),
            datos={"minuto": minuto, "conjunto": c.datos["conjunto"], "nombres": [n for g in grupo for n in g.datos["nombres"]]},
            rutina={**c.rutina, "disparador": {**c.rutina["disparador"], "hora": tiempo.reloj(minuto)}}))
    return salida


# ---------------------------------------------------------------- al salir y al llegar

def _noche(t: int, zona) -> bool:
    """Sin coordenadas no se sabe cuándo se pone el sol: se usa una franja prudente según la estación."""
    local = tiempo.local(t, zona)
    invierno = local.month in (10, 11, 12, 1, 2, 3)
    return local.hour >= (18 if invierno else 21) or local.hour < 7


def presencia(h: Historial, exigencia, llegar: bool) -> list[Candidato]:
    momentos = (h.llegadas if llegar else h.salidas)[-20:]
    if len(momentos) < 5:
        return []
    elegidos = []
    for sid, cosa in h.cosas.items():
        if sid not in h.cambios:
            continue
        valor = "on" if llegar else ("closed" if cosa.tipo == "cover" else "off")
        if not _accion(h, sid, valor):
            continue
        noche = llegar and cosa.tipo == "light"
        aciertos = falsos = auto = 0
        for m in momentos:
            if noche and not _noche(m, h.zona):
                continue
            antes = h.estado_en(sid, m - (0 if llegar else 12 * MIN_MS))
            if antes is None or antes == valor:
                continue
            ventana = h.entre(sid, m - (0 if llegar else 12 * MIN_MS), m + (15 if llegar else 10) * MIN_MS)
            hechos = [c for c in ventana if c.valor == valor]
            if any(c.quien == "auto" for c in hechos):
                auto += 1
            elif any(not c.deshecho for c in hechos):
                aciertos += 1
            else:
                falsos += 1
        exig = exigencia(cosa.tipo, "rutina")
        if aciertos >= 5 and auto <= 1 and wilson(aciertos, aciertos + falsos) >= exig:
            elegidos.append((sid, valor, aciertos, aciertos + falsos, noche))
    if not elegidos:
        return []
    clase = "llegar" if llegar else "salir"
    salida = []
    # Se agrupan por verbo (apagar luces y cerrar persianas van por separado).
    for verbo in {_accion(h, e[0], e[1]) for e in elegidos}:
        grupo = [e for e in elegidos if _accion(h, e[0], e[1]) == verbo]
        veces, de = min(e[2] for e in grupo), max(e[3] for e in grupo)
        noche = any(e[4] for e in grupo)
        salida.append(Candidato(
            tipo="rutina", clase=clase, partes=[f"{clase}|{h.cosas[e[0]].clave}" for e in grupo],
            sujetos=[e[0] for e in grupo], accion=verbo, valor=grupo[0][1], veces=veces, de=de,
            desde=momentos[0], fuerza=min(wilson(e[2], e[3]) for e in grupo),
            datos={"nombres": [h.cosas[e[0]].nombre for e in grupo], "noche": noche},
            rutina={"disparador": {"tipo": clase}, **({"condicion": "noche"} if noche else {})}))
    return salida


# ---------------------------------------------------------------- «tras A, B»

def secuencias(h: Historial, exigencia, ventana_min: int = 5) -> list[Candidato]:
    disparos = []  # (hora, sid, valor)
    for sid, cambios in h.cambios.items():
        cosa = h.cosas.get(sid)
        if not cosa or cosa.tipo in ("person", "scene", "sensor", "alarm_control_panel", "lock"):
            continue
        ultimo = {}
        for c in cambios:
            if c.deshecho or c.quien == "auto":
                continue
            if c.hora - ultimo.get(c.valor, -10**15) < 10 * MIN_MS:
                continue  # el mismo disparo repetido en 10 minutos cuenta una vez
            ultimo[c.valor] = c.hora
            disparos.append((c.hora, sid, c.valor))
    disparos.sort()
    ocurrencias: dict = {}
    for hora, sid, valor in disparos:
        ocurrencias.setdefault((sid, valor), []).append(hora)
    resultados = []
    dias = max(1, len(h.dias_observados(90)))
    for (sa, va), horas_a in ocurrencias.items():
        if len(horas_a) < 8:
            continue
        cosa_a = h.cosas[sa]
        for sb, cambios_b in h.cambios.items():
            if sb == sa:
                continue
            for vb in {c.valor for c in cambios_b}:
                if not _accion(h, sb, vb):
                    continue
                aciertos = falsos = antes_que = 0
                huecos = []
                for t in horas_a:
                    estado = h.estado_en(sb, t)
                    if estado is None or estado == vb:
                        continue
                    despues = [c for c in h.entre(sb, t, t + ventana_min * MIN_MS)
                               if c.valor == vb and c.quien != "auto" and not c.deshecho]
                    if despues:
                        aciertos += 1
                        huecos.append(despues[0].hora - t)
                    else:
                        falsos += 1
                    if any(c.valor == vb for c in h.entre(sb, t - ventana_min * MIN_MS, t - 1)):
                        antes_que += 1
                if aciertos < 8 or not huecos or statistics.median(huecos) < 3000:
                    continue  # menos de 3 s: lo hace una escena o un grupo a la vez, no es una costumbre
                if antes_que > 0.3 * aciertos:
                    continue  # el orden no está claro
                fuerza = wilson(aciertos, aciertos + falsos)
                propios = sum(1 for c in cambios_b if c.valor == vb and c.quien != "auto")
                azar = 1 - math.exp(-propios / dias * ventana_min / (16 * 60))
                if fuerza < exigencia(h.cosas[sb].tipo, "rutina") + 0.05 or fuerza < azar * 3:
                    continue
                disparo = "movimiento" if cosa_a.clase in ("motion", "occupancy", "presence") and va == "on" else va
                resultados.append(Candidato(
                    tipo="rutina", clase="tras", partes=[f"tras|{cosa_a.clave}|{va}|{h.cosas[sb].clave}|{vb}"],
                    sujetos=[sb], accion=_accion(h, sb, vb), valor=vb, veces=aciertos, de=aciertos + falsos,
                    desde=horas_a[0], fuerza=fuerza,
                    datos={"nombres": [h.cosas[sb].nombre], "nombre_a": cosa_a.nombre, "disparo": disparo},
                    rutina={"disparador": {"tipo": "tras", "sujeto": cosa_a.clave, "valor": va}}))
    return resultados


# ---------------------------------------------------------------- duraciones normales

MINIMO_EXCESO = {"light": 60, "switch": 60, "fan": 60, "humidifier": 60, "media_player": 60,
                 "climate": 120, "water_heater": 120, "binary_sensor": 15}


def duraciones(h: Historial) -> dict:
    """Para cada cosa encendida o abierta: cuánto suele durar. Se calcula de madrugada."""
    modelo = {}
    for sid, cambios in h.cambios.items():
        cosa = h.cosas.get(sid)
        if not cosa or cosa.tipo not in MINIMO_EXCESO:
            continue
        if cosa.tipo == "binary_sensor" and cosa.clase not in ("door", "window", "opening", "garage_door"):
            continue
        tramos = [b.hora - a.hora for a, b in zip(cambios, cambios[1:])
                  if a.valor in ("on", "open") and b.valor in ("off", "closed") and b.hora - a.hora >= MIN_MS]
        if len(tramos) < 8:
            continue
        tramos.sort()
        q50 = tramos[len(tramos) // 2]
        q95 = tramos[min(len(tramos) - 1, int(len(tramos) * 0.95))]
        limite = max(q95 * 1.5, q50 * 3, q50 + MINIMO_EXCESO[cosa.tipo] * MIN_MS)
        modelo[str(sid)] = {"normal": q50, "limite": int(limite), "n": len(tramos)}
    return modelo


# ---------------------------------------------------------------- valores normales por hora

MINIMA_DIFERENCIA = {"temperature": 4.0, "humidity": 15.0}
DESVIACION_MINIMA = {"temperature": 0.5, "humidity": 3.0, "power": 5.0}


def normales(filas: list, zona) -> dict:
    """filas: (sid, metrica, hora, valor) de las últimas 4 semanas. Por hora del día: mediana, desviación y rango."""
    por: dict = {}
    for sid, metrica, hora, valor in filas:
        if metrica not in ("temperature", "humidity", "power"):
            continue
        t = tiempo.local(hora, zona)
        por.setdefault((sid, metrica), {}).setdefault((t.date(), t.hour), []).append(valor)
    modelo = {}
    for (sid, metrica), celdas in por.items():
        if metrica == "power":
            valores = sorted(statistics.fmean(v) for v in celdas.values())
            if len({d for d, _ in celdas}) >= 10:
                modelo[f"{sid}|power"] = {"p99": valores[min(len(valores) - 1, int(len(valores) * 0.99))]}
            continue
        horas = [None] * 24
        for hora in range(24):
            # Cada hora se mira con sus vecinas para tener más días.
            diarios = [statistics.fmean(v) for (d, hh), v in celdas.items() if min(abs(hh - hora), 24 - abs(hh - hora)) <= 1]
            if len({d for (d, hh) in celdas if min(abs(hh - hora), 24 - abs(hh - hora)) <= 1}) < 10:
                continue
            med = statistics.median(diarios)
            mad = statistics.median(abs(x - med) for x in diarios) * 1.4826
            horas[hora] = [round(med, 2), round(max(mad, DESVIACION_MINIMA[metrica]), 2),
                           round(min(diarios), 2), round(max(diarios), 2)]
        if any(horas):
            modelo[f"{sid}|{metrica}"] = horas
    return modelo


def fuera_de_lo_normal(normal: list, metrica: str, valor: float) -> bool:
    med, dev, bajo, alto = normal
    margen = MINIMA_DIFERENCIA[metrica] / 2
    return abs(valor - med) > max(4 * dev, MINIMA_DIFERENCIA[metrica]) and (valor > alto + margen or valor < bajo - margen)


# ---------------------------------------------------------------- correcciones y rutinas sin uso

def correcciones(h: Historial) -> list[Candidato]:
    """Una automatización hace algo y alguien lo cambia enseguida, una y otra vez."""
    cuentas: dict = {}
    for sid, cambios in h.cambios.items():
        cosa = h.cosas.get(sid)
        if not cosa or cosa.tipo in ("person", "binary_sensor", "sensor", "scene"):
            continue
        for i, c in enumerate(cambios):
            if c.quien != "auto":
                continue
            k = (sid, c.valor, c.automatizacion)
            e = cuentas.setdefault(k, [0, 0, c.hora])
            e[0] += 1
            siguiente = cambios[i + 1] if i + 1 < len(cambios) else None
            if siguiente and siguiente.quien == "persona" and siguiente.valor != c.valor and siguiente.hora - c.hora <= 30 * MIN_MS:
                e[1] += 1
    salida = []
    for (sid, valor, auto), (veces, corregidas, desde) in cuentas.items():
        if veces >= 5 and corregidas >= 4 and wilson(corregidas, veces) >= 0.5:
            cosa = h.cosas[sid]
            salida.append(Candidato(
                tipo="cambio", clase="correccion", partes=[f"correccion|{cosa.clave}|{valor}|{auto or ''}"],
                sujetos=[sid], valor=valor, veces=corregidas, de=veces, desde=desde, fuerza=wilson(corregidas, veces),
                datos={"nombres": [cosa.nombre], "valor": valor, "automatizacion": auto}))
    return salida


def rutinas_sin_uso(rutinas: list, usos: dict, primero_app: int | None, ahora: int, dias: int = 60) -> list[Candidato]:
    """rutinas: [(clave, nombre, vista_desde)]; usos: clave → última vez. Solo si hay datos de la app de hace 60 días."""
    limite = ahora - dias * tiempo.DIA_MS
    if not primero_app or primero_app > limite:
        return []
    salida = []
    for clave, nombre, vista in rutinas:
        ultimo = usos.get(clave)
        if vista <= limite and (ultimo is None or ultimo < limite):
            salida.append(Candidato(tipo="cambio", clase="sin_uso", partes=[f"sin_uso|{clave}"], sujetos=[],
                                    veces=0, de=0, fuerza=0.6,
                                    datos={"nombres": [nombre or clave], "dias": dias, "rutina": clave}))
    return salida


# ---------------------------------------------------------------- todo junto (de madrugada)

def analizar(h: Historial, exigencia) -> dict:
    """Devuelve los candidatos a rutina y cambio, y los modelos para lo continuo (`ahora`, `raro`)."""
    salir = presencia(h, exigencia, llegar=False)
    llegar = presencia(h, exigencia, llegar=True)
    horas = horas_fijas(h, exigencia)
    cubiertos = {(s, c.valor) for c in salir + llegar for s in c.sujetos}
    # Si algo se enciende «a las 18:45» porque es cuando llegas, la costumbre es llegar, no la hora.
    horas = [c for c in horas if not all((s, c.valor) in cubiertos for s in c.sujetos)]
    cubiertos |= {(s, c.valor) for c in horas for s in c.sujetos}
    tras = [c for c in secuencias(h, exigencia) if (c.sujetos[0], c.valor) not in cubiertos]
    # Para «ahora», cada costumbre suelta (no agrupada), con la exigencia de las sugerencias del momento.
    habitos = []
    for c in horas:
        for parte, sid, nombre in zip(c.partes, c.sujetos, c.datos["nombres"]):
            habitos.append({"parte": parte.replace("hora|", "ahora|", 1), "sid": sid, "valor": c.valor,
                            "accion": c.accion, "minuto": c.datos["minuto"], "conjunto": c.datos["conjunto"],
                            "nombre": nombre, "fuerza": c.fuerza, "veces": c.veces, "de": c.de})
    al_salir = [{"sid": s, "valor": c.valor, "accion": c.accion, "nombre": n, "fuerza": c.fuerza}
                for c in salir for s, n in zip(c.sujetos, c.datos["nombres"])]
    return {"candidatos": salir + llegar + horas + tras + correcciones(h),
            "habitos": habitos, "salir": al_salir, "duraciones": duraciones(h)}


def aplicable_hoy(conjunto: str, d) -> bool:
    return d.weekday() in CONJUNTOS[conjunto]
