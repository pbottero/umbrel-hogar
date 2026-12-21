"""Arranque: comprueba la clave, abre la base y levanta la API, el panel, Home Assistant, el modelo y el motor."""

import os
import signal
import sys
import threading

from . import api, config, panel, red
from .servicio import Memoria


def main() -> int:
    os.umask(0o077)
    try:
        ajustes = config.leer()
    except config.ErrorDeArranque as e:
        print(f"No arranca: {e}", file=sys.stderr, flush=True)
        return 2
    memoria = Memoria(ajustes)
    servidor_api = red.Servidor(("0.0.0.0", ajustes.puerto_api), api.Api(memoria, memoria.clave_api.actual).atender,
                                tls=memoria.tls)
    vista = panel.Panel(memoria)
    servidor_panel = red.Servidor(("0.0.0.0", ajustes.puerto_panel), vista.atender, max_conexiones=8, max_por_ip=8,
                                  permitida=panel.permitidas(ajustes.panel_permitidos))
    hilos = [threading.Thread(target=servidor_api.serve_forever, name="api", daemon=True),
             threading.Thread(target=servidor_panel.serve_forever, name="panel", daemon=True),
             threading.Thread(target=memoria.bucle, name="motor", daemon=True), memoria.conector]
    hilos.append(memoria.vigia)
    hilos.append(threading.Thread(target=memoria.guardia.bucle, name="guardia", daemon=True))
    if memoria.modelo:
        hilos.append(memoria.modelo)
    for h in hilos:
        h.start()
    fin = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: fin.set())
    signal.signal(signal.SIGINT, lambda *_: fin.set())
    print(f"Cerebro de Hogar {config.VERSION} en marcha (API {ajustes.puerto_api}, panel {ajustes.puerto_panel})", flush=True)
    while not fin.wait(30):
        if not all(h.is_alive() for h in hilos[:4]):
            print("Un hilo esencial se ha parado: se reinicia", file=sys.stderr, flush=True)
            return 1
    memoria.parar.set()
    servidor_api.shutdown()
    servidor_panel.shutdown()
    memoria.base.vaciar_wal()
    return 0


if __name__ == "__main__":
    sys.exit(main())
