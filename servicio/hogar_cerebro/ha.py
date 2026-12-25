"""Conexión con Home Assistant: solo lectura, más un único servicio para mandar avisos.

- Direcciones solo http/https de red privada (o host.docker.internal), comprobadas al conectar y sin seguir
  redirecciones.
- Toda petición pasa por `ClienteHA._pedir`, que solo deja leer unas rutas fijas y escribir en
  `shell_command.hogar_enviar`.
"""

import codecs
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

from . import casa_ha, tiempo
from .validacion import Invalido

RUTA_AVISO = "/api/services/shell_command/hogar_enviar?return_response"
_LECTURAS = re.compile(r"^/api/(states|config|stream\?restrict=[a-z_,]{1,120}|"
                       r"history/period/[0-9A-Za-z:.%-]{10,40}\?[A-Za-z0-9_.,=&%:-]{1,4000})$")
_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_TOKEN = re.compile(r"^[A-Za-z0-9._-]{20,1000}$")
_ETIQUETA = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
EVENTOS = "state_changed,call_service,automation_triggered,script_started"
MAX_RESPUESTA = 16 * 1024 * 1024
# /api/states se lee entidad a entidad (puede pesar decenas de MB) y de cada una se guarda solo lo que se usa.
MAX_ESTADOS = 128 * 1024 * 1024
MAX_ELEMENTO = 1024 * 1024
ATRIBUTOS = ("friendly_name", "device_class", "unit_of_measurement", "current_temperature", "temperature", "brightness")
MAX_LINEA_SSE = 1024 * 1024


class SinPermiso(Exception):
    pass


def ip_permitida(texto: str) -> bool:
    try:
        ip = ipaddress.ip_address(texto.split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        return False
    return ip.is_private or (ip.version == 4 and ip in _CGNAT)


def host_valido(host: str) -> bool:
    """Nombre de equipo, etiqueta a etiqueta: sin cuantificadores anidados, tarda lo mismo con cualquier entrada."""
    h = host[:-1] if host.endswith(".") else host
    return 0 < len(h) <= 253 and all(_ETIQUETA.fullmatch(e) for e in h.split("."))


def validar_direccion(texto: str) -> str:
    """Normaliza la dirección («http://equipo:8123»). Los nombres se comprueban al conectar."""
    if not isinstance(texto, str) or len(texto) > 200:
        raise Invalido("dirección no válida")
    try:
        u = urlsplit(texto.strip())
        puerto = u.port
    except ValueError:
        raise Invalido("dirección no válida") from None
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
        raise Invalido("dirección no válida")
    if u.path not in ("", "/") or u.query or u.fragment:
        raise Invalido("solo la dirección, sin rutas")
    host = u.hostname
    es_ip = True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        es_ip = False
    if es_ip and not ip_permitida(host):
        raise Invalido("solo direcciones de la red de casa")
    if not es_ip and not host_valido(host):
        raise Invalido("dirección no válida")
    alojamiento = f"[{host}]" if ":" in host else host
    return f"{u.scheme}://{alojamiento}:{puerto or (443 if u.scheme == 'https' else 80)}"


def recortar(e: dict) -> dict:
    """De un estado de Home Assistant, solo lo que usa el servicio."""
    a = e.get("attributes")
    return {"entity_id": e.get("entity_id"), "state": e.get("state"), "last_changed": e.get("last_changed"),
            "last_updated": e.get("last_updated"),
            "attributes": {k: a[k] for k in ATRIBUTOS if k in a} if isinstance(a, dict) else {}}


def elementos_json(leer, maximo_total: int, maximo_elemento: int):
    """Genera uno a uno los elementos de una lista JSON, leyendo a trozos: nunca está entera en memoria."""
    decodificador, analizador = codecs.getincrementaldecoder("utf-8")(), json.JSONDecoder()
    texto, i, total, abierta, acabado = "", 0, 0, False, False

    def mas():
        nonlocal texto, i, total, acabado
        trozo = leer(65536)
        total += len(trozo)
        if total > maximo_total:
            raise ConnectionError("respuesta demasiado grande")
        acabado = not trozo
        texto, i = texto[i:] + decodificador.decode(trozo, final=acabado), 0

    while True:
        while True:
            while i < len(texto) and (texto[i] in " \t\r\n" or (abierta and texto[i] == ",")):
                i += 1
            if i < len(texto) or acabado:
                break
            mas()
        if i >= len(texto):
            raise ConnectionError("respuesta cortada")
        if not abierta:
            if texto[i] != "[":
                raise ConnectionError("no es una lista")
            abierta, i = True, i + 1
            continue
        if texto[i] == "]":
            return
        try:
            objeto, fin = analizador.raw_decode(texto, i)
        except json.JSONDecodeError:
            if acabado:
                raise ConnectionError("respuesta no válida") from None
            if len(texto) - i > maximo_elemento:
                raise ConnectionError("elemento demasiado grande") from None
            mas()
            continue
        if fin == len(texto) and not acabado and not isinstance(objeto, (dict, list)):
            mas()  # un número o una palabra puede seguir en el trozo siguiente
            continue
        if fin - i > maximo_elemento:
            raise ConnectionError("elemento demasiado grande")
        i = fin
        yield objeto


def validar_token(token: str) -> str:
    if not isinstance(token, str) or not _TOKEN.match(token.strip()):
        raise Invalido("token no válido")
    return token.strip()


def _conectar(host: str, puerto: int, plazo: float) -> socket.socket:
    """Resuelve y solo conecta si todas las direcciones son de la red de casa (evita el «DNS rebinding»)."""
    direcciones = socket.getaddrinfo(host, puerto, type=socket.SOCK_STREAM)
    if not direcciones or not all(ip_permitida(d[4][0]) for d in direcciones):
        raise PermissionError("dirección fuera de la red de casa")
    familia, tipo, proto, _, destino = direcciones[0]
    s = socket.socket(familia, tipo, proto)
    s.settimeout(plazo)
    try:
        s.connect(destino)
    except OSError:
        s.close()
        raise
    return s


class _Http(http.client.HTTPConnection):
    def connect(self):
        self.sock = _conectar(self.host, self.port, self.timeout)


class _Https(http.client.HTTPSConnection):
    def connect(self):
        bruto = _conectar(self.host, self.port, self.timeout)
        self.sock = self._context.wrap_socket(bruto, server_hostname=self.host)


class Configuracion:
    """Dirección y token en un fichero 600 dentro de los datos de la app."""

    def __init__(self, carpeta: Path):
        self.ruta = carpeta / "home-assistant.json"
        self.cambio = threading.Event()

    def leer(self) -> tuple[str, str] | None:
        try:
            d = json.loads(self.ruta.read_text())
            return validar_direccion(d["direccion"]), validar_token(d["token"])
        except (OSError, ValueError, KeyError, TypeError, Invalido):
            return None

    def direccion(self) -> str | None:
        c = self.leer()
        return c[0] if c else None

    def guardar(self, direccion: str | None, token: str | None) -> None:
        actual = self.leer()
        direccion = validar_direccion(direccion) if direccion else (actual[0] if actual else None)
        if token:
            token = validar_token(token)
        elif actual and actual[0] == direccion:
            token = actual[1]  # misma dirección: se conserva el token guardado
        else:
            raise Invalido("falta el token")  # dirección nueva: el token viejo no viaja a otro sitio
        if not direccion:
            raise Invalido("falta la dirección")
        temporal = self.ruta.with_suffix(".tmp")
        fd = os.open(temporal, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"direccion": direccion, "token": token}, f)
        os.replace(temporal, self.ruta)
        self.cambio.set()

    def quitar(self) -> None:
        self.ruta.unlink(missing_ok=True)
        self.cambio.set()


class ClienteHA:
    def __init__(self, direccion: str, token: str, plazo: float = 30):
        u = urlsplit(direccion)
        self.https = u.scheme == "https"
        self.host, self.puerto = u.hostname, u.port
        self._token, self.plazo = token, plazo

    def _pedir(self, metodo: str, ruta: str, cuerpo: bytes | None = None, plazo: float | None = None):
        # Única puerta hacia Home Assistant.
        if metodo == "GET":
            if not _LECTURAS.match(ruta):
                raise PermissionError("lectura no permitida")
        elif metodo == "POST":
            if ruta != RUTA_AVISO:
                raise PermissionError("escritura no permitida")
        else:
            raise PermissionError("método no permitido")
        clase = _Https if self.https else _Http
        argumentos = {"context": ssl.create_default_context()} if self.https else {}
        con = clase(self.host, self.puerto, timeout=plazo or self.plazo, **argumentos)
        cabeceras = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        if cuerpo is not None:
            cabeceras["Content-Type"] = "application/json"
        con.request(metodo, ruta, body=cuerpo, headers=cabeceras)
        r = con.getresponse()
        if r.status in (401, 403):
            con.close()
            raise SinPermiso()
        if r.status != 200:  # las redirecciones no se siguen
            con.close()
            raise ConnectionError(f"Home Assistant respondió {r.status}")
        return con, r

    def json(self, ruta: str):
        con, r = self._pedir("GET", ruta)
        try:
            datos = r.read(MAX_RESPUESTA + 1)
        finally:
            con.close()
        if len(datos) > MAX_RESPUESTA:
            raise ConnectionError("respuesta demasiado grande")
        return json.loads(datos)

    def estados(self) -> list:
        con, r = self._pedir("GET", "/api/states")
        try:
            return [recortar(e) for e in elementos_json(r.read, MAX_ESTADOS, MAX_ELEMENTO) if isinstance(e, dict)]
        finally:
            con.close()

    def equipos(self) -> dict[str, dict]:
        """MAC → IP y si está conectado, de los equipos que ve el router. Nada más de ellos."""
        con, r = self._pedir("GET", "/api/states")
        fuera = {}
        try:
            for e in elementos_json(r.read, MAX_ESTADOS, MAX_ELEMENTO):
                if not isinstance(e, dict) or not str(e.get("entity_id", "")).startswith("device_tracker."):
                    continue
                a = e.get("attributes") or {}
                mac = re.sub("[^0-9a-f]", "", str(a.get("mac") or a.get("mac_address") or "").lower())
                ip = str(a.get("ip") or a.get("ip_address") or "")
                if len(mac) == 12 and ip_permitida(ip):
                    fuera[mac] = {"ip": ip, "conectado": e.get("state") == "home"}
        finally:
            con.close()
        return fuera

    def zona(self) -> str | None:
        d = self.json("/api/config")
        return d.get("time_zone") if isinstance(d, dict) else None  # solo la zona: nada de coordenadas

    def historial(self, entidades: list[str], desde_ms: int, hasta_ms: int) -> list:
        ruta = (f"/api/history/period/{quote(tiempo.iso_utc(desde_ms), safe='')}?filter_entity_id="
                f"{quote(','.join(entidades), safe=',')}&end_time={quote(tiempo.iso_utc(hasta_ms), safe='')}"
                "&minimal_response&no_attributes&significant_changes_only=0")
        d = self.json(ruta)
        return d if isinstance(d, list) else []

    def flujo(self):
        """Eventos en directo (SSE). Genera diccionarios; termina si se corta."""
        con, r = self._pedir("GET", f"/api/stream?restrict={EVENTOS}", plazo=75)  # hay «ping» cada 50 s
        try:
            while True:
                linea = r.fp.readline(MAX_LINEA_SSE + 1)
                if not linea:
                    return
                if len(linea) > MAX_LINEA_SSE:
                    raise ConnectionError("evento demasiado grande")
                if linea.startswith(b"data: ") and not linea.startswith(b"data: ping"):
                    try:
                        evento = json.loads(linea[6:])
                    except ValueError:
                        continue
                    if isinstance(evento, dict):
                        yield evento
                else:
                    yield None  # latido
        finally:
            con.close()

    def avisar(self, datos: dict) -> str:
        """Qué ha sido del aviso: «entregado» (Apple lo tiene para todos), «sin_confirmar» (no lo dice, o falló alguno)
        o «» si no ha salido. Que Home Assistant conteste no basta: contesta igual cuando el programa falla."""
        con, r = self._pedir("POST", RUTA_AVISO, json.dumps(datos, ensure_ascii=False).encode())
        try:
            cuerpo = r.read(65536)
        finally:
            con.close()
        try:
            dicho = json.loads(cuerpo)["service_response"]
            salida, errores, codigo = str(dicho.get("stdout") or ""), dicho.get("stderr"), dicho.get("returncode")
        except (ValueError, KeyError, TypeError, AttributeError):
            return "sin_confirmar"
        lista = next((l for l in salida.splitlines() if l.startswith("enviados:")), None)
        if lista is not None and lista[len("enviados:"):].split():
            return "sin_confirmar" if errores else "entregado"
        return "" if codigo not in (0, None) or errores else "sin_confirmar"


_PERMITIDOS_AVISO = re.compile(r"[^0-9A-Za-zÁÉÍÓÚÜÑáéíóúüñ¿?¡!.,:;()%°º/ +-]")


def texto_aviso(t: str, maximo: int) -> str:
    """Home Assistant parte los argumentos del comando con shlex: fuera comillas, llaves y barras."""
    return re.sub(r"\s+", " ", _PERMITIDOS_AVISO.sub("", t or "")).strip()[:maximo]


class Conector(threading.Thread):
    """Mantiene el flujo en directo, recupera huecos desde el historial y guarda lo útil."""

    def __init__(self, memoria, configuracion: Configuracion):
        super().__init__(name="home-assistant", daemon=True)
        self.memoria, self.config = memoria, configuracion
        self.estado, self.ultimo = "sin configurar", None
        self.parar = threading.Event()
        self.filtro, self.contextos = casa_ha.Filtro(), casa_ha.Contextos()
        self._previos: dict[str, str] = {}
        self._clases: dict[str, dict] = {}

    def cliente(self) -> ClienteHA | None:
        c = self.config.leer()
        return ClienteHA(*c) if c else None

    def run(self):
        espera = 2
        while not self.parar.is_set():
            cliente = self.cliente()
            self.config.cambio.clear()
            if cliente is None:
                self.estado = "sin configurar"
                self.config.cambio.wait(3600)
                continue
            inicio = time.monotonic()
            try:
                self._sesion(cliente)
            except SinPermiso:
                self.estado = "sin permiso"
                # Home Assistant puede bloquear la IP tras varios intentos fallidos: se espera mucho.
                self.config.cambio.wait(900)
                continue
            except Exception:
                self.estado = "sin conexion"
            if time.monotonic() - inicio > 120:
                espera = 2
            if self.config.cambio.wait(espera):
                espera = 2
            else:
                # Con la alarma a su cargo no puede estar minutos sin escuchar.
                espera = min(espera * 2, 10 if self.memoria.guardia.plano else 300)

    def _sesion(self, cliente: ClienteHA):
        zona = cliente.zona()
        if zona:
            self.memoria.zona_ha(zona)
        flujo = cliente.flujo()
        next(flujo)  # primer «ping»: ya estamos dentro
        # Primero se escucha y luego se pregunta: al revés, la alarma podría saltar en medio sin que nadie se entere.
        estados = cliente.estados()
        self._conocer(estados)
        self.estado = "conectado"
        desde = self.memoria.base.ajuste("ha_ultimo")
        threading.Thread(target=self._recuperar, args=(cliente, desde), daemon=True, name="ha-hueco").start()
        self._estado_inicial(estados)
        ultimo_guardado = time.monotonic()
        for evento in flujo:
            if self.parar.is_set() or self.config.cambio.is_set():
                return
            if evento:
                self._evento(evento)
            if time.monotonic() - ultimo_guardado > 60 and self.ultimo:
                self.memoria.base.poner_ajuste("ha_ultimo", self.ultimo)
                ultimo_guardado = time.monotonic()
        raise ConnectionError("flujo cortado")

    def _conocer(self, estados: list) -> None:
        for e in estados:
            if isinstance(e, dict) and isinstance(e.get("entity_id"), str):
                self._clases[e["entity_id"]] = e.get("attributes") or {}

    def _estado_inicial(self, estados: list) -> None:
        self.memoria.guardia.inicial(estados)
        for e in estados:
            if isinstance(e, dict) and isinstance(e.get("entity_id"), str):
                self._previos[e["entity_id"]] = casa_ha.valor(e)
        # Lo que quedó marcado y ahora no lo está (volvió mientras no se escuchaba, o es un mando sin estado).
        vivos = [("vivo", casa_ha.sujeto(e)) for e in estados
                 if isinstance(e, dict) and isinstance(e.get("entity_id"), str) and not casa_ha.callado(e)
                 and casa_ha.util(e["entity_id"], e.get("attributes"))]
        if vivos:
            self.memoria.ingresar_ha(vivos)

    def _evento(self, evento: dict) -> None:
        tipo, datos = evento.get("event_type"), evento.get("data") or {}
        contexto = evento.get("context") or {}
        if not isinstance(datos, dict) or not isinstance(contexto, dict):
            return
        if tipo == "automation_triggered":
            self.contextos.apuntar(contexto.get("id"), "automatizacion", datos.get("name"))
        elif tipo == "script_started":
            self.contextos.apuntar(contexto.get("id"), "rutina", datos.get("name"))
        elif tipo == "state_changed" and isinstance(datos.get("new_state"), dict):
            self._guardia(datos["new_state"])
            self.procesar(datos["new_state"], datos.get("old_state"), contexto)

    def _guardia(self, nuevo: dict) -> None:
        """Lo primero, y sin que un fallo suyo corte el flujo."""
        try:
            self.memoria.guardia.ver(nuevo)
        except Exception as e:
            print(f"guardia: error interno ({type(e).__name__})", flush=True)

    def procesar(self, nuevo: dict, viejo: dict | None, contexto: dict | None) -> None:
        entidad = nuevo.get("entity_id")
        if not isinstance(entidad, str):
            return
        if isinstance(nuevo.get("attributes"), dict):
            self._clases[entidad] = recortar(nuevo)["attributes"]
        hora = casa_ha.hora_estado(nuevo) or tiempo.ahora_ms()
        self.ultimo = max(self.ultimo or 0, hora)
        lotes = []
        v = casa_ha.valor(nuevo)
        previo = self._previos.get(entidad, casa_ha.valor(viejo))
        if casa_ha.util(entidad, self._clases.get(entidad)):
            if casa_ha.callado(nuevo):
                lotes.append(("callado", casa_ha.sujeto(nuevo), hora))
            elif nuevo.get("state") == "unknown":
                lotes.append(("vivo", casa_ha.sujeto(nuevo)))
        if v is not None:
            if v != previo or entidad.startswith("scene."):
                origen, nombre = self.contextos.origen(contexto)
                extra = {"automatizacion": nombre} if nombre else {}
                if entidad.startswith(("climate.", "water_heater.")):
                    extra["modo"] = str(nuevo.get("state"))[:20]
                lotes.append(("registro", casa_ha.sujeto(nuevo),
                              casa_ha.registro(entidad, v, hora, origen, (contexto or {}).get("id"), extra or None)))
            self._previos[entidad] = v
        hora_medida = tiempo.leer_iso(nuevo.get("last_updated") or "") or hora
        for metrica, n in casa_ha.medidas(nuevo):
            if self.filtro.pasa(entidad, metrica, hora_medida, n):
                lotes.append(("medida", casa_ha.sujeto(nuevo), metrica, hora_medida, n))
        if lotes:
            self.memoria.ingresar_ha(lotes)

    def _recuperar(self, cliente: ClienteHA, desde: int | None) -> None:
        """Pide al historial lo que pasó mientras no se escuchaba (o los últimos 10 días la primera vez)."""
        ahora = tiempo.ahora_ms()
        inicio = max(desde - 60_000, ahora - 10 * tiempo.DIA_MS) if desde else ahora - 10 * tiempo.DIA_MS
        entidades = sorted(e for e, a in self._clases.items() if casa_ha.util(e, a))
        filtro, total = casa_ha.Filtro(), 0
        try:
            for i in range(0, len(entidades), 40):
                grupo = entidades[i:i + 40]
                t = inicio
                while t < ahora:
                    fin = min(t + tiempo.DIA_MS // 2, ahora)
                    total += self._trozo(cliente.historial(grupo, t, fin), t, filtro)
                    t = fin
        except Exception:
            return  # la próxima reconexión lo vuelve a intentar desde el último evento guardado
        if total:
            self.memoria.importado(total)

    def _trozo(self, listas: list, inicio: int, filtro: casa_ha.Filtro) -> int:
        lotes = []
        for lista in listas:
            if not isinstance(lista, list) or not lista or not isinstance(lista[0], dict):
                continue
            entidad = lista[0].get("entity_id")
            if not isinstance(entidad, str):
                continue
            atributos = self._clases.get(entidad, {})
            previo = None
            for e in lista:
                if not isinstance(e, dict):
                    continue
                estado = {"entity_id": entidad, "state": e.get("state"), "attributes": atributos}
                hora = tiempo.leer_iso(e.get("last_changed") or "")
                v = casa_ha.valor(estado)
                if hora is None:
                    continue
                if v is not None and v != previo and hora >= inicio:
                    lotes.append(("registro", casa_ha.sujeto(estado), casa_ha.registro(entidad, v, hora)))
                if v is not None:
                    previo = v
                for metrica, n in casa_ha.medidas(estado):
                    if filtro.pasa(entidad, metrica, hora, n):
                        lotes.append(("medida", casa_ha.sujeto(estado), metrica, hora, n))
        if lotes:
            self.memoria.ingresar_ha(lotes)
        return len(lotes)

    def equipos(self) -> dict[str, dict]:
        cliente = self.cliente()
        return cliente.equipos() if cliente else {}

    def avisar(self, datos: dict) -> str:
        cliente = self.cliente()
        # Lo urgente se intenta aunque se haya cortado el flujo.
        if cliente is None or self.estado != "conectado" and not datos.get("urgente"):
            return ""
        limpio = {"categoria": datos["categoria"] if datos.get("categoria") in ("alarma", "seguridad", "red") else "ideas",
                  "clave": texto_aviso(datos["clave"], 80),
                  "titulo": texto_aviso(datos["titulo"], 80), "cuerpo": texto_aviso(datos["cuerpo"], 400),
                  "urgente": 1 if datos.get("urgente") else 0}
        try:
            return cliente.avisar(limpio)
        except Exception:
            return ""
