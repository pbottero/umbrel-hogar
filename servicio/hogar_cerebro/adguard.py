"""Conexión con AdGuard Home, en este mismo Umbrel o en la red de casa.

Toda petición pasa por `ClienteAdGuard._pedir`, que solo deja leer unas rutas fijas y escribir en dos:
las reglas propias y la ficha de un equipo. El registro de consultas solo se puede pedir de UN equipo por su IP:
no hay forma de leerlo entero desde aquí.
"""

import base64
import http.client
import ipaddress
import json
import os
import re
import ssl
import threading
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

from .ha import SinPermiso, _conectar, validar_direccion
from .validacion import Invalido

_LECTURAS = re.compile(r"^/control/(clients|filtering/status|blocked_services/all|blocked_services/get|"
                       r"querylog\?search=%22[0-9A-Fa-f.%]{3,60}%22&limit=[0-9]{1,4}(&older_than=[0-9A-Za-z%.+-]{20,60})?)$")
_ESCRITURAS = {"/control/filtering/set_rules", "/control/clients/update"}
MAX_RESPUESTA = 24 * 1024 * 1024
PAGINA = 500
_FRACCION = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:\d\d)$")


class _Http(http.client.HTTPConnection):
    def connect(self):
        self.sock = _conectar(self.host, self.port, self.timeout)


class _Https(http.client.HTTPSConnection):
    def connect(self):
        self.sock = self._context.wrap_socket(_conectar(self.host, self.port, self.timeout), server_hostname=self.host)


def ns(texto) -> int | None:
    """Hora de AdGuard (RFC 3339 con hasta 9 decimales) → nanosegundos Unix."""
    m = _FRACCION.match(texto) if isinstance(texto, str) else None
    if not m:
        return None
    try:
        segundos = int(datetime.fromisoformat(m[1] + ("+00:00" if m[3] == "Z" else m[3])).timestamp())
    except (ValueError, OverflowError, OSError):
        return None
    return segundos * 1_000_000_000 + int((m[2] or "").ljust(9, "0"))


class ConfiguracionAdGuard:
    """Dirección, usuario y contraseña en un fichero 600. La contraseña no sale nunca de aquí."""

    def __init__(self, carpeta: Path):
        self.ruta = carpeta / "adguard.json"
        self.cambio = threading.Event()

    def leer(self) -> tuple[str, str, str] | None:
        try:
            d = json.loads(self.ruta.read_text())
            return validar_direccion(d["direccion"]), str(d["usuario"]), str(d["contrasena"])
        except (OSError, ValueError, KeyError, TypeError, Invalido):
            return None

    def guardar(self, direccion: str, usuario: str, contrasena: str) -> None:
        direccion = validar_direccion(direccion)
        actual = self.leer()
        if not contrasena and actual and actual[:2] == (direccion, usuario):
            contrasena = actual[2]  # mismo sitio y usuario: se conserva; a una dirección nueva no viaja la vieja
        if not usuario or not contrasena:
            raise Invalido("falta la contraseña")
        if len(usuario) > 200 or ":" in usuario or len(contrasena) > 500:
            raise Invalido("usuario o contraseña no válidos")
        temporal = self.ruta.with_suffix(".tmp")
        fd = os.open(temporal, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"direccion": direccion, "usuario": usuario, "contrasena": contrasena}, f)
        os.replace(temporal, self.ruta)
        self.cambio.set()

    def quitar(self) -> None:
        self.ruta.unlink(missing_ok=True)
        self.cambio.set()


class ClienteAdGuard:
    def __init__(self, direccion: str, usuario: str, contrasena: str, plazo: float = 30):
        u = urlsplit(direccion)
        self.https, self.host, self.puerto, self.plazo = u.scheme == "https", u.hostname, u.port, plazo
        self._acceso = "Basic " + base64.b64encode(f"{usuario}:{contrasena}".encode()).decode()

    def _pedir(self, metodo: str, ruta: str, datos=None):
        # Única puerta hacia AdGuard.
        if not ((metodo == "GET" and _LECTURAS.match(ruta)) or (metodo == "POST" and ruta in _ESCRITURAS)):
            raise PermissionError("petición no permitida")
        argumentos = {"context": ssl.create_default_context()} if self.https else {}
        con = (_Https if self.https else _Http)(self.host, self.puerto, timeout=self.plazo, **argumentos)
        cabeceras = {"Authorization": self._acceso, "Accept": "application/json"}
        cuerpo = None
        if datos is not None:
            cuerpo = json.dumps(datos, ensure_ascii=False).encode()
            cabeceras["Content-Type"] = "application/json"
        try:
            con.request(metodo, ruta, body=cuerpo, headers=cabeceras)
            r = con.getresponse()
            if r.status in (401, 403):
                raise SinPermiso()
            if r.status != 200:  # las redirecciones no se siguen
                raise ConnectionError(f"AdGuard respondió {r.status}")
            texto = r.read(MAX_RESPUESTA + 1)
        finally:
            con.close()
        if len(texto) > MAX_RESPUESTA:
            raise ConnectionError("respuesta demasiado grande")
        return json.loads(texto) if metodo == "GET" else None

    def clientes(self) -> list[dict]:
        """Las fichas de equipos con nombre, enteras (para poder devolverlas tal cual al cambiar una)."""
        d = self._pedir("GET", "/control/clients")
        lista = d.get("clients") if isinstance(d, dict) else None
        return [c for c in lista or [] if isinstance(c, dict) and isinstance(c.get("name"), str) and c["name"]]

    def filtros(self) -> tuple[dict[int, str], list[str]]:
        """Nombre de cada lista y reglas propias."""
        d = self._pedir("GET", "/control/filtering/status")
        reglas = d.get("user_rules")
        if not (reglas is None or (isinstance(reglas, list) and all(isinstance(r, str) for r in reglas))):
            raise ConnectionError("reglas no reconocidas")  # antes que escribir encima de algo que no se entiende
        if "user_rules" not in d:
            raise ConnectionError("faltan las reglas")
        return {f["id"]: str(f.get("name", "")) for f in d.get("filters") or [] if isinstance(f.get("id"), int)}, list(reglas or [])

    def poner_reglas(self, reglas: list[str]) -> None:
        self._pedir("POST", "/control/filtering/set_rules", {"rules": reglas})

    def servicios(self) -> list[dict]:
        d = self._pedir("GET", "/control/blocked_services/all")
        return [{"id": s["id"], "nombre": s["name"]} for s in d.get("blocked_services") or []
                if isinstance(s.get("id"), str) and isinstance(s.get("name"), str)]

    def servicios_de_todos(self) -> list[str]:
        return list(self._pedir("GET", "/control/blocked_services/get").get("ids") or [])

    def cambiar_cliente(self, nombre: str, ficha: dict) -> None:
        self._pedir("POST", "/control/clients/update", {"name": nombre, "data": ficha})

    def registro(self, ip: str, desde_ns: int, paginas: int = 2000):
        """Consultas de un equipo, de la más nueva a la más vieja, hasta `desde_ns` (sin incluirlo)."""
        ip = str(ipaddress.ip_address(ip))
        base, anterior = f"/control/querylog?search=%22{quote(ip, safe='')}%22&limit={PAGINA}", None
        for _ in range(paginas):
            d = self._pedir("GET", base + (f"&older_than={quote(anterior, safe='')}" if anterior else ""))
            for fila in d.get("data") or []:
                t = ns(fila.get("time"))
                if t is None:
                    continue
                if t <= desde_ns:
                    return
                # La búsqueda de AdGuard también mira nombres: solo vale lo que es de esa IP exacta.
                if fila.get("client") == ip:
                    yield t, fila
            mas_vieja = d.get("oldest")
            if not mas_vieja or mas_vieja == anterior:
                return
            if (ns(mas_vieja) or 0) <= desde_ns:
                return
            anterior = mas_vieja
        raise ConnectionError("demasiadas consultas")
