"""Clave de la API derivada con sal y cambiable desde la página (M4)."""

import hashlib
import hmac
import threading

from hogar_cerebro import api, firma, modelo, red

from .ayuda import CLAVE, Cliente, ajustes
from .base_prueba import ConServicio


class ClaveCambiable(ConServicio):
    con_api = False

    def setUp(self):
        super().setUp()
        self.api = api.Api(self.memoria, self.memoria.clave_api.actual)
        self.servidor = red.Servidor(("127.0.0.1", 0), self.api.atender)
        threading.Thread(target=self.servidor.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.puerto = self.servidor.server_address[1]

    def tearDown(self):
        self.servidor.shutdown()
        self.servidor.server_close()
        super().tearDown()

    def test_derivada_de_la_contrasena_de_umbrel_y_una_sal(self):
        sal = (self.carpeta / "sal").read_text().strip()
        self.assertRegex(sal, r"^[0-9a-f]{64}$")
        self.assertEqual(oct((self.carpeta / "sal").stat().st_mode & 0o777), "0o600")
        esperada = hmac.new(CLAVE.encode(), f"hogar-cerebro|{sal}".encode(), hashlib.sha256).hexdigest()
        self.assertEqual(self.memoria.clave_api.actual(), esperada)
        self.assertNotEqual(esperada, CLAVE)
        # La contraseña de Umbrel ya no sirve como clave de la API.
        self.assertEqual(Cliente(self.puerto, clave=CLAVE).pedir("GET", "/v1/estado")[0], 401)
        self.assertEqual(Cliente(self.puerto, clave=esperada).pedir("GET", "/v1/estado")[0], 200)

    def test_la_misma_tras_reiniciar(self):
        antes = self.memoria.clave_api.actual()
        from hogar_cerebro import claves
        self.assertEqual(claves.ClaveApi(CLAVE, self.carpeta).actual(), antes)

    def test_cambiar_invalida_la_anterior_en_el_acto(self):
        vieja = self.memoria.clave_api.actual()
        clave_modelo = modelo.Modelo(ajustes(self.carpeta, modelo=True))._clave
        nueva = self.memoria.clave_api.cambiar()
        self.assertNotEqual(nueva, vieja)
        self.assertEqual(Cliente(self.puerto, clave=vieja).pedir("GET", "/v1/estado")[0], 401)
        codigo, _, valida = Cliente(self.puerto, clave=nueva).pedir("GET", "/v1/estado")
        self.assertEqual((codigo, valida), (200, True))
        # La clave del motor del modelo sale de la contraseña de Umbrel, no de la sal: no cambia.
        self.assertEqual(modelo.Modelo(ajustes(self.carpeta, modelo=True))._clave, clave_modelo)
        self.assertEqual(clave_modelo, firma.derivar(CLAVE, "modelo"))
