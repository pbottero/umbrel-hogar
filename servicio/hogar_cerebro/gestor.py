"""Qué sugerencias se enseñan, cuándo, cuántas, y cómo aprende de las respuestas. Mejor callar que cansar.

- Continuo y barato (cada minuto): `ahora` y `raro`, con modelos calculados de madrugada.
- De madrugada: análisis completo para `rutina` y `cambio`, copia de la base y textos del modelo.
"""

import json
import re
import uuid

from . import almacen, detectores, historial, modelo as modelo_, preferencias, reglas, textos, tiempo
from .detectores import Candidato

MAX_VIVAS = 3
MAX_NUEVAS_DIA = 4
MAX_AVISOS_DIA = 3
SILENCIO_NO_DIAS = [3, 7, 21, 60, 180]
NO_UTIL = 3  # «No es útil» pesa como tres «Ahora no»: calla 21 días
CADUCA = {"ahora": 90 * 60_000, "raro": 12 * 3_600_000, "rutina": 7 * tiempo.DIA_MS, "cambio": 7 * tiempo.DIA_MS}
REPETIR = {"ahora": 20 * 3_600_000, "raro": 12 * 3_600_000, "rutina": 7 * tiempo.DIA_MS, "cambio": 7 * tiempo.DIA_MS}
SEGURIDAD = {"moisture", "smoke", "gas", "carbon_monoxide"}


class Gestor:
    def __init__(self, memoria):
        self.m = memoria
        self._ajustes: dict = {}
        self._ultimo_raro_lento = 0
        self._lentos: list = []

    @property
    def base(self):
        return self.m.base

    # ---------------------------------------------------------------- exigencia que aprende
    def calcular_ajustes(self) -> None:
        """Con muchos «no» se exige más; con «sí», algo menos. Por tipo de sugerencia, últimos 90 días."""
        desde = tiempo.ahora_ms() - 90 * tiempo.DIA_MS
        cuenta: dict = {}
        with self.base.leer() as c:
            for tipo, respuesta in c.execute("SELECT tipo, respuesta FROM sugerencias WHERE respondida >= ? "
                                             "AND respuesta IS NOT NULL", (desde,)):
                cuenta.setdefault(tipo, []).append(respuesta)
        self._ajustes = {}
        for tipo, rs in cuenta.items():
            n = len(rs)
            if n < 3:
                continue
            no = sum(r in ("no", "nunca") for r in rs) / n
            caducadas = rs.count("caducada") / n
            si = rs.count("si") / n
            self._ajustes[tipo] = max(-0.05, min(0.2, 0.25 * no + 0.1 * caducadas - 0.1 * si))

    def exigencia(self, tipo_cosa: str | None, tipo_sugerencia: str) -> float:
        return reglas.exigencia(tipo_cosa, self._ajustes.get(tipo_sugerencia, 0.0))

    # ---------------------------------------------------------------- de madrugada
    def noche(self) -> None:
        ahora = tiempo.ahora_ms()
        zona = self.m.zona()
        self.calcular_ajustes()
        h = historial.cargar(self.base, zona, 90, ahora)
        res = detectores.analizar(h, self.exigencia)
        with self.base.leer() as c:
            filas = c.execute("SELECT sujeto, metrica, hora, valor FROM medidas WHERE hora >= ?",
                              (ahora - 28 * tiempo.DIA_MS,)).fetchall()
            rutinas = c.execute("SELECT clave, nombre, vista_desde FROM rutinas").fetchall()
            usos = dict(c.execute("""SELECT s.clave, MAX(r.hora) FROM registros r JOIN sujetos s ON s.id = r.sujeto
                                     WHERE r.grupo = 'rutina' GROUP BY s.clave""").fetchall())
            primero_app = c.execute("SELECT MIN(hora) FROM registros WHERE aparato IS NOT NULL").fetchone()[0]
        normales = detectores.normales(filas, zona)
        latidos = _latidos(filas)
        candidatos = res["candidatos"] + detectores.rutinas_sin_uso(rutinas, usos, primero_app, ahora)
        with self.base.escribir() as c:
            for clave, valor in (("habitos", res["habitos"]), ("salir", res["salir"]), ("duraciones", res["duraciones"]),
                                 ("normales", normales), ("latidos", latidos)):
                c.execute("INSERT INTO modelos(clave, cuerpo) VALUES(?, ?) ON CONFLICT(clave) DO UPDATE SET "
                          "cuerpo=excluded.cuerpo", (clave, json.dumps(valor)))
        candidatos = [x for x in candidatos if not self._silenciada(x.partes, ahora) and not self._automatizada(x)]
        candidatos = self._permitidas(candidatos, ahora)
        candidatos = self._ordenar(candidatos)
        self._preparar_textos(candidatos[:3], res["habitos"])
        self.publicar(candidatos, ahora)

    def _automatizada(self, c: Candidato) -> bool:
        """Si una automatización que la app conoce ya lo hace, no se propone."""
        with self.base.leer() as con:
            cat = almacen.catalogo_unido(con)
        textos_auto = [reglas.plano(a["nombre"] + " " + a["resumen"]) for a in cat["automatizaciones"]]
        nombres = [reglas.plano(n) for n in c.datos.get("nombres", [])]
        if c.clase in ("salir", "llegar"):
            claves = ("se vaya", "al salir", "ultimo", "ultima") if c.clase == "salir" else ("llegue", "al llegar")
            return any(any(k in t for k in claves) and (any(n in t for n in nombres) or "todo" in t) for t in textos_auto)
        if c.clase == "hora":
            reloj = c.datos["minuto"] % 1440
            for t in textos_auto:
                if all(n in t for n in nombres):
                    for hh, mm in _relojes(t):
                        if abs(hh * 60 + mm - reloj) <= 45:
                            return True
        return False

    @staticmethod
    def _ordenar(cands: list[Candidato]) -> list[Candidato]:
        """Siempre en código: primero lo importante y luego lo más probado."""
        return sorted(cands, key=lambda x: (-x.importancia, -x.fuerza, -(x.veces / x.de if x.de else 0)))

    def _preparar_textos(self, cands: list[Candidato], habitos: list[dict]) -> None:
        """Si el modelo está activo, reescribe de madrugada los textos de las ideas ya elegidas."""
        if not self.m.modelo:
            return
        with self.base.leer() as c:
            todos = [n for n, in c.execute("SELECT nombre FROM sujetos WHERE nombre IS NOT NULL")]
            todos += [n for n, in c.execute("SELECT nombre FROM rutinas WHERE nombre IS NOT NULL")]
        ideas = list(cands)
        for hab in habitos[:10]:
            ideas.append(Candidato(tipo="ahora", clase="hora", partes=[hab["parte"]], sujetos=[hab["sid"]],
                                   accion=hab["accion"], valor=hab["valor"], veces=hab["veces"], de=hab["de"],
                                   datos={"minuto": hab["minuto"], "conjunto": hab["conjunto"], "nombres": [hab["nombre"]]}))
        for c in ideas:
            plantilla = textos.redactar(c)
            datos = {**textos.para_modelo(c), "plantilla": {"titulo": plantilla["titulo"], "detalle": plantilla["detalle"]}}
            r = modelo_.validar_redaccion(self.m.modelo.json(modelo_.SISTEMA_SUGERENCIA, datos, modelo_.ESQUEMA_TEXTO),
                                          c, plantilla, todos)
            if r:
                with self.base.escribir() as con:
                    con.execute("INSERT INTO textos(clave, hora, cuerpo) VALUES(?,?,?) ON CONFLICT(clave) DO UPDATE "
                                "SET hora=excluded.hora, cuerpo=excluded.cuerpo",
                                (c.clave, tiempo.ahora_ms(), json.dumps({**r, "huella": _huella(c)})))

    # ---------------------------------------------------------------- continuo
    def tick(self) -> None:
        ahora = tiempo.ahora_ms()
        self._caducar(ahora)
        cands = self._permitidas(self._ahora(ahora) + self._raros(ahora), ahora)
        self._resolver(ahora, cands)
        self.publicar(cands, ahora)
        self._al_dia(cands)
        self.avisar(ahora)

    def _permitidas(self, cands: list[Candidato], ahora: int) -> list[Candidato]:
        """Las que respetan lo que en casa se ha pedido cambiar. Las de seguridad salen siempre."""
        with self.base.leer() as c:
            prefs = preferencias.cargar(c)
            if not prefs:
                return cands
            estados, cosas = self._estados(c), self._cosas(c)
        zona, alguien = self.m.zona(), self._alguien(estados, cosas)
        return [x for x in cands if x.importancia >= preferencias.SEGURIDAD or preferencias.permite(
            prefs, x.partes, [cosas[s][1] for s in x.sujetos if s in cosas], x.tipo, ahora, zona, alguien)]

    def _modelos(self) -> dict:
        with self.base.leer() as c:
            return {k: json.loads(v) for k, v in c.execute("SELECT clave, cuerpo FROM modelos")}

    def _estados(self, c) -> dict:
        return {s: (v, d, h) for s, v, d, h in c.execute("SELECT sujeto, valor, desde, hora FROM estados")}

    def _cosas(self, c) -> dict:
        return {f[0]: f for f in c.execute("SELECT id, clave, nombre, habitacion, tipo, clase, puede, en_catalogo, "
                                           "callado_desde, entidad FROM sujetos")}

    def _alguien(self, estados: dict, cosas: dict) -> bool | None:
        personas = [s for s, f in cosas.items() if f[4] == "person" or (f[9] or "").startswith("person.")]
        valores = [estados[s][0] for s in personas if s in estados]
        if not personas or len(valores) < len(personas):
            return None
        return any(v == "home" for v in valores)

    def _ahora(self, ahora: int) -> list[Candidato]:
        zona = self.m.zona()
        mod = self._modelos()
        with self.base.leer() as c:
            estados, cosas, prefs = self._estados(c), self._cosas(c), preferencias.cargar(c)
        alguien = self._alguien(estados, cosas)
        hoy, minuto = tiempo.dia_logico(ahora, zona)
        salida = []
        for hab in mod.get("habitos", []):
            sid = hab["sid"]
            espera = preferencias.espera_ms(prefs, [hab["parte"]], [cosas[sid][1]] if sid in cosas else []) // 60_000
            if not detectores.aplicable_hoy(hab["conjunto"], hoy) or not 25 <= minuto - hab["minuto"] - espera <= 75:
                continue
            est = estados.get(sid)
            inicio = tiempo.ms_de(hoy, hab["minuto"] - detectores.PRUEBA_MIN, zona)
            if est is None or est[0] == hab["valor"] or est[2] >= inicio or sid not in cosas:
                continue  # ya está así, o se ha tocado hace poco
            if hab["valor"] == "on" and alguien is False:
                continue
            salida.append(Candidato(
                tipo="ahora", clase="hora", partes=[hab["parte"]], sujetos=[sid], accion=hab["accion"],
                valor=hab["valor"], veces=hab["veces"], de=hab["de"], fuerza=hab["fuerza"],
                datos={"minuto": hab["minuto"], "conjunto": hab["conjunto"], "nombres": [cosas[sid][2] or cosas[sid][1]],
                       "caduca": tiempo.ms_de(hoy, hab["minuto"] + 90 + espera, zona)}))
        # La casa se ha quedado vacía y sigue encendido lo que se suele apagar al salir.
        if alguien is False:
            ultima_salida = max((estados[s][1] for s, f in cosas.items() if f[4] == "person" and s in estados), default=0)
            fuera = ahora - ultima_salida
            if 5 * 60_000 <= fuera <= 6 * 3_600_000:
                for x in mod.get("salir", []):
                    est = estados.get(x["sid"])
                    if est and est[0] not in (x["valor"], "off", "closed") and x["sid"] in cosas:
                        clave = cosas[x["sid"]][1]
                        espera = preferencias.espera_ms(prefs, [f"ahora-salir|{clave}"], [clave])
                        if not 5 * 60_000 <= fuera - espera <= 2 * 3_600_000:
                            continue
                        salida.append(Candidato(
                            tipo="ahora", clase="salir", partes=[f"ahora-salir|{clave}"],
                            sujetos=[x["sid"]], accion=x["accion"], valor=x["valor"], fuerza=x["fuerza"],
                            datos={"nombres": [cosas[x["sid"]][2] or cosas[x["sid"]][1]],
                                   "caduca": ultima_salida + 2 * 3_600_000 + espera}))
        return salida

    def _raros(self, ahora: int) -> list[Candidato]:
        mod = self._modelos()
        with self.base.leer() as c:
            estados, cosas, prefs = self._estados(c), self._cosas(c), preferencias.cargar(c)
        alguien = self._alguien(estados, cosas)
        salida = []
        for sid_texto, d in mod.get("duraciones", {}).items():
            sid = int(sid_texto)
            est, f = estados.get(sid), cosas.get(sid)
            if not est or not f or est[0] not in ("on", "open"):
                continue
            lleva = ahora - est[1]
            if not d["limite"] + preferencias.espera_ms(prefs, [f"duracion|{f[1]}"], [f[1]]) < lleva < 10 * tiempo.DIA_MS:
                continue
            orden = reglas.accion(f[4], f[5], f[2], "off", json.loads(f[6]) if f[6] else []) if f[7] else None
            vacia = alguien is False
            salida.append(Candidato(
                tipo="raro", clase="duracion", partes=[f"duracion|{f[1]}"], sujetos=[sid], accion=orden,
                valor="off" if orden else None, fuerza=0.7, importancia=2 if (vacia and f[4] == "binary_sensor") else 1,
                datos={"nombres": [f[2] or f[1]], "lleva": lleva, "normal": d["normal"], "vacia": vacia}))
        for sid, (valor, desde, _) in estados.items():
            f = cosas.get(sid)
            if f and f[4] == "binary_sensor" and f[5] in SEGURIDAD and valor == "on" and ahora - desde < 30 * 60_000:
                salida.append(Candidato(tipo="raro", clase="seguridad", partes=[f"seguridad|{f[1]}|{desde}"],
                                        sujetos=[sid], fuerza=1.0, importancia=3,
                                        datos={"nombres": [f[2] or f[1]], "sensor": f[5]}))
        # Lo más caro (medidas y sensores callados), cada 10 minutos.
        if ahora - self._ultimo_raro_lento >= 10 * 60_000:
            self._ultimo_raro_lento = ahora
            self._lentos = self._raros_lentos(ahora, mod, cosas)
        return salida + self._lentos

    def _raros_lentos(self, ahora: int, mod: dict, cosas: dict) -> list[Candidato]:
        zona, salida = self.m.zona(), []
        with self.base.leer() as c:
            recientes = c.execute("SELECT sujeto, metrica, hora, valor FROM medidas WHERE hora >= ? ORDER BY hora",
                                  (ahora - 3 * 3_600_000,)).fetchall()
            ultimas = dict(c.execute("SELECT sujeto, MAX(hora) FROM medidas WHERE hora >= ? GROUP BY sujeto",
                                     (ahora - 30 * tiempo.DIA_MS,)).fetchall())
        series: dict = {}
        for sid, metrica, hora, valor in recientes:
            series.setdefault((sid, metrica), []).append((hora, valor))
        hora_local = tiempo.local(ahora, zona).hour
        for clave, normal in mod.get("normales", {}).items():
            sid_texto, metrica = clave.split("|")
            sid, f = int(sid_texto), cosas.get(int(sid_texto))
            serie = series.get((sid, metrica), [])
            if not f or not serie:
                continue
            if metrica == "power":
                altos = [v for h, v in serie if h >= ahora - 3_600_000]
                previos = [v for h, v in serie if h < ahora - 3_600_000]
                if previos and altos and min(altos + previos[-1:]) > normal["p99"] * 1.2:
                    salida.append(self._valor(f, metrica, altos[-1], normal["p99"]))
                continue
            n = normal[hora_local] if isinstance(normal, list) else None
            ultimos = [v for h, v in serie if h >= ahora - 3_600_000][-2:]
            if n and len(ultimos) == 2 and all(detectores.fuera_de_lo_normal(n, metrica, v) for v in ultimos):
                salida.append(self._valor(f, metrica, ultimos[-1], n[0]))
        if self.m.ha_conectado_desde() and ahora - self.m.ha_conectado_desde() > 2 * 3_600_000:
            for sid_texto, latido in mod.get("latidos", {}).items():
                sid, f = int(sid_texto), cosas.get(int(sid_texto))
                ultima = ultimas.get(sid)
                # Una batería puede pasar semanas con la misma cifra: si se va de verdad, Home Assistant lo dice (`callado_desde`).
                if f and f[5] != "battery" and ultima and ahora - ultima > max(tiempo.DIA_MS, 3 * latido):
                    salida.append(Candidato(tipo="raro", clase="callado", partes=[f"callado|{f[1]}"], sujetos=[sid],
                                            fuerza=0.6, datos={"nombres": [f[2] or f[1]], "lleva": ahora - ultima}))
            for sid, f in cosas.items():
                if f[8] and ahora - f[8] > tiempo.DIA_MS:
                    salida.append(Candidato(tipo="raro", clase="callado", partes=[f"callado|{f[1]}"], sujetos=[sid],
                                            fuerza=0.6, datos={"nombres": [f[2] or f[1]], "lleva": ahora - f[8]}))
        return salida

    def _valor(self, f, metrica: str, valor: float, normal: float) -> Candidato:
        importancia = 2 if metrica == "temperature" and (valor >= 40 or valor <= 5) else 1
        return Candidato(tipo="raro", clase="valor", partes=[f"valor|{f[1]}|{metrica}"], sujetos=[f[0]], fuerza=0.6,
                         importancia=importancia,
                         datos={"nombres": [f[2] or f[1]], "habitacion": f[3], "metrica": metrica,
                                "valor": round(valor, 1), "normal": round(normal, 1)})

    # ---------------------------------------------------------------- publicar
    def _silenciada(self, partes: list, ahora: int) -> bool:
        marcas = ",".join("?" * len(partes))
        with self.base.leer() as c:
            return c.execute(f"SELECT 1 FROM silencios WHERE parte IN ({marcas}) AND (nunca = 1 OR hasta > ?) LIMIT 1",
                             (*partes, ahora)).fetchone() is not None

    def publicar(self, cands: list[Candidato], ahora: int) -> list[str]:
        zona = self.m.zona()
        hoy = tiempo.inicio_dia_ms(tiempo.local(ahora, zona).date(), zona)
        with self.base.leer() as c:
            vivas = c.execute("SELECT id, clave, importancia, partes FROM sugerencias WHERE estado='viva'").fetchall()
            sujetos_vivos = {s for (cuerpo,) in c.execute("SELECT cuerpo FROM sugerencias WHERE estado='viva'")
                             for s in json.loads(cuerpo).get("sujetos", [])}
            de_hoy = c.execute("SELECT tipo, importancia FROM sugerencias WHERE creada >= ?", (hoy,)).fetchall()
        partes_vivas = {p for v in vivas for p in json.loads(v[3])}
        nuevas = sum(1 for t, i in de_hoy if i < 3)
        largas = sum(1 for t, i in de_hoy if t in ("rutina", "cambio"))
        creadas = []
        for cand in sorted(cands, key=lambda x: (-x.importancia, -x.fuerza)):
            if cand.clave in {v[1] for v in vivas} or partes_vivas & set(cand.partes):
                continue
            if self._silenciada(cand.partes, ahora) or self._reciente(cand, ahora):
                continue
            claves = {self._clave_sujeto(s) for s in cand.sujetos}
            if cand.importancia < 3 and claves & sujetos_vivos:
                continue  # una sola sugerencia viva por cosa
            if cand.importancia < 3:
                if nuevas >= MAX_NUEVAS_DIA or len(vivas) >= MAX_VIVAS:
                    continue
                if cand.tipo in ("rutina", "cambio") and largas >= 1:
                    continue
            elif len(vivas) >= MAX_VIVAS:
                sustituible = sorted((v for v in vivas if v[2] < 3), key=lambda v: v[2])
                if not sustituible:
                    continue
                with self.base.escribir() as c:
                    c.execute("UPDATE sugerencias SET estado='retirada' WHERE id=?", (sustituible[0][0],))
                vivas.remove(sustituible[0])
            sid = self._crear(cand, ahora)
            if sid is None:
                continue
            creadas.append(sid)
            vivas.append((sid, cand.clave, cand.importancia, json.dumps(cand.partes)))
            partes_vivas |= set(cand.partes)
            sujetos_vivos |= claves
            nuevas += cand.importancia < 3
            largas += cand.tipo in ("rutina", "cambio")
        return creadas

    def _clave_sujeto(self, sid: int) -> str | None:
        with self.base.leer() as c:
            fila = c.execute("SELECT clave FROM sujetos WHERE id=?", (sid,)).fetchone()
        return fila[0] if fila else None

    def _reciente(self, cand: Candidato, ahora: int) -> bool:
        with self.base.leer() as c:
            return c.execute("SELECT 1 FROM sugerencias WHERE clave=? AND creada > ? LIMIT 1",
                             (cand.clave, ahora - REPETIR[cand.tipo])).fetchone() is not None

    def _crear(self, cand: Candidato, ahora: int) -> str | None:
        with self.base.leer() as c:
            cosas = {f[0]: f for f in c.execute("SELECT id, clave, nombre, tipo, clase FROM sujetos")}
            guardado = c.execute("SELECT cuerpo FROM textos WHERE clave=?", (cand.clave,)).fetchone()
        acciones = []
        if cand.accion:
            for sid in cand.sujetos:
                f = cosas.get(sid)
                if not f or not reglas.accion_segura(cand.accion, f[3], f[4], f[2]):
                    return None  # nunca se publica una acción que no pase las reglas
                acciones.append({"sujeto": f[1], "orden": cand.accion})
        texto = textos.redactar(cand)
        redactada = "plantilla"
        if guardado:
            g = json.loads(guardado[0])
            if g.get("huella") == _huella(cand):
                texto = {**texto, "titulo": g["titulo"], "detalle": g["detalle"]}
                redactada = "modelo"
        sid_nuevo = str(uuid.uuid4())
        cuerpo = {"id": sid_nuevo, "clave": cand.clave, "tipo": cand.tipo, "titulo": texto["titulo"],
                  "detalle": texto["detalle"], "si": texto["si"], "importancia": cand.importancia,
                  "sujetos": [cosas[s][1] for s in cand.sujetos if s in cosas]}
        if acciones:
            cuerpo["acciones"] = acciones
        if cand.tipo == "rutina" and cand.rutina:
            cuerpo["rutina"] = cand.rutina
        if cand.de:
            cuerpo["pruebas"] = {"veces": cand.veces, "de": cand.de, **({"desde": cand.desde} if cand.desde else {})}
        caduca = cand.datos.get("caduca") or ahora + CADUCA[cand.tipo]
        cuerpo.update({"creada": ahora, "caduca": caduca, "redactada": redactada})
        with self.base.escribir() as c:
            c.execute("""INSERT INTO sugerencias(id, clave, tipo, importancia, cuerpo, partes, creada, caduca, estado)
                         VALUES(?,?,?,?,?,?,?,?, 'viva')""",
                      (sid_nuevo, cand.clave, cand.tipo, cand.importancia, json.dumps(cuerpo, ensure_ascii=False),
                       json.dumps(cand.partes), ahora, caduca))
        return sid_nuevo

    def _caducar(self, ahora: int) -> None:
        with self.base.escribir() as c:
            c.execute("UPDATE sugerencias SET estado='caducada' WHERE estado='viva' AND caduca <= ?", (ahora,))

    def _resolver(self, ahora: int, cands: list[Candidato]) -> None:
        """Las de `ahora` y `raro` que ya no aplican (alguien lo apagó, volvió a lo normal) se retiran solas."""
        vigentes = {x.clave for x in cands}
        with self.base.escribir() as c:
            for sid, clave in c.execute("SELECT id, clave FROM sugerencias WHERE estado='viva' AND tipo IN ('ahora', 'raro') "
                                        "AND importancia < 3").fetchall():
                if clave not in vigentes:
                    c.execute("UPDATE sugerencias SET estado='resuelta' WHERE id=?", (sid,))

    def _al_dia(self, cands: list[Candidato]) -> None:
        """Lo que se quedó encendido de madrugada se avisa por la mañana: dice las horas que lleva entonces, no las de cuando se vio."""
        lleva = {x.clave: textos.redactar(x) for x in cands if x.clase == "duracion"}
        if not lleva:
            return
        with self.base.escribir() as c:
            for sid, clave, cuerpo in c.execute("SELECT id, clave, cuerpo FROM sugerencias WHERE estado='viva' AND avisada IS NULL "
                                                "AND respuesta IS NULL AND tipo='raro'").fetchall():
                s = json.loads(cuerpo)
                if clave in lleva and s["titulo"] != lleva[clave]["titulo"]:
                    s.update({"titulo": lleva[clave]["titulo"], "detalle": lleva[clave]["detalle"], "redactada": "plantilla"})
                    c.execute("UPDATE sugerencias SET cuerpo=? WHERE id=?", (json.dumps(s, ensure_ascii=False), sid))

    # ---------------------------------------------------------------- respuestas y avisos
    def responder(self, sid: str, r: dict) -> bool:
        ahora = tiempo.ahora_ms()
        with self.base.escribir() as c:
            fila = c.execute("SELECT tipo, clave, partes, estado, respuesta FROM sugerencias WHERE id=?", (sid,)).fetchone()
            if fila is None:
                return False
            tipo, clave, partes, _, previa = fila
            if previa and previa != "vista":
                return True  # ya contestada en otro aparato
            if r["respuesta"] == "vista":
                c.execute("UPDATE sugerencias SET respuesta='vista' WHERE id=?", (sid,))
            else:
                c.execute("UPDATE sugerencias SET respuesta=?, respondida=?, estado='contestada' WHERE id=?",
                          (r["respuesta"], ahora, sid))
                for parte in json.loads(partes):
                    self._aprender(c, parte, tipo, r["respuesta"], ahora, r.get("util", True))
            # Queda apuntada como un registro de `propuesta`, igual que las que manda la app.
            dia, franja = tiempo.dia_y_franja(r["hora"], self.m.zona())
            ap = r.get("aparato")
            c.execute("""INSERT OR IGNORE INTO registros(id, hora, llegada, dia, franja, aparato, persona, grupo, accion,
                         sujeto, valor, origen, datos) VALUES(?,?,?,?,?,?,?,'propuesta','responder',?,?,'mano',?)""",
                      (r["id"].lower(), r["hora"], ahora, dia, franja, ap["id"] if ap else None, r.get("persona"),
                       almacen.sujeto_por_clave(c, clave[:200]), r["respuesta"],
                       json.dumps({"fuente": "memoria", "tipo": tipo, "sugerencia": sid,
                                   **({} if r.get("util", True) else {"util": False}),
                                   **({"motivo": r["motivo"]} if r.get("motivo") else {})}, ensure_ascii=False)))
        return True

    def _aprender(self, c, parte: str, tipo: str, respuesta: str, ahora: int, util: bool = True) -> None:
        fila = c.execute("SELECT noes, sies FROM silencios WHERE parte=?", (parte,)).fetchone() or (0, 0)
        noes, sies, hasta, nunca = fila[0], fila[1], 0, 0
        if respuesta == "no":
            noes = noes + 1 if util else max(noes + 1, NO_UTIL)
            hasta = ahora + SILENCIO_NO_DIAS[min(int(noes) - 1, len(SILENCIO_NO_DIAS) - 1)] * tiempo.DIA_MS
        elif respuesta == "nunca":
            nunca = 1
        elif respuesta == "si":
            sies += 1
            # Lo que no da señales no se arregla en un día: enterado es enterado.
            corto = tipo in ("ahora", "raro") and not parte.startswith("callado|")
            hasta = ahora + (20 * 3_600_000 if corto else 30 * tiempo.DIA_MS)
        elif respuesta == "caducada":
            noes += 0.25
            hasta = ahora + tiempo.DIA_MS
        c.execute("""INSERT INTO silencios(parte, hasta, noes, sies, nunca) VALUES(?,?,?,?,?) ON CONFLICT(parte) DO UPDATE SET
                     hasta=excluded.hasta, noes=excluded.noes, sies=excluded.sies, nunca=MAX(nunca, excluded.nunca)""",
                  (parte, hasta, noes, sies, nunca))

    def avisar(self, ahora: int) -> None:
        """Aviso al móvil con Hogar cerrada: como mucho 3 al día (sin contar seguridad) y nunca de madrugada."""
        zona = self.m.zona()
        local = tiempo.local(ahora, zona)
        hoy = tiempo.inicio_dia_ms(local.date(), zona)
        silencio = local.hour < 9 or (local.hour * 60 + local.minute) >= 22 * 60 + 30
        with self.base.leer() as c:
            enviados = c.execute("SELECT COUNT(*) FROM sugerencias WHERE avisada >= ? AND importancia < 3",
                                 (hoy,)).fetchone()[0]
            detectores_ = {f[0] for f in c.execute("SELECT clave, clase FROM sujetos") if f[1] in SEGURIDAD}
            pendientes = c.execute("SELECT id, tipo, importancia, cuerpo, creada FROM sugerencias WHERE estado='viva' "
                                   "AND avisada IS NULL AND respuesta IS NULL ORDER BY importancia DESC, creada").fetchall()
        for sid, tipo, importancia, cuerpo, creada in pendientes:
            s = json.loads(cuerpo)
            # Lo que no da señales se ve en la app; al móvil, solo si es un detector (humo, gas, agua…).
            if s.get("clave", "").startswith("callado|") and not detectores_ & set(s.get("sujetos", [])):
                continue
            if importancia < 3:
                if silencio or enviados >= MAX_AVISOS_DIA:
                    continue
                if tipo in ("ahora", "raro") and ahora - creada < 2 * 60_000:
                    continue  # se da un margen por si ya se ve en la app
                if tipo in ("rutina", "cambio") and not 18 <= local.hour < 21:
                    continue
            if self.m.avisar({"clave": f"sugerencia:{sid}", "titulo": s["titulo"], "cuerpo": s["detalle"],
                              "categoria": "seguridad" if importancia >= 3 else "ideas", "urgente": importancia >= 3}):
                with self.base.escribir() as c:
                    c.execute("UPDATE sugerencias SET avisada=? WHERE id=?", (ahora, sid))
                enviados += importancia < 3

    def vivas(self) -> list[dict]:
        with self.base.leer() as c:
            filas = c.execute("SELECT cuerpo FROM sugerencias WHERE estado='viva' ORDER BY importancia DESC, creada").fetchall()
        return [json.loads(f[0]) for f in filas]


def _huella(c: Candidato) -> str:
    return json.dumps([c.clave, c.veces, c.de, c.datos.get("minuto"), c.datos.get("conjunto")])


def _relojes(texto: str):
    for m in re.finditer(r"\b(\d{1,2})[:.](\d{2})\b", texto):
        hh, mm = int(m.group(1)), int(m.group(2))
        if hh < 24 and mm < 60:
            yield hh, mm


def _latidos(filas: list) -> dict:
    """Hueco más largo normal entre medidas de cada sensor (para saber cuándo se ha callado)."""
    por: dict = {}
    for sid, _, hora, _ in filas:
        por.setdefault(sid, []).append(hora)
    salida = {}
    for sid, horas in por.items():
        horas.sort()
        huecos = sorted(b - a for a, b in zip(horas, horas[1:]))
        if len(huecos) >= 50:
            salida[str(sid)] = huecos[min(len(huecos) - 1, int(len(huecos) * 0.99))]
    return salida
