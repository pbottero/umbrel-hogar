"""Servidor HTTP de la biblioteca estándar, endurecido: plazos totales, límites y sin detalles hacia fuera."""

import io
import ipaddress
import json
import select
import socket
import ssl
import threading
import time
from email.utils import formatdate
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, NamedTuple

MAX_LINEA = 4096
MAX_CABECERAS_BYTES = 16_384
MAX_CABECERAS = 40
# Línea de petición y cabeceras: unos segundos en total. El cuerpo, a una velocidad mínima.
PLAZO_CABECERAS_S = 5
VELOCIDAD_MINIMA = 32 * 1024  # bytes por segundo
# Saludo TLS: en el hilo de cada conexión y con plazo total, para que uno lento no frene a los demás.
PLAZO_SALUDO_S = 5
TEXTOS = {400: "petición no válida", 401: "no autorizado", 403: "prohibido", 404: "no existe",
          405: "método no permitido", 411: "falta la longitud", 413: "demasiado grande", 414: "ruta demasiado larga",
          429: "demasiados intentos", 431: "cabeceras demasiado grandes", 500: "error interno", 503: "ocupado"}


class Peticion(NamedTuple):
    metodo: str
    objetivo: str          # tal cual en la línea de petición (ruta y consulta)
    ruta: str
    consulta: str
    cabeceras: dict        # en minúsculas
    ip: str
    leer_cuerpo: Callable  # leer_cuerpo(maximo) -> bytes, o lanza Rechazo


class Respuesta(NamedTuple):
    codigo: int
    cuerpo: bytes
    cabeceras: dict


class Rechazo(Exception):
    def __init__(self, codigo: int):
        super().__init__(codigo)
        self.codigo = codigo


def grupo_ip(ip: str) -> str:
    """Con quién se cuentan las conexiones y los fallos: la IPv4 tal cual; la IPv6, por su bloque /64."""
    try:
        d = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return ip
    if d.version == 6:
        if d.ipv4_mapped:
            return str(d.ipv4_mapped)
        return str(ipaddress.ip_network(f"{d}/64", strict=False))
    return str(d)


def json_respuesta(codigo: int, datos, extra: dict | None = None) -> Respuesta:
    cuerpo = json.dumps(datos, ensure_ascii=False, separators=(",", ":")).encode()
    return Respuesta(codigo, cuerpo, {"Content-Type": "application/json; charset=utf-8", **(extra or {})})


def error(codigo: int) -> Respuesta:
    return json_respuesta(codigo, {"error": TEXTOS.get(codigo, "error")})


class _LectorConPlazo(io.RawIOBase):
    """Lee del socket con un plazo total (contra conexiones lentas a propósito) y un tope de bytes."""

    def __init__(self, sock: socket.socket, plazo: float):
        self.sock, self.limite_final, self.tope = sock, time.monotonic() + plazo, MAX_CABECERAS_BYTES + MAX_LINEA
        self.leidos = 0

    def readable(self):
        return True

    def readinto(self, b):
        resta = self.limite_final - time.monotonic()
        if resta <= 0:
            raise TimeoutError
        if self.leidos >= self.tope:
            raise Rechazo(431)
        self.sock.settimeout(min(resta, 10))
        vista = memoryview(b)[: max(0, min(len(b), self.tope - self.leidos))]
        n = self.sock.recv_into(vista)
        self.leidos += n
        return n


class Servidor(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(self, direccion, atender: Callable[[Peticion], Respuesta], max_conexiones: int = 96,
                 max_por_ip: int = 8, permitida: Callable[[str], bool] | None = None,
                 tls: ssl.SSLContext | None = None):
        # El tope total es mucho mayor que el de un equipo: hacen falta muchos para llenarlo.
        self.atender, self.permitida, self.tls = atender, permitida, tls
        self._total = threading.BoundedSemaphore(max_conexiones)
        self._por_ip: dict[str, int] = {}
        self._max_ip, self._max_total = max_por_ip, max_conexiones
        self._cerrojo = threading.Lock()
        super().__init__(direccion, _Manejador)

    def process_request(self, request, client_address):
        if self.permitida and not self.permitida(client_address[0]):
            self.shutdown_request(request)
            return
        if not self._total.acquire(blocking=False):
            self.shutdown_request(request)
            return
        ip = grupo_ip(client_address[0])
        with self._cerrojo:
            if self._por_ip.get(ip, 0) >= self._max_ip:
                self._total.release()
                self.shutdown_request(request)
                return
            self._por_ip[ip] = self._por_ip.get(ip, 0) + 1
        try:
            super().process_request(request, client_address)
        except Exception:
            self._soltar(ip)
            raise

    def finish_request(self, request, client_address):
        if self.tls is None:
            return super().finish_request(request, client_address)
        try:
            segura = _saludo(self.tls, request)
        except (OSError, ValueError):
            return  # saludo malo o lento: se corta sin más
        try:
            self.RequestHandlerClass(segura, client_address, self)
        finally:
            segura.close()

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._soltar(grupo_ip(client_address[0]))

    def _soltar(self, ip):
        with self._cerrojo:
            n = self._por_ip.get(ip, 1) - 1
            if n <= 0:
                self._por_ip.pop(ip, None)
            else:
                self._por_ip[ip] = n
        self._total.release()

    def handle_error(self, request, client_address):
        pass  # nada de trazas con datos de la petición


def _saludo(ctx: ssl.SSLContext, sock: socket.socket) -> ssl.SSLSocket:
    """Saludo TLS sin bloquear y con plazo total (no por cada lectura)."""
    s = ctx.wrap_socket(sock, server_side=True, do_handshake_on_connect=False)
    try:
        s.setblocking(False)
        limite = time.monotonic() + PLAZO_SALUDO_S
        sondeo = select.poll()
        while True:
            try:
                s.do_handshake()
                break
            except ssl.SSLWantReadError:
                sondeo.register(s, select.POLLIN)
            except ssl.SSLWantWriteError:
                sondeo.register(s, select.POLLOUT)
            resta = limite - time.monotonic()
            if resta <= 0 or not sondeo.poll(resta * 1000):
                raise TimeoutError
        s.setblocking(True)
        return s
    except BaseException:
        s.close()
        raise


class _Manejador(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = ""
    sys_version = ""

    def setup(self):
        self.connection = self.request
        self.connection.settimeout(10)
        self._lector = _LectorConPlazo(self.connection, PLAZO_CABECERAS_S)
        self.rfile = io.BufferedReader(self._lector, 4096)
        self.wfile = socket.SocketIO(self.connection, "wb")

    def handle(self):
        try:
            self._una()
        except (Rechazo, TimeoutError, OSError, ValueError) as e:
            codigo = e.codigo if isinstance(e, Rechazo) else 400
            if not isinstance(e, (TimeoutError, OSError)):
                self._enviar(error(codigo))

    def _una(self):
        linea = self.rfile.readline(MAX_LINEA + 1)
        if not linea:
            return
        if len(linea) > MAX_LINEA:
            raise Rechazo(414)
        partes = linea.decode("latin-1").rstrip("\r\n").split(" ")
        if len(partes) != 3 or partes[2] not in ("HTTP/1.1", "HTTP/1.0"):
            raise Rechazo(400)
        metodo, objetivo, _ = partes
        if not metodo.isalpha() or not objetivo.startswith("/") or objetivo.startswith("//") or not objetivo.isprintable():
            raise Rechazo(400)
        cabeceras = {}
        for _ in range(MAX_CABECERAS + 1):
            l = self.rfile.readline(MAX_LINEA + 1)
            if len(l) > MAX_LINEA:
                raise Rechazo(431)
            if l in (b"\r\n", b"\n", b""):
                break
            nombre, sep, valor = l.decode("latin-1").partition(":")
            nombre = nombre.strip().lower()
            if not sep or not nombre or " " in nombre:
                raise Rechazo(400)
            if nombre in cabeceras and nombre in ("content-length", "host", "x-hogar-firma", "x-hogar-nonce", "x-hogar-fecha"):
                raise Rechazo(400)
            cabeceras[nombre] = valor.strip()
        else:
            raise Rechazo(431)
        if "transfer-encoding" in cabeceras:
            raise Rechazo(411)
        ruta, _, consulta = objetivo.partition("?")
        self._leido = False

        def leer_cuerpo(maximo: int) -> bytes:
            texto = cabeceras.get("content-length", "0")
            if not texto.isascii() or not texto.isdecimal():
                raise Rechazo(400)
            n = int(texto)
            if n > maximo:
                raise Rechazo(413)
            self._lector.tope = self._lector.leidos + n + 4096
            self._lector.limite_final = time.monotonic() + PLAZO_CABECERAS_S + n / VELOCIDAD_MINIMA
            datos = self.rfile.read(n) if n else b""
            if len(datos) != n:
                raise Rechazo(400)
            return datos

        r = self.server.atender(Peticion(metodo, objetivo, ruta, consulta, cabeceras, grupo_ip(self.client_address[0]),
                                       leer_cuerpo))
        self._enviar(r)

    def _enviar(self, r: Respuesta):
        try:
            self.connection.settimeout(10)
            cabeceras = [f"HTTP/1.1 {r.codigo} {HTTPStatus(r.codigo).phrase}",
                         f"Date: {formatdate(usegmt=True)}", f"Content-Length: {len(r.cuerpo)}", "Connection: close",
                         "Cache-Control: no-store", "X-Content-Type-Options: nosniff"]
            cabeceras += [f"{k}: {v}" for k, v in r.cabeceras.items()]
            self.connection.sendall(("\r\n".join(cabeceras) + "\r\n\r\n").encode("latin-1") + r.cuerpo)
        except OSError:
            pass

    def log_message(self, *args):
        pass
