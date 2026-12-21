"""Panel web mínimo detrás del acceso de Umbrel: estado y conexión con Home Assistant. Sin JavaScript."""

import base64
import hashlib
import hmac
import html
import ipaddress
import secrets
import time
from datetime import datetime
from urllib.parse import parse_qsl, urlsplit

from . import config
from .red import Peticion, Respuesta, Rechazo
from .validacion import Invalido

CSS = ("body{font:16px/1.5 system-ui,sans-serif;max-width:34rem;margin:2rem auto;padding:0 1rem;color:#1d1d1f}"
       "h1{font-size:1.4rem}h2{font-size:1.1rem;margin-top:2rem}dl{display:grid;grid-template-columns:auto 1fr;gap:.3rem 1rem}dt{color:#6e6e73}"
       "dd{margin:0}form{margin:1.5rem 0}label{display:block;margin:.8rem 0 .2rem}"
       "input{width:100%;box-sizing:border-box;padding:.5rem;font:inherit;border:1px solid #c7c7cc;border-radius:8px}"
       "button{margin-top:1rem;padding:.5rem 1rem;font:inherit;border:0;border-radius:8px;background:#0a7d5a;color:#fff}"
       ".quitar button{background:#8e8e93}.aviso{padding:.6rem .8rem;border-radius:8px;background:#eef6f2}"
       ".mal{background:#fbeeee}small{color:#6e6e73}code{font:14px ui-monospace,monospace;word-break:break-all}")
_HASH_CSS = base64.b64encode(hashlib.sha256(CSS.encode()).digest()).decode()
CABECERAS = {
    "Content-Type": "text/html; charset=utf-8",
    "Content-Security-Policy": f"default-src 'none'; style-src 'sha256-{_HASH_CSS}'; form-action 'self'; "
                               "frame-ancestors 'none'; base-uri 'none'",
    # «same-origin» y no «no-referrer»: con esa, el navegador manda «Origin: null» al guardar y se rechazaría lo propio.
    "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin", "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin", "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}
MENSAJES = {"ok": ("Guardado.", False), "quitado": ("Conexión quitada.", False),
            "clave": ("Clave cambiada. La anterior ya no vale: pega la nueva en Hogar en cada aparato.", False),
            "token": ("Falta el token: con una dirección nueva hay que volver a ponerlo.", True),
            "direccion": ("La dirección no vale. Usa la de la red de casa, por ejemplo http://host.docker.internal:8123.", True),
            "invalido": ("Revisa los datos.", True)}
ESTADOS_HA = {"sin configurar": "Sin configurar", "conectado": "Conectado", "sin conexion": "Sin conexión",
              "sin permiso": "Sin permiso (el token tiene que ser de un usuario administrador)"}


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
            return Respuesta(200, self._pagina(consulta.get("m")).encode(), CABECERAS)
        if p.ruta in ("/guardar", "/quitar", "/clave"):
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
            if p.ruta == "/clave":
                self.m.clave_api.cambiar()
                return _volver("clave")
            try:
                self.m.config_ha.guardar(campos.get("direccion", "").strip(), campos.get("token", "").strip())
            except Invalido as e:
                return _volver("token" if "token" in str(e) else "direccion" if "direcci" in str(e) else "invalido")
            return _volver("ok")
        return _texto(404)

    def _pagina(self, mensaje: str | None) -> str:
        e = self.m.estado()
        z = self.m.zona()
        e_ = html.escape

        def cuando(ms):
            return datetime.fromtimestamp(ms / 1000, tz=z).strftime("%d/%m/%Y %H:%M") if ms else "nunca"
        guardada = self.m.config_ha.leer()
        aviso = ""
        if mensaje in MENSAJES:
            texto, mal = MENSAJES[mensaje]
            aviso = f'<p class="aviso{" mal" if mal else ""}">{e_(texto)}</p>'
        token = self._token(int(time.time() // 3600))
        modelo = {"apagado": "Apagado", "descargando": "Descargando", "listo": "Listo",
                  "sin memoria": "En espera (poca memoria libre)", "error": "Error al preparar"}.get(e["modelo"]["estado"], "")
        return f"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Cerebro de Hogar</title>
<style>{CSS}</style></head><body><h1>Cerebro de Hogar</h1>{aviso}
<dl><dt>Versión</dt><dd>{e_(config.VERSION)}</dd>
<dt>Home Assistant</dt><dd>{e_(ESTADOS_HA.get(e["ha"]["estado"], ""))}</dd>
<dt>Último cambio</dt><dd>{e_(cuando(e["ha"]["ultimo"]))}</dd>
<dt>Registros</dt><dd>{int(e["registros"] or 0)} · medidas {int(e["medidas"] or 0)}</dd>
<dt>Ocupan</dt><dd>{_tamano(e["tamano"])} · quedan libres {_tamano(e["libre"])}</dd>
<dt>Inteligencia artificial</dt><dd>{e_(modelo)}</dd>
<dt>Última copia</dt><dd>{e_(cuando(e["copia"]))}</dd>
<dt>Puerto para Hogar</dt><dd>{int(self.m.ajustes.puerto_api)} (HTTPS)</dd>
<dt>Certificado</dt><dd><code>{e_(_agrupada(self.m.certificado))}</code></dd></dl>
<h2>Clave para Hogar</h2>
<p><code>{e_(self.m.clave_api.actual())}</code></p>
<small>Pégala en Hogar, en cada aparato. Si crees que alguien la ha visto, cámbiala: la anterior deja de valer
en el acto.</small>
<form class="quitar" method="post" action="/clave"><input type="hidden" name="csrf" value="{token}">
<button>Cambiar clave</button></form>
<h2>Home Assistant</h2>
<form method="post" action="/guardar"><input type="hidden" name="csrf" value="{token}">
<label for="d">Dirección de Home Assistant</label>
<input id="d" name="direccion" placeholder="http://host.docker.internal:8123" value="{e_(guardada[0] if guardada else "")}" autocomplete="off">
<label for="t">Token de acceso de larga duración</label>
<input id="t" name="token" type="password" autocomplete="off" placeholder="{"Guardado (déjalo vacío para mantenerlo)" if guardada else ""}">
<small>Créalo en Home Assistant, en tu perfil, con un usuario administrador. Solo se usa para leer y para mandar avisos.</small>
<button>Guardar</button></form>
{'<form class="quitar" method="post" action="/quitar"><input type="hidden" name="csrf" value="' + token + '"><button>Quitar conexión</button></form>' if guardada else ""}
</body></html>"""


def _tamano(n) -> str:
    n = int(n or 0)
    for unidad, base in (("GB", 1024**3), ("MB", 1024**2)):
        if n >= base:
            return f"{n / base:.1f} {unidad}".replace(".", ",")
    return f"{max(1, round(n / 1024))} KB"


def _agrupada(huella: str | None) -> str:
    """Huella del certificado en grupos de 2 (como la enseñan los navegadores), para compararla a ojo."""
    return ":".join(huella[i:i + 2] for i in range(0, len(huella), 2)).upper() if huella else ""


def _texto(codigo: int) -> Respuesta:
    textos = {403: "Prohibido", 404: "No existe", 405: "Método no permitido", 413: "Demasiado grande"}
    return Respuesta(codigo, textos.get(codigo, "Error").encode(), {**CABECERAS, "Content-Type": "text/plain; charset=utf-8"})


def _volver(mensaje: str) -> Respuesta:
    return Respuesta(303, b"", {**CABECERAS, "Location": f"/?m={mensaje}"})

