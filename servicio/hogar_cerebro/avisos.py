"""Avisos a los aparatos de casa, directos a Apple (APNs) con la clave .p8 de quien lo instala. Sin intermediarios.

Todo está en `data/avisos` (carpeta 700):
  AuthKey.p8      la clave de Apple. La copia aquí el dueño; el servicio solo la lee.
  apns.json       {"key_id": "ABCDE12345", "team_id": "FGHIJ67890", "topic": "com.ejemplo.app"}. También la copia él.
  aparatos.json   los aparatos apuntados (los apunta la app al abrirse).
  para-home-assistant.json   lo que necesita Home Assistant para pedir un aviso: una clave que solo sirve para eso.

Lo urgente (humo) no puede esperar: nada de aquí toca la base de datos, que puede estar ocupada con las estadísticas.
Firma con el `openssl` de la imagen y habla con Apple con `curl`, porque Apple exige HTTP/2. Los datos les llegan por
la entrada estándar: así no salen en la lista de procesos. Los identificadores de los aparatos no se enseñan nunca.
"""

import base64
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import unicodedata
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import firma, tiempo
from .ha import texto_aviso
from .validacion import Invalido, objeto, texto

CLAVE, AJUSTES = "AuthKey.p8", "apns.json"
APARATOS, PARA_HA = "aparatos.json", "para-home-assistant.json"
SERVIDORES = {"production": "https://api.push.apple.com", "sandbox": "https://api.sandbox.push.apple.com"}
MAX_APARATOS = 30
# El humo se pide a la vez aquí y por Home Assistant, que también pregunta aquí: el mismo aviso dos veces en este rato
# suena una; la segunda vez solo se intenta con los que fallaron. Da tiempo a que Home Assistant tropiece una vez y no llega al
# minuto, que es cuando Hogar repite el aviso para que alguien lo oiga.
REPETIDO_S = 45
# Lo que cada uno puede quitarse en Hogar › Ajustes › Avisos. El mismo reparto que hace Home Assistant.
ELEGIBLES = {"personas", "alarma", "puertas", "encendido", "ideas"}
# Los que llevan botones propios, según cómo empieza su clave. También en los dos sitios.
BOTONES = {"humo:": "humo", "plantas:": "plantas", "atenta:pregunta:": "atenta", "atenta:hecho:": "atenta-hecho",
           "alarma:triggered": "alarma", "alarma:foto:": "alarma"}
SALTA = "alarma:triggered"      # la clave de que alguien ha entrado: la única con sirena
_DISPOSITIVO = re.compile(r"[A-Za-z0-9-]{1,40}")
_TOKEN = re.compile(r"[0-9a-f]{32,200}")
_CATEGORIA = re.compile(r"[a-z][a-z0-9_-]{0,29}")
_HORA = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
_SILENCIO = re.compile(r"silencio=(\d\d):(\d\d)-(\d\d):(\d\d)")
_APPLE_ID = re.compile(r"[A-Z0-9]{10}")
_TOPIC = re.compile(r"[A-Za-z0-9.-]{3,150}")


class SinPreparar(Exception):
    """Falta la clave o no hay ningún aparato: quien lo pide tiene que mandarlo por otro lado."""


# ---------------------------------------------------------------- a quién le toca
def le_toca(categoria: str, urgente: bool, partes: list[str]) -> bool:
    """Lo de seguridad y cualquier categoría nueva va a todos; que salte la alarma, también. Lo demás, a quien no se lo
    haya quitado."""
    if categoria not in ELEGIBLES or (categoria == "alarma" and urgente):
        return True
    return categoria in partes


def en_silencio(avisos: str, hora: str) -> bool:
    m = _SILENCIO.search(avisos)
    if not m:
        return False
    h, mi = map(int, hora.split(":"))
    ahora, desde, hasta = h * 60 + mi, int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])
    return desde <= ahora < hasta if desde <= hasta else (ahora >= desde or ahora < hasta)


def grupo(clave: str) -> str:
    """Dos avisos con el mismo grupo no se suman: el segundo sustituye al primero. Va en una cabecera, sin tildes."""
    return unicodedata.normalize("NFKD", clave).encode("ascii", "ignore").decode()[:64]


def carga(a: dict, silencio: bool, partes: list[str] | tuple = ()) -> str:
    """`partes`: lo que ha dicho ese aparato. «sirena», si su Hogar lleva el sonido de la alarma; «critico», si Apple y la persona
    dejan que suene aunque esté en silencio o en No molestar. Lo mismo hace Home Assistant."""
    critico = a["urgente"] and "critico" in partes and (a["categoria"] == "humo" or a["clave"] == SALTA)
    aps = {"alert": {"title": a["titulo"], "body": a["cuerpo"]}, "thread-id": a["categoria"],
           "interruption-level": "passive" if silencio else ("time-sensitive" if a["urgente"] else "active")}
    if not silencio:
        aps["sound"] = "alarma.caf" if a["urgente"] and a["clave"] == SALTA and "sirena" in partes else "default"
    if critico:
        aps["interruption-level"] = "critical"
        aps["sound"] = {"critical": 1, "name": aps["sound"], "volume": 1.0}
    for principio, botones in BOTONES.items():
        if a["clave"].startswith(principio):
            aps["category"] = botones
    return json.dumps({"aps": aps, "clave": a["clave"]}, ensure_ascii=False)


# ---------------------------------------------------------------- validar lo que llega
def aparato(v) -> dict:
    v = objeto(v, "aparato", True)
    nombre, token = v.get("dispositivo"), v.get("token")
    if not isinstance(nombre, str) or not _DISPOSITIVO.fullmatch(nombre):
        raise Invalido("dispositivo no válido")
    if not isinstance(token, str) or not _TOKEN.fullmatch(token):
        raise Invalido("token no válido")
    if v.get("entorno") not in SERVIDORES:
        raise Invalido("entorno no válido")
    return {"dispositivo": nombre, "token": token, "entorno": v["entorno"], "avisos": texto(v.get("avisos"), 300, nombre="avisos") or ""}


def aviso(v) -> dict:
    v = objeto(v, "aviso", True)
    categoria, hora, urgente = v.get("categoria"), v.get("hora"), v.get("urgente", False)
    if not isinstance(categoria, str) or not _CATEGORIA.fullmatch(categoria):
        raise Invalido("categoria no válida")
    if hora is not None and (not isinstance(hora, str) or not _HORA.fullmatch(hora)):
        raise Invalido("hora no válida")
    if urgente not in (True, False):                # también 0 y 1
        raise Invalido("urgente no válido")
    if v.get("callado", False) not in (True, False):
        raise Invalido("callado no válido")
    return {"categoria": categoria, "clave": texto(v.get("clave"), 120, True, "clave"),
            "titulo": texto(v.get("titulo"), 150, True, "titulo"), "cuerpo": texto(v.get("cuerpo"), 800, nombre="cuerpo") or "",
            "urgente": bool(urgente), "persona": texto(v.get("persona"), 100, nombre="persona"), "hora": hora,
            "callado": bool(v.get("callado", False))}


# ---------------------------------------------------------------- hablar con Apple
def _b64(datos: bytes) -> str:
    return base64.urlsafe_b64encode(datos).rstrip(b"=").decode()


def der_a_plana(der: bytes) -> bytes:
    """La firma de `openssl` (DER: dos números) en los 64 bytes seguidos que pide ES256."""
    if len(der) < 8 or der[0] != 0x30 or der[1] != len(der) - 2:
        raise ValueError("firma no válida")
    salida, i = b"", 2
    for _ in range(2):
        if der[i] != 0x02:
            raise ValueError("firma no válida")
        n = der[i + 1]
        numero = der[i + 2:i + 2 + n].lstrip(b"\0")
        if len(numero) > 32:
            raise ValueError("firma no válida")
        salida += numero.rjust(32, b"\0")
        i += 2 + n
    return salida


class Apple:
    """El pase firmado (se guarda 40 minutos en memoria) y el envío a un aparato."""

    def __init__(self, carpeta: Path, servidores: dict = SERVIDORES, extra: tuple = ()):
        self.carpeta, self.servidores, self.extra = carpeta, servidores, extra
        self._pase, self._cerrojo = None, threading.Lock()

    def ajustes(self) -> dict | None:
        try:
            d = json.loads((self.carpeta / AJUSTES).read_text())
            bien = (_APPLE_ID.fullmatch(d["key_id"]) and _APPLE_ID.fullmatch(d["team_id"]) and _TOPIC.fullmatch(d["topic"]))
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return d if bien else None

    def preparada(self) -> bool:
        return os.access(self.carpeta / CLAVE, os.R_OK) and self.ajustes() is not None

    def pase(self, nuevo: bool = False) -> tuple[str, str]:
        with self._cerrojo:
            d = self.ajustes()
            programa = shutil.which("openssl")
            if d is None or programa is None:
                raise SinPreparar
            quien = (d["key_id"], d["team_id"])
            if not nuevo and self._pase and self._pase[0] == quien and time.monotonic() - self._pase[1] < 40 * 60:
                return self._pase[2], d["topic"]
            cabeza = _b64(json.dumps({"alg": "ES256", "kid": d["key_id"]}).encode())
            cuerpo = _b64(json.dumps({"iss": d["team_id"], "iat": int(time.time())}).encode())
            r = subprocess.run([programa, "dgst", "-sha256", "-sign", str(self.carpeta / CLAVE)], capture_output=True,
                               input=f"{cabeza}.{cuerpo}".encode(), timeout=10)
            if r.returncode != 0:
                raise SinPreparar
            pase = f"{cabeza}.{cuerpo}.{_b64(der_a_plana(r.stdout))}"
            self._pase = (quien, time.monotonic(), pase)
            return pase, d["topic"]

    def _curl(self, url: str, cabeceras: dict, cuerpo: str, espera: int) -> tuple[int, str]:
        def comillas(t: str) -> str:
            return '"' + t.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r") + '"'
        lineas = [f"url = {comillas(url)}", 'proto = "=https"', "http2", "tlsv1.2", "silent", 'request = "POST"',
                  f"max-time = {espera}", "connect-timeout = 4", 'write-out = "\\n%{http_code}"', *self.extra,
                  *(f"header = {comillas(f'{k}: {v}')}" for k, v in cabeceras.items()), f"data-binary = {comillas(cuerpo)}"]
        try:
            r = subprocess.run(["curl", "-q", "-K", "-"], input="\n".join(lineas).encode(), capture_output=True, timeout=espera + 3)
        except (OSError, subprocess.TimeoutExpired):
            return 0, ""
        salida, _, codigo = r.stdout.decode("utf-8", "replace").rpartition("\n")
        return (int(codigo) if codigo.isdecimal() else 0), salida[:500]

    def mandar(self, entorno: str, token: str, coleccion: str, cuerpo: str, espera: int = 8) -> tuple[int, str]:
        pase, topic = self.pase()
        for vuelta in range(2):
            codigo, dice = self._curl(f"{self.servidores[entorno]}/3/device/{token}", {
                "authorization": f"bearer {pase}", "apns-topic": topic, "apns-push-type": "alert", "apns-priority": "10",
                "apns-collapse-id": coleccion, "content-type": "application/json"}, cuerpo, espera)
            if vuelta == 0 and codigo == 403 and "ProviderToken" in dice:
                pase, topic = self.pase(nuevo=True)     # caducado, o han cambiado la clave
            elif vuelta == 0 and (codigo == 0 or codigo >= 500):
                time.sleep(0.3)                         # un tropiezo de la red
            else:
                break
        return codigo, dice


# ---------------------------------------------------------------- nonces en memoria
class Nonces:
    """De un solo uso, sin base de datos. Tras un reinicio se rechaza lo firmado antes de arrancar: podría estar repetido."""

    def __init__(self, maximo: int = 20_000):
        self._vistos: OrderedDict[str, float] = OrderedDict()
        self._maximo, self._arranque, self._cerrojo = maximo, int(time.time()), threading.Lock()

    def nuevo(self, nonce: str, fecha: str) -> bool:
        ahora = time.monotonic()
        with self._cerrojo:
            while self._vistos and next(iter(self._vistos.values())) < ahora:
                self._vistos.popitem(last=False)
            if int(fecha) < self._arranque or nonce in self._vistos or len(self._vistos) >= self._maximo:
                return False
            self._vistos[nonce] = ahora + 2 * (firma.MARGEN_S + 60)
            return True


# ---------------------------------------------------------------- lo demás
def _guardar(ruta: Path, datos: dict) -> None:
    temporal = ruta.with_name(f".{ruta.name}.tmp")
    temporal.unlink(missing_ok=True)
    fd = os.open(temporal, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(datos, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temporal, ruta)


def _leer(ruta: Path) -> dict:
    try:
        d = json.loads(ruta.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


class Avisos:
    def __init__(self, datos: Path, zona, certificado: str, puerto: int, apple: Apple | None = None):
        """`zona`: la de la casa al arrancar; el bucle del servicio la pone al día (leerla de la base podría hacer esperar)."""
        self.carpeta = datos / "avisos"
        self.carpeta.mkdir(mode=0o700, exist_ok=True)
        os.chmod(self.carpeta, 0o700)
        self.zona, self.apple, self.nonces = zona, apple or Apple(self.carpeta), Nonces()
        self._cerrojo, self._turnos = threading.Lock(), {}
        self._recientes: dict[tuple, tuple[float, list[str]]] = {}
        self._aparatos = {n: a for n, a in _leer(self.carpeta / APARATOS).items() if self._bueno(n, a)}
        anterior = _leer(self.carpeta / PARA_HA)
        clave = anterior.get("clave")
        if not isinstance(clave, str) or not re.fullmatch(r"[0-9a-f]{64}", clave):
            clave = secrets.token_hex(32)
        self.clave_ha = clave
        ficha = {"puerto": puerto, "clave": clave, "certificado": certificado}
        if ficha != anterior:
            _guardar(self.carpeta / PARA_HA, ficha)

    @staticmethod
    def _bueno(nombre, a) -> bool:
        try:
            aparato({**a, "dispositivo": nombre})
            return True
        except (Invalido, TypeError):
            return False

    def estado(self) -> dict:
        n = len(self._aparatos)
        return {"estado": "falta la clave" if not self.apple.preparada() else ("preparados" if n else "sin aparatos"), "aparatos": n}

    def nombres(self) -> list[str]:
        """Cómo se llaman, sin sus identificadores: para comprobar que no falta ninguno."""
        return sorted(self._aparatos)

    def apuntar(self, d: dict) -> dict:
        nombre = d["dispositivo"]
        with self._cerrojo:
            if nombre not in self._aparatos and len(self._aparatos) >= MAX_APARATOS:
                raise Invalido("demasiados aparatos")
            nuevos = {k: v for k, v in self._aparatos.items() if v["token"] != d["token"] or k == nombre}
            nuevos[nombre] = {"token": d["token"], "entorno": d["entorno"], "avisos": d["avisos"], "actualizado": int(time.time())}
            _guardar(self.carpeta / APARATOS, nuevos)
            self._aparatos = nuevos
        return self.estado()

    def _quitar(self, nombre: str, token: str) -> None:
        """Apple dice que ya no existe. Solo si no se ha vuelto a apuntar mientras tanto."""
        with self._cerrojo:
            if self._aparatos.get(nombre, {}).get("token") == token:
                nuevos = {k: v for k, v in self._aparatos.items() if k != nombre}
                _guardar(self.carpeta / APARATOS, nuevos)
                self._aparatos = nuevos

    def enviar(self, a: dict) -> dict:
        """{"enviados": [a quién], "fallidos": [a quién no se ha podido], "apuntados": [todos los que se conocen aquí]}.
        A quien no le toca solo sale en la última: quien lo pide sabe así a quién no conocemos."""
        # Tal como queda al pasar por Home Assistant, que quita comillas y recorta: así se reconoce el mismo aviso.
        cual = (a["categoria"], grupo(texto_aviso(a["clave"], 80)), texto_aviso(a["titulo"], 80), texto_aviso(a["cuerpo"], 400))
        with self._cerrojo:
            turno = self._turnos.setdefault(cual, [threading.Lock(), 0])
            turno[1] += 1
        try:
            if not turno[0].acquire(timeout=6):
                raise SinPreparar                       # el primero no acaba: que lo mande el otro lado
            try:
                ahora = time.monotonic()
                self._recientes = {k: v for k, v in self._recientes.items() if ahora - v[0] < REPETIDO_S}
                desde, ya = self._recientes.get(cual, (ahora, []))
                r = self._repartir(a, ya)
                r["enviados"] = [*ya, *r["enviados"]]
                if r["enviados"]:
                    self._recientes = {**self._recientes, cual: (desde, r["enviados"])}
                return {**r, "apuntados": self.nombres()}
            finally:
                turno[0].release()
        finally:
            with self._cerrojo:
                turno[1] -= 1
                if not turno[1]:
                    self._turnos.pop(cual, None)

    def _repartir(self, a: dict, ya: list[str]) -> dict:
        aparatos = dict(self._aparatos)
        if not aparatos or not self.apple.preparada():
            raise SinPreparar
        self.apple.pase()                               # si la clave no vale, se sabe antes de repartir
        hora = a["hora"] or f"{tiempo.local(tiempo.ahora_ms(), self.zona):%H:%M}"
        tocan = []
        for nombre, d in aparatos.items():
            partes = d["avisos"].split(",")
            if nombre in ya or not le_toca(a["categoria"], a["urgente"], partes):
                continue
            if a["categoria"] == "personas" and a["persona"] and f"yo={a['persona']}" in partes:
                continue                                # tus propias llegadas no se avisan
            tocan.append((nombre, d, carga(a, (a.get("callado") or en_silencio(d["avisos"], hora)) and not a["urgente"], partes)))

        def uno(caso) -> tuple[str, bool | None]:
            nombre, d, cuerpo = caso
            try:
                codigo, dice = self.apple.mandar(d["entorno"], d["token"], grupo(a["clave"]), cuerpo)
            except Exception as e:                      # si falla uno, los demás salen igual
                print(f"avisos: {nombre}: {type(e).__name__}", flush=True)
                return nombre, False
            if codigo == 200:
                return nombre, True
            if codigo == 410 or "BadDeviceToken" in dice:   # app borrada o identificador caducado
                self._quitar(nombre, d["token"])
                return nombre, None
            motivo = re.search(r'"reason"\s*:\s*"(\w{1,40})"', dice)
            print(f"avisos: {nombre}: {codigo} {motivo[1] if motivo else ''}".rstrip(), flush=True)
            return nombre, False

        if not tocan:
            return {"enviados": [], "fallidos": []}
        with ThreadPoolExecutor(min(8, len(tocan)), thread_name_prefix="aviso") as hilos:
            resultado = list(hilos.map(uno, tocan))
        return {"enviados": [n for n, bien in resultado if bien], "fallidos": [n for n, bien in resultado if bien is False]}
