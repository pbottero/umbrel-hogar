"""Base común: un servicio de verdad en una carpeta temporal, con la API escuchando en un puerto libre."""

import tempfile
import threading
import unittest
from pathlib import Path

from hogar_cerebro import api, red
from hogar_cerebro.servicio import Memoria

from .ayuda import CLAVE, Cliente, ajustes


class ConServicio(unittest.TestCase):
    con_api = True

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.carpeta = Path(self._tmp.name)
        self.memoria = Memoria(ajustes(self.carpeta))
        if self.con_api:
            self.api = api.Api(self.memoria, CLAVE)
            self.servidor = red.Servidor(("127.0.0.1", 0), self.api.atender)
            threading.Thread(target=self.servidor.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
            self.cliente = Cliente(self.servidor.server_address[1])

    def tearDown(self):
        if self.con_api:
            self.servidor.shutdown()
            self.servidor.server_close()
        # Un borrado deja una copia haciéndose aparte: si no se espera, escribe en la carpeta mientras se quita.
        for h in threading.enumerate():
            if h.name == "copia":
                h.join(10)
        self.memoria.base.cerrar()
        self._tmp.cleanup()
