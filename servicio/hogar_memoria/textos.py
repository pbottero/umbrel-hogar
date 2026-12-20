"""Plantillas en español claro. Son el texto normal de las sugerencias: el modelo, si está activo, solo las
reescribe, y si algo no cuadra se queda la plantilla.

Los nombres de la casa son datos. Si se sabe su artículo («la luz del salón», «los focos»), se concuerda en
género y número; si no, van entre « » tal cual y se usan frases que no necesitan saberlo.
"""

import hashlib
from dataclasses import dataclass

from . import tiempo
from .reglas import plano

_PALABRAS = {
    "la": "luz lampara lamparita tele television tv radio calefaccion persiana cafetera estufa bomba plancha regleta "
          "tira guirnalda nevera lavadora secadora caldera depuradora maquina campana puerta ventana cortina "
          "alarma piscina consola impresora freidora bombilla tostadora placa vitroceramica olla mampara barra",
    "el": "deshumidificador humidificador ventilador enchufe foco flexo aire termo calentador aspirador robot "
          "altavoz purificador radiador toldo televisor sensor termometro horno extractor riego portatil agua "
          "microondas lavavajillas frigorifico congelador router ordenador monitor proyector equipo detector "
          "secador acuario difusor interruptor ambientador",
    "las": "luces persianas lamparas tiras cortinas bombillas ventanas puertas",
    "los": "focos enchufes altavoces ventiladores radiadores toldos sensores",
}
_ARTICULOS = {palabra: art for art, palabras in _PALABRAS.items() for palabra in palabras.split()}
_LUGARES = {
    "el": "salon dormitorio bano aseo estudio pasillo garaje sotano despacho comedor recibidor jardin porche "
          "atico trastero hall cuarto patio",
    "la": "cocina entrada terraza habitacion galeria buhardilla oficina sala biblioteca bodega",
}
_ARTICULOS_LUGAR = {palabra: art for art, palabras in _LUGARES.items() for palabra in palabras.split()}

DIAS = {"todos": "cada día", "laborables": "de lunes a viernes", "finde": "los fines de semana"}
SEMANA = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
# Verbo: (yo, tú, infinitivo, botón)
VERBOS = {"encender": ("Enciendo", "enciendes", "encender", "Encender"),
          "apagar": ("Apago", "apagas", "apagar", "Apagar"),
          "cerrar": ("Cierro", "cierras", "cerrar", "Cerrar")}


@dataclass(frozen=True)
class Nombre:
    texto: str              # como va dentro de la frase: «la luz del salón», o el nombre tal cual entre « »
    genero: str | None      # "f", "m" o None si no se sabe
    plural: bool

    @property
    def lo(self) -> str:
        """Pronombre: la, lo, las, los. Sin saber el género, «lo» (neutro)."""
        return {("f", False): "la", ("f", True): "las", ("m", True): "los"}.get((self.genero, self.plural), "lo")

    def final(self, raiz: str) -> str:
        """Concordancia del participio: encendid + a/o/as/os."""
        return raiz + {("f", False): "a", ("f", True): "as", ("m", True): "os"}.get((self.genero, self.plural), "o")

    @property
    def mayuscula(self) -> str:
        return self.texto[:1].upper() + self.texto[1:]


def nombre(n: str | None) -> Nombre:
    n = (n or "").strip() or "eso"
    art = _ARTICULOS.get(plano(n.split()[0]))
    if art is None:
        return Nombre(f"«{n}»", None, False)
    # Dentro de la frase, los aparatos van en minúscula: «la luz del salón».
    return Nombre(f"{art} {n[0].lower()}{n[1:]}", "f" if art in ("la", "las") else "m", art in ("las", "los"))


def varios(nombres: list[str]) -> Nombre:
    partes = [nombre(n) for n in nombres]
    if len(partes) == 1:
        return partes[0]
    texto = ", ".join(p.texto for p in partes[:-1]) + " y " + partes[-1].texto
    if all(p.genero for p in partes):
        return Nombre(texto, "f" if all(p.genero == "f" for p in partes) else "m", True)
    return Nombre(texto, None, False)


def cosa(n: str | None) -> str:
    return nombre(n).texto


def lugar(habitacion: str | None) -> str | None:
    if not habitacion:
        return None
    art = _ARTICULOS_LUGAR.get(plano(habitacion.split()[0]))
    return f"{art} {habitacion[0].lower()}{habitacion[1:]}" if art else None


def mayuscula(t: str) -> str:
    return t[:1].upper() + t[1:]


def dias(conjunto: str) -> str:
    return f"cada {SEMANA[int(conjunto[1])]}" if conjunto.startswith("d") else DIAS[conjunto]


def veces(n: int) -> str:
    return "1 vez" if n == 1 else f"{n} veces"


def duracion(ms: int) -> str:
    minutos = max(1, round(ms / 60_000))
    if minutos < 90:
        return "1 minuto" if minutos == 1 else f"{minutos} minutos"
    horas = round(minutos / 60)
    return f"{horas} horas" if horas < 48 else f"{round(horas / 24)} días"


def lo_normal(ms: int) -> str:
    texto = duracion(ms)
    return f"Lo normal es {texto}." if texto.startswith("1 ") else f"Lo normal son {texto}."


def _n(x: float) -> str:
    return f"{x:.0f}" if abs(x - round(x)) < 0.05 or abs(x) >= 100 else f"{x:.1f}".replace(".", ",")


def _elige(clave: str, opciones: list):
    """Variedad estable: la misma idea sale siempre igual; ideas distintas, con frases distintas."""
    return opciones[int(hashlib.sha256(clave.encode()).hexdigest(), 16) % len(opciones)]


def redactar(c) -> dict:
    """Título, detalle y botón de un candidato (ver detectores.Candidato)."""
    d = c.datos
    n = varios(d.get("nombres") or ["eso"])
    yo, tu, inf, boton = VERBOS.get(c.accion or "", ("", "", "", "Vale"))
    sabido = n.genero is not None
    hazlo = f"{inf}{n.lo}" if sabido else "hacerlo"         # «apagarla» o «hacerlo»
    lo_haces = f"{n.lo} {tu}" if sabido else "lo haces"     # «la apagas» o «lo haces»
    k = c.clave

    if c.clase == "hora":
        reloj = tiempo.reloj(d["minuto"])
        if c.tipo == "ahora":
            detalle = _elige(k, [f"Sueles {hazlo} sobre las {reloj}: {c.veces} de los últimos {c.de} días.",
                                 f"A esta hora {lo_haces} casi siempre: {c.veces} de {c.de} días."])
            return {"titulo": f"¿{yo} {n.texto}?", "detalle": detalle, "si": boton}
        titulo = _elige(k, [f"¿{yo} {n.texto} {dias(d['conjunto'])} a las {reloj}?",
                            f"¿{yo} {n.texto} a las {reloj}, {dias(d['conjunto'])}?"])
        detalle = _elige(k + "|d", [f"{mayuscula(lo_haces)} a esa hora {dias(d['conjunto'])}: {c.veces} de {c.de} veces.",
                                    f"Lo has hecho {c.veces} de {c.de} días, casi siempre hacia las {reloj}."])
        return {"titulo": titulo, "detalle": detalle, "si": "Crear rutina"}

    if c.clase == "salir":
        if c.tipo == "ahora":
            return {"titulo": f"¿{yo} {n.texto}?",
                    "detalle": _elige(k, ["No queda nadie en casa.", f"Ya no hay nadie en casa y sueles {hazlo} al salir."]),
                    "si": boton}
        return {"titulo": _elige(k, [f"¿{yo} {n.texto} cuando se vaya el último?",
                                     f"¿{yo} {n.texto} al quedarse la casa vacía?"]),
                "detalle": f"{mayuscula(lo_haces)} al salir: {c.veces} de las últimas {c.de} veces que la casa se quedó vacía.",
                "si": "Crear rutina"}

    if c.clase == "llegar":
        noche = " de noche" if d.get("noche") else ""
        return {"titulo": f"¿{yo} {n.texto} al llegar a casa{noche}?",
                "detalle": f"{mayuscula(lo_haces)} nada más llegar{noche}: {c.veces} de {c.de} veces.",
                "si": "Crear rutina"}

    if c.clase == "tras":
        a = nombre(d["nombre_a"])
        if d["disparo"] == "movimiento":
            cuando = f"{a.texto} {'detecten' if a.plural else 'detecte'} movimiento"
        else:
            verbo = {"on": "se encienda", "off": "se apague", "open": "se abra", "closed": "se cierre"}.get(
                d["disparo"], "cambie")
            cuando = f"{verbo}{'n' if a.plural else ''} {a.texto}"
        return {"titulo": f"¿{yo} {n.texto} cuando {cuando}?",
                "detalle": f"{mayuscula(lo_haces)} en los minutos siguientes: {c.veces} de {c.de} veces.",
                "si": "Crear rutina"}

    if c.clase == "duracion":
        lleva = "llevan" if n.plural else "lleva"
        if c.accion:
            ofrece = f" ¿{mayuscula(n.lo)} {yo.lower()}?" if sabido else f" ¿{yo} {n.texto}?"
            return {"titulo": f"{n.mayuscula} {lleva} {duracion(d['lleva'])} {n.final('encendid')}",
                    "detalle": lo_normal(d["normal"]) + ofrece, "si": boton}
        extra = " No queda nadie en casa." if d.get("vacia") else ""
        return {"titulo": f"{n.mayuscula} {lleva} {duracion(d['lleva'])} {n.final('abiert')}",
                "detalle": lo_normal(d["normal"]) + extra, "si": "Vale"}

    if c.clase == "valor":
        v, normal, sitio = _n(d["valor"]), _n(d["normal"]), lugar(d.get("habitacion"))
        if d["metrica"] == "temperature":
            titulo = f"Hace {v} °C en {sitio}" if sitio else f"{n.mayuscula} marca {v} °C"
            return {"titulo": titulo, "detalle": f"Lo normal a esta hora son {normal} °C.", "si": "Vale"}
        if d["metrica"] == "humidity":
            titulo = f"Humedad del {v} % en {sitio}" if sitio else f"{n.mayuscula} marca un {v} % de humedad"
            return {"titulo": titulo, "detalle": f"Lo normal a esta hora es un {normal} %.", "si": "Vale"}
        return {"titulo": f"{n.mayuscula} {'gastan' if n.plural else 'gasta'} {v} W",
                "detalle": f"Lo normal es como mucho {normal} W.", "si": "Vale"}

    if c.clase == "callado":
        return {"titulo": f"{n.mayuscula} no {'dan' if n.plural else 'da'} señales",
                "detalle": f"Nada desde hace {duracion(d['lleva'])}. Puede que le falte pila o conexión.", "si": "Vale"}

    if c.clase == "seguridad":
        que = {"moisture": "agua", "smoke": "humo", "gas": "gas", "carbon_monoxide": "monóxido de carbono"}.get(
            d.get("sensor"), "un peligro")
        return {"titulo": f"{n.mayuscula} detecta {que}", "detalle": "Revísalo cuanto antes.", "si": "Vale"}

    if c.clase == "correccion":
        hace = {"on": "Enciende", "off": "Apaga", "closed": "Cierra", "open": "Abre"}.get(d["valor"], "Cambia")
        vuelta = {"on": "apagar", "off": "encender", "closed": "abrir", "open": "cerrar"}.get(d["valor"])
        quien = f"«{d['automatizacion']}»" if d.get("automatizacion") else "esa automatización"
        corriges = f"{n.lo} vuelves a {vuelta}" if sabido and vuelta else "lo cambias"
        return {"titulo": f"¿Cambio {quien}?",
                "detalle": f"{hace} {n.texto} y {corriges} enseguida: {c.veces} de {c.de} veces.", "si": "Revisar"}

    if c.clase == "sin_uso":
        rutina = (d.get("nombres") or ["eso"])[0]
        return {"titulo": f"¿Quito la rutina «{rutina}»?",
                "detalle": _elige(k, [f"Nadie la usa desde hace {d['dias']} días.",
                                      f"Lleva {d['dias']} días sin usarse."]), "si": "Revisar"}
    return {"titulo": "Algo ha cambiado en casa", "detalle": "", "si": "Vale"}


def resumen(datos: dict) -> str:
    """Frase del resumen de estadísticas: total, comparación, lo más usado y el día con más uso."""
    total, dias_, anterior = datos["total"], datos["dias"], datos.get("anterior")
    periodo = {7: "Esta semana", 30: "Estos 30 días", 365: "Este año"}.get(dias_, f"Estos {dias_} días")
    if not total:
        return f"{periodo}, nada apuntado todavía."
    frase = f"{periodo}, {'1 acción' if total == 1 else f'{total} acciones'}"
    if anterior:
        diferencia = total - anterior
        if abs(diferencia) <= max(2, anterior // 20):
            frase += ", parecido al periodo anterior"
        else:
            frase += f", {abs(diferencia)} {'más' if diferencia > 0 else 'menos'} que el periodo anterior"
    frases = [frase + "."]
    cosas = datos.get("cosas") or []
    if cosas:
        primera = f"{cosa(cosas[0]['nombre'])} ({veces(cosas[0]['total'])})"
        segunda = f" y {cosa(cosas[1]['nombre'])} ({cosas[1]['total']})" if len(cosas) > 1 else ""
        frases.append(f"Lo más usado: {primera}{segunda}.")
    if datos.get("dia_top") is not None:
        frases.append(f"El día con más uso, el {SEMANA[datos['dia_top']]}.")
    return " ".join(frases)


def para_modelo(c) -> dict:
    """Lo que ve el modelo para reescribir una sugerencia: los mismos datos que usa la plantilla."""
    d, plantilla = c.datos, redactar(c)
    base = {"tipo": c.tipo, "aparato": " y ".join(d.get("nombres") or [])}
    if c.accion:
        base["accion"] = c.accion
    if c.clase == "hora":
        base.update({"cuando": f"a las {tiempo.reloj(d['minuto'])}, {dias(d['conjunto'])}", "veces": c.veces, "de": c.de})
    elif c.clase in ("salir", "llegar", "tras"):
        cuando = {"salir": "cuando se va el último de casa",
                  "llegar": "al llegar a casa" + (" de noche" if d.get("noche") else ""),
                  "tras": f"justo después de que cambie «{d.get('nombre_a')}»"}[c.clase]
        base.update({"cuando": cuando, "veces": c.veces, "de": c.de})
    elif c.clase == "duracion":
        base.update({"que_pasa": f"{'encendido' if c.accion else 'abierto'} desde hace {duracion(d['lleva'])}",
                     "lo_normal": duracion(d["normal"]), "ofrecer": c.accion or "nada"})
    elif c.clase in ("valor", "callado", "seguridad"):
        base.update({"que_pasa": plantilla["titulo"], "lo_normal": plantilla["detalle"], "ofrecer": "nada"})
    elif c.clase == "correccion":
        base = {"tipo": "cambio", "automatizacion": d.get("automatizacion") or "",
                "que_hace": plantilla["detalle"].split(" y ")[0], "que_corriges": "lo deshaces enseguida",
                "veces": c.veces, "de": c.de}
    elif c.clase == "sin_uso":
        base = {"tipo": "cambio", "rutina": (d.get("nombres") or [""])[0], "sin_usar": f"{d['dias']} días"}
    return base
