"""Lo que en casa se ha pedido cambiar de las sugerencias: callarlas, solo a ciertas horas o días, o esperar más.

Las de seguridad (agua, humo, gas) no se cambian: siempre avisan.
"""

import json

from . import tiempo
from .validacion import Invalido

MAXIMO = 200
SEGURIDAD = 3  # importancia a partir de la cual no se toca nada


def cargar(c) -> list[dict]:
    return [{"id": i, "partes": set(json.loads(p)), **json.loads(cuerpo)}
            for i, p, cuerpo in c.execute("SELECT id, partes, cuerpo FROM preferencias")]


def _suyas(prefs: list[dict], partes, claves) -> list[dict]:
    buscadas = set(partes) | {f"cosa|{k}" for k in claves if k}
    return [p for p in prefs if p["partes"] & buscadas]


def espera_ms(prefs: list[dict], partes, claves) -> int:
    """Cuánto más hay que esperar antes de proponerlo."""
    return max((p.get("espera") or 0 for p in _suyas(prefs, partes, claves)), default=0) * 60_000


def permite(prefs: list[dict], partes, claves, tipo: str, ahora: int, zona, alguien: bool | None) -> bool:
    for p in _suyas(prefs, partes, claves):
        if p.get("callar") == "siempre" or p.get("callar_hasta", 0) > ahora:
            return False
        # Una rutina se propone una vez, para crearla: la hora o quién hay en ese momento no dicen nada.
        if tipo in ("ahora", "raro") and p.get("solo") and not _toca(p["solo"], ahora, zona, alguien):
            return False
    return True


def _toca(solo: dict, ahora: int, zona, alguien: bool | None) -> bool:
    local = tiempo.local(ahora, zona)
    dia = local.isoweekday()
    if "desde" in solo:
        minuto, desde, hasta = local.hour * 60 + local.minute, solo["desde"], solo["hasta"]
        if desde <= hasta:
            dentro = desde <= minuto < hasta
        else:  # pasa la medianoche: de madrugada aún cuenta como la noche del día anterior
            dentro = minuto >= desde or minuto < hasta
            if minuto < hasta:
                dia = dia - 1 or 7
        if not dentro:
            return False
    if solo.get("dias") and dia not in solo["dias"]:
        return False
    # Sin saber si hay alguien, se calla.
    return not solo.get("casa") or (alguien is not None and alguien == (solo["casa"] == "alguien"))


def guardar(c, sid: str, r: dict, ahora: int) -> bool:
    fila = c.execute("SELECT tipo, importancia, partes, cuerpo FROM sugerencias WHERE id=?", (sid,)).fetchone()
    if fila is None:
        return False
    tipo, importancia, suyas, cuerpo = fila[0], fila[1], json.loads(fila[2]), json.loads(fila[3])
    if importancia >= SEGURIDAD:
        raise Invalido("los avisos de seguridad no se cambian")
    if tipo not in ("ahora", "raro") and not r["callar"]:
        raise Invalido("una rutina solo se puede callar")
    partes, sujetos = suyas, set()
    if r["alcance"] == "cosa" and cuerpo.get("sujetos"):
        sujetos = set(cuerpo["sujetos"])
        partes = [f"cosa|{k}" for k in cuerpo["sujetos"]]
    partes = json.dumps(sorted(partes))
    datos = {k: r[k] for k in ("solo", "espera") if r[k]}
    if r["callar"] == "siempre":
        datos["callar"] = "siempre"
    elif r["callar"]:
        datos["callar_hasta"] = ahora + r["callar"] * tiempo.DIA_MS
    c.execute("DELETE FROM preferencias WHERE partes=? OR id=?", (partes, r["id"]))  # manda lo último que se pide
    if c.execute("SELECT COUNT(*) FROM preferencias").fetchone()[0] >= MAXIMO:
        raise Invalido("demasiados cambios guardados")
    c.execute("INSERT INTO preferencias(id, hora, partes, cuerpo, titulo, nota, aparato, persona) VALUES(?,?,?,?,?,?,?,?)",
              (r["id"], ahora, partes, json.dumps(datos), cuerpo["titulo"], r["nota"],
               r["aparato"]["id"] if r["aparato"] else None, r["persona"]))
    if not r["callar"]:
        _reabrir(c, suyas)  # se quiere seguir viéndola, pero de otra manera
    for otra, su_cuerpo in c.execute("SELECT id, cuerpo FROM sugerencias WHERE estado='viva' AND importancia < ?",
                                     (SEGURIDAD,)).fetchall():
        if otra == sid or (r["callar"] and sujetos & set(json.loads(su_cuerpo).get("sujetos", []))):
            c.execute("UPDATE sugerencias SET estado='retirada' WHERE id=?", (otra,))
    return True


def quitar(c, cual: str) -> bool:
    """Quita un cambio, o vuelve a dejar que salga una sugerencia que se calló."""
    fila = c.execute("SELECT partes FROM preferencias WHERE id=?", (cual,)).fetchone()
    if fila:
        c.execute("DELETE FROM preferencias WHERE id=?", (cual,))
    else:
        fila = c.execute("SELECT partes FROM sugerencias WHERE id=?", (cual,)).fetchone()
        if fila is None:
            return False
    _reabrir(c, json.loads(fila[0]))
    return True


def _reabrir(c, partes) -> None:
    for parte in partes:
        c.execute("UPDATE silencios SET hasta=0, nunca=0 WHERE parte=?", (parte,))


def lista(c) -> dict:
    motivos = {}
    for texto, in c.execute("SELECT datos FROM registros WHERE grupo='propuesta' AND json_extract(datos, '$.motivo') "
                            "IS NOT NULL ORDER BY hora DESC LIMIT 50"):
        d = json.loads(texto)
        motivos.setdefault(d.get("sugerencia"), d["motivo"])
    calladas = {p for p, in c.execute("SELECT parte FROM silencios WHERE nunca = 1")}
    contestadas, claves = [], set()
    for i, clave, tipo, respuesta, hora, cuerpo, partes in c.execute(
            "SELECT id, clave, tipo, respuesta, respondida, cuerpo, partes FROM sugerencias "
            "WHERE respuesta IN ('no', 'nunca') ORDER BY respondida DESC LIMIT 200"):
        # De la misma idea, la última vez que se contestó. Las calladas para siempre salen aunque sean antiguas.
        callada = bool(calladas & set(json.loads(partes)))
        if clave in claves or (len(contestadas) >= 20 and not callada):
            continue
        claves.add(clave)
        contestadas.append({"id": i, "tipo": tipo, "titulo": json.loads(cuerpo)["titulo"], "respuesta": respuesta,
                            "hora": hora, "callada": callada, **({"motivo": motivos[i]} if i in motivos else {})})
    cambios = [{"id": i, "titulo": t, "nota": n, "hora": h}
               for i, t, n, h in c.execute("SELECT id, titulo, nota, hora FROM preferencias ORDER BY hora DESC")]
    return {"preferencias": cambios, "contestadas": contestadas}


def olvidar(c, claves: set, patrones: list) -> None:
    for i, partes, titulo, nota in c.execute("SELECT id, partes, titulo, nota FROM preferencias").fetchall():
        if {x for p in json.loads(partes) for x in p.split("|")} & claves or \
                any(p.search(f"{titulo} {nota or ''}") for p in patrones):
            c.execute("DELETE FROM preferencias WHERE id=?", (i,))
