"""Informes: lo que se le pidió a Hogar y no salió bien, para poder ver a distancia qué pasó. Solo se guardan y se enseñan."""

import json

from . import tiempo
from .validacion import Invalido, _lista, aparato, clave, entero, hora, identificador, objeto, parrafo, texto

GUARDAR_DIAS = 90
MAXIMO = 500
MAX_CUERPO = 128 * 1024
RESULTADOS = {"error", "sin terminar"}
ORIGENES = {"app", "siri", "voz"}


def validar(v) -> dict:
    v = objeto(v, "informe", True)
    if v.get("resultado") not in RESULTADOS:
        raise Invalido("resultado no válido")
    if v.get("origen") not in ORIGENES:
        raise Invalido("origen no válido")

    def parrafos(nombre: str, maximo: int = 40, largo: int = 4000) -> list[str]:
        return [t for t in (parrafo(x, largo, nombre) for x in _lista(v.get(nombre), nombre, maximo)) if t]

    pasos = []
    for x in _lista(v.get("pasos"), "pasos", 60):
        x = objeto(x, "paso", True)
        if not isinstance(x.get("fallo"), bool):
            raise Invalido("fallo no válido")
        pasos.append({"herramienta": texto(x.get("herramienta"), 80, nombre="herramienta") or "",
                      "entrada": parrafo(x.get("entrada"), 4000, "entrada") or "",
                      "resultado": parrafo(x.get("resultado"), 4000, "resultado") or "", "fallo": x["fallo"]})
    return {
        "id": identificador(v.get("id")).lower(),
        "hora": hora(v.get("hora")),
        "ms": None if v.get("ms") is None else entero(v["ms"], 0, 86_400_000, "ms"),
        "aparato": aparato(v.get("aparato")),
        "persona": clave(v.get("persona"), "persona"),
        "sistema": texto(v.get("sistema"), 120, nombre="sistema"),
        "version": texto(v.get("version"), 40, nombre="version"),
        "origen": v["origen"],
        "resultado": v["resultado"],
        "texto": parrafo(v.get("texto"), 4000, "texto") or "",
        "casa": parrafo(v.get("casa"), 1000, "casa"),
        "notas": parrafos("notas"), "pasos": pasos, "respuestas": parrafos("respuestas"),
        "hecho": parrafos("hecho"), "errores": parrafos("errores"),
    }


def guardar(c, i: dict) -> None:
    """El mismo informe otra vez (uno que quedó a medias y luego acabó) sustituye al anterior."""
    c.execute("INSERT OR REPLACE INTO informes(id, hora, aparato, persona, cuerpo) VALUES(?,?,?,?,?)",
              (i["id"], i["hora"], i["aparato"]["id"], i["persona"], json.dumps(i, ensure_ascii=False)))
    limpiar(c)


def limpiar(c) -> None:
    c.execute("DELETE FROM informes WHERE hora < ?", (tiempo.ahora_ms() - GUARDAR_DIAS * tiempo.DIA_MS,))
    c.execute("DELETE FROM informes WHERE id NOT IN (SELECT id FROM informes ORDER BY hora DESC, id LIMIT ?)", (MAXIMO,))


def todos(c, cuantos: int = MAXIMO) -> list[dict]:
    """Enteros, del más reciente al más antiguo."""
    return [json.loads(x) for x, in c.execute("SELECT cuerpo FROM informes ORDER BY hora DESC, id LIMIT ?", (cuantos,))]


def lista(c, cuantos: int = 100) -> list[dict]:
    """Lo justo para una lista; lo demás se pide de uno en uno."""
    return [{**{k: i[k] for k in ("id", "hora", "aparato", "version", "resultado", "errores")}, "texto": i["texto"][:300]}
            for i in todos(c, cuantos)]


def uno(c, cual: str) -> dict | None:
    fila = c.execute("SELECT cuerpo FROM informes WHERE id=?", (cual.lower(),)).fetchone()
    return json.loads(fila[0]) if fila else None
