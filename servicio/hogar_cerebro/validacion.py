"""Validación de todo lo que llega por la API: tipos, longitudes y rangos. Nada se guarda sin pasar por aquí."""

import json
import re
import unicodedata

from . import tiempo

GRUPOS = {"uso", "orden", "rutina", "escena", "voz", "propuesta", "musica", "casa"}
ORIGENES = {"mano", "voz", "rutina", "automatizacion", "widget", "control", "siri", "sugerencia", "sistema", "desconocido"}
TIPOS_APARATO = {"ipad", "iphone", "mac"}
METRICAS = {"temperature", "humidity", "target", "brightness", "battery", "power"}
RESPUESTAS = {"vista", "si", "no", "nunca", "caducada"}
HORA_MINIMA = 1_420_070_400_000  # 2015-01-01
_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_ENTIDAD = re.compile(r"^[a-z_]{1,40}\.[a-z0-9_]{1,200}$")
_DIA = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RELOJ = re.compile(r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
# Caracteres de control y de dirección del texto (pueden disfrazar lo que se ve).
_RAROS = {"Cc", "Cf", "Cs", "Co", "Cn"}


class Invalido(ValueError):
    pass


def texto(v, maximo: int, obligatorio: bool = False, nombre: str = "texto") -> str | None:
    if v is None:
        if obligatorio:
            raise Invalido(f"falta {nombre}")
        return None
    if not isinstance(v, str):
        raise Invalido(f"{nombre} no es texto")
    limpio = "".join(ch for ch in v if unicodedata.category(ch) not in _RAROS or ch in " ").strip()
    if obligatorio and not limpio:
        raise Invalido(f"falta {nombre}")
    return limpio[:maximo] if limpio else None


def parrafo(v, maximo: int, nombre: str) -> str | None:
    """Como `texto`, pero conserva los saltos de línea."""
    if v is None:
        return None
    if not isinstance(v, str):
        raise Invalido(f"{nombre} no es texto")
    return "\n".join(texto(x, maximo) or "" for x in v[:maximo * 2].splitlines()).strip()[:maximo] or None


def clave(v, nombre: str = "clave", obligatorio: bool = False) -> str | None:
    t = texto(v, 200, obligatorio, nombre)
    if t is not None and len(v) > 200:
        raise Invalido(f"{nombre} demasiado larga")
    return t


def entero(v, minimo: int, maximo: int, nombre: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not minimo <= v <= maximo:
        raise Invalido(f"{nombre} fuera de rango")
    return v


def numero(v, minimo: float, maximo: float, nombre: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or not minimo <= v <= maximo:
        raise Invalido(f"{nombre} fuera de rango")
    return float(v)


def hora(v, nombre: str = "hora") -> int:
    return entero(v, HORA_MINIMA, tiempo.ahora_ms() + tiempo.DIA_MS, nombre)


def identificador(v, nombre: str = "id") -> str:
    if not isinstance(v, str) or not _ID.match(v):
        raise Invalido(f"{nombre} no válido")
    return v


def valor_simple(v, nombre: str) -> str | None:
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)) and v == v and abs(v) < 1e12:
        return f"{v:g}" if isinstance(v, float) else str(v)
    if isinstance(v, str):
        return texto(v, 200, nombre=nombre)
    raise Invalido(f"{nombre} no válido")


def objeto(v, nombre: str, obligatorio: bool = False) -> dict | None:
    if v is None and not obligatorio:
        return None
    if not isinstance(v, dict):
        raise Invalido(f"{nombre} no válido")
    return v


def aparato(v, obligatorio: bool = True) -> dict | None:
    v = objeto(v, "aparato", obligatorio)
    if v is None:
        return None
    tipo = v.get("tipo")
    return {
        "id": identificador(v.get("id"), "aparato.id"),
        "nombre": texto(v.get("nombre"), 80, nombre="aparato.nombre"),
        "tipo": tipo if tipo in TIPOS_APARATO else None,
    }


def sujeto(v) -> dict | None:
    v = objeto(v, "sujeto")
    if v is None:
        return None
    entidad = v.get("entidad")
    if entidad is not None and (not isinstance(entidad, str) or not _ENTIDAD.match(entidad)):
        raise Invalido("sujeto.entidad no válida")
    resultado = {
        "clave": clave(v.get("clave"), "sujeto.clave"),
        "nombre": texto(v.get("nombre"), 80, nombre="sujeto.nombre"),
        "habitacion": texto(v.get("habitacion"), 60, nombre="sujeto.habitacion"),
        "entidad": entidad,
        "tipo": texto(v.get("tipo"), 30, nombre="sujeto.tipo"),
    }
    if not resultado["clave"] and not entidad:
        raise Invalido("sujeto sin clave")
    resultado["clave"] = resultado["clave"] or entidad
    return resultado


def registro(v) -> dict:
    v = objeto(v, "registro", True)
    r = {
        "id": identificador(v.get("id")),
        "hora": hora(v.get("hora")),
        "zona": v.get("zona") if tiempo.zona(v.get("zona")) else None,
        "aparato": aparato(v.get("aparato"), obligatorio=False),
        "persona": clave(v.get("persona"), "persona"),
        "grupo": v.get("grupo"),
        "accion": texto(v.get("accion"), 40, nombre="accion"),
        "sujeto": sujeto(v.get("sujeto")),
        "valor": valor_simple(v.get("valor"), "valor"),
        "antes": valor_simple(v.get("antes"), "antes"),
        "origen": v.get("origen") if v.get("origen") in ORIGENES else "desconocido",
        "causa": None if v.get("causa") is None else identificador(v.get("causa"), "causa").lower(),
        "contexto": None if v.get("contexto") is None else identificador(v.get("contexto"), "contexto"),
        "ok": None,
        "ms": None if v.get("ms") is None else entero(v.get("ms"), 0, 86_400_000, "ms"),
        "datos": None,
    }
    if r["grupo"] not in GRUPOS:
        raise Invalido("grupo desconocido")
    if v.get("ok") is not None:
        if not isinstance(v["ok"], bool):
            raise Invalido("ok no válido")
        r["ok"] = int(v["ok"])
    datos = objeto(v.get("datos"), "datos")
    if datos is not None:
        bruto = json.dumps(datos, ensure_ascii=False, separators=(",", ":"))
        if len(bruto.encode()) > 2048:
            raise Invalido("datos demasiado grandes")
        r["datos"] = bruto
    if r["grupo"] == "casa" and (r["sujeto"] is None or r["valor"] is None):
        raise Invalido("casa sin sujeto o valor")
    if r["grupo"] == "propuesta" and r["valor"] not in RESPUESTAS:
        raise Invalido("respuesta de propuesta no válida")
    return r


def medida(v) -> dict:
    v = objeto(v, "medida", True)
    metrica = v.get("metrica")
    if metrica not in METRICAS:
        raise Invalido("metrica desconocida")
    return {
        "sujeto": clave(v.get("sujeto"), "sujeto", obligatorio=True),
        "metrica": metrica,
        "hora": hora(v.get("hora")),
        "valor": numero(v.get("valor"), -1e7, 1e7, "valor"),
    }


def _lista(v, nombre: str, maximo: int) -> list:
    if v is None:
        return []
    if not isinstance(v, list) or len(v) > maximo:
        raise Invalido(f"{nombre} no válido")
    return v


def catalogo(v) -> dict:
    v = objeto(v, "catalogo", True)
    cosas = []
    for c in _lista(v.get("cosas"), "cosas", 2000):
        c = objeto(c, "cosa", True)
        s = sujeto(c)
        puede = [p for p in _lista(c.get("puede"), "puede", 20) if isinstance(p, str) and len(p) <= 20]
        cosas.append({**s, "puede": puede})

    def pares(nombre: str, maximo: int, campo: str = "clave") -> list:
        resultado = []
        for x in _lista(v.get(nombre), nombre, maximo):
            x = objeto(x, nombre, True)
            resultado.append({campo: clave(x.get(campo), campo, obligatorio=True),
                              "nombre": texto(x.get("nombre"), 80, nombre="nombre")})
        return resultado

    automatizaciones = []
    for a in _lista(v.get("automatizaciones"), "automatizaciones", 1000):
        a = objeto(a, "automatizacion", True)
        automatizaciones.append({"nombre": texto(a.get("nombre"), 120, nombre="nombre") or "",
                                 "resumen": texto(a.get("resumen"), 500, nombre="resumen") or ""})
    return {
        "aparato": aparato(v.get("aparato")),
        "cosas": cosas,
        "escenas": pares("escenas", 500),
        "rutinas": pares("rutinas", 500),
        "automatizaciones": automatizaciones,
        "personas": pares("personas", 50),
    }


def respuesta(v) -> dict:
    v = objeto(v, "respuesta", True)
    if v.get("respuesta") not in RESPUESTAS:
        raise Invalido("respuesta no válida")
    return {
        "id": identificador(v.get("id")),
        "hora": hora(v.get("hora")),
        "respuesta": v["respuesta"],
        "aparato": aparato(v.get("aparato"), obligatorio=False),
        "persona": clave(v.get("persona"), "persona"),
        "util": v.get("util") is not False,
        "motivo": texto(v.get("motivo"), 300, nombre="motivo"),
    }


def _minuto(v, nombre: str) -> int:
    if not isinstance(v, str) or not _RELOJ.match(v):
        raise Invalido(f"{nombre} no válido")
    return int(v[:2]) * 60 + int(v[3:])


def _entero(v, minimo: int, maximo: int, nombre: str) -> int:
    if not isinstance(v, int) or isinstance(v, bool) or not minimo <= v <= maximo:
        raise Invalido(f"{nombre} no válido")
    return v


def preferencia(v) -> dict:
    """Un cambio pedido sobre una sugerencia: callarla, solo en ciertos momentos o esperar más."""
    v = objeto(v, "preferencia", True)
    callar, solo_, espera = v.get("callar"), objeto(v.get("solo"), "solo"), v.get("espera")
    if callar is not None and callar != "siempre":
        callar = _entero(callar, 1, 365, "callar")
    solo = {}
    if solo_ and (solo_.get("desde") is not None or solo_.get("hasta") is not None):
        solo["desde"], solo["hasta"] = _minuto(solo_.get("desde"), "desde"), _minuto(solo_.get("hasta"), "hasta")
        if solo["desde"] == solo["hasta"]:
            raise Invalido("horas no válidas")
    if solo_ and solo_.get("dias") is not None:
        if not isinstance(solo_["dias"], list) or not 1 <= len(solo_["dias"]) <= 7:
            raise Invalido("dias no válido")
        solo["dias"] = sorted({_entero(d, 1, 7, "dias") for d in solo_["dias"]})
    if solo_ and solo_.get("casa") is not None:
        if solo_["casa"] not in ("alguien", "vacia"):
            raise Invalido("casa no válido")
        solo["casa"] = solo_["casa"]
    if espera is not None:
        espera = _entero(espera, 1, 240, "espera")
    if not callar and not solo and not espera:
        raise Invalido("no dice qué cambiar")
    if v.get("alcance", "esta") not in ("esta", "cosa"):
        raise Invalido("alcance no válido")
    return {
        "id": identificador(v.get("id")),
        "alcance": v.get("alcance", "esta"),
        "callar": callar, "solo": solo, "espera": espera,
        "nota": texto(v.get("nota"), 200, nombre="nota"),
        "aparato": aparato(v.get("aparato"), obligatorio=False),
        "persona": clave(v.get("persona"), "persona"),
    }


def borrado(v) -> tuple[str, object]:
    v = objeto(v, "borrado", True)
    if v.get("confirmar") != "BORRAR":
        raise Invalido("falta confirmar")
    opciones = [k for k in ("dia", "persona", "aparato", "todo") if k in v]
    if len(opciones) != 1:
        raise Invalido("indica una sola cosa que borrar")
    k = opciones[0]
    if k == "todo":
        if v["todo"] is not True:
            raise Invalido("todo no válido")
        return k, True
    if k == "dia":
        if not isinstance(v["dia"], str) or not _DIA.match(v["dia"]):
            raise Invalido("dia no válido")
        try:
            d = tiempo.dia_de_numero(int(v["dia"].replace("-", "")))
        except ValueError:
            raise Invalido("dia no válido") from None
        return k, tiempo.dia_numero(d)
    if k == "aparato":
        return k, identificador(v["aparato"], "aparato")
    return k, clave(v["persona"], "persona", obligatorio=True)


def red_aparatos(v) -> list[dict]:
    from . import vigia
    lista = objeto(v, "aparatos", True).get("aparatos")
    if not isinstance(lista, list) or len(lista) > 200:
        raise Invalido("aparatos no válidos")
    fuera = []
    for x in lista:
        x = objeto(x, "aparato", True)
        if x.get("tipo") not in vigia.TIPOS or not isinstance(x.get("vigilado"), bool) or not isinstance(x.get("protegido"), bool):
            raise Invalido("aparato no válido")
        fuera.append({"id": vigia.id_valido(x.get("id")), "tipo": x["tipo"], "vigilado": x["vigilado"], "protegido": x["protegido"]})
    return fuera


def red_bloqueo(v) -> tuple[str, str | None, str | None, bool]:
    """Aparato, dominio o servicio (uno solo) y si se pone o se quita. Exige que la app haya preguntado."""
    from . import vigia
    from .empresas import principal
    from .ha import host_valido
    v = objeto(v, "bloqueo", True)
    if v.get("confirmado") is not True:
        raise Invalido("falta confirmar")
    dominio, servicio, poner = v.get("dominio"), v.get("servicio"), v.get("bloquear")
    if not isinstance(poner, bool) or (dominio is None) == (servicio is None):
        raise Invalido("bloqueo no válido")
    if dominio is not None:
        if not isinstance(dominio, str) or dominio != dominio.lower() or not host_valido(dominio) or principal(dominio) is None:
            raise Invalido("dominio no válido")
    elif not isinstance(servicio, str) or not re.fullmatch(r"[a-z0-9_-]{1,60}", servicio):
        raise Invalido("servicio no válido")
    return vigia.id_valido(v.get("aparato")), dominio, servicio, poner


def leer_json(cuerpo: bytes):
    """JSON estricto: UTF-8, sin NaN ni Infinity y sin anidar sin fin."""
    def rechazar(_):
        raise Invalido("número no válido")
    try:
        return json.loads(cuerpo.decode("utf-8"), parse_constant=rechazar)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError):
        raise Invalido("JSON no válido") from None
