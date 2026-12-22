"""Panel web mínimo detrás del acceso de Umbrel: estado y conexión con Home Assistant. Sin JavaScript."""

import base64
import hashlib
import hmac
import ipaddress
import json
import secrets
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from . import pagina
from .red import Peticion, Respuesta, Rechazo
from .validacion import Invalido

_HASH_CSS = base64.b64encode(hashlib.sha256(pagina.CSS.encode()).digest()).decode()
ICONO = (Path(__file__).parent / "icono.png").read_bytes()
CABECERAS = {
    "Content-Type": "text/html; charset=utf-8",
    "Content-Security-Policy": f"default-src 'none'; style-src 'sha256-{_HASH_CSS}'; img-src 'self'; form-action 'self'; "
                               "frame-ancestors 'none'; base-uri 'none'",
    # «same-origin» y no «no-referrer»: con esa, el navegador manda «Origin: null» al guardar y se rechazaría lo propio.
    "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin", "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin", "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


def pasarelas() -> set[str]:
    """IP de la pasarela de Docker: por ahí llegan las peticiones del acceso de Umbrel."""
    ips = set()
    try:
        with open("/proc/net/route") as f:
            for linea in list(f)[1:]:
                campos = linea.split()
                if len(campos) > 2 and campos[1] == "00000000":
                    ips.add(".".join(str(b) for b in reversed(bytes.fromhex(campos[2]))))
    except (OSError, ValueError):
        pass
    return ips


def permitidas(ajuste: str):
    fijas = {x.strip() for x in ajuste.split(",") if x.strip() and x.strip() != "pasarela"}
    usa_pasarela = "pasarela" in ajuste
    cache = {"t": float("-inf"), "ips": set()}

    def permitida(ip: str) -> bool:
        if ip in fijas:
            return True
        if usa_pasarela:
            if time.monotonic() - cache["t"] > 60:
                cache.update(t=time.monotonic(), ips=pasarelas())
            return ip in cache["ips"]
        return False
    return permitida


class Panel:
    def __init__(self, memoria):
        self.m = memoria
        self._secreto = secrets.token_bytes(32)

    def _token(self, ventana: int) -> str:
        return hmac.new(self._secreto, f"csrf|{ventana}".encode(), hashlib.sha256).hexdigest()

    def _token_valido(self, token: str) -> bool:
        ventana = int(time.time() // 3600)
        return any(hmac.compare_digest(self._token(v), token or "") for v in (ventana, ventana - 1))

    def _mismo_origen(self, p: Peticion) -> bool:
        sitio = p.cabeceras.get("sec-fetch-site")
        if sitio is not None and sitio not in ("same-origin", "none"):
            return False
        origen = p.cabeceras.get("origin")
        if origen is not None:
            try:
                return urlsplit(origen).netloc.lower() == p.cabeceras.get("host", "").lower()
            except ValueError:
                return False
        return True

    @staticmethod
    def _por_el_acceso(p: Peticion) -> bool:
        """Lo que entra por el acceso de Umbrel trae X-Forwarded-For (una IP) y X-Forwarded-Host igual a Host.
        Se exige además de venir de la pasarela; no es un secreto, pero deja fuera lo que no pasa por él."""
        reenviada, host = p.cabeceras.get("x-forwarded-for", ""), p.cabeceras.get("host", "")
        try:
            ipaddress.ip_address(reenviada.split(",")[-1].strip())
        except ValueError:
            return False
        return bool(host) and p.cabeceras.get("x-forwarded-host", "").lower() == host.lower()

    def atender(self, p: Peticion) -> Respuesta:
        if not self._por_el_acceso(p):
            return _texto(403)
        if p.ruta == "/" and p.metodo == "GET":
            consulta = dict(parse_qsl(p.consulta, max_num_fields=3))
            return Respuesta(200, self._pagina(p, consulta.get("m")).encode(), CABECERAS)
        if p.ruta == "/icono.png" and p.metodo == "GET":
            return Respuesta(200, ICONO, {**CABECERAS, "Content-Type": "image/png"})
        if p.ruta == "/informes.json" and p.metodo == "GET":
            cuerpo = json.dumps({"informes": self.m.informes_enteros()}, ensure_ascii=False, indent=1).encode()
            return Respuesta(200, cuerpo, {**CABECERAS, "Content-Type": "application/json; charset=utf-8",
                                           "Content-Disposition": 'attachment; filename="informes-de-hogar.json"'})
        if p.ruta in ("/guardar", "/quitar", "/clave", "/adguard", "/adguard-quitar"):
            if p.metodo != "POST":
                return _texto(405)
            try:
                cuerpo = p.leer_cuerpo(4096)
            except Rechazo as r:
                return _texto(r.codigo)
            campos = dict(parse_qsl(cuerpo.decode("utf-8", "replace"), max_num_fields=5))
            if not self._mismo_origen(p) or not self._token_valido(campos.get("csrf", "")):
                return _texto(403)
            if p.ruta == "/quitar":
                self.m.config_ha.quitar()
                return _volver("quitado")
            if p.ruta == "/adguard-quitar":
                self.m.config_adguard.quitar()
                return _volver("adguard-quitado")
            if p.ruta == "/adguard":
                try:
                    self.m.config_adguard.guardar(campos.get("direccion", "").strip(), campos.get("usuario", "").strip(),
                                                  campos.get("contrasena", ""))
                except Invalido:
                    return _volver("adguard-mal")
                self.m.vigia.estado = "conectando"
                return _volver("adguard")
            if p.ruta == "/clave":
                self.m.clave_api.cambiar()
                return _volver("clave")
            try:
                self.m.config_ha.guardar(campos.get("direccion", "").strip(), campos.get("token", "").strip())
            except Invalido as e:
                return _volver("token" if "token" in str(e) else "direccion" if "direcci" in str(e) else "invalido")
            return _volver("ok")
        return _texto(404)

    def _pagina(self, p: Peticion, mensaje: str | None) -> str:
        guardada = self.m.config_ha.leer()
        return pagina.dibujar(
            self.m.estado(), zona=self.m.zona(), direccion=guardada[0] if guardada else None,
            clave=self.m.clave_api.actual(), hogar=self.m.base.ajuste("hogar_visto"),
            puerto=int(self.m.ajustes.puerto_api), csrf=self._token(int(time.time() // 3600)),
            equipo=p.cabeceras.get("host", ""), mensaje=mensaje,
            adguard=(self.m.config_adguard.leer() or (None, None))[:2], red=self.m.vigia.estado,
            sin_leer=self.m.vigia.sin_leer(), informes=self.m.informes_enteros(pagina.INFORMES))


def _texto(codigo: int) -> Respuesta:
    textos = {403: "Prohibido", 404: "No existe", 405: "Método no permitido", 413: "Demasiado grande"}
    return Respuesta(codigo, textos.get(codigo, "Error").encode(), {**CABECERAS, "Content-Type": "text/plain; charset=utf-8"})


def _volver(mensaje: str) -> Respuesta:
    return Respuesta(303, b"", {**CABECERAS, "Location": f"/?m={mensaje}"})

