"""Un AdGuard Home falso: equipos, registro de consultas, reglas y servicios. Todo inventado.

También se puede lanzar suelto: python -m pruebas.adguard_falso --puerto 8095
"""

import argparse
import base64
import json
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

USUARIO, CONTRASENA = "casa", "clave-inventada"


def ficha(nombre, *ids, **extra):
    return {"name": nombre, "ids": list(ids), "tags": [], "use_global_settings": True, "filtering_enabled": True,
            "safe_search": {"enabled": False}, "use_global_blocked_services": True, "blocked_services": None,
            "blocked_services_schedule": {"time_zone": "Local"}, "upstreams": [], "ignore_querylog": False, **extra}


def hora(t_ns: int) -> str:
    base = datetime.fromtimestamp(t_ns // 10**9, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    decimales = f"{t_ns % 10**9:09d}".rstrip("0")   # como Go: sin ceros al final
    return base + (f".{decimales}" if decimales else "") + "Z"


class AdGuardFalso(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, direccion=("127.0.0.1", 0)):
        super().__init__(direccion, _Manejador)
        self.clientes, self.consultas, self.peticiones, self.escrituras = [], [], [], []
        self.reglas = ["@@||permitido.example.net^", "! una nota de casa"]
        self.generales = ["tiktok"]
        self.filtros = [{"id": 1, "name": "AdGuard DNS filter"}, {"id": 7, "name": "HaGeZi's Threat Intelligence Feeds"}]
        self.se_pierde = False
        self.rotas = set()   # IP cuyo registro da siempre error

    def consulta(self, ip, nombre, ms, motivo="NotFilteredNotFound", lista=None, extra_ns=0):
        self.consultas.append((ms * 1_000_000 + extra_ns, {
            "client": ip, "question": {"name": nombre, "type": "A", "class": "IN"}, "reason": motivo,
            "rules": [{"filter_list_id": lista, "text": f"||{nombre}^"}] if lista else []}))

    def arrancar(self):
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        return self


class _Manejador(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def _json(self, codigo, datos=None):
        cuerpo = json.dumps(datos).encode() if datos is not None else b"OK\n"
        self.send_response(codigo)
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def _entra(self):
        self.server.peticiones.append(self.path)
        bueno = "Basic " + base64.b64encode(f"{USUARIO}:{CONTRASENA}".encode()).decode()
        if self.headers.get("Authorization") != bueno:
            self._json(401, {})
            return False
        return True

    def do_GET(self):
        if not self._entra():
            return
        s, u = self.server, urlsplit(self.path)
        ruta, q = u.path.removeprefix("/control"), parse_qs(u.query)
        if ruta == "/clients":
            self._json(200, {"clients": s.clientes, "auto_clients": [], "supported_tags": []})
        elif ruta == "/filtering/status":
            self._json(200, {"filters": s.filtros, "user_rules": s.reglas, "enabled": True})
        elif ruta == "/blocked_services/all":
            self._json(200, {"groups": [], "blocked_services": [{"id": i, "name": n, "icon_svg": "", "rules": []}
                                                                for i, n in (("youtube", "YouTube"), ("tiktok", "TikTok"), ("netflix", "Netflix"))]})
        elif ruta == "/blocked_services/get":
            self._json(200, {"ids": s.generales, "schedule": {}})
        elif ruta == "/querylog":
            busca, limite = q["search"][0], int(q["limit"][0])
            if busca.strip('"') in s.rotas:
                return self._json(500, {})
            antes = q.get("older_than", [None])[0]
            # Como el de verdad, la búsqueda mira también el nombre preguntado.
            filas = sorted((f for f in s.consultas if busca.strip('"') in (f[1]["client"], f[1]["question"]["name"])),
                           key=lambda f: -f[0])
            if antes:
                filas = [f for f in filas if hora(f[0]) != antes and f[0] < _ns(antes)]
            pagina = filas[:limite]
            self._json(200, {"data": [{**f, "time": hora(t)} for t, f in pagina],
                             "oldest": hora(pagina[-1][0]) if len(pagina) == limite else ""})
        else:
            self._json(404, {})

    def do_POST(self):
        datos = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        if not self._entra():
            return
        s, ruta = self.server, self.path.removeprefix("/control")
        s.escrituras.append((ruta, datos))
        if ruta == "/filtering/set_rules":
            if not s.se_pierde:
                s.reglas = datos["rules"]
        elif ruta == "/clients/update":
            s.clientes = [datos["data"] if c["name"] == datos["name"] else c for c in s.clientes]
        else:
            return self._json(404, {})
        self._json(200)


def _ns(texto):
    from hogar_cerebro.adguard import ns
    return ns(texto)


def casa_de_ejemplo(s: AdGuardFalso, ahora: int) -> None:
    """Dos semanas de una casa inventada, con algo de cada cosa que se avisa."""
    HORA, DIA = 3_600_000, 86_400_000
    s.clientes = [ficha("Router", "192.168.50.1"), ficha("Umbrel", "192.168.50.2", "02:00:00:00:00:02"),
                  ficha("Puente Hue", "192.168.50.10", "02:00:00:00:00:10"), ficha("Tele del salón", "192.168.50.11", "02:00:00:00:00:11"),
                  ficha("Robot", "192.168.50.12", "02:00:00:00:00:12"), ficha("Cámara de la entrada", "192.168.50.13", "02:00:00:00:00:13"),
                  ficha("Enchufe del pasillo", "192.168.50.14", "02:00:00:00:00:14"), ficha("iPhone de Ana", "192.168.50.30", "02:00:00:00:00:30"),
                  ficha("iPad de la pared", "192.168.50.31", "02:00:00:00:00:31")]
    for d in range(14):
        for h in range(24):
            t = ahora - d * DIA - h * HORA
            for i in range(4):
                s.consulta("192.168.50.12", "eu-app.roborock.com", t - i * 60_000)
                s.consulta("192.168.50.13", "api.aqara.com", t - i * 61_000)
                s.consulta("192.168.50.10", "discovery.meethue.com", t - i * 62_000)
                s.consulta("192.168.50.10", "2.pool.ntp.org", t - i * 63_000)
            if 6 <= h <= 14:
                for i in range(25):
                    s.consulta("192.168.50.11", "api.netflix.com" if i % 2 else "cdn.samsungcloud.com", t - i * 30_000)
                for i in range(8):
                    s.consulta("192.168.50.11", "ads.samsungads.com", t - i * 40_000, "FilteredBlackList", 1)
            s.consulta("192.168.50.30", "privado.example.org", t)
    for i in range(6):
        s.consulta("192.168.50.13", "telemetria.ejemplo-raro.com", ahora - i * 60_000)
    s.consulta("192.168.50.12", "malo.ejemplo-peligroso.com", ahora - 120_000, "FilteredBlackList", 7)


if __name__ == "__main__":
    import time
    a = argparse.ArgumentParser()
    a.add_argument("--puerto", type=int, default=8095)
    servidor = AdGuardFalso(("127.0.0.1", a.parse_args().puerto))
    casa_de_ejemplo(servidor, time.time_ns() // 1_000_000)
    servidor.serve_forever()
