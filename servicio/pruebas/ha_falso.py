"""Un Home Assistant falso para las pruebas: estados, historial, flujo de eventos (SSE) y el servicio de avisos.

También se puede lanzar suelto (prueba de punta a punta en Docker):
    python -m pruebas.ha_falso --puerto 8123 --token <token>
"""

import argparse
import json
import queue
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

TOKEN = "token-de-prueba-0123456789abcdef"


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def estado(entidad, valor, atributos=None, cuando=None):
    cuando = cuando or datetime.now(timezone.utc)
    return {"entity_id": entidad, "state": valor, "attributes": atributos or {}, "last_changed": iso(cuando),
            "last_updated": iso(cuando), "context": {"id": "01JF" + "0" * 22, "parent_id": None, "user_id": None}}


ESTADOS = [
    estado("light.salon", "off", {"friendly_name": "Luz del salón", "brightness": None}),
    estado("switch.deshumidificador", "off", {"friendly_name": "Deshumidificador"}),
    estado("sensor.temperatura_salon", "21.0", {"device_class": "temperature", "unit_of_measurement": "°C",
                                                "friendly_name": "Temperatura salón"}),
    estado("sensor.router_rx", "1234", {"device_class": "data_rate", "friendly_name": "Router bajada"}),
    estado("device_tracker.movil_ana", "home", {"latitude": 10.5, "longitude": 20.5}),
    estado("sun.sun", "above_horizon", {}),
    estado("binary_sensor.puerta_entrada", "off", {"device_class": "door", "friendly_name": "Puerta de entrada"}),
    estado("person.ana", "home", {"friendly_name": "Ana", "latitude": 10.5, "longitude": 20.5}),
    estado("climate.salon", "heat", {"current_temperature": 20.5, "temperature": 21, "friendly_name": "Clima"}),
    estado("update.core", "off", {}),
]


class HaFalso(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, direccion=("127.0.0.1", 0), token=TOKEN):
        super().__init__(direccion, _Manejador)
        self.token, self.vistos, self.avisos = token, [], []
        self.programa = None        # lo que contesta el programa que manda los avisos
        self.eventos: queue.Queue = queue.Queue()
        self.redirigir = False
        self.historial: dict = {}  # entidad -> [(iso, estado)]
        self.estados = list(ESTADOS)
        self.cuerpo_estados: bytes | None = None  # para servir una respuesta grande ya preparada

    def handle_error(self, peticion, direccion):
        pass  # conexiones cortadas al acabar cada prueba

    def emitir(self, tipo: str, datos: dict, contexto: dict | None = None) -> None:
        self.eventos.put({"event_type": tipo, "data": datos, "origin": "LOCAL",
                          "time_fired": iso(datetime.now(timezone.utc)),
                          "context": contexto or {"id": "01JF" + "1" * 22, "parent_id": None, "user_id": None}})

    def cortar(self) -> None:
        self.eventos.put(None)

    def arrancar(self):
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        return self


class _Manejador(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _json(self, codigo, datos):
        cuerpo = json.dumps(datos).encode()
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def _autorizado(self):
        self.server.vistos.append((self.command, self.path))
        if self.headers.get("Authorization") != f"Bearer {self.server.token}":
            self._json(401, {"message": "Unauthorized"})
            return False
        if self.server.redirigir:
            self.send_response(302)
            self.send_header("Location", "http://198.51.100.7/api/states")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False
        return True

    def do_GET(self):
        if not self._autorizado():
            return
        u = urlsplit(self.path)
        if u.path == "/api/config":
            return self._json(200, {"time_zone": "Europe/Madrid", "latitude": 10.0, "longitude": 20.0})
        if u.path == "/api/states":
            if self.server.cuerpo_estados is not None:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(self.server.cuerpo_estados)))
                self.end_headers()
                vista = memoryview(self.server.cuerpo_estados)
                for i in range(0, len(vista), 1 << 20):
                    self.wfile.write(vista[i:i + (1 << 20)])
                return
            return self._json(200, self.server.estados)
        if u.path.startswith("/api/history/period/"):
            q = parse_qs(u.query)
            pedidas = q.get("filter_entity_id", [""])[0].split(",")
            desde = datetime.fromisoformat(unquote(u.path.rsplit("/", 1)[1]))
            hasta = datetime.fromisoformat(q["end_time"][0])
            salida = []
            for e in pedidas:
                lista = [(cuando, v) for cuando, v in self.server.historial.get(e, [])
                         if desde <= datetime.fromisoformat(cuando) < hasta]
                if lista:
                    primero = {"entity_id": e, "state": lista[0][1], "attributes": {}, "last_changed": lista[0][0],
                               "last_updated": lista[0][0]}
                    salida.append([primero] + [{"state": v, "last_changed": c} for c, v in lista[1:]])
            return self._json(200, salida)
        if u.path == "/api/stream":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b"data: ping\n\n")
            self.wfile.flush()
            while True:
                try:
                    ev = self.server.eventos.get(timeout=1)
                except queue.Empty:
                    continue
                if ev is None:
                    break
                self.wfile.write(b"data: " + json.dumps(ev).encode() + b"\n\n")
                self.wfile.flush()
            self.close_connection = True
            return
        self._json(404, {"message": "Not found"})

    def do_POST(self):
        if not self._autorizado():
            return
        n = int(self.headers.get("Content-Length", "0"))
        cuerpo = self.rfile.read(n)
        if self.path == "/api/services/shell_command/hogar_enviar?return_response":
            self.server.avisos.append(json.loads(cuerpo))
            dicho = self.server.programa
            return self._json(200, [] if dicho is None else {"changed_states": [], "service_response": dicho})
        self._json(400, {"message": "Service not found"})


def argumentos(lista=None):
    p = argparse.ArgumentParser()
    p.add_argument("--puerto", type=int, default=8123)
    p.add_argument("--token", default=TOKEN)
    # Solo en el propio equipo, salvo que se pida otra cosa (por ejemplo, dentro de un contenedor de prueba).
    p.add_argument("--direccion", default="127.0.0.1")
    return p.parse_args(lista)


def principal():
    """Modo suelto: enciende y apaga cosas de vez en cuando para la prueba de punta a punta."""
    a = argumentos()
    ha = HaFalso((a.direccion, a.puerto), a.token)
    ahora = datetime.now(timezone.utc)
    ha.historial = {"light.salon": [(iso(ahora - timedelta(days=2, hours=h)), "on" if h % 2 else "off")
                                    for h in range(20, 0, -1)]}
    ha.arrancar()
    print(f"HA falso en {a.puerto}", flush=True)
    i = 0
    while True:
        time.sleep(5)
        i += 1
        valor = "on" if i % 2 else "off"
        nuevo = estado("light.salon", valor, {"friendly_name": "Luz del salón", "brightness": 128})
        ha.emitir("state_changed", {"entity_id": "light.salon", "new_state": nuevo, "old_state": None})
        temp = estado("sensor.temperatura_salon", f"{21 + (i % 4) * 0.5:.1f}",
                      {"device_class": "temperature", "unit_of_measurement": "°C"})
        ha.emitir("state_changed", {"entity_id": "sensor.temperatura_salon", "new_state": temp, "old_state": None})
        if ha.avisos:
            print(f"avisos recibidos: {len(ha.avisos)}", flush=True)


if __name__ == "__main__":
    principal()
