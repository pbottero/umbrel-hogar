import http.client
import re
import socket
import threading
from urllib.parse import urlencode

from hogar_memoria import panel, red

from .base_prueba import ConServicio
from .ha_falso import TOKEN


class Panel(ConServicio):
    def setUp(self):
        super().setUp()
        self.vista = panel.Panel(self.memoria)
        self.web = red.Servidor(("127.0.0.1", 0), self.vista.atender, permitida=panel.permitidas("127.0.0.1"))
        threading.Thread(target=self.web.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.puerto = self.web.server_address[1]

    def tearDown(self):
        self.web.shutdown()
        self.web.server_close()
        super().tearDown()

    def pedir(self, metodo, ruta, campos=None, cabeceras=None):
        con = http.client.HTTPConnection("127.0.0.1", self.puerto, timeout=5)
        cuerpo = urlencode(campos).encode() if campos is not None else None
        h = {"Host": f"127.0.0.1:{self.puerto}", **({"Content-Type": "application/x-www-form-urlencoded"} if cuerpo else {}),
             **(cabeceras or {})}
        con.request(metodo, ruta, body=cuerpo, headers=h)
        r = con.getresponse()
        return r.status, dict(r.getheaders()), r.read().decode()

    def csrf(self):
        _, _, html = self.pedir("GET", "/")
        return re.search(r'name="csrf" value="([0-9a-f]+)"', html).group(1)

    def test_pagina_con_cabeceras_estrictas(self):
        codigo, h, html = self.pedir("GET", "/")
        self.assertEqual(codigo, 200)
        self.assertIn("default-src 'none'", h["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'none'", h["Content-Security-Policy"])
        self.assertNotIn("script", html.lower())
        self.assertEqual(h["X-Frame-Options"], "DENY")
        self.assertNotIn("Server", h)
        self.assertIn("Inteligencia artificial", html)

    def test_guardar_y_no_enseñar_el_token(self):
        csrf = self.csrf()
        codigo, h, _ = self.pedir("POST", "/guardar", {"csrf": csrf, "direccion": "http://192.168.1.10:8123",
                                                       "token": TOKEN}, {"Sec-Fetch-Site": "same-origin"})
        self.assertEqual((codigo, h["Location"]), (303, "/?m=ok"))
        self.assertEqual(self.memoria.config_ha.leer(), ("http://192.168.1.10:8123", TOKEN))
        _, _, html = self.pedir("GET", "/?m=ok")
        self.assertNotIn(TOKEN, html)
        self.assertIn("Guardado.", html)
        self.assertIn('value="http://192.168.1.10:8123"', html)

    def test_sin_csrf_o_desde_otro_sitio(self):
        campos = {"direccion": "http://192.168.1.10:8123", "token": TOKEN}
        self.assertEqual(self.pedir("POST", "/guardar", campos)[0], 403)
        self.assertEqual(self.pedir("POST", "/guardar", {**campos, "csrf": "0" * 64})[0], 403)
        csrf = self.csrf()
        self.assertEqual(self.pedir("POST", "/guardar", {**campos, "csrf": csrf}, {"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.pedir("POST", "/guardar", {**campos, "csrf": csrf}, {"Origin": "http://malo.example"})[0], 403)
        self.assertIsNone(self.memoria.config_ha.leer())

    def test_direccion_mala(self):
        csrf = self.csrf()
        _, h, _ = self.pedir("POST", "/guardar", {"csrf": csrf, "direccion": "http://8.8.8.8:8123", "token": TOKEN})
        self.assertEqual(h["Location"], "/?m=direccion")
        _, _, html = self.pedir("GET", "/?m=<script>")
        self.assertNotIn("<script>", html)

    def test_quitar(self):
        self.memoria.config_ha.guardar("http://192.168.1.10:8123", TOKEN)
        self.assertEqual(self.pedir("POST", "/quitar", {"csrf": self.csrf()})[0], 303)
        self.assertIsNone(self.memoria.config_ha.leer())

    def test_el_panel_no_sirve_la_api_ni_la_api_el_panel(self):
        self.assertEqual(self.pedir("GET", "/v1/estado")[0], 404)
        self.assertEqual(self.pedir("GET", "/guardar")[0], 405)
        self.assertEqual(self.cliente.pedir("GET", "/")[0], 404)

    def test_solo_desde_la_pasarela(self):
        otro = red.Servidor(("127.0.0.1", 0), self.vista.atender, permitida=panel.permitidas("pasarela"))
        threading.Thread(target=otro.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        try:
            s = socket.create_connection(("127.0.0.1", otro.server_address[1]))
            s.settimeout(3)
            try:
                s.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
                recibido = s.recv(100)
            except ConnectionResetError:
                recibido = b""
            s.close()
            self.assertEqual(recibido, b"")  # cerrada sin contestar
        finally:
            otro.shutdown()
            otro.server_close()

    def test_pasarela_desde_la_tabla_de_rutas(self):
        from unittest import mock
        tabla = ("Iface\tDestination\tGateway\tFlags\n"
                 "eth0\t00000000\t010015AC\t0003\n"
                 "eth0\t000015AC\t00000000\t0001\n")
        with mock.patch("builtins.open", mock.mock_open(read_data=tabla)):
            self.assertEqual(panel.pasarelas(), {"172.21.0.1"})
