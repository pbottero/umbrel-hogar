"""Qué hace cada aparato de la red: lee AdGuard, resume por horas, aprende lo normal, avisa y frena si se le pide.

- Solo se leen las consultas de los aparatos que en casa se han marcado; de móviles y ordenadores, nunca.
- No se guarda cada consulta: solo cuántas por aparato, hora y dominio principal, durante 90 días.
- Bloquear es lo único que escribe, siempre por una orden de la app, y nunca a lo protegido.
"""

import ipaddress
import json
import re
import statistics
import threading
import time
from collections import Counter, defaultdict

from . import empresas, tiempo
from .adguard import ClienteAdGuard
from .ha import SinPermiso, host_valido
from .validacion import Invalido

ESPERA_BLOQUEO = 5  # segundos
HORA_MS = 3_600_000
CADA_S = 300
ESPERA_MAX_MS = 6 * HORA_MS   # un aparato que falla siempre se vuelve a probar cada vez más tarde, hasta esto
HISTORIA_DIAS = 14       # lo que guarda AdGuard: con eso ya se empieza sabiendo algo
GUARDAR_DIAS = 90
APRENDER_DIAS = 7        # sin una semana de un aparato no se dice que algo suyo es raro
SILENCIO_DIAS = 30       # tras «Es normal»
TIPOS = {"tele", "altavoz", "camara", "robot", "enchufe", "clima", "luz", "electrodomestico", "consola", "impresora",
         "puente", "router", "servidor", "movil", "tableta", "ordenador", "otro"}
PERSONALES = {"movil", "tableta", "ordenador"}      # enseñarían qué hace cada persona: no se vigilan
SIEMPRE_PROTEGIDOS = {"router", "servidor"}
DOMOTICA = {"altavoz", "camara", "robot", "enchufe", "clima", "luz", "electrodomestico", "puente", "impresora"}
_ID = re.compile(r"^(?:[0-9a-f]{12}|ip-[0-9a-f-]{3,45})$")
_MAC = re.compile(r"^(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}$")
_AMENAZAS = re.compile(r"threat|malware|phish|malicious|urlhaus|scam|botnet", re.I)
# Por el nombre se propone qué es; en casa se corrige. El orden importa: gana lo primero que encaje.
_PISTAS = [
    ("servidor", r"umbrel|servidor|server|\bnas\b|synology|home ?assistant"),
    ("router", r"router|archer"),
    ("tele", r"apple ?tv"),
    ("puente", r"puente|bridge|\bhub\b|homepod|matter|thread|zigbee|\bhue\b|\bgw[-_ ]?\d+\b"),
    ("tableta", r"ipad|tablet"),
    ("movil", r"iphone|m[oó]vil|phone|android|galaxy|pixel|watch|reloj"),
    ("ordenador", r"mac(book|mini| mini)?\b|imac|port[aá]til|laptop|\bpc\b|desktop|ordenador|windows|^xw|thinkpad"),
    ("robot", r"robot|roborock|roomba|conchita|aspirad|dreame|vacuum"),
    ("camara", r"c[aá]mara|camera|\bcam\b|timbre|doorbell|reolink|arlo"),
    ("consola", r"playstation|\bps[345]\b|xbox|nintendo|switch(?!bot)|consola"),
    ("tele", r"tele|\btv\b|samsung|chromecast|fire ?tv|roku|proyector"),
    ("altavoz", r"altavoz|sonos|alexa|echo|speaker|sonido"),
    ("impresora", r"impresora|printer|epson|brother|canon"),
    ("clima", r"clima|aire|daikin|vaillant|caldera|termostato|calefac|deshumid|humidific|purifica|netatmo|tado"),
    ("luz", r"luz|l[aá]mpara|bombilla|light|\bled\b|nanoleaf|yeelight"),
    ("enchufe", r"enchufe|plug|shelly|meross|interruptor|esp[-_]|tuya|rel[eé]"),
    ("electrodomestico", r"horno|lavadora|lavavajillas|nevera|frigor|secadora|cafetera|vitro|freidora"),
    # Lo último: una pasarela puede ser de la caldera. El router se reconoce además por su dirección.
    ("puente", r"gateway|pasarela"),
]
_ETIQUETAS = {"device_tv": "tele", "device_camera": "camara", "device_phone": "movil", "device_pc": "ordenador",
              "device_laptop": "ordenador", "device_tablet": "tableta", "device_gameconsole": "consola",
              "device_printer": "impresora", "device_audio": "altavoz", "device_nas": "servidor"}


# Sostienen la domótica o son la pantalla de casa: se proponen como protegidos (en casa se puede cambiar).
# También nace protegido lo que no se sabe qué es: puede ser un altavoz central con el nombre de su cuarto.
_PROTEGER = re.compile(r"puente|bridge|\bhub\b|homepod|apple ?tv|matter|thread|zigbee|\bhue\b|\bgw[-_ ]?\d+\b|gateway|pasarela|ipad|pared", re.I)


class NoSePuede(Exception):
    """Lo pedido no se hace; el motivo es una palabra que entiende la app."""


def proponer_tipo(nombre: str, etiquetas=()) -> str:
    for e in etiquetas or ():
        if e in _ETIQUETAS:
            return _ETIQUETAS[e]
    return next((tipo for tipo, patron in _PISTAS if re.search(patron, nombre, re.I)), "otro")


def identificar(ficha: dict) -> tuple[str | None, str | None]:
    """Identificador estable (la MAC si la hay) y la IP con la que está apuntado en AdGuard."""
    mac = ip = None
    for x in ficha.get("ids") or []:
        x = str(x).lower()
        if mac is None and _MAC.match(x):
            mac = re.sub("[:-]", "", x)
        elif ip is None:
            try:
                ip = str(ipaddress.ip_address(x))
            except ValueError:
                pass
    return mac or (f"ip-{re.sub('[.:]', '-', ip)}" if ip else None), ip


def id_valido(v) -> str:
    if not isinstance(v, str) or not _ID.match(v):
        raise Invalido("aparato no válido")
    return v


def regla(dominio: str, nombre: str) -> str:
    """Bloquea un dominio solo a un equipo. En el nombre se escapan comillas, comas y barras, como pide AdGuard."""
    if any(ord(ch) < 32 for ch in nombre):
        raise NoSePuede("nombre")
    escapado = re.sub(r"([\\'\",|])", r"\\\1", nombre)
    return f"||{dominio}^$client='{escapado}'"


class Vigia(threading.Thread):
    def __init__(self, memoria, configuracion, cliente=None):
        super().__init__(name="vigia", daemon=True)
        self.m, self.base, self.config = memoria, memoria.base, configuracion
        self._cliente_fijo = cliente
        self.estado = "falta"
        self.parar = threading.Event()
        self._cerrojo = threading.Lock()          # una sola vuelta o un solo bloqueo a la vez
        self._equipos: dict[str, dict] = {}       # MAC → {ip, conectado}, según el router
        self._equipos_hora = float("-inf")
        self._servicios: list[dict] = []
        self._fallos: dict[str, tuple[int, int]] = {}   # aparato → (veces seguidas que no se ha podido leer, hasta cuándo esperar)

    def cliente(self):
        if self._cliente_fijo:
            return self._cliente_fijo
        c = self.config.leer()
        return ClienteAdGuard(*c) if c else None

    # ---------------------------------------------------------------- trabajo periódico
    def run(self) -> None:
        while not self.parar.is_set():
            self.config.cambio.clear()
            try:
                self.vuelta()
            except SinPermiso:
                # AdGuard cierra la puerta tras varios intentos fallidos: no se insiste hasta que cambien los datos.
                self.estado = "sin permiso"
                self.config.cambio.wait()
                continue
            except Exception as e:
                self.estado = "sin conexion"
                print(f"vigía: {type(e).__name__}", flush=True)
            # Sin configurar no hay nada que mirar hasta que alguien ponga la clave en la página.
            if self.config.cambio.wait(CADA_S if self.estado != "falta" else 3600):
                # Han cambiado los datos o la lista: los que fallaban se prueban ya.
                self._fallos = {cual: (veces, 0) for cual, (veces, _) in self._fallos.items()}

    def vuelta(self, ahora: int | None = None) -> None:
        cliente = self.cliente()
        if cliente is None:
            self.estado = "falta"
            return
        if self.estado == "falta":
            self.estado = "conectando"
        ahora = ahora or tiempo.ahora_ms()
        with self._cerrojo:
            self._sincronizar(cliente.clientes())
            nombres, _ = cliente.filtros()
        listas = {i for i, n in nombres.items() if _AMENAZAS.search(n)}
        self._mirar_router()
        self._leer_todos(cliente, listas, ahora)
        self._presencia(ahora)
        self.revisar(ahora)
        self.estado = "conectado"
        self._resumen_del_dia(ahora)

    def _leer_todos(self, cliente, listas: set[int], ahora: int) -> None:
        """Cada aparato por su cuenta: si uno falla, se sigue con el siguiente y solo ese espera, cada vez más."""
        vigilados = self._vigilados()
        self._fallos = {a["id"]: self._fallos[a["id"]] for a in vigilados if a["id"] in self._fallos}
        for a in vigilados:
            veces, hasta = self._fallos.get(a["id"], (0, 0))
            if ahora < hasta:
                continue
            try:
                self._leer(cliente, a, listas, ahora)
            except SinPermiso:
                raise   # la contraseña es la misma para todos: insistir haría que AdGuard cerrase la puerta
            except Exception as e:
                espera = min(CADA_S * 1000 * 2 ** min(veces, 10), ESPERA_MAX_MS)
                self._fallos[a["id"]] = (veces + 1, ahora + espera)
                print(f"vigía: un aparato no se puede leer ({type(e).__name__}), van {veces + 1}", flush=True)
            else:
                self._fallos.pop(a["id"], None)

    def sin_leer(self) -> list[str]:
        """Los nombres de los aparatos que ahora mismo no se pueden leer, para la página."""
        fallos = dict(self._fallos)
        return sorted((a["nombre"] for a in self._vigilados() if a["id"] in fallos), key=str.lower) if fallos else []

    def _sincronizar(self, fichas: list[dict]) -> None:
        vistos = []
        with self.base.escribir() as c:
            for f in fichas:
                cual, ip = identificar(f)
                if cual is None:
                    continue
                vistos.append(cual)
                tipo = proponer_tipo(f["name"], f.get("tags"))
                if ip and ip.endswith(".1"):
                    tipo = "router"
                protegido = tipo in SIEMPRE_PROTEGIDOS | {"puente", "tableta", "otro"} or bool(_PROTEGER.search(f["name"]))
                c.execute("""INSERT INTO red_aparatos(id, nombre, ip, tipo, vigilado, protegido) VALUES(?, ?, ?, ?, 0, ?)
                             ON CONFLICT(id) DO UPDATE SET nombre=excluded.nombre, ip=excluded.ip""",
                          (cual, f["name"][:120], ip, tipo, protegido))
            for cual, in c.execute("SELECT id FROM red_aparatos").fetchall():
                if cual not in vistos:
                    _olvidar(c, cual)
                    c.execute("DELETE FROM red_aparatos WHERE id=?", (cual,))

    def _mirar_router(self) -> None:
        """Qué equipos ve el router y con qué IP (por Home Assistant). Si no se sabe, no se inventa."""
        if time.monotonic() - self._equipos_hora < 1500:
            return
        self._equipos_hora = time.monotonic()
        try:
            self._equipos = self.m.conector.equipos()
        except Exception:
            pass  # vale lo último que se supo

    def _vigilados(self) -> list[dict]:
        with self.base.leer() as c:
            return [a for a in _filas(c, "SELECT * FROM red_aparatos WHERE vigilado=1") if a["tipo"] not in PERSONALES]

    def _ip_de(self, a: dict) -> str | None:
        """La IP de la que leer. Si esa IP es ahora de otro equipo, ninguna: serían las consultas de otro."""
        router = self._equipos.get(a["id"])
        ip = (router or {}).get("ip") or a["ip"]
        if ip and any(m != a["id"] and e["ip"] == ip and e["conectado"] for m, e in self._equipos.items()) \
                and not a["id"].startswith("ip-"):
            return None
        return ip

    def _leer(self, cliente, a: dict, listas: set[int], ahora: int) -> None:
        ip = self._ip_de(a)
        if ip is None:
            return
        desde = a["cursor"] or (ahora - HISTORIA_DIAS * tiempo.DIA_MS) * 1_000_000
        horas, primeras, ultimas, amenazas = defaultdict(lambda: [0, 0]), {}, {}, {}
        ultimo = desde
        for t, fila in cliente.registro(ip, desde):
            ultimo = max(ultimo, t)
            nombre = str((fila.get("question") or {}).get("name") or "")
            dominio = empresas.principal(nombre)
            if dominio is None or len(dominio) > 253:
                continue
            ms = t // 1_000_000
            motivo = str(fila.get("reason") or "")
            bloqueada = motivo.startswith("Filtered") and motivo != "FilteredSafeSearch"
            cuenta = horas[(ms // HORA_MS * HORA_MS, dominio)]
            cuenta[0] += 1
            cuenta[1] += bloqueada
            primeras[dominio] = min(ms, primeras.get(dominio, ms))
            ultimas[dominio] = max(ms, ultimas.get(dominio, ms))
            ids = {r.get("filter_list_id") for r in fila.get("rules") or [] if isinstance(r, dict)}
            if motivo == "FilteredSafeBrowsing" or (motivo == "FilteredBlackList" and ids & listas):
                amenazas[dominio] = max(ms, amenazas.get(dominio, 0))
        with self.base.escribir() as c:
            # Pudo dejar de vigilarse mientras se leía: entonces no se guarda nada.
            if not c.execute("SELECT 1 FROM red_aparatos WHERE id=? AND vigilado=1", (a["id"],)).fetchone():
                return
            for (hora, dominio), (n, b) in horas.items():
                c.execute("""INSERT INTO red_horas(aparato, hora, dominio, consultas, bloqueadas) VALUES(?, ?, ?, ?, ?)
                             ON CONFLICT DO UPDATE SET consultas=consultas+excluded.consultas,
                             bloqueadas=bloqueadas+excluded.bloqueadas""", (a["id"], hora, dominio, n, b))
            for dominio, primera in primeras.items():
                c.execute("""INSERT INTO red_destinos(aparato, dominio, primera, ultima, amenaza) VALUES(?, ?, ?, ?, ?)
                             ON CONFLICT DO UPDATE SET ultima=MAX(ultima, excluded.ultima),
                             amenaza=COALESCE(MAX(excluded.amenaza, amenaza), excluded.amenaza, amenaza)""",
                          (a["id"], dominio, primera, ultimas[dominio], amenazas.get(dominio)))
            c.execute("UPDATE red_aparatos SET cursor=?, desde=COALESCE(desde, ?) WHERE id=?",
                      (ultimo, min(primeras.values(), default=None), a["id"]))

    def _presencia(self, ahora: int) -> None:
        hora = ahora // HORA_MS * HORA_MS
        with self.base.escribir() as c:
            for a in _filas(c, "SELECT id FROM red_aparatos WHERE vigilado=1"):
                if self._equipos.get(a["id"], {}).get("conectado"):
                    c.execute("INSERT OR IGNORE INTO red_presencia(aparato, hora) VALUES(?, ?)", (a["id"], hora))

    # ---------------------------------------------------------------- qué se sale de lo normal
    def revisar(self, ahora: int) -> None:
        aparatos = self._vigilados()
        with self.base.leer() as c:
            cifras = {a["id"]: _cifras(c, a["id"], a["desde"], ahora) for a in aparatos}
            destinos = {a["id"]: _filas(c, "SELECT * FROM red_destinos WHERE aparato=?", a["id"]) for a in aparatos}
            encendido = {a["id"]: c.execute("SELECT COUNT(*) FROM red_presencia WHERE aparato=? AND hora > ?",
                                            (a["id"], ahora - tiempo.DIA_MS)).fetchone()[0] for a in aparatos}
        nuevos = []
        # De los que no se han podido leer no se sabe si callan.
        leidos = [a for a in aparatos if a["id"] not in self._fallos]
        callados = [a for a in leidos if _callado(cifras[a["id"]], encendido[a["id"]])]
        # Si se callan casi todos a la vez, lo que falla es AdGuard o el servidor, no los aparatos.
        if len(callados) > 1 and len(callados) * 2 > len(leidos):
            callados = []
        for a in aparatos:
            sabido = a["desde"] is not None and ahora - a["desde"] >= APRENDER_DIAS * tiempo.DIA_MS
            for d in destinos[a["id"]]:
                if d["amenaza"] and not d["normal"]:
                    nuevos.append((a["id"], "amenaza", d["dominio"], d["amenaza"], {}))
                elif sabido and not d["normal"] and self._raro(a, d, destinos[a["id"]], ahora):
                    nuevos.append((a["id"], "nuevo", d["dominio"], d["primera"], {}))
            hoy, antes, _ = cifras[a["id"]]
            if sabido and len(antes) >= APRENDER_DIAS and hoy > 4 * max(antes) and hoy - max(antes) >= 500:
                nuevos.append((a["id"], "mucho", "", ahora, {"hoy": hoy, "normal": round(statistics.median(antes))}))
            if sabido and a in callados:
                nuevos.append((a["id"], "poco", "", ahora, {}))
        with self.base.escribir() as c:
            for cual, tipo, dominio, hora, datos in nuevos:
                # El mismo aviso no se repite: con destino, nunca; sin él, tras un silencio.
                previo = c.execute("SELECT MAX(hora) FROM red_avisos WHERE aparato=? AND tipo=? AND dominio=?",
                                   (cual, tipo, dominio)).fetchone()[0]
                if previo is not None and (dominio or ahora - previo < SILENCIO_DIAS * tiempo.DIA_MS):
                    continue
                c.execute("INSERT INTO red_avisos(aparato, tipo, dominio, hora, datos, estado) VALUES(?, ?, ?, ?, ?, 'abierto')",
                          (cual, tipo, dominio, hora, json.dumps(datos)))
        self._avisar_amenazas(ahora)

    @staticmethod
    def _raro(a: dict, d: dict, todos: list[dict], ahora: int) -> bool:
        """Un destino visto por primera vez en el último día y que no se explica solo."""
        if d["primera"] < ahora - tiempo.DIA_MS or d["primera"] - a["desde"] < APRENDER_DIAS * tiempo.DIA_MS:
            return False
        if a["tipo"] not in DOMOTICA:
            return False   # una tele o una consola estrenan destinos cada día: salen en su ficha, sin aviso
        quien = empresas.de(d["dominio"])
        if quien is None:
            return True
        conocidas = {e[0].split(" · ")[0] for x in todos if x["primera"] < d["primera"] - tiempo.DIA_MS
                     and (e := empresas.de(x["dominio"]))}
        return not quien[2] and quien[0].split(" · ")[0] not in conocidas

    def _avisar_amenazas(self, ahora: int) -> None:
        with self.base.leer() as c:
            pendientes = _filas(c, """SELECT v.*, a.nombre FROM red_avisos v JOIN red_aparatos a ON a.id = v.aparato
                                      WHERE v.tipo='amenaza' AND v.estado='abierto' AND v.avisado IS NULL AND v.hora > ?""",
                                ahora - tiempo.DIA_MS)
        for v in pendientes:
            if self.m.avisar({"categoria": "red", "clave": f"red-{v['aparato']}-{v['dominio']}",
                              "titulo": f"{v['nombre']}: destino peligroso",
                              "cuerpo": f"Ha buscado {v['dominio']}, que está en la lista de amenazas. AdGuard lo ha bloqueado."}):
                self._avisado([v["n"]], ahora)

    def _resumen_del_dia(self, ahora: int) -> None:
        """Lo que no es una amenaza va junto, una vez al día como mucho, y la primera semana solo en la app."""
        local = tiempo.local(ahora, self.m.zona())
        hoy = local.date().isoformat()
        empezo = self.base.ajuste("red_desde")
        if not 10 <= local.hour < 22 or self.base.ajuste("red_resumen") == hoy or empezo is None \
                or ahora - empezo < APRENDER_DIAS * tiempo.DIA_MS:
            return
        with self.base.leer() as c:
            pendientes = _filas(c, """SELECT v.*, a.nombre FROM red_avisos v JOIN red_aparatos a ON a.id = v.aparato
                                      WHERE v.tipo!='amenaza' AND v.estado='abierto' AND v.avisado IS NULL AND v.hora > ?
                                      ORDER BY v.hora DESC""", ahora - 2 * tiempo.DIA_MS)
        if not pendientes:
            return
        frases = {"nuevo": "destino nuevo", "mucho": "pregunta mucho más de lo normal", "poco": "casi no pasa por el filtro"}
        porque = {}
        for v in pendientes:
            porque.setdefault(v["nombre"], [])
            if frases[v["tipo"]] not in porque[v["nombre"]]:
                porque[v["nombre"]].append(frases[v["tipo"]])
        cuerpo = ". ".join(f"{n}: {', '.join(p)}" for n, p in list(porque.items())[:4])
        if self.m.avisar({"categoria": "red", "clave": "red-resumen", "titulo": "Algo distinto en la red", "cuerpo": cuerpo}):
            self.base.poner_ajuste("red_resumen", hoy)
            self._avisado([v["n"] for v in pendientes], ahora)

    def _avisado(self, numeros: list[int], ahora: int) -> None:
        with self.base.escribir() as c:
            c.executemany("UPDATE red_avisos SET avisado=? WHERE n=?", [(ahora, n) for n in numeros])

    def noche(self) -> None:
        limite = tiempo.ahora_ms() - GUARDAR_DIAS * tiempo.DIA_MS
        with self.base.escribir() as c:
            c.execute("DELETE FROM red_horas WHERE hora < ?", (limite,))
            c.execute("DELETE FROM red_presencia WHERE hora < ?", (limite,))
            c.execute("DELETE FROM red_destinos WHERE ultima < ? AND normal=0", (limite,))
            c.execute("DELETE FROM red_avisos WHERE hora < ?", (limite,))

    # ---------------------------------------------------------------- lo que enseña la app
    def lista(self, ahora: int | None = None) -> dict:
        ahora = ahora or tiempo.ahora_ms()
        with self.base.leer() as c:
            aparatos = _filas(c, "SELECT * FROM red_aparatos ORDER BY nombre COLLATE NOCASE")
            avisos = [_aviso(v) for v in _filas(c, "SELECT * FROM red_avisos WHERE estado='abierto' AND hora > ? ORDER BY hora DESC",
                                               ahora - HISTORIA_DIAS * tiempo.DIA_MS)]
            fuera = []
            for a in aparatos:
                uno = {"id": a["id"], "nombre": a["nombre"], "ip": a["ip"], "tipo": a["tipo"], "vigilado": bool(a["vigilado"]),
                       "protegido": bool(a["protegido"]), "siempre": a["tipo"] in SIEMPRE_PROTEGIDOS,
                       "propuesto": a["tipo"] not in PERSONALES | SIEMPRE_PROTEGIDOS | {"otro"}, "estado": None, "consultas": 0}
                if a["vigilado"]:
                    semana, horas = (c.execute(q, (a["id"], ahora - d * tiempo.DIA_MS)).fetchone()[0] or 0 for q, d in (
                        ("SELECT SUM(consultas) FROM red_horas WHERE aparato=? AND hora > ?", 7),
                        ("SELECT COUNT(*) FROM red_presencia WHERE aparato=? AND hora > ?", 1)))
                    uno["consultas"] = semana
                    if any(v["aparato"] == a["id"] for v in avisos):
                        uno["estado"] = "mirar"
                    elif self._ip_de(a) is None:
                        uno["estado"] = "direccion"
                    elif a["id"] in self._fallos:
                        uno["estado"] = "no se lee"
                    elif semana < 20 and horas >= 22:
                        uno["estado"] = "no se ve"
                    elif a["desde"] is None:
                        uno["estado"] = "sin datos"
                    elif ahora - a["desde"] < APRENDER_DIAS * tiempo.DIA_MS:
                        uno["estado"] = "aprendiendo"
                    else:
                        uno["estado"] = "bien"
                fuera.append(uno)
        return {"estado": self.estado, "confirmado": bool(self.base.ajuste("red_confirmado")), "aparatos": fuera, "avisos": avisos}

    def ficha(self, cual: str, dias: int, ahora: int | None = None) -> dict | None:
        ahora = ahora or tiempo.ahora_ms()
        z, desde = self.m.zona(), ahora - dias * tiempo.DIA_MS
        with self.base.leer() as c:
            aparatos = _filas(c, "SELECT * FROM red_aparatos WHERE id=? AND vigilado=1", cual)
            if not aparatos:
                return None
            sumas = _filas(c, """SELECT h.dominio, SUM(h.consultas) consultas, SUM(h.bloqueadas) bloqueadas, d.primera, d.amenaza, d.normal
                                 FROM red_horas h LEFT JOIN red_destinos d ON d.aparato=h.aparato AND d.dominio=h.dominio
                                 WHERE h.aparato=? AND h.hora >= ? GROUP BY h.dominio ORDER BY consultas DESC""", cual, desde)
            por_hora = c.execute("SELECT hora, SUM(consultas) FROM red_horas WHERE aparato=? AND hora >= ? GROUP BY hora",
                                 (cual, desde)).fetchall()
        a = aparatos[0]
        grupos: dict[str, dict] = {}
        for s in sumas:
            quien = empresas.de(s["dominio"])
            g = grupos.setdefault(quien[0] if quien else s["dominio"],
                                  {"nombre": quien[0] if quien else s["dominio"], "para": quien[1] if quien else None,
                                   "conocida": bool(quien), "consultas": 0, "bloqueadas": 0, "destinos": []})
            g["consultas"] += s["consultas"]
            g["bloqueadas"] += s["bloqueadas"]
            nuevo = bool(a["desde"] and s["primera"] and s["primera"] >= ahora - 2 * tiempo.DIA_MS
                         and s["primera"] - a["desde"] >= APRENDER_DIAS * tiempo.DIA_MS and not s["normal"])
            if len(g["destinos"]) < 30:
                g["destinos"].append({"dominio": s["dominio"], "consultas": s["consultas"], "bloqueadas": s["bloqueadas"],
                                      "primera": s["primera"], "nuevo": nuevo, "amenaza": bool(s["amenaza"])})
        horas = Counter()
        for hora, n in por_hora:
            horas[tiempo.local(hora, z).hour] += n
        # Lo nuevo y lo peligroso no se queda fuera aunque sea poco.
        orden = sorted(grupos.values(), key=lambda g: (not any(d["nuevo"] or d["amenaza"] for d in g["destinos"]), -g["consultas"]))
        return {"id": cual, "nombre": a["nombre"], "dias": dias, "desde": a["desde"],
                "consultas": sum(s["consultas"] for s in sumas), "bloqueadas": sum(s["bloqueadas"] for s in sumas),
                "horas": [horas[h] for h in range(24)], "grupos": orden[:60], "bloqueos": self._bloqueos(a)}

    # ---------------------------------------------------------------- lo que pide la app
    def configurar(self, lista: list[dict]) -> None:
        """Qué se vigila y qué está protegido. Hasta que se confirma una vez, no se puede frenar nada."""
        ahora = tiempo.ahora_ms()
        borrado = False
        with self.base.escribir() as c:
            for x in lista:
                fila = c.execute("SELECT vigilado, tipo, ip FROM red_aparatos WHERE id=?", (x["id"],)).fetchone()
                if fila is None:
                    continue
                # Lo que es el router por su dirección lo sigue siendo, se diga lo que se diga.
                tipo = "router" if (fila[2] or "").endswith(".1") else x["tipo"]
                vigilar = x["vigilado"] and tipo not in PERSONALES
                protegido = x["protegido"] or tipo in SIEMPRE_PROTEGIDOS
                if fila[0] and not vigilar:
                    _olvidar(c, x["id"])
                    borrado = True
                c.execute("UPDATE red_aparatos SET tipo=?, vigilado=?, protegido=? WHERE id=?",
                          (tipo, vigilar, protegido, x["id"]))
        self.base.poner_ajuste("red_confirmado", True)
        if any(x["vigilado"] for x in lista) and self.base.ajuste("red_desde") is None:
            self.base.poner_ajuste("red_desde", ahora)
        if borrado:   # las copias de la noche también lo llevaban
            with self.base.cerrojo_copia:
                self.base.vaciar_wal()
                self.base.borrar_copias(self.m.ajustes.carpeta_copias)
        self.config.cambio.set()   # que lo lea ya, sin esperar a la próxima vuelta

    def es_normal(self, n: int) -> bool:
        with self.base.escribir() as c:
            fila = c.execute("SELECT aparato, dominio, tipo FROM red_avisos WHERE n=?", (n,)).fetchone()
            if fila is None:
                return False
            c.execute("UPDATE red_avisos SET estado='normal' WHERE n=?", (n,))
            if fila[1]:
                c.execute("UPDATE red_destinos SET normal=1 WHERE aparato=? AND dominio=?", (fila[0], fila[1]))
            else:   # el silencio de 30 días cuenta desde ahora
                c.execute("UPDATE red_avisos SET hora=? WHERE n=?", (tiempo.ahora_ms(), n))
            return True

    def servicios(self) -> list[dict]:
        if not self._servicios:
            cliente = self._listo()
            self._servicios = sorted(cliente.servicios(), key=lambda s: s["nombre"].lower())
        return self._servicios

    def _listo(self):
        cliente = self.cliente()
        if cliente is None:
            raise NoSePuede("sin adguard")
        if self.estado == "sin permiso":
            raise NoSePuede("sin permiso")
        return cliente

    def _bloqueos(self, a: dict) -> dict | None:
        """Lo que AdGuard le bloquea a este aparato en particular, leído de AdGuard. None si no se puede saber."""
        try:
            cliente = self._listo()
            _, reglas = cliente.filtros()
            ficha = next((f for f in cliente.clientes() if identificar(f)[0] == a["id"]), None)
            if ficha is None:
                return None
            fin = regla("", ficha["name"])[2:]
        except SinPermiso:
            self.estado = "sin permiso"
            return None
        except Exception:
            return None
        dominios = [r[2:-len(fin)] for r in reglas if r.startswith("||") and r.endswith(fin)]
        propios = ficha.get("blocked_services") or [] if ficha.get("use_global_blocked_services") is False else []
        return {"dominios": sorted({d for d in dominios if host_valido(d)}), "servicios": sorted(propios)}

    def bloquear(self, cual: str, dominio: str | None, servicio: str | None, poner: bool) -> None:
        # Si AdGuard va lento, mejor decir que no: la app espera 15 s, daría error y el bloqueo saldría después.
        if not self._cerrojo.acquire(timeout=ESPERA_BLOQUEO):
            raise NoSePuede("ocupado")
        try:
            cliente = self._listo()
            with self.base.leer() as c:
                aparatos = _filas(c, "SELECT * FROM red_aparatos WHERE id=?", cual)
            if not aparatos:
                raise NoSePuede("no existe")
            a = aparatos[0]
            ficha = next((f for f in cliente.clientes() if identificar(f)[0] == cual), None)
            if ficha is None:
                raise NoSePuede("no existe")
            # Quitar un bloqueo siempre se puede; ponerlo, solo a lo vigilado y sin proteger.
            if poner:
                if not self.base.ajuste("red_confirmado"):
                    raise NoSePuede("sin confirmar")
                if a["protegido"] or a["tipo"] in SIEMPRE_PROTEGIDOS:
                    raise NoSePuede("protegido")
                if not a["vigilado"]:
                    raise NoSePuede("sin vigilar")
            if dominio:
                self._regla(cliente, regla(dominio, ficha["name"]), poner)
            else:
                self._servicio(cliente, ficha, servicio, poner)
        finally:
            self._cerrojo.release()

    @staticmethod
    def _regla(cliente, linea: str, poner: bool) -> None:
        """AdGuard cambia la lista entera de reglas propias: se lee, se toca una línea y se comprueba."""
        _, reglas = cliente.filtros()
        if poner == (linea in reglas):
            return
        nuevas = reglas + [linea] if poner else [r for r in reglas if r != linea]
        cliente.poner_reglas(nuevas)
        if cliente.filtros()[1] != nuevas:
            raise NoSePuede("sin comprobar")

    @staticmethod
    def _servicio(cliente, ficha: dict, servicio: str, poner: bool) -> None:
        if poner and servicio not in {s["id"] for s in cliente.servicios()}:
            raise NoSePuede("no existe")
        generales = ficha.get("use_global_blocked_services") is not False
        # Al pasar a una lista propia se conserva lo que ya se bloqueaba a toda la casa.
        actuales = cliente.servicios_de_todos() if generales else list(ficha.get("blocked_services") or [])
        if poner == (servicio in actuales):
            return
        if generales and not poner:
            raise NoSePuede("general")   # está bloqueado para toda la casa, no solo para este aparato
        nuevos = actuales + [servicio] if poner else [s for s in actuales if s != servicio]
        cambiada = {**ficha, "use_global_blocked_services": False, "blocked_services": nuevos}
        cliente.cambiar_cliente(ficha["name"], cambiada)
        puesta = next((f for f in cliente.clientes() if f["name"] == ficha["name"]), {})
        if sorted(puesta.get("blocked_services") or []) != sorted(nuevos):
            raise NoSePuede("sin comprobar")


# -------------------------------------------------------------------- consultas pequeñas
def _filas(c, consulta: str, *valores) -> list[dict]:
    r = c.execute(consulta, valores)
    columnas = [d[0] for d in r.description]
    return [dict(zip(columnas, f)) for f in r.fetchall()]


def _cifras(c, cual: str, desde: int | None, ahora: int) -> tuple[int, list[int], list[int]]:
    """Consultas permitidas en las últimas 24 h y en cada día anterior; y las mismas con las bloqueadas (hoy, primero).

    Para «muchas más» no cuentan las bloqueadas: un aparato al que se le corta algo insiste mucho."""
    permitidas, todas = Counter(), Counter()
    for hora, n, b in c.execute("SELECT hora, consultas, bloqueadas FROM red_horas WHERE aparato=? AND hora > ? AND hora <= ?",
                                (cual, ahora - 15 * tiempo.DIA_MS, ahora)):
        k = (ahora - hora) // tiempo.DIA_MS
        permitidas[k] += n - b
        todas[k] += n
    dias = min(14, (ahora - desde) // tiempo.DIA_MS) if desde else 0
    return permitidas[0], [permitidas[k] for k in range(1, dias)], [todas[k] for k in range(0, dias)]


def _callado(cifras: tuple, encendido: int) -> bool:
    todas = cifras[2]
    if len(todas) < APRENDER_DIAS or encendido < 22:
        return False
    normal = statistics.median(todas[1:])
    return normal >= 50 and todas[0] < normal * 0.1


def _aviso(v: dict) -> dict:
    return {"n": v["n"], "aparato": v["aparato"], "tipo": v["tipo"], "dominio": v["dominio"] or None, "hora": v["hora"],
            **json.loads(v["datos"])}


def _olvidar(c, cual: str) -> None:
    for tabla in ("red_horas", "red_destinos", "red_avisos", "red_presencia"):
        c.execute(f"DELETE FROM {tabla} WHERE aparato=?", (cual,))  # nombres fijos, no vienen de fuera
    c.execute("UPDATE red_aparatos SET cursor=NULL, desde=NULL WHERE id=?", (cual,))
