"""HTTPS en la API (M1): certificado propio, fijado por la app con el flujo del contrato, y saludo TLS sin bloquear."""

import hashlib
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
import warnings
from datetime import datetime, timezone
from pathlib import Path

from hogar_cerebro import api, red, tls

from .ayuda import CLAVE
from .base_prueba import ConServicio
from .cliente_prueba import ClienteFijado, ErrorDeFijado


class Certificado(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.carpeta = Path(self._tmp.name) / "tls"

    def tearDown(self):
        self._tmp.cleanup()

    def test_se_crea_una_vez_con_permisos_y_se_reutiliza(self):
        _, huella = tls.preparar(self.carpeta)
        self.assertRegex(huella, r"^[0-9a-f]{64}$")
        self.assertEqual(oct(self.carpeta.stat().st_mode & 0o777), "0o700")
        for f in self.carpeta.iterdir():
            self.assertEqual(oct(f.stat().st_mode & 0o777), "0o600", f.name)
        self.assertEqual(tls.preparar(self.carpeta)[1], huella)
        pem = (self.carpeta / "certificado.pem").read_text()
        self.assertEqual(hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest(), huella)

    def test_p256_diez_anos_y_autofirmado(self):
        tls.preparar(self.carpeta)
        datos = ssl._ssl._test_decode_cert(str(self.carpeta / "certificado.pem"))
        fin = datetime.fromtimestamp(ssl.cert_time_to_seconds(datos["notAfter"]), timezone.utc)
        self.assertGreater((fin - datetime.now(timezone.utc)).days, 3640)
        self.assertEqual(datos["subject"], datos["issuer"])
        if not shutil.which("openssl"):
            self.skipTest("sin el programa openssl para comprobarlo por fuera")
        c = str(self.carpeta / "certificado.pem")
        texto = subprocess.run(["openssl", "x509", "-in", c, "-noout", "-text"], capture_output=True, text=True).stdout
        self.assertIn("ecdsa-with-SHA256", texto)
        self.assertRegex(texto, r"prime256v1|P-256")
        # La firma del propio certificado la comprueba OpenSSL por fuera.
        r = subprocess.run(["openssl", "verify", "-check_ss_sig", "-CAfile", c, c], capture_output=True, text=True)
        self.assertIn(": OK", r.stdout, r.stderr)

    def test_si_se_estropea_se_hace_otro(self):
        _, huella = tls.preparar(self.carpeta)
        (self.carpeta / "certificado.pem").write_text("basura")
        _, otra = tls.preparar(self.carpeta)
        self.assertNotEqual(otra, huella)


class Https(ConServicio):
    con_api = False

    def setUp(self):
        super().setUp()
        self.clave = self.memoria.clave_api.actual()
        self.api = api.Api(self.memoria, self.memoria.clave_api.actual)
        self.servidor = red.Servidor(("127.0.0.1", 0), self.api.atender, tls=self.memoria.tls)
        threading.Thread(target=self.servidor.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.puerto = self.servidor.server_address[1]

    def tearDown(self):
        self.servidor.shutdown()
        self.servidor.server_close()
        super().tearDown()

    def test_estado_dice_el_certificado_y_el_cliente_lo_fija(self):
        guardadas = []
        c = ClienteFijado("127.0.0.1", self.puerto, self.clave, guardar_huella=guardadas.append)
        codigo, datos = c.pedir("GET", "/v1/estado")
        self.assertEqual(codigo, 200)
        self.assertEqual(datos["certificado"], self.memoria.certificado)
        self.assertEqual(guardadas, [self.memoria.certificado])
        self.assertEqual(c.pedir("GET", "/v1/resumen?dias=7")[0], 200)

    def test_con_otro_certificado_fijado_vuelve_a_fijar_con_la_firma(self):
        c = ClienteFijado("127.0.0.1", self.puerto, self.clave, huella="0" * 64)
        self.assertEqual(c.pedir("GET", "/v1/estado")[0], 200)
        self.assertEqual(c.huella, self.memoria.certificado)

    def test_intermediario_sin_la_clave_no_se_fija(self):
        c = ClienteFijado("127.0.0.1", self.puerto, "f" * 64)
        with self.assertRaises(ErrorDeFijado):
            c.pedir("GET", "/v1/estado")
        self.assertIsNone(c.huella)

    def test_intermediario_que_reenvia_no_se_fija(self):
        # Un intermediario que reenvía la respuesta firmada enseña su propio certificado: no coincide.
        self.memoria.certificado = "ab" * 32
        self.memoria._cache_estado = (float("-inf"), {})
        c = ClienteFijado("127.0.0.1", self.puerto, self.clave)
        with self.assertRaises(ErrorDeFijado):
            c.pedir("GET", "/v1/estado")
        self.assertIsNone(c.huella)

    def test_sin_tls_no_contesta_en_claro(self):
        s = socket.create_connection(("127.0.0.1", self.puerto))
        s.settimeout(8)
        s.sendall(b"GET /v1/estado HTTP/1.1\r\nHost: x\r\n\r\n")
        try:
            recibido = s.recv(100)
        except OSError:
            recibido = b""
        s.close()
        self.assertFalse(recibido.startswith(b"HTTP/"))

    def test_tls_1_2_como_minimo(self):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                ctx.minimum_version = ssl.TLSVersion.TLSv1
                ctx.maximum_version = ssl.TLSVersion.TLSv1_1
        except ValueError:
            self.skipTest("este OpenSSL ya no sabe hablar TLS 1.1")
        with self.assertRaises((ssl.SSLError, OSError)):
            with socket.create_connection(("127.0.0.1", self.puerto), timeout=5) as s:
                ctx.wrap_socket(s).close()

    def test_saludo_lento_no_bloquea_a_los_demas(self):
        # Conexiones que abren y no saludan: se atienden en su propio hilo y se cortan solas.
        mudas = [socket.create_connection(("127.0.0.1", self.puerto)) for _ in range(4)]
        try:
            inicio = time.monotonic()
            c = ClienteFijado("127.0.0.1", self.puerto, self.clave)
            self.assertEqual(c.pedir("GET", "/v1/estado")[0], 200)
            self.assertLess(time.monotonic() - inicio, 2)
            for s in mudas:
                s.settimeout(red.PLAZO_SALUDO_S + 3)
                inicio = time.monotonic()
                try:
                    s.recv(10)
                except OSError:
                    pass
                self.assertLess(time.monotonic() - inicio, red.PLAZO_SALUDO_S + 2)
        finally:
            for s in mudas:
                s.close()

    def test_salud_por_https_con_el_certificado_guardado(self):
        from unittest import mock
        from hogar_cerebro import salud
        entorno = {"APP_PASSWORD": CLAVE, "HOGAR_PUERTO_API": str(self.puerto), "HOGAR_DATOS": str(self.carpeta)}
        with mock.patch.dict("os.environ", entorno):
            self.assertEqual(salud.main(), 0)
        with mock.patch.dict("os.environ", {**entorno, "APP_PASSWORD": "f" * 64}):
            self.assertEqual(salud.main(), 1)
