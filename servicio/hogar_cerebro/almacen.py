"""Guardar lo que llega (de la app y de Home Assistant) sin duplicar, unir órdenes con su resultado y borrar."""

import json
import re
import uuid
from datetime import timedelta

from . import preferencias, tiempo

VENTANA_CASA_MS = 120_000
# Una orden y su efecto: el cambio llega como mucho 90 s después (o 5 s antes, por relojes distintos).
UNION_ANTES_MS, UNION_DESPUES_MS = 5_000, 90_000
ORIGEN_PERSONA = {"mano", "voz", "widget", "control", "siri", "sugerencia"}
ORIGEN_AUTO = {"rutina", "automatizacion", "sistema"}
_NS = uuid.UUID("5d0c5e0e-7c47-4a8e-9a43-7f0b3f6a2d11")


def id_determinista(*partes) -> str:
    return str(uuid.uuid5(_NS, "|".join(str(p) for p in partes)))


def quien(origen: str) -> str:
    if origen in ORIGEN_PERSONA:
        return "persona"
    if origen in ORIGEN_AUTO:
        return "auto"
    return "desconocido"


def equivalentes(valor: str | None, accion: str | None = None) -> tuple[str, ...]:
    """Estados de la casa que produciría una orden con este valor."""
    v = (valor or accion or "").strip().lower()
    if v in ("on", "encender", "true", "1", "playing"):
        return ("on",)
    if v in ("off", "apagar", "false", "0"):
        return ("off", "closed")
    if v in ("open", "abrir"):
        return ("open",)
    if v in ("closed", "close", "cerrar"):
        return ("closed",)
    try:
        n = float(v)
    except ValueError:
        return (v,) if v else ()
    return ("off", "closed") if n == 0 else ("on", "open")


# ---------------------------------------------------------------- sujetos

def sujeto_id(c, s: dict, en_catalogo: bool = False) -> int:
    """Clave portátil → id. Junta en uno lo que se conocía solo por la entidad de Home Assistant."""
    clave, entidad = s["clave"], s.get("entidad")
    fila = c.execute("SELECT id, entidad FROM sujetos WHERE clave=?", (clave,)).fetchone()
    if fila is None and entidad:
        otro = c.execute("SELECT id, clave FROM sujetos WHERE entidad=? ORDER BY en_catalogo DESC, id LIMIT 1",
                         (entidad,)).fetchone()
        if otro and not en_catalogo:
            return otro[0]
        if otro and otro[1] == entidad:
            # Se conocía solo por la entidad: pasa a llamarse por su clave portátil.
            c.execute("UPDATE sujetos SET clave=? WHERE id=?", (clave, otro[0]))
            fila = (otro[0], entidad)
    if fila is None:
        cur = c.execute("INSERT INTO sujetos(clave, nombre, habitacion, entidad, tipo, clase) VALUES(?,?,?,?,?,?)",
                        (clave, s.get("nombre"), s.get("habitacion"), entidad, s.get("tipo"), s.get("clase")))
        sid = cur.lastrowid
    else:
        sid = fila[0]
        if entidad and fila[1] is None and clave != entidad:
            provisional = c.execute("SELECT id FROM sujetos WHERE clave=?", (entidad,)).fetchone()
            if provisional:
                _fusionar(c, provisional[0], sid)
        c.execute("""UPDATE sujetos SET nombre=COALESCE(?, nombre), habitacion=COALESCE(?, habitacion),
                     entidad=COALESCE(?, entidad), tipo=COALESCE(?, tipo), clase=COALESCE(?, clase) WHERE id=?""",
                  (s.get("nombre"), s.get("habitacion"), entidad, s.get("tipo"), s.get("clase"), sid))
    return sid


def _fusionar(c, desde: int, hacia: int) -> None:
    c.execute("UPDATE registros SET sujeto=? WHERE sujeto=?", (hacia, desde))
    c.execute("UPDATE OR IGNORE medidas SET sujeto=? WHERE sujeto=?", (hacia, desde))
    c.execute("DELETE FROM medidas WHERE sujeto=?", (desde,))
    viejo = c.execute("SELECT valor, desde, hora FROM estados WHERE sujeto=?", (desde,)).fetchone()
    if viejo:
        c.execute("""INSERT INTO estados(sujeto, valor, desde, hora) VALUES(?,?,?,?)
                     ON CONFLICT(sujeto) DO UPDATE SET valor=excluded.valor, desde=excluded.desde, hora=excluded.hora
                     WHERE excluded.hora > estados.hora""", (hacia, *viejo))
    c.execute("DELETE FROM estados WHERE sujeto=?", (desde,))
    c.execute("DELETE FROM sujetos WHERE id=?", (desde,))


def sujeto_por_clave(c, clave: str) -> int:
    fila = c.execute("SELECT id FROM sujetos WHERE clave=?", (clave,)).fetchone()
    return fila[0] if fila else c.execute("INSERT INTO sujetos(clave) VALUES(?)", (clave,)).lastrowid


# ---------------------------------------------------------------- registros

def guardar_registro(c, r: dict, zona_casa, llegada: int) -> str:
    """Devuelve «nuevo», «repetido» o «fusionado». `r` ya viene validado."""
    rid = r["id"].lower()
    if c.execute("SELECT 1 FROM registros WHERE id=?", (rid,)).fetchone():
        return "repetido"
    # Las respuestas a sugerencias del propio servicio ya se guardan al contestarlas.
    if r["grupo"] == "propuesta" and (json.loads(r["datos"] or "{}") or {}).get("fuente") == "memoria":
        return "repetido"
    z = tiempo.zona(r.get("zona")) or zona_casa
    sid = sujeto_id(c, r["sujeto"]) if r.get("sujeto") else None
    ap = r.get("aparato")
    if ap:
        c.execute("""INSERT INTO aparatos(id, nombre, tipo) VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET
                     nombre=COALESCE(excluded.nombre, nombre), tipo=COALESCE(excluded.tipo, tipo)""",
                  (ap["id"], ap["nombre"], ap["tipo"]))
    if r["grupo"] == "casa" and _fusionar_casa(c, sid, r):
        return "fusionado"
    dia, franja = tiempo.dia_y_franja(r["hora"], z)
    c.execute("""INSERT INTO registros(id, hora, llegada, dia, franja, aparato, persona, grupo, accion, sujeto, valor,
                 antes, origen, causa, contexto, ok, ms, datos) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
              (rid, r["hora"], llegada, dia, franja, ap["id"] if ap else None, r["persona"], r["grupo"],
               r["accion"], sid, r["valor"], r["antes"], r["origen"], r["causa"], r["contexto"], r["ok"],
               r["ms"], r["datos"]))
    if r["grupo"] == "casa":
        _poner_estado(c, sid, r["valor"], r["hora"])
        _unir_casa(c, rid, sid, r)
    elif r["grupo"] == "orden" and sid is not None:
        _unir_orden(c, rid, sid, r)
    return "nuevo"


def _fusionar_casa(c, sid: int, r: dict) -> bool:
    """Dos de casa con el mismo sujeto y valor a menos de 120 s, sin otro valor entre medias, son el mismo."""
    h = r["hora"]
    filas = c.execute("""SELECT n, hora, valor FROM registros WHERE grupo='casa' AND sujeto=? AND hora BETWEEN ? AND ?
                         ORDER BY hora""", (sid, h - VENTANA_CASA_MS, h + VENTANA_CASA_MS)).fetchall()
    gemelo = None
    for n, hora_v, valor in filas:
        if valor != r["valor"]:
            continue
        entre = [v for _, hv, v in filas if min(h, hora_v) < hv < max(h, hora_v)]
        if all(v == r["valor"] for v in entre) and (gemelo is None or abs(hora_v - h) < abs(gemelo[1] - h)):
            gemelo = (n, hora_v)
    if gemelo is None:
        return False
    # Se completa lo que faltaba (quién, desde dónde, por qué).
    c.execute("""UPDATE registros SET
                 origen=CASE WHEN origen='desconocido' THEN ? ELSE origen END,
                 persona=COALESCE(persona, ?), contexto=COALESCE(contexto, ?), causa=COALESCE(causa, ?),
                 aparato=COALESCE(aparato, ?) WHERE n=?""",
              (r["origen"], r["persona"], r["contexto"], r["causa"],
               r["aparato"]["id"] if r.get("aparato") else None, gemelo[0]))
    return True


def _poner_estado(c, sid: int, valor: str, hora: int) -> None:
    c.execute("""INSERT INTO estados(sujeto, valor, desde, hora) VALUES(?,?,?,?)
                 ON CONFLICT(sujeto) DO UPDATE SET
                   desde=CASE WHEN excluded.valor=estados.valor THEN estados.desde ELSE excluded.hora END,
                   valor=excluded.valor, hora=excluded.hora
                 WHERE excluded.hora >= estados.hora""", (sid, valor, hora, hora))


def _unir_casa(c, rid: str, sid: int, r: dict) -> None:
    if r["causa"]:
        return
    orden = None
    if r["contexto"]:
        orden = c.execute("SELECT id, origen, persona FROM registros WHERE contexto=? AND grupo='orden' LIMIT 1",
                          (r["contexto"],)).fetchone()
    if orden is None:
        for o in c.execute("""SELECT id, origen, persona, valor, accion FROM registros WHERE grupo='orden' AND sujeto=?
                              AND hora BETWEEN ? AND ? ORDER BY ABS(hora-?)""",
                           (sid, r["hora"] - UNION_DESPUES_MS, r["hora"] + UNION_ANTES_MS, r["hora"])):
            if r["valor"] in equivalentes(o[3], o[4]) and not c.execute(
                    "SELECT 1 FROM registros WHERE causa=? AND grupo='casa'", (o[0],)).fetchone():
                orden = o[:3]
                break
    if orden:
        c.execute("UPDATE registros SET causa=?, origen=?, persona=COALESCE(persona, ?) WHERE id=?",
                  (orden[0], orden[1], orden[2], rid))


def _unir_orden(c, rid: str, sid: int, r: dict) -> None:
    casa = None
    if r["contexto"]:
        casa = c.execute("SELECT n FROM registros WHERE contexto=? AND grupo='casa' AND causa IS NULL LIMIT 1",
                         (r["contexto"],)).fetchone()
    if casa is None:
        posibles = equivalentes(r["valor"], r["accion"])
        if posibles:
            marcas = ",".join("?" * len(posibles))
            casa = c.execute(f"""SELECT n FROM registros WHERE grupo='casa' AND sujeto=? AND causa IS NULL
                                 AND valor IN ({marcas}) AND hora BETWEEN ? AND ? ORDER BY ABS(hora-?) LIMIT 1""",
                             (sid, *posibles, r["hora"] - UNION_ANTES_MS, r["hora"] + UNION_DESPUES_MS,
                              r["hora"])).fetchone()
    if casa:
        c.execute("UPDATE registros SET causa=?, origen=?, persona=COALESCE(persona, ?) WHERE n=?",
                  (rid, r["origen"], r["persona"], casa[0]))


def guardar_medida(c, sid: int, metrica: str, hora: int, valor: float) -> bool:
    cur = c.execute("INSERT OR IGNORE INTO medidas(sujeto, metrica, hora, valor) VALUES(?,?,?,?)",
                    (sid, metrica, hora, valor))
    return cur.rowcount == 1


# ---------------------------------------------------------------- catálogo

def guardar_catalogo(c, cat: dict, hora: int) -> None:
    ap = cat["aparato"]
    c.execute("""INSERT INTO aparatos(id, nombre, tipo) VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET
                 nombre=COALESCE(excluded.nombre, nombre), tipo=COALESCE(excluded.tipo, tipo)""",
              (ap["id"], ap["nombre"], ap["tipo"]))
    c.execute("""INSERT INTO catalogos(aparato, hora, cuerpo) VALUES(?,?,?) ON CONFLICT(aparato) DO UPDATE SET
                 hora=excluded.hora, cuerpo=excluded.cuerpo""",
              (ap["id"], hora, json.dumps(cat, ensure_ascii=False)))
    marcar_catalogo(c, hora)


def marcar_catalogo(c, hora: int) -> None:
    """Pone al día qué sujetos y rutinas están en algún catálogo guardado."""
    presentes = set()
    for cuerpo, in c.execute("SELECT cuerpo FROM catalogos").fetchall():
        otro = json.loads(cuerpo)
        for cosa in otro["cosas"]:
            sid = sujeto_id(c, cosa, en_catalogo=True)
            c.execute("UPDATE sujetos SET puede=? WHERE id=?", (json.dumps(cosa["puede"]), sid))
            presentes.add(sid)
        for p in otro["personas"]:
            presentes.add(sujeto_id(c, {"clave": p["clave"], "nombre": p["nombre"], "tipo": "person",
                                        "entidad": p["clave"] if p["clave"].startswith("person.") else None},
                                    en_catalogo=True))
        for rutina in otro["rutinas"]:
            c.execute("""INSERT INTO rutinas(clave, nombre, vista_desde) VALUES(?,?,?) ON CONFLICT(clave)
                         DO UPDATE SET nombre=COALESCE(excluded.nombre, nombre)""",
                      (rutina["clave"], rutina["nombre"], hora))
    c.execute("UPDATE sujetos SET en_catalogo=0")
    c.executemany("UPDATE sujetos SET en_catalogo=1 WHERE id=?", [(s,) for s in presentes])


def catalogo_unido(c) -> dict:
    """Todo lo que dicen los aparatos, junto."""
    unido = {"cosas": {}, "escenas": {}, "rutinas": {}, "automatizaciones": [], "personas": {}}
    vistas = set()
    for cuerpo, in c.execute("SELECT cuerpo FROM catalogos ORDER BY hora").fetchall():
        cat = json.loads(cuerpo)
        for campo in ("cosas", "escenas", "rutinas", "personas"):
            for x in cat[campo]:
                unido[campo][x["clave"]] = x
        for a in cat["automatizaciones"]:
            if (a["nombre"], a["resumen"]) not in vistas:
                vistas.add((a["nombre"], a["resumen"]))
                unido["automatizaciones"].append(a)
    return unido


# ---------------------------------------------------------------- borrado

def _cadenas(x):
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for v in x.values():
            yield from _cadenas(v)
    elif isinstance(x, list):
        for v in x:
            yield from _cadenas(v)


def _olvidar(c, claves: set, nombres: set) -> None:
    """Quita las sugerencias (vivas o no) y los silencios que nombran algo borrado, por su clave o su nombre."""
    claves = {k for k in claves if k}
    patrones = [re.compile(r"(?<!\w)" + re.escape(n) + r"(?!\w)") for n in nombres if n and len(n) >= 2]
    if not claves and not patrones:
        return
    for sid, cuerpo, partes in c.execute("SELECT id, cuerpo, partes FROM sugerencias").fetchall():
        datos = json.loads(cuerpo)
        trozos = set(_cadenas(datos)) | {x for parte in json.loads(partes) for x in parte.split("|")}
        texto = " ".join(str(datos.get(k) or "") for k in ("titulo", "detalle", "si"))
        if trozos & claves or any(p.search(texto) for p in patrones):
            c.execute("DELETE FROM sugerencias WHERE id=?", (sid,))
    for parte, in c.execute("SELECT parte FROM silencios").fetchall():
        if set(parte.split("|")) & claves:
            c.execute("DELETE FROM silencios WHERE parte=?", (parte,))
    preferencias.olvidar(c, claves, patrones)


def _quitar_sujetos(c, ids: set) -> tuple[set, set]:
    """Borra sujetos con todo lo suyo. Devuelve sus claves y nombres (para olvidar sugerencias)."""
    claves, nombres = set(), set()
    for sid in ids:
        fila = c.execute("SELECT clave, nombre, entidad FROM sujetos WHERE id=?", (sid,)).fetchone()
        if not fila:
            continue
        claves |= {fila[0], fila[2]}
        nombres.add(fila[1])
        for tabla in ("registros", "medidas"):
            c.execute(f"DELETE FROM {tabla} WHERE sujeto=?", (sid,))  # nombres fijos
        c.execute("DELETE FROM estados WHERE sujeto=?", (sid,))
        c.execute("DELETE FROM sujetos WHERE id=?", (sid,))
    return claves - {None}, nombres - {None}


def _sin_uso(c, ids: set) -> set:
    """De estos sujetos, los que ya no tienen registros ni están en ningún catálogo guardado."""
    en_catalogos = set()
    for cuerpo, in c.execute("SELECT cuerpo FROM catalogos"):
        cat = json.loads(cuerpo)
        en_catalogos |= {x["clave"] for campo in ("cosas", "personas") for x in cat.get(campo, [])}
    salida = set()
    for sid in ids:
        fila = c.execute("SELECT clave FROM sujetos WHERE id=?", (sid,)).fetchone()
        if fila and fila[0] not in en_catalogos and \
                c.execute("SELECT 1 FROM registros WHERE sujeto=? LIMIT 1", (sid,)).fetchone() is None:
            salida.add(sid)
    return salida


def _quitar_aparatos(c, ids: set) -> set:
    """Borra aparatos y sus catálogos. Devuelve los sujetos que solo conocían ellos."""
    conocidos = set()
    for aid in ids:
        fila = c.execute("SELECT cuerpo FROM catalogos WHERE aparato=?", (aid,)).fetchone()
        if fila:
            cat = json.loads(fila[0])
            for x in (*cat.get("cosas", []), *cat.get("personas", [])):
                s = c.execute("SELECT id FROM sujetos WHERE clave=?", (x["clave"],)).fetchone()
                if s:
                    conocidos.add(s[0])
        c.execute("DELETE FROM catalogos WHERE aparato=?", (aid,))
        c.execute("DELETE FROM aparatos WHERE id=?", (aid,))
    return conocidos


def borrar(c, tipo: str, valor, zona_casa) -> int:
    """Borra lo pedido y todo rastro suyo: sujetos, medidas, catálogos, aparatos y sugerencias que lo nombran."""
    if tipo == "todo":
        n = c.execute("SELECT (SELECT COUNT(*) FROM registros) + (SELECT COUNT(*) FROM medidas)"
                      " + (SELECT COUNT(*) FROM informes)").fetchone()[0]
        for tabla in ("registros", "medidas", "estados", "catalogos", "rutinas", "modelos", "sugerencias",
                      "silencios", "textos", "aparatos", "sujetos", "preferencias", "red_horas", "red_destinos",
                      "red_presencia", "red_avisos", "red_aparatos", "informes"):
            c.execute(f"DELETE FROM {tabla}")  # nombres fijos, no vienen de fuera
        return n
    claves, nombres = set(), set()
    if tipo == "dia":
        d = tiempo.dia_de_numero(valor)
        desde = tiempo.inicio_dia_ms(d, zona_casa)
        siguiente = tiempo.inicio_dia_ms(d + timedelta(days=1), zona_casa)  # el día puede durar 23 o 25 h
        n = c.execute("DELETE FROM registros WHERE dia=?", (valor,)).rowcount
        n += c.execute("DELETE FROM medidas WHERE hora >= ? AND hora < ?", (desde, siguiente)).rowcount
        for tabla in ("red_horas", "red_presencia", "red_avisos", "informes"):
            n += c.execute(f"DELETE FROM {tabla} WHERE hora >= ? AND hora < ?", (desde, siguiente)).rowcount
    elif tipo == "aparato":
        tocados = {s for s, in c.execute("SELECT DISTINCT sujeto FROM registros WHERE aparato=? AND sujeto IS NOT NULL",
                                          (valor,))}
        n = c.execute("DELETE FROM registros WHERE aparato=?", (valor,)).rowcount
        n += c.execute("DELETE FROM informes WHERE aparato=?", (valor,)).rowcount
        c.execute("DELETE FROM preferencias WHERE aparato=?", (valor,))
        tocados |= _quitar_aparatos(c, {valor})
        huerfanos = _sin_uso(c, tocados)
        n += c.execute(f"SELECT COUNT(*) FROM registros WHERE sujeto IN ({','.join('?' * len(huerfanos))})",
                       tuple(huerfanos)).fetchone()[0] if huerfanos else 0
        claves, nombres = _quitar_sujetos(c, huerfanos)
    else:
        aparatos = {a for a, in c.execute("SELECT DISTINCT aparato FROM registros WHERE persona=? AND aparato IS NOT NULL",
                                          (valor,))}
        tocados = {s for s, in c.execute("SELECT DISTINCT sujeto FROM registros WHERE persona=? AND sujeto IS NOT NULL",
                                          (valor,))}
        n = c.execute("DELETE FROM registros WHERE persona=?", (valor,)).rowcount
        n += c.execute("DELETE FROM informes WHERE persona=?", (valor,)).rowcount
        c.execute("DELETE FROM preferencias WHERE persona=?", (valor,))
        claves.add(valor)
        # Su nombre en los catálogos guardados, y su entrada en ellos.
        for aid, cuerpo in c.execute("SELECT aparato, cuerpo FROM catalogos").fetchall():
            cat = json.loads(cuerpo)
            suyas = [x for x in cat.get("personas", []) if x["clave"] == valor]
            if suyas:
                nombres |= {x["nombre"] for x in suyas}
                cat["personas"] = [x for x in cat["personas"] if x["clave"] != valor]
                c.execute("UPDATE catalogos SET cuerpo=? WHERE aparato=?", (json.dumps(cat, ensure_ascii=False), aid))
        # Ella misma como sujeto (persona de Home Assistant): sus registros, medidas y estado.
        propio = c.execute("SELECT id FROM sujetos WHERE clave=? OR entidad=?", (valor, valor)).fetchall()
        ids = {s for s, in propio}
        n += c.execute(f"SELECT COUNT(*) FROM registros WHERE sujeto IN ({','.join('?' * len(ids))})",
                       tuple(ids)).fetchone()[0] if ids else 0
        # Los aparatos que solo usaba ella, y lo que solo conocían ellos o solo tocaba ella.
        solo_suyos = {a for a in aparatos
                      if c.execute("SELECT 1 FROM registros WHERE aparato=? LIMIT 1", (a,)).fetchone() is None}
        tocados |= _quitar_aparatos(c, solo_suyos)
        ids |= _sin_uso(c, tocados - ids)
        k, nom = _quitar_sujetos(c, ids)
        claves |= k
        nombres |= nom
    marcar_catalogo(c, tiempo.ahora_ms())
    _olvidar(c, claves, nombres)
    # Lo calculado a partir de lo borrado se rehace esta noche; lo que está a la vista se retira.
    c.execute("DELETE FROM modelos")
    c.execute("DELETE FROM textos")
    c.execute("UPDATE sugerencias SET estado='retirada' WHERE estado='viva'")
    return n
