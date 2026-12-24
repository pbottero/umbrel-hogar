import http.client
import re
import socket
import threading
from unittest import mock
from urllib.parse import urlencode

from hogar_cerebro import panel, red
from hogar_cerebro.servicio import Memoria

from .base_prueba import ConServicio
from .ha_falso import TOKEN


class ConPanel(ConServicio):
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
        """Como llega por el acceso de Umbrel: con X-Forwarded-For y X-Forwarded-Host (None quita una cabecera)."""
        con = http.client.HTTPConnection("127.0.0.1", self.puerto, timeout=5)
        cuerpo = urlencode(campos).encode() if campos is not None else None
        host = f"127.0.0.1:{self.puerto}"
        h = {"Host": host, "X-Forwarded-For": "192.168.1.30", "X-Forwarded-Host": host, "X-Forwarded-Proto": "http",
             **({"Content-Type": "application/x-www-form-urlencoded"} if cuerpo else {}), **(cabeceras or {})}
        con.request(metodo, ruta, body=cuerpo, headers={k: v for k, v in h.items() if v is not None})
        r = con.getresponse()
        resultado = r.status, dict(r.getheaders()), r.read().decode()
        con.close()
        return resultado

    def csrf(self):
        _, _, html = self.pedir("GET", "/")
        return re.search(r'name="csrf" value="([0-9a-f]+)"', html).group(1)


class Panel(ConPanel):
    def test_pagina_con_cabeceras_estrictas(self):
        codigo, h, html = self.pedir("GET", "/")
        self.assertEqual(codigo, 200)
        self.assertIn("default-src 'none'", h["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'none'", h["Content-Security-Policy"])
        self.assertNotIn("script", html.lower())
        self.assertEqual(h["X-Frame-Options"], "DENY")
        self.assertNotIn("Server", h)
        self.assertIn("Inteligencia artificial", html)
        self.assertRegex(html, r"Ocupan</dt><dd>[\d,.]+ (KB|MB|GB) · quedan libres [\d,.]+ (KB|MB|GB)")

    def test_adguard_se_guarda_y_no_se_enseña(self):
        campos = {"csrf": self.csrf(), "direccion": "http://192.168.1.10:8095", "usuario": "ana", "contrasena": "clave-inventada"}
        self.assertEqual(self.pedir("POST", "/adguard", {**campos, "csrf": "0" * 64})[0], 403)
        self.assertEqual(self.pedir("POST", "/adguard", {**campos, "direccion": "http://8.8.8.8"})[1]["Location"], "/?m=adguard-mal")
        self.assertEqual(self.pedir("POST", "/adguard", campos)[1]["Location"], "/?m=adguard")
        html = self.pedir("GET", "/?m=adguard")[2]
        self.assertIn("Ya guardada", html)
        self.assertNotIn("clave-inventada", html)
        self.pedir("POST", "/adguard-quitar", {"csrf": self.csrf()})
        self.assertIsNone(self.memoria.config_adguard.leer())

    def test_adguard_dice_que_aparato_falla(self):
        self.memoria.config_adguard.guardar("http://192.168.1.10:8095", "ana", "clave-inventada")
        self.memoria.vigia.estado = "conectado"
        self.assertNotIn("No se puede leer", self.pedir("GET", "/")[2])
        with self.memoria.base.escribir() as c:
            c.execute("INSERT INTO red_aparatos(id, nombre, tipo, vigilado, protegido) VALUES('020000000012', 'Robot <b>', 'robot', 1, 0)")
        self.memoria.vigia._fallos = {"020000000012": (1, 0)}
        html = self.pedir("GET", "/")[2]
        self.assertIn("No se puede leer: Robot &lt;b&gt;.", html)
        self.assertIn("Falla un aparato", html)
        self.assertNotIn("Sin conexión", html)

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

    def test_guardar_como_lo_manda_un_navegador(self):
        # Por http no hay Sec-Fetch-Site, y lo que va en Origin lo decide la Referrer-Policy de la página:
        # con «no-referrer», los formularios salen con «Origin: null», aunque sean de la propia página.
        _, h, _ = self.pedir("GET", "/")
        self.assertEqual(h["Referrer-Policy"], "same-origin")
        origen = {"Origin": f"http://127.0.0.1:{self.puerto}"}
        campos = {"csrf": self.csrf(), "direccion": "http://192.168.1.10:8123", "token": TOKEN}
        codigo, h, _ = self.pedir("POST", "/guardar", campos, origen)
        self.assertEqual((codigo, h["Location"]), (303, "/?m=ok"))
        self.assertEqual(self.pedir("POST", "/clave", {"csrf": self.csrf()}, origen)[0], 303)
        self.assertEqual(self.pedir("POST", "/quitar", {"csrf": self.csrf()}, origen)[0], 303)
        # Un origen opaco (otra página con sandbox, por ejemplo) sigue fuera.
        self.assertEqual(self.pedir("POST", "/guardar", campos, {"Origin": "null"})[0], 403)

    def test_icono(self):
        con = http.client.HTTPConnection("127.0.0.1", self.puerto, timeout=5)
        host = f"127.0.0.1:{self.puerto}"
        con.request("GET", "/icono.png", headers={"Host": host, "X-Forwarded-For": "192.168.1.30", "X-Forwarded-Host": host})
        r = con.getresponse()
        self.assertEqual((r.status, r.getheader("Content-Type")), (200, "image/png"))
        self.assertTrue(r.read().startswith(b"\x89PNG"))
        con.close()
        self.assertEqual(self.pedir("GET", "/icono.png", None, {"X-Forwarded-For": None})[0], 403)

    def test_cada_estado_dice_que_hacer(self):
        _, _, html = self.pedir("GET", "/")
        self.assertIn("Falta conectar Home Assistant", html)
        self.assertIn('value="http://host.docker.internal:8123"', html)  # ya puesta: solo falta el token
        self.assertIn('href="http://127.0.0.1:8123/profile/security"', html)
        self.assertNotIn("http-equiv", html)
        self.memoria.config_ha.guardar("http://192.168.1.10:8123", TOKEN)
        self.memoria.conector.estado = "sin configurar"
        _, _, html = self.pedir("GET", "/?m=ok")
        self.assertIn("Conectando con Home Assistant", html)
        self.assertIn('http-equiv="refresh"', html)
        for estado, texto in (("conectado", "Cerebro <span>aprendiendo</span>"), ("sin conexion", "No llega a Home Assistant"),
                              ("sin permiso", "Home Assistant no acepta el token")):
            self.memoria.conector.estado = estado
            _, _, html = self.pedir("GET", "/")
            self.assertIn(texto, html)
            self.assertNotIn("http-equiv", html)  # no se recarga mientras alguien puede estar escribiendo

    def test_dice_por_donde_salen_los_avisos(self):
        for estado, dice in (("falta la clave", "Aparatos ya apuntados: 3."), ("sin aparatos", "Sin aparatos"), ("preparados", "directos a 3 aparatos")):
            with mock.patch.object(self.memoria.avisos, "estado", return_value={"estado": estado, "aparatos": 3}):
                self.assertIn(dice, self.pedir("GET", "/")[2], estado)

    def test_dice_si_hogar_ha_hablado(self):
        self.assertNotIn("Conectada", self.pedir("GET", "/")[2])
        # Firmada, pero desde dentro del contenedor: es la comprobación de salud, no Hogar.
        self.assertEqual(self.cliente.pedir("GET", "/v1/estado")[0], 200)
        self.assertNotIn("Conectada", self.pedir("GET", "/")[2])
        with mock.patch.object(self.memoria, "app_vista", lambda ip: Memoria.app_vista(self.memoria, "192.168.1.20")):
            self.assertEqual(self.cliente.pedir("GET", "/")[0], 404)  # firmada: es Hogar, aunque la ruta no exista
        self.assertIn("Conectada", self.pedir("GET", "/")[2])

    def test_el_nombre_del_equipo_no_mete_nada_en_la_pagina(self):
        malo = 'x"><b>:8470'
        _, _, html = self.pedir("GET", "/", None, {"Host": malo, "X-Forwarded-Host": malo})
        self.assertNotIn('x"><b>', html)
        self.assertNotIn("profile/security", html)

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

    def test_ensena_la_clave_y_la_cambia(self):
        vieja = self.memoria.clave_api.actual()
        _, _, html = self.pedir("GET", "/")
        self.assertIn(vieja, html)
        self.assertIn("Cambiar clave", html)
        self.assertIn(self.memoria.certificado[:16], html.replace(":", "").lower())
        # Sin CSRF, o desde otro sitio, no cambia.
        self.assertEqual(self.pedir("POST", "/clave", {})[0], 403)
        self.assertEqual(self.pedir("POST", "/clave", {"csrf": self.csrf()}, {"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.pedir("GET", "/clave")[0], 405)
        self.assertEqual(self.memoria.clave_api.actual(), vieja)
        codigo, h, _ = self.pedir("POST", "/clave", {"csrf": self.csrf()}, {"Sec-Fetch-Site": "same-origin"})
        self.assertEqual((codigo, h["Location"]), (303, "/?m=clave"))
        nueva = self.memoria.clave_api.actual()
        self.assertNotEqual(nueva, vieja)
        _, _, html = self.pedir("GET", "/?m=clave")
        self.assertIn(nueva, html)
        self.assertNotIn(vieja, html)

    def test_sin_pasar_por_el_acceso_de_umbrel_no_cambia_nada(self):
        # B2: además de venir de la pasarela, tiene que traer las cabeceras que pone el acceso de Umbrel.
        self.memoria.config_ha.guardar("http://192.168.1.10:8123", TOKEN)
        vieja = self.memoria.clave_api.actual()
        csrf = self.csrf()
        for quitar in ({"X-Forwarded-For": None}, {"X-Forwarded-Host": None}, {"X-Forwarded-For": "no-es-una-ip"},
                       {"X-Forwarded-Host": "otro.example"}):
            for ruta, campos in (("/clave", {"csrf": csrf}), ("/quitar", {"csrf": csrf}),
                                 ("/guardar", {"csrf": csrf, "direccion": "http://192.168.1.11:8123", "token": TOKEN})):
                self.assertEqual(self.pedir("POST", ruta, campos, quitar)[0], 403, (ruta, quitar))
            codigo, _, html = self.pedir("GET", "/", None, quitar)
            self.assertEqual(codigo, 403)
            self.assertNotIn(vieja, html)
        self.assertEqual(self.memoria.clave_api.actual(), vieja)
        self.assertEqual(self.memoria.config_ha.leer(), ("http://192.168.1.10:8123", TOKEN))
