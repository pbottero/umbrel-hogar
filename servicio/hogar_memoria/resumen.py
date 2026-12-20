"""Estadísticas para Ajustes. Secundarias: se calculan con SQL y se guardan un minuto."""

import json
from datetime import timedelta

from . import almacen, textos, tiempo

# Lo que cuenta como «uso»: lo que hace la gente, no los cambios de estado automáticos.
USO = ("(r.grupo NOT IN ('casa', 'propuesta') OR (r.grupo = 'casa' AND r.causa IS NULL "
       "AND r.origen IN ('mano', 'voz', 'siri', 'widget', 'control')))")


def calcular(base, zona, dias: int, ahora: int | None = None) -> dict:
    """Los últimos `dias` días del calendario de la casa, hoy incluido."""
    ahora = ahora or tiempo.ahora_ms()
    desde = tiempo.inicio_dia_ms(tiempo.local(ahora, zona).date() - timedelta(days=dias - 1), zona)
    p = (desde, ahora)
    with base.leer() as c:
        total = c.execute(f"SELECT COUNT(*) FROM registros r WHERE r.hora BETWEEN ? AND ? AND {USO}", p).fetchone()[0]
        por_dia = dict(c.execute(f"SELECT r.dia, COUNT(*) FROM registros r WHERE r.hora BETWEEN ? AND ? AND {USO} "
                                 "GROUP BY r.dia", p).fetchall())
        mapa = [[0] * 24 for _ in range(7)]
        for franja, n in c.execute(f"SELECT r.franja, COUNT(*) FROM registros r WHERE r.hora BETWEEN ? AND ? AND {USO} "
                                   "GROUP BY r.franja", p):
            if 0 <= franja < 168:
                mapa[franja // 24][franja % 24] = n

        def ranking(condicion: str):
            return [{"clave": k, "nombre": n or k, "total": t} for k, n, t in c.execute(
                f"""SELECT s.clave, s.nombre, COUNT(*) FROM registros r JOIN sujetos s ON s.id = r.sujeto
                    WHERE r.hora BETWEEN ? AND ? AND {USO} AND {condicion}
                    GROUP BY r.sujeto ORDER BY 3 DESC LIMIT 20""", p)]

        cosas = ranking("r.grupo IN ('orden', 'casa')")
        rutinas = ranking("r.grupo = 'rutina'")
        escenas = ranking("r.grupo = 'escena'")
        usadas = {x["clave"] for x in rutinas}
        cat = almacen.catalogo_unido(c)
        vistas = dict(c.execute("SELECT clave, vista_desde FROM rutinas").fetchall())
        sin_uso = [{"clave": k, "nombre": v.get("nombre") or k} for k, v in cat["rutinas"].items()
                   if k not in usadas and vistas.get(k, ahora) <= desde]
        personas = [{"clave": k, "total": t} for k, t in c.execute(
            f"SELECT r.persona, COUNT(*) FROM registros r WHERE r.hora BETWEEN ? AND ? AND {USO} "
            "AND r.persona IS NOT NULL GROUP BY r.persona ORDER BY 2 DESC LIMIT 20", p)]
        aparatos = [{"id": i, "nombre": n or i, "total": t} for i, n, t in c.execute(
            f"""SELECT r.aparato, a.nombre, COUNT(*) FROM registros r LEFT JOIN aparatos a ON a.id = r.aparato
                WHERE r.hora BETWEEN ? AND ? AND {USO} AND r.aparato IS NOT NULL GROUP BY r.aparato
                ORDER BY 3 DESC LIMIT 20""", p)]
        voz = {"total": 0, "local": 0, "claude": 0, "sin_resolver": 0}
        for resuelto, n in c.execute("""SELECT json_extract(datos, '$.resuelto'), COUNT(*) FROM registros
                                        WHERE grupo = 'voz' AND hora BETWEEN ? AND ? GROUP BY 1""", p):
            voz["total"] += n
            clave = {"local": "local", "claude": "claude"}.get(resuelto, "sin_resolver")
            voz[clave] += n
        voz["no_entendido"] = [{"texto": t, "veces": n} for t, n in c.execute(
            """SELECT lower(json_extract(datos, '$.texto')), COUNT(*) FROM registros
               WHERE grupo = 'voz' AND hora BETWEEN ? AND ? AND json_extract(datos, '$.texto') IS NOT NULL
               AND (json_extract(datos, '$.resuelto') = 'no' OR json_extract(datos, '$.fallo') IS NOT NULL)
               GROUP BY 1 ORDER BY 2 DESC LIMIT 10""", p)]
        propuestas = [{"tipo": t or "otra", "vistas": v, "si": s, "no": n} for t, v, s, n in c.execute(
            """SELECT json_extract(datos, '$.fuente'), SUM(valor = 'vista'), SUM(valor = 'si'),
                      SUM(valor IN ('no', 'nunca'))
               FROM registros WHERE grupo = 'propuesta' AND hora BETWEEN ? AND ? GROUP BY 1""", p)]
        anterior = c.execute(f"SELECT COUNT(*) FROM registros r WHERE r.hora >= ? AND r.hora < ? AND {USO}",
                             (desde - (ahora - desde), desde)).fetchone()[0]
        temas = c.execute("SELECT hora, cuerpo FROM textos WHERE clave = 'voz:temas'").fetchone()

    lista_dias = []
    d, fin = tiempo.local(desde, zona).date(), tiempo.local(ahora, zona).date()
    while d <= fin:
        lista_dias.append({"dia": d.isoformat(), "total": por_dia.get(tiempo.dia_numero(d), 0)})
        d += timedelta(days=1)
    por_semana = [sum(fila) for fila in mapa]
    datos = {"total": total, "dias": dias, "cosas": cosas, "anterior": anterior,
             "dia_top": por_semana.index(max(por_semana)) if total else None}
    # Los temas de voz, si el modelo está activo, se preparan de madrugada sobre la última semana.
    if temas and dias == 7 and ahora - temas[0] < 2 * tiempo.DIA_MS:
        voz["temas"] = json.loads(temas[1])
    return {"desde": desde, "hasta": ahora, "total": total, "texto": textos.resumen(datos), "redactado": "plantilla",
            "por_dia": lista_dias, "mapa": mapa, "cosas": cosas, "rutinas": rutinas, "escenas": escenas,
            "rutinas_sin_uso": sin_uso, "personas": personas, "aparatos": aparatos, "voz": voz,
            "propuestas": propuestas}
