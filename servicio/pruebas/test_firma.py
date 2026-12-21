import secrets
import socket
import time
import unittest

from hogar_cerebro import config, firma

from .ayuda import CLAVE, registro_casa
from .base_prueba import ConServicio


class Firmas(unittest.TestCase):
    def test_formato_de_cabeceras(self):
        ahora = time.time()
        bien = ("%d" % ahora, "a" * 32, "b" * 64)
        self.assertTrue(firma.cabeceras_validas(*bien, ahora=ahora))
        self.assertFalse(firma.cabeceras_validas("%d" % (ahora - 301), "a" * 32, "b" * 64, ahora=ahora))
        self.assertFalse(firma.cabeceras_validas(bien[0], "A" * 32, bien[2], ahora=ahora))
        self.assertFalse(firma.cabeceras_validas(bien[0], "a" * 31, bien[2], ahora=ahora))
        self.assertFalse(firma.cabeceras_validas("12a", bien[1], bien[2], ahora=ahora))
        self.assertFalse(firma.cabeceras_validas(None, bien[1], bien[2], ahora=ahora))

    def test_derivada_distinta(self):
        self.assertNotEqual(firma.derivar(CLAVE, "modelo"), CLAVE)
        self.assertEqual(firma.derivar(CLAVE, "modelo"), firma.derivar(CLAVE, "modelo"))

    def test_freno_con_memoria_acotada(self):
        f = firma.Freno(fallos=3, ventana_s=60, maximo_ips=10)
        for _ in range(3):
            f.fallo("10.0.0.1")
        self.assertTrue(f.frenada("10.0.0.1"))
        for i in range(50):
            f.fallo(f"10.0.1.{i}")
        self.assertLessEqual(len(f._ips), 10)
        self.assertFalse(f.frenada("10.0.0.1"))  # olvidada al llenarse


class FirmaEnLaApi(ConServicio):
    def test_firma_buena_y_respuesta_firmada(self):
        codigo, datos, valida = self.cliente.pedir("GET", "/v1/estado")
        self.assertEqual(codigo, 200)
        self.assertTrue(valida)
        self.assertEqual(datos["version"], config.VERSION)
        # B3: no se borra nada con el tiempo, así que se enseña cuánto ocupa y cuánto espacio queda.
        self.assertGreater(datos["tamano"], 0)
        self.assertGreater(datos["libre"], 0)

    def test_firma_mala(self):
        malo = type(self.cliente)(self.cliente.puerto, clave="f" * 64)
        codigo, datos, valida = malo.pedir("GET", "/v1/estado")
        self.assertEqual((codigo, datos), (401, {"error": "no autorizado"}))
        self.assertFalse(valida)  # los 401 no van firmados

    def test_hora_desfasada(self):
        self.assertEqual(self.cliente.pedir("GET", "/v1/estado", fecha=int(time.time()) - 301)[0], 401)
        self.assertEqual(self.cliente.pedir("GET", "/v1/estado", fecha=int(time.time()) + 290)[0], 200)

    def test_nonce_repetido(self):
        nonce = "c" * 32
        self.assertEqual(self.cliente.pedir("GET", "/v1/estado", nonce=nonce)[0], 200)
        self.assertEqual(self.cliente.pedir("GET", "/v1/estado", nonce=nonce)[0], 401)

    def test_nonces_sin_contar_en_cada_peticion(self):
        # Informativo: nada de COUNT(*) sobre nonces en cada petición; los caducados se purgan de vez en cuando.
        sentencias = []
        self.memoria.base._c.set_trace_callback(sentencias.append)
        try:
            with self.memoria.base.escribir() as c:
                c.execute("INSERT INTO nonces(nonce, caduca) VALUES('viejo', 1)")
            self.memoria._purga_nonces = float("-inf")  # como si hubiera pasado el rato
            self.assertTrue(self.memoria.nonce_nuevo("e" * 32))
            self.assertFalse(self.memoria.nonce_nuevo("e" * 32))
            for _ in range(20):
                self.memoria.nonce_nuevo(secrets.token_hex(16))
        finally:
            self.memoria.base._c.set_trace_callback(None)
        self.assertFalse([s for s in sentencias if "COUNT" in s.upper()])
        self.assertEqual(sum("DELETE FROM nonces" in s for s in sentencias), 1)
        with self.memoria.base.leer() as c:
            self.assertIsNone(c.execute("SELECT 1 FROM nonces WHERE nonce='viejo'").fetchone())

    def test_nonce_sobrevive_a_un_reinicio(self):
        nonce = "d" * 32
        self.assertTrue(self.memoria.nonce_nuevo(nonce))
        from hogar_cerebro.servicio import Memoria
        otra = Memoria(self.memoria.ajustes)
        self.assertFalse(otra.nonce_nuevo(nonce))
        otra.base.cerrar()

    def test_cuerpo_o_consulta_cambiados(self):
        import http.client
        import json
        import secrets
        cuerpo = json.dumps({"registros": []}).encode()
        fecha, nonce = str(int(time.time())), secrets.token_hex(16)
        f = firma.firmar_peticion(CLAVE, "POST", "/v1/registros", fecha, nonce, cuerpo)
        con = http.client.HTTPConnection("127.0.0.1", self.cliente.puerto)
        con.request("POST", "/v1/registros", body=cuerpo + b" ", headers={
            "X-Hogar-Fecha": fecha, "X-Hogar-Nonce": nonce, "X-Hogar-Firma": f})
        self.assertEqual(con.getresponse().status, 401)
        f2 = firma.firmar_peticion(CLAVE, "GET", "/v1/resumen?dias=7", fecha, nonce, b"")
        con = http.client.HTTPConnection("127.0.0.1", self.cliente.puerto)
        con.request("GET", "/v1/resumen?dias=30", headers={"X-Hogar-Fecha": fecha, "X-Hogar-Nonce": nonce,
                                                           "X-Hogar-Firma": f2})
        self.assertEqual(con.getresponse().status, 401)

    def test_freno_tras_varios_fallos(self):
        malo = type(self.cliente)(self.cliente.puerto, clave="e" * 64)
        for _ in range(10):
            self.assertEqual(malo.pedir("GET", "/v1/estado")[0], 401)
        # Frenada: lo que no venga bien firmado recibe 429, sin firma.
        self.assertEqual(malo.pedir("GET", "/v1/estado")[:2], (429, {"error": "demasiados intentos"}))
        # M3: quien está en la misma IP no puede dejar fuera a la app: lo pequeño y bien firmado pasa.
        codigo, _, valida = self.cliente.pedir("GET", "/v1/estado")
        self.assertEqual((codigo, valida), (200, True))
        self.assertEqual(self.cliente.pedir("POST", "/v1/registros", {"registros": [registro_casa("luz", "on", 1)]})[0], 200)
        # Lo grande no se lee mientras dure el freno, aunque venga firmado.
        grande = {"registros": [registro_casa("luz", "on", 1, nombre="x" * 70) for _ in range(200)]}
        self.assertEqual(self.cliente.pedir("POST", "/v1/registros", grande)[0], 429)
        # Seguir fallando lo mantiene frenado.
        self.assertEqual(malo.pedir("GET", "/v1/estado")[0], 429)
        self.assertTrue(self.api.freno.frenada("127.0.0.1"))

    def test_sin_cabecera_de_version(self):
        import http.client
        con = http.client.HTTPConnection("127.0.0.1", self.cliente.puerto)
        con.request("GET", "/v1/estado")
        r = con.getresponse()
        self.assertIsNone(r.getheader("Server"))
        self.assertEqual(r.status, 401)

    def test_peticiones_raras(self):
        for bruto in (b"GET http://otro/v1/estado HTTP/1.1\r\n\r\n", b"GET //v1/estado HTTP/1.1\r\n\r\n",
                      b"GET /v1/estado\r\n\r\n", b"POST /v1/registros HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n",
                      b"GET /" + b"a" * 5000 + b" HTTP/1.1\r\n\r\n",
                      b"GET / HTTP/1.1\r\n" + b"X: y\r\n" * 60 + b"\r\n"):
            s = socket.create_connection(("127.0.0.1", self.cliente.puerto))
            s.sendall(bruto)
            respuesta = s.recv(200)
            s.close()
            self.assertRegex(respuesta, rb"^HTTP/1.1 4\d\d ")

    def _cortada_antes_de(self, s, trozo: bytes, cada: float, limite: float) -> float:
        """Manda `trozo` cada `cada` segundos hasta que el servidor corta; devuelve cuánto tardó."""
        inicio = time.monotonic()
        s.setblocking(False)
        while time.monotonic() - inicio < limite + 3:
            try:
                s.sendall(trozo)
                if s.recv(1, socket.MSG_PEEK) == b"":
                    break
            except BlockingIOError:
                pass
            except OSError:
                break
            time.sleep(cada)
        s.close()
        return time.monotonic() - inicio

    def test_cabeceras_lentas_se_cortan_pronto(self):
        # M5: la línea de petición y las cabeceras tienen unos 5 s en total, no 30.
        s = socket.create_connection(("127.0.0.1", self.cliente.puerto))
        self.assertLess(self._cortada_antes_de(s, b"G", 0.3, 7), 7)

    def test_cuerpo_lento_se_corta(self):
        # M5: el cuerpo tiene que llegar a una velocidad mínima (unos 32 KiB/s), no a cuentagotas.
        import secrets
        fecha, nonce = str(int(time.time())), secrets.token_hex(16)
        s = socket.create_connection(("127.0.0.1", self.cliente.puerto))
        s.sendall(f"PUT /v1/catalogo HTTP/1.1\r\nContent-Length: 20000\r\nX-Hogar-Fecha: {fecha}\r\n"
                  f"X-Hogar-Nonce: {nonce}\r\nX-Hogar-Firma: {'0' * 64}\r\n\r\n".encode())
        self.assertLess(self._cortada_antes_de(s, b"x" * 100, 0.4, 8), 8)

    def test_topes_de_conexiones(self):
        # M5: el tope total es bastante mayor que 4 × el de una IP, para que 4 equipos no lo llenen.
        from hogar_cerebro import red
        self.assertGreater(self.servidor._max_total, 4 * self.servidor._max_ip)
        self.assertEqual(red.grupo_ip("2001:db8:1:2:aaaa::1"), red.grupo_ip("2001:db8:1:2:bbbb:cccc:dddd:9"))
        self.assertNotEqual(red.grupo_ip("2001:db8:1:2::1"), red.grupo_ip("2001:db8:1:3::1"))
        self.assertEqual(red.grupo_ip("::ffff:10.0.0.7"), "10.0.0.7")
        self.assertEqual(red.grupo_ip("10.0.0.7"), "10.0.0.7")
        self.assertEqual(red.grupo_ip("fe80::1%eth0"), red.grupo_ip("fe80::2"))

    def test_limite_de_conexiones_por_ip(self):
        abiertas = [socket.create_connection(("127.0.0.1", self.cliente.puerto)) for _ in range(self.servidor._max_ip)]
        time.sleep(0.3)
        extra = socket.create_connection(("127.0.0.1", self.cliente.puerto))
        extra.settimeout(3)
        try:
            recibido = extra.recv(10)
        except ConnectionResetError:
            recibido = b""
        self.assertEqual(recibido, b"")  # cerrada sin atender
        for s in abiertas + [extra]:
            s.close()

    def test_cuerpo_demasiado_grande(self):
        # Se rechaza por la longitud anunciada, sin leer el cuerpo (y con la firma bien hecha).
        import secrets
        for ruta, largo in (("/v1/registros", 2 * 1024 * 1024 + 1), ("/v1/borrar", 20000)):
            fecha, nonce = str(int(time.time())), secrets.token_hex(16)
            f = firma.firmar_peticion(CLAVE, "POST", ruta, fecha, nonce, b"")
            s = socket.create_connection(("127.0.0.1", self.cliente.puerto))
            s.sendall(f"POST {ruta} HTTP/1.1\r\nContent-Length: {largo}\r\nX-Hogar-Fecha: {fecha}\r\n"
                      f"X-Hogar-Nonce: {nonce}\r\nX-Hogar-Firma: {f}\r\n\r\n".encode())
            self.assertTrue(s.recv(100).startswith(b"HTTP/1.1 413 "))
            s.close()

    def test_rutas_y_metodos(self):
        self.assertEqual(self.cliente.pedir("GET", "/v1/nada")[0], 404)
        self.assertEqual(self.cliente.pedir("DELETE", "/v1/registros")[0], 405)
        self.assertEqual(self.cliente.pedir("GET", "/v1/resumen?dias=8")[0], 400)
        self.assertEqual(self.cliente.pedir("GET", "/v1/resumen?dias=30")[0], 200)
        self.assertEqual(self.cliente.pedir("GET", "/v1/sugerencias?aparato=..%2F..")[0], 400)
        self.assertEqual(self.cliente.pedir("POST", "/v1/sugerencias/00000000-0000-0000-0000-000000000000/respuesta",
                                            {"id": "00000000-0000-0000-0000-000000000000", "hora": int(time.time() * 1000),
                                             "respuesta": "si"})[0], 404)

    def test_json_raro(self):
        for cuerpo in (b"{\"registros\": [NaN]}", b"[" * 5000 + b"]" * 5000, b"\xff\xfe", b"no"):
            self.assertEqual(self.cliente.pedir("POST", "/v1/registros", cuerpo=cuerpo)[0], 400)
        self.assertEqual(self.cliente.pedir("POST", "/v1/registros",
                                            {"registros": [registro_casa("x", "on", 1)] * 501})[0], 400)
