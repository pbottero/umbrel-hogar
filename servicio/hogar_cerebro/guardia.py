"""La guardia: cuando salta la alarma, sigue por dónde va quien ha entrado y lo cuenta.

Vive aquí y no en un iPad para que siga funcionando aunque se lleven los aparatos. El plano y los sensores los manda
la app (`configurar`) y solo se guardan en este Umbrel: en el código no hay ninguna casa.

Dos clases de ojos, ninguno dentro de los cuartos:
- `movimiento`: dice que hay alguien en su zona. Al apagarse, ha salido por alguna puerta cercana.
- `radar`: da la posición. Se sabe junto a qué puerta desaparece.
Lo visto y lo deducido van siempre separados (`pasos` y `puede`).

Hay alarmas que suenan y no se lo dicen a nadie. Por eso no se espera solo a que lo cuente: con ella puesta en «fuera»,
moverse por casa y no quitarla enseguida ya es motivo de aviso (`motivo`: «movimiento», y no «alarma»: no se dice que suene).

Medidas en metros; y crece hacia abajo; ángulos en grados, 0 a la derecha y 90 abajo.
"""

import math
import re
import threading
import time
import uuid
from collections import deque

from . import tiempo
from .validacion import Invalido

ANTES_MS = 3 * 60_000        # lo que pasó justo antes de saltar también cuenta
PERDIDO_S = 1.5              # un radar parpadea: hasta entonces no se da por perdido
AVISO_S = 8                  # como mucho un aviso nuevo cada tanto
JUNTO_A_PUERTA = 1.1         # metros
MISMA_PERSONA = 1.2          # dos radares que ven el mismo punto ven a la misma persona
MEDIO_ANGULO = 50
SALIDA_MS = 90_000           # al ponerla hay que poder salir de casa
GRACIA_MS = 30_000           # y al volver, quitarla
CALMA_MS = 10 * 60_000       # un aviso por movimiento se cierra solo si nadie se mueve más
AVISO_MOVIMIENTO_S = 60      # sin alarma sonando se cuenta con más calma
MAX_PASOS, MAX_RUTA, INFORMES, DIAS = 200, 600, 10, 30
CLAVE_AVISO = "alarma:triggered"   # la misma que usa la app: si avisan los dos, llega uno
_ENTIDAD = re.compile(r"^[a-z_]{1,40}\.[a-z0-9_]{1,200}$")
_UNIDADES = {"mm": 0.001, "cm": 0.01, "m": 1.0, "in": 0.0254, "ft": 0.3048}


# -------------------------------------------------------------------- el plano que manda la app
def _texto(v, que: str) -> str:
    if not isinstance(v, str) or not v.strip() or len(v) > 60:
        raise Invalido(f"{que} no válido")
    return v.strip()


def _numero(v, minimo: float, maximo: float, que: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not minimo <= v <= maximo:
        raise Invalido(f"{que} no válido")
    return float(v)


def _entidad(v, que: str, falta: bool = False) -> str | None:
    if v is None and falta:
        return None
    if not isinstance(v, str) or not _ENTIDAD.match(v):
        raise Invalido(f"{que} no válido")
    return v


def _lista(v, maximo: int, que: str) -> list:
    if not isinstance(v, list) or len(v) > maximo or not all(isinstance(x, (dict, list)) for x in v):
        raise Invalido(f"{que} no válido")
    return v


class Sonando(Exception):
    """Con la alarma sonando no se deja de vigilar."""


def validar(d) -> dict:
    """Deja solo lo conocido. Lo que no cuadra se rechaza entero: un plano a medias engañaría."""
    if not isinstance(d, dict):
        raise Invalido("plano no válido")
    cuartos = []
    for h in _lista(d.get("habitaciones"), 40, "habitaciones"):
        if not isinstance(h, dict):
            raise Invalido("habitación no válida")
        esquinas = _lista(h.get("esquinas"), 60, "esquinas")
        if len(esquinas) < 3 or not all(isinstance(e, list) and len(e) == 2 for e in esquinas):
            raise Invalido("esquinas no válido")
        cuartos.append({"nombre": _texto(h.get("nombre"), "nombre"),
                        "esquinas": [[_numero(x, -100, 200, "x"), _numero(y, -100, 200, "y")] for x, y in esquinas]})
    nombres = {c["nombre"] for c in cuartos}
    if not cuartos or len(nombres) != len(cuartos):
        raise Invalido("habitaciones no válido")
    puertas = []
    for p in _lista(d.get("puertas"), 80, "puertas"):
        if not isinstance(p, dict):
            raise Invalido("puerta no válida")
        une = p.get("habitaciones")
        if not isinstance(une, list) or not 1 <= len(une) <= 2 or not all(isinstance(x, str) and x in nombres for x in une):
            raise Invalido("puerta no válida")
        puertas.append({"habitaciones": une, "x": _numero(p.get("x"), -100, 200, "x"), "y": _numero(p.get("y"), -100, 200, "y"),
                        "nombre": _texto(p["nombre"], "nombre") if p.get("nombre") is not None else None,
                        "sensor": _entidad(p.get("sensor"), "sensor", True)})
    sensores = []
    for s in _lista(d.get("sensores"), 40, "sensores"):
        if not isinstance(s, dict) or s.get("tipo") not in ("movimiento", "radar"):
            raise Invalido("sensor no válido")
        uno = {"zona": _texto(s.get("zona"), "zona"), "tipo": s["tipo"], "x": _numero(s.get("x"), -100, 200, "x"),
               "y": _numero(s.get("y"), -100, 200, "y"), "angulo": _numero(s.get("angulo"), -360, 360, "ángulo"),
               "alcance": _numero(s.get("alcance"), 0.3, 30, "alcance"), "espejo": s.get("espejo") is True}
        if s["tipo"] == "movimiento":
            uno["entidad"] = _entidad(s.get("entidad"), "entidad")
        else:
            uno["objetivos"] = []
            for o in _lista(s.get("objetivos"), 5, "objetivos"):
                if not isinstance(o, list) or len(o) != 2:
                    raise Invalido("objetivos no válido")
                uno["objetivos"].append([_entidad(o[0], "objetivo"), _entidad(o[1], "objetivo")])
            if not uno["objetivos"]:
                raise Invalido("objetivos no válido")
        sensores.append(uno)
    if len({s["zona"] for s in sensores}) != len(sensores):
        raise Invalido("dos sensores con la misma zona")
    return {"habitaciones": cuartos, "puertas": puertas, "sensores": sensores,
            "alarma": _entidad(d.get("alarma"), "alarma"), "puesta": _entidad(d.get("puesta"), "puesta", True),
            "fuera": _entidad(d.get("fuera"), "fuera", True),
            "robot": _entidad(d.get("robot"), "robot", True), "avisar": d.get("avisar") is True}


# -------------------------------------------------------------------- geometría y deducción (puras)
def _dentro(esquinas: list, x: float, y: float) -> bool:
    dentro, j = False, len(esquinas) - 1
    for i, (ax, ay) in enumerate(esquinas):
        bx, by = esquinas[j]
        if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
            dentro = not dentro
        j = i
    return dentro


def cuarto_en(plano: dict, x: float, y: float) -> str | None:
    return next((h["nombre"] for h in plano["habitaciones"] if _dentro(h["esquinas"], x, y)), None)


def _ve(s: dict, x: float, y: float) -> bool:
    if math.hypot(x - s["x"], y - s["y"]) > s["alcance"]:
        return False
    giro = math.degrees(math.atan2(y - s["y"], x - s["x"])) - s["angulo"]
    return abs((giro + 180) % 360 - 180) <= MEDIO_ANGULO


def en_casa(s: dict, lateral: float, frente: float) -> tuple[float, float]:
    """De lo que mide el radar (a su lado y al frente) a un punto del plano."""
    a, lado = math.radians(s["angulo"]), -lateral if s["espejo"] else lateral
    return s["x"] + frente * math.cos(a) - lado * math.sin(a), s["y"] + frente * math.sin(a) + lado * math.cos(a)


def _tras(plano: dict, puertas: list, vigilados: set) -> tuple[list[str], bool]:
    """Las habitaciones sin sensor a las que se llega por esas puertas, y las que solo se alcanzan por ellas."""
    hallados, pendientes, fuera = [], list(puertas), False
    while pendientes:
        p = pendientes.pop(0)
        if len(p["habitaciones"]) == 1:
            fuera = fuera or p in puertas
            continue
        for h in p["habitaciones"]:
            if h not in vigilados and h not in hallados:
                hallados.append(h)
                pendientes += [q for q in plano["puertas"] if h in q["habitaciones"] and len(q["habitaciones"]) == 2]
    return hallados, fuera


def _vigilados(plano: dict) -> set:
    return {c for s in plano["sensores"] if (c := cuarto_en(plano, s["x"], s["y"]))}


def tras_zona(plano: dict, zona: str) -> tuple[list[str], bool]:
    """Dejó de verse en la zona de un sensor de movimiento: por las puertas que le tocan a ese sensor."""
    s = next((s for s in plano["sensores"] if s["zona"] == zona), None)
    aqui = cuarto_en(plano, s["x"], s["y"]) if s else None
    if aqui is None:
        return [], False
    pares = [o for o in plano["sensores"] if cuarto_en(plano, o["x"], o["y"]) == aqui]

    def le_toca(p):
        ven = [o for o in pares if _ve(o, p["x"], p["y"])] or pares
        return min(ven, key=lambda o: math.hypot(o["x"] - p["x"], o["y"] - p["y"])) is s
    return _tras(plano, [p for p in plano["puertas"] if aqui in p["habitaciones"] and le_toca(p)], _vigilados(plano))


def tras_punto(plano: dict, x: float, y: float) -> tuple[list[str], bool]:
    """Desapareció del radar en un punto: por la puerta que tenía al lado. Si no hay ninguna cerca, no se inventa."""
    aqui = cuarto_en(plano, x, y)
    cerca = sorted(((math.hypot(p["x"] - x, p["y"] - y), i) for i, p in enumerate(plano["puertas"])
                    if aqui is None or aqui in p["habitaciones"]))
    if not cerca or cerca[0][0] > JUNTO_A_PUERTA:
        return [], False
    # Dos puertas igual de cerca: se dicen las dos.
    return _tras(plano, [plano["puertas"][i] for d, i in cerca if d - cerca[0][0] < 0.25], _vigilados(plano))


def _en(lugar: str) -> str:
    """«en la cocina», «en el pasillo». Un cuarto con nombre de persona va sin artículo: «en Ana»."""
    bajo = lugar[:1].lower() + lugar[1:]
    primera = bajo.split()[0]
    if primera in {"cocina", "entrada", "plancha", "terraza", "habitación", "galería", "sala", "despensa", "buhardilla", "escalera"}:
        return f"en la {bajo}"
    if primera in {"salón", "dormitorio", "pasillo", "baño", "aseo", "estudio", "comedor", "garaje", "despacho", "recibidor", "lavadero",
                   "trastero", "sótano", "fondo"}:
        return f"en el {bajo}"
    return f"en {lugar}"


def frase(informe: dict) -> str:
    """Lo último visto y lo que se deduce, sin mezclarlos."""
    pasos = [p for p in informe["pasos"] if not p["robot"]] or informe["pasos"]
    trozos = []
    entrada = next((p for p in pasos if p["causa"] == "puerta"), None)
    if entrada:
        trozos.append(f"Se ha abierto: {entrada['origen']}")
    visto = next((p for p in reversed(pasos) if p["causa"] != "puerta"), None)
    if informe["puede"] or informe["fuera"]:
        if visto:
            trozos.append(f"Visto por última vez {_en(visto['zona'])}")
        sitios = [_en(h) for h in informe["puede"]] + (["fuera de casa"] if informe["fuera"] else [])
        dicho = sitios[0] if len(sitios) == 1 else ", ".join(sitios[:-1]) + " o " + sitios[-1]
        trozos.append(("Ha entrado o sigue " if informe["seguro"] else "Puede estar ") + dicho)
    elif visto:
        trozos.append(f"Ahora, movimiento {_en(visto['zona'])}")
    return ". ".join(trozos) or "Ningún sensor ha visto movimiento todavía"


# -------------------------------------------------------------------- en marcha
class Guardia:
    def __init__(self, memoria):
        self.m, self.base = memoria, memoria.base
        self._cerrojo = threading.RLock()
        self._estados: dict[str, dict] = {}      # entidad → {"valor", "unidad", "hora"}
        self._recientes: deque = deque(maxlen=100)
        self._pistas: dict[tuple, dict] = {}     # (zona, objetivo) → última posición
        self._puesta_desde: int | None = None
        self._fuera_desde: int | None = None
        self._sospecha: dict | None = None       # {"desde", "causa"}: movimiento con la alarma puesta, aún sin quitarla
        self._dicho, self._dicho_en, self._mandando = "", float("-inf"), False
        self._cargar()

    def _cargar(self) -> None:
        self.plano = self.base.ajuste("alarma_plano")
        self.informes = self.base.ajuste("alarma_informes") or []
        self.informe = next((i for i in self.informes if i["fin"] is None), None)
        p = self.plano or {}
        self._puertas = {q["sensor"]: q for q in p.get("puertas", []) if q["sensor"]}
        self._movimiento = {s["entidad"]: s for s in p.get("sensores", []) if s["tipo"] == "movimiento"}
        self._ejes = {e: (s, i) for s in p.get("sensores", []) if s["tipo"] == "radar"
                      for i, par in enumerate(s["objetivos"]) for e in par}
        self._sigue = set(self._puertas) | set(self._movimiento) | set(self._ejes) | {p.get("alarma"), p.get("puesta"), p.get("fuera"), p.get("robot")}
        self._sigue.discard(None)

    def configurar(self, plano: dict) -> None:
        with self._cerrojo:
            self.base.poner_ajuste("alarma_plano", plano)
            self.base.poner_ajuste("alarma_plano_quitado", None)
            self._cargar()
            self._pistas.clear()
        threading.Thread(target=self._preguntar, daemon=True, name="guardia-estados").start()

    def _preguntar(self) -> None:
        """Con un plano nuevo hay que saber ya cómo está cada sensor, sin esperar a que cambie."""
        try:
            cliente = self.m.conector.cliente()
            if cliente:
                pedido = tiempo.ahora_ms()
                self.inicial(cliente.estados(), pedido=pedido)
        except Exception as e:
            print(f"guardia: sin estados ({type(e).__name__})", flush=True)

    def quitar_plano(self) -> None:
        """Deja de vigilar y olvida la casa. Queda apuntado, para que un aparato de la app no lo vuelva a mandar solo."""
        with self._cerrojo:
            if self.informe is not None:
                raise Sonando("está sonando la alarma")
            self.base.poner_ajuste("alarma_plano", None)
            self.base.poner_ajuste("alarma_plano_quitado", True)
            self._cargar()
            for lo_visto in (self._pistas, self._estados, self._recientes):
                lo_visto.clear()
            self._puesta_desde = self._fuera_desde = self._sospecha = None

    def olvidar(self) -> None:
        """Con «borrar todo» se van los recorridos. El plano se queda: sin él no habría vigilancia."""
        with self._cerrojo:
            self.base.poner_ajuste("alarma_informes", None)
            self._cargar()

    # ------------------------------------------------ lo que llega de Home Assistant
    def inicial(self, estados: list, ahora: int | None = None, pedido: int | None = None) -> None:
        """Al conectar: se aprende cómo está todo, sin tomarlo por algo que acaba de pasar.
        Lo que se haya oído después de pedirlo (`pedido`) es más nuevo y no se toca."""
        ahora = ahora or tiempo.ahora_ms()
        with self._cerrojo:
            for e in estados:
                if isinstance(e, dict) and e.get("entity_id") in self._sigue:
                    if pedido is not None and self._estados.get(e["entity_id"], {}).get("hora", 0) >= pedido:
                        continue
                    self._apuntar(e, ahora)
            self._mirar_alarma(ahora)

    def ver(self, estado: dict, ahora: int | None = None) -> None:
        entidad = estado.get("entity_id")
        if entidad not in self._sigue:
            return
        ahora = ahora or tiempo.ahora_ms()
        with self._cerrojo:
            antes, valor = self._apuntar(estado, ahora)
            if entidad in self._ejes:
                self._radar(*self._ejes[entidad], ahora)
            elif entidad in self._movimiento and antes == "off" and valor == "on":
                self._paso(self._movimiento[entidad]["zona"], "movimiento", self._movimiento[entidad]["zona"], ahora)
            elif entidad in self._puertas and antes == "off" and valor == "on":
                p = self._puertas[entidad]
                self._paso(p["habitaciones"][0], "puerta", p["nombre"] or p["habitaciones"][0], ahora, p["x"], p["y"])
            elif entidad == self.plano["puesta"] and antes == "off" and valor == "on":
                self._puesta_desde = ahora
            elif entidad == self.plano.get("fuera") and antes == "off" and valor == "on":
                self._fuera_desde = ahora
            self._mirar_alarma(ahora)
            self._deducir(ahora)

    def _apuntar(self, estado: dict, ahora: int) -> tuple[str | None, str | None]:
        entidad, valor = estado["entity_id"], estado.get("state")
        antes = self._estados.get(entidad, {}).get("valor")
        # Sin respuesta no es «apagado»: se conserva lo último que se supo, salvo en el radar, que deja de ver.
        if valor in ("unavailable", "unknown", "", None) and entidad not in self._ejes:
            return antes, antes
        self._estados[entidad] = {"valor": valor, "hora": ahora,
                                  "unidad": (estado.get("attributes") or {}).get("unit_of_measurement")}
        return antes, valor

    def _vale(self, entidad: str | None) -> str | None:
        return self._estados.get(entidad, {}).get("valor") if entidad else None

    # ------------------------------------------------ salta y se acaba
    def _mirar_alarma(self, ahora: int) -> None:
        if not self.plano:
            return
        valor = self._vale(self.plano["alarma"])
        if valor in ("on", "triggered"):
            self._sospecha = None
            if self.informe is None:
                self._empezar("alarma", ahora)
            elif self.informe.get("motivo") == "movimiento":
                self.informe["motivo"] = "alarma"     # ahora sí suena: se dice, aunque el recorrido sea el mismo
                self._dicho = ""
                self._guardar(ahora)
                self._contar(primero=True)
            return
        if self.informe is not None and self.informe.get("motivo") == "movimiento":
            ultimo = max([self.informe["desde"], *(p["ultimo"] for p in self.informe["pasos"])])
            if not self._cuenta(self.informe["causa"]) or ahora - ultimo >= CALMA_MS and not self._alguien():
                self._acabar(ahora)
        elif valor is not None and self.informe is not None:
            self._acabar(ahora)
        if self._sospecha and not self._cuenta(self._sospecha["causa"]):
            self._sospecha = None
        if self._sospecha and self.informe is None and ahora - self._sospecha["desde"] >= GRACIA_MS:
            causa, self._sospecha = self._sospecha["causa"], None
            self._empezar("movimiento", ahora, causa)

    def _empezar(self, motivo: str, ahora: int, causa: str | None = None) -> None:
        antes = [self._puesta_desde or 0, *(i["fin"] or 0 for i in self.informes), 0]
        if motivo == "movimiento":
            antes.append((self._fuera_desde or 0) if causa != "puerta" else 0)
        desde = max(ahora - ANTES_MS, *antes)
        self.informe = {"id": str(uuid.uuid4()), "desde": ahora, "fin": None, "pasos": [], "ruta": [], "puede": [],
                        "fuera": False, "seguro": False, "aviso": None, "motivo": motivo, "causa": causa}
        self.informes.insert(0, self.informe)
        for paso in [p for p in self._recientes if p["desde"] >= desde]:
            self.informe["pasos"].append(dict(paso))
        self._dicho = ""
        self._guardar(ahora)
        self._contar(primero=True)

    def _acabar(self, ahora: int) -> None:
        self.informe["fin"] = ahora
        self.informe = None
        self._pistas.clear()
        self._guardar(ahora)

    # ------------------------------------------------ puesta, y alguien se mueve
    def _cuenta(self, causa: str) -> bool:
        """Con la alarma en «fuera», cualquier cosa; de noche o en casa la familia se mueve, y solo cuenta abrir una entrada."""
        puesta, fuera = self._vale(self.plano["puesta"]), self._vale(self.plano.get("fuera"))
        if puesta == "off":
            return False       # los dos interruptores no llegan a la vez: quitarla manda
        return fuera == "on" or causa == "puerta" and puesta == "on"

    def _sospechar(self, causa: str, ahora: int) -> None:
        if self._sospecha is not None or self.informe is not None or not self._cuenta(causa):
            return
        if ahora - max(self._puesta_desde or 0, self._fuera_desde or 0) < SALIDA_MS:
            return
        self._sospecha = {"desde": ahora, "causa": causa}

    def _alguien(self) -> bool:
        return any(self._vale(e) == "on" for e in self._movimiento) or any(p["perdida"] is None for p in self._pistas.values())

    def _guardar(self, ahora: int) -> None:
        self.informes[:] = [i for i in self.informes if i["desde"] > ahora - DIAS * tiempo.DIA_MS][:INFORMES]
        self.base.poner_ajuste("alarma_informes", self.informes)

    def _robot(self) -> bool:
        return self._vale(self.plano["robot"]) in ("cleaning", "returning")

    def _paso(self, zona: str, causa: str, origen: str, ahora: int, x: float | None = None, y: float | None = None) -> None:
        paso = {"zona": zona, "causa": causa, "origen": origen, "desde": ahora, "ultimo": ahora, "x": x, "y": y,
                "robot": causa != "puerta" and self._robot()}
        self._recientes.append(paso)
        i = self.informe
        if i is None:
            if not paso["robot"]:
                self._sospechar(causa, ahora)
            return
        if not paso["robot"]:
            i["puede"], i["fuera"], i["seguro"] = [], False, False
        ultimo = i["pasos"][-1] if i["pasos"] else None
        if ultimo and ultimo["zona"] == zona and ultimo["causa"] == causa != "puerta" and ultimo["robot"] == paso["robot"]:
            ultimo["ultimo"] = ahora
        elif len(i["pasos"]) < MAX_PASOS:
            i["pasos"].append(dict(paso))
        self._guardar(ahora)
        self._contar()

    # ------------------------------------------------ radar
    def _medida(self, entidad: str) -> float | None:
        e = self._estados.get(entidad)
        try:
            n = float(e["valor"]) * _UNIDADES.get(e["unidad"] or "mm", 0.001) if e else None
        except (TypeError, ValueError):
            return None
        return n if n is not None and math.isfinite(n) else None

    def _radar(self, s: dict, objetivo: int, ahora: int) -> None:
        lateral, frente = (self._medida(e) for e in s["objetivos"][objetivo])
        clave = (s["zona"], objetivo)
        if lateral is None or frente is None:
            self._pistas.pop(clave, None)      # el radar no contesta: eso no dice que nadie se haya ido
            return
        # Un objetivo en (0, 0) es un hueco libre, no alguien pegado al radar.
        if lateral == 0 and frente == 0:
            pista = self._pistas.get(clave)
            if pista and pista["perdida"] is None:
                if self._cerca(pista, MISMA_PERSONA, viva=True):
                    del self._pistas[clave]    # lo sigue viendo otro radar
                else:
                    pista["perdida"] = ahora
            return
        if lateral == 0 or frente == 0:
            return                             # los dos ejes llegan por separado: a medio camino del (0, 0)
        x, y = en_casa(s, lateral, frente)
        # Lo que cae fuera de la habitación del radar es un reflejo o alguien tras un tabique.
        if cuarto_en(self.plano, x, y) != cuarto_en(self.plano, s["x"], s["y"]):
            return
        nueva = clave not in self._pistas or self._pistas[clave]["perdida"] is not None
        if nueva:
            # Quien aparece junto a donde alguien acaba de perderse es la misma persona.
            for otra in self._cerca({"x": x, "y": y}, 2 * MISMA_PERSONA, viva=False):
                if ahora - self._pistas[otra]["perdida"] < PERDIDO_S * 1000 and otra != clave:
                    del self._pistas[otra]
        self._pistas[clave] = {"x": x, "y": y, "hora": ahora, "perdida": None}
        if self.informe is None:
            if nueva:
                self._paso(s["zona"], "radar", s["zona"], ahora, x, y)
            return
        if nueva:
            self._paso(s["zona"], "radar", s["zona"], ahora, x, y)
        ruta = self.informe["ruta"]
        if not ruta or math.hypot(ruta[-1][0] - x, ruta[-1][1] - y) >= 0.3:
            ruta.append([round(x, 2), round(y, 2), ahora])
            del ruta[:-MAX_RUTA]

    def _cerca(self, punto: dict, distancia: float, viva: bool) -> list[tuple]:
        return [k for k, p in self._pistas.items() if p is not punto and (p["perdida"] is None) == viva
                and math.hypot(p["x"] - punto["x"], p["y"] - punto["y"]) < distancia]

    # ------------------------------------------------ ya no se ve
    def _deducir(self, ahora: int) -> None:
        i = self.informe
        if i is None or not i["pasos"] or any(self._vale(e) == "on" for e in self._movimiento):
            return
        vivas = [p for p in self._pistas.values() if p["perdida"] is None]
        idas = [p for p in self._pistas.values() if p["perdida"] is not None]
        if any(ahora - p["perdida"] < PERDIDO_S * 1000 for p in idas):
            return   # `latido` vuelve a mirarlo enseguida
        paso = next((p for p in reversed(i["pasos"]) if not p["robot"]), None)
        # Si después lo ha visto un sensor de movimiento, manda lo último.
        idas = [p for p in idas if not (paso and paso["causa"] == "movimiento" and paso["ultimo"] > p["perdida"])]
        if idas:
            ultima = max(idas, key=lambda p: p["hora"])
            puede, fuera = tras_punto(self.plano, ultima["x"], ultima["y"])
            seguro = len(puede) + fuera == 1
        elif vivas:
            return
        else:
            if paso is None or paso["causa"] != "movimiento":
                return
            puede, fuera = tras_zona(self.plano, paso["zona"])
            seguro = False
        if (puede or fuera) and (puede, fuera) != (i["puede"], i["fuera"]):
            i["puede"], i["fuera"], i["seguro"] = puede, fuera, seguro
            self._guardar(ahora)
            self._contar()

    def latido(self, ahora: int | None = None) -> None:
        """Dos veces por segundo mientras pasa algo: lo que depende del paso del tiempo."""
        if self.informe is None and self._sospecha is None:
            return
        ahora = ahora or tiempo.ahora_ms()
        with self._cerrojo:
            if self._sospecha or self.informe and self.informe.get("motivo") == "movimiento":
                self._mirar_alarma(ahora)
            self._deducir(ahora)
            self._contar()

    def bucle(self) -> None:
        while not self.m.parar.wait(0.5):
            try:
                self.latido()
            except Exception as e:
                print(f"guardia: error interno ({type(e).__name__})", flush=True)

    # ------------------------------------------------ contarlo
    def _contar(self, primero: bool = False) -> None:
        i = self.informe
        if i is None or not self.plano["avisar"] or self._mandando:
            return
        texto = frase(i)
        if texto == self._dicho or not primero and time.monotonic() - self._dicho_en < (
                AVISO_MOVIMIENTO_S if i.get("motivo") == "movimiento" else AVISO_S):
            return
        self._mandando, self._dicho_en = True, time.monotonic()
        # Fuera del hilo que escucha: mandar el aviso no puede retrasar lo siguiente que pase.
        threading.Thread(target=self._mandar, args=(i, texto), daemon=True, name="guardia-aviso").start()

    def _mandar(self, informe: dict, texto: str) -> None:
        """`aviso` dice cómo fue el último: si no consta que ha llegado, la app lo manda también por su cuenta."""
        aviso = "fallo"
        try:
            titulo = "Movimiento con la alarma puesta" if informe.get("motivo") == "movimiento" else "¡Ha saltado la alarma!"
            dicho = self.m.avisar({"categoria": "alarma", "clave": CLAVE_AVISO, "titulo": titulo,
                                   "cuerpo": texto, "urgente": True})
            if dicho:
                self._dicho = texto   # si falla, `latido` lo reintenta
                aviso = "sin_confirmar" if dicho == "sin_confirmar" else "entregado"
        finally:
            with self._cerrojo:
                informe["aviso"] = aviso
            self._mandando = False

    def estado(self) -> dict:
        """Lo que enseñan igual el iPhone y todos los iPads."""
        with self._cerrojo:
            ojos = [{"zona": s["zona"], "tipo": s["tipo"],
                     "conocido": all(e in self._estados for e in ([s["entidad"]] if s["tipo"] == "movimiento" else s["objetivos"][0]))}
                    for s in (self.plano or {}).get("sensores", [])]
            vivas = [[round(p["x"], 2), round(p["y"], 2)] for p in self._pistas.values() if p["perdida"] is None]
            return {"configurada": self.plano is not None, "quitado": bool(self.base.ajuste("alarma_plano_quitado")),
                    "sonando": self.informe is not None,
                    "alarma_conocida": bool(self.plano) and self._vale(self.plano["alarma"]) is not None,
                    "sensores": ojos, "ahora": vivas if self.informe else [],
                    "informes": [{**i, "frase": frase(i)} for i in self.informes]}
