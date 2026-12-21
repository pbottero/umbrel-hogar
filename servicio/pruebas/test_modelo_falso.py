"""El camino entero con el modelo activado, contra un llama.cpp falso (sin descargar nada)."""

import json
import os
import tempfile
import threading
import unittest
import uuid
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from hogar_cerebro import config, firma, modelo, tiempo
from hogar_cerebro.servicio import Memoria

from .ayuda import CLAVE, ZONA, ajustes
from .simulacion import Z, Casa


class LlamaFalso(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Manejador)
        self.peticiones, self.dormido = [], False
        self.responder = lambda sistema, datos: {"titulo": "x", "detalle": "y"}

    def handle_error(self, *a):
        pass


class _Manejador(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, codigo, datos):
        cuerpo = json.dumps(datos).encode()
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def do_GET(self):
        if self.path == "/props":
            return self._json(200, {"is_sleeping": self.server.dormido})
        self._json(404, {})

    def do_POST(self):
        cuerpo = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.peticiones.append((self.headers.get("Authorization"), cuerpo))
        if self.headers.get("Authorization") != f"Bearer {firma.derivar(CLAVE, 'modelo')}":
            return self._json(401, {"error": "no"})
        sistema = cuerpo["messages"][0]["content"]
        datos = json.loads(cuerpo["messages"][1]["content"].removeprefix("Datos: "))
        texto = json.dumps(self.server.responder(sistema, datos), ensure_ascii=False)
        self._json(200, {"choices": [{"message": {"content": texto}}]})


class ConModelo(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.carpeta = Path(self._tmp.name)
        self.llama = LlamaFalso()
        threading.Thread(target=self.llama.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        a = ajustes(self.carpeta, modelo=True, modelo_servidor=f"127.0.0.1:{self.llama.server_address[1]}")
        self.memoria = Memoria(a)
        m = self.memoria.modelo
        m.carpeta.mkdir()
        # Un fichero «descargado» del tamaño exacto, sin ocupar disco (disperso).
        with open(m.fichero, "wb") as f:
            f.truncate(config.MODELO_BYTES)
        (m.carpeta / "activo").write_text(m.fichero.name)

    def tearDown(self):
        self.llama.shutdown()
        self.llama.server_close()
        self.memoria.base.cerrar()
        self._tmp.cleanup()

    def costumbre(self):
        hoy = tiempo.local(tiempo.ahora_ms(), Z).date()
        c = Casa(self.memoria, hoy - timedelta(days=43), 43, 4)
        c.cosa("luz.salon", "Luz del salón", "light")
        c.cosa("tele", "Tele", "media_player")
        for dia in c.dias_():
            if dia.weekday() < 5:
                c.poner(c.a_las(dia, 7, 30, ruido_min=10), "luz.salon", "on")
                c.poner(c.a_las(dia, c.azar.randint(9, 22), c.azar.randint(0, 59)), "luz.salon", "off")
        c.guardar(tiempo.ahora_ms())

    def test_peticion_como_debe(self):
        r = self.memoria.modelo.json(modelo.SISTEMA_SUGERENCIA, {"a": 1}, modelo.ESQUEMA_TEXTO)
        self.assertEqual(r, {"titulo": "x", "detalle": "y"})
        auth, cuerpo = self.llama.peticiones[-1]
        self.assertNotIn(CLAVE, auth)  # el modelo tiene su propia clave, derivada
        self.assertEqual((cuerpo["temperature"], cuerpo["seed"], cuerpo["cache_prompt"]), (0.2, 7, True))
        self.assertEqual(cuerpo["chat_template_kwargs"], {"enable_thinking": False})
        self.assertTrue(cuerpo["response_format"]["json_schema"]["strict"])

    def test_dormido_y_sin_memoria_no_se_le_despierta(self):
        self.llama.dormido = True
        with mock.patch.object(modelo, "memoria_libre", return_value=1024**3):
            self.assertIsNone(self.memoria.modelo.json(modelo.SISTEMA_SUGERENCIA, {}, modelo.ESQUEMA_TEXTO))
        self.assertEqual(self.llama.peticiones, [])

    def test_texto_bueno_se_usa(self):
        self.costumbre()

        def responder(sistema, datos):
            self.assertIn("plantilla", datos)
            self.assertEqual(datos["accion"], "encender")
            return {"titulo": "¿Enciendo siempre la luz del salón a esa hora?",
                    "detalle": f"Lo haces entre semana: {datos['veces']} de {datos['de']} días."}
        self.llama.responder = responder
        self.memoria.gestor.noche()
        s = self.memoria.gestor.vivas()[0]
        self.assertEqual((s["redactada"], s["titulo"]), ("modelo", "¿Enciendo siempre la luz del salón a esa hora?"))
        self.assertEqual(s["acciones"], [{"sujeto": "luz.salon", "orden": "encender"}])  # la acción no la toca

    def test_verbo_cambiado_o_nombre_cambiado_queda_la_plantilla(self):
        self.costumbre()
        for respuesta in ({"titulo": "¿Apago la luz del salón a las 7:30?", "detalle": "Lo haces casi siempre."},
                          {"titulo": "¿Enciendo la luz principal?", "detalle": "Lo haces casi siempre."},
                          {"titulo": "¿Enciendo la luz del salón y la tele?", "detalle": "Lo haces casi siempre."}):
            with self.memoria.base.escribir() as c:
                c.execute("DELETE FROM sugerencias")
                c.execute("DELETE FROM textos")
            self.llama.responder = lambda s, d, r=respuesta: r
            self.memoria.gestor.noche()
            s = self.memoria.gestor.vivas()[0]
            self.assertEqual(s["redactada"], "plantilla", respuesta)
            self.assertTrue(s["titulo"].startswith("¿Enciendo la luz del salón"))

    def test_el_modelo_nunca_elige_ni_ordena(self):
        self.costumbre()
        self.llama.responder = lambda s, d: {"titulo": "x" * 10, "detalle": "y" * 10}
        self.memoria.gestor.noche()
        sistemas = [c["messages"][0]["content"] for _, c in self.llama.peticiones]
        self.assertTrue(sistemas and all(s == modelo.SISTEMA_SUGERENCIA for s in sistemas))

    def test_frases_de_voz_agrupadas(self):
        ahora = tiempo.ahora_ms()
        frases = ["abre el toldo", "recoge el toldo", "llama a casa", "abre el toldo"]
        regs = [{"id": str(uuid.uuid4()), "hora": ahora - (i + 1) * 3_600_000, "zona": ZONA, "grupo": "voz",
                 "accion": "pedir", "origen": "voz", "datos": {"texto": t, "resuelto": "no"}} for i, t in enumerate(frases)]
        self.memoria.registros({"registros": regs})

        def responder(sistema, datos):
            self.assertEqual(sistema, modelo.SISTEMA_VOZ)
            textos = [f["texto"] for f in datos["frases"]]
            return {"temas": ["Mover el toldo", "Hacer llamadas"],
                    "frases": [{"frase": t, "tema": 2 if "llama" in t else 1} for t in textos]}
        self.llama.responder = responder
        self.memoria._agrupar_voz()
        voz = self.memoria.resumen(7)["voz"]
        self.assertEqual(voz["temas"][0], {"tema": "Mover el toldo", "veces": 3,
                                           "frases": ["abre el toldo", "recoge el toldo"]})
        self.assertEqual(self.memoria.resumen(7)["redactado"], "plantilla")  # el resumen, siempre con plantilla


class Desactivado(unittest.TestCase):
    def test_apagado_no_queda_nada(self):
        with tempfile.TemporaryDirectory() as t:
            carpeta = Path(t) / "modelo"
            carpeta.mkdir()
            for f in ("activo", "clave", "modelo-0123456789ab.gguf", ".descarga"):
                (carpeta / f).write_text("x")
            m = Memoria(ajustes(Path(t), modelo=False))
            self.assertIsNone(m.modelo)
            self.assertEqual(os.listdir(carpeta), [])
            m.base.cerrar()
