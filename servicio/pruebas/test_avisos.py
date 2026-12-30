"""Avisos a los móviles: reparto, firma, envío (a un Apple falso) y quién puede pedirlos. Todo inventado; nada sale de aquí."""

import base64
import http.server
import json
import shutil
import ssl
import subprocess
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from hogar_cerebro import avisos, tls
from hogar_cerebro.ha import texto_aviso
from hogar_cerebro.validacion import Invalido

from .ayuda import Cliente
from .base_prueba import ConServicio

FICHA = {"key_id": "ABCDE12345", "team_id": "FGHIJ67890", "topic": "com.ejemplo.app"}
TODO = "personas,alarma,puertas,encendido,ideas"


def poner_clave(carpeta: Path) -> None:
    subprocess.run([shutil.which("openssl"), "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256",
                    "-out", str(carpeta / avisos.CLAVE)], check=True, capture_output=True)
    (carpeta / avisos.AJUSTES).write_text(json.dumps(FICHA))


def ficha(n: int, quiere: str = TODO, entorno: str = "production") -> dict:
    return {"dispositivo": f"iPhone-{n:06x}", "token": f"{n:064x}", "entorno": entorno, "avisos": quiere}


def humo(**cambios) -> dict:
    return {"categoria": "humo", "clave": "humo:Monóxido en la cocina", "titulo": "Monóxido en la cocina",
            "cuerpo": 'Con "comillas", \\ y\nsalto. @x', "urgente": 1, **cambios}


class AppleFalso(http.server.BaseHTTPRequestHandler):
    """Contesta lo que diga `respuestas[token]` (una lista que se gasta) y apunta lo que recibe."""
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        cuerpo = self.rfile.read(int(self.headers["content-length"]))
        token = self.path.rsplit("/", 1)[1]
        self.server.vistos.append((token, dict(self.headers), json.loads(cuerpo)))
        cola = self.server.respuestas.get(token) or [(200, "")]
        codigo, motivo = cola.pop(0) if len(cola) > 1 else cola[0]
        dice = json.dumps({"reason": motivo}).encode() if motivo else b""
        self.send_response(codigo)
        self.send_header("content-length", str(len(dice)))
        self.end_headers()
        self.wfile.write(dice)

    def log_message(self, *a):
        pass


class ConApple(ConServicio):
    def setUp(self):
        super().setUp()
        ctx, _ = tls.preparar(self.carpeta / "apple")
        self.apple = http.server.ThreadingHTTPServer(("127.0.0.1", 0), AppleFalso)
        self.apple.vistos, self.apple.respuestas = [], {}
        self.apple.socket = ctx.wrap_socket(self.apple.socket, server_side=True)
        threading.Thread(target=self.apple.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        url = f"https://127.0.0.1:{self.apple.server_address[1]}"
        a = self.memoria.avisos
        a.apple = avisos.Apple(a.carpeta, {"production": url, "sandbox": url}, extra=("insecure",))
        poner_clave(a.carpeta)

    def tearDown(self):
        self.apple.shutdown()
        self.apple.server_close()
        super().tearDown()

    def apuntar(self, *fichas):
        for f in fichas:
            codigo, _, valida = self.cliente.pedir("POST", "/v1/avisos/aparato", f)
            self.assertEqual((codigo, valida), (200, True))

    def enviar(self, datos, cliente=None):
        return (cliente or self.cliente).pedir("POST", "/v1/avisos/enviar", datos)[:2]


class Envio(ConApple):
    def test_el_humo_llega_a_todos_con_su_firma(self):
        self.apuntar(ficha(1, ""), ficha(2, "ideas,silencio=00:00-23:59"), ficha(3, entorno="sandbox"))
        codigo, r = self.enviar(humo())
        self.assertEqual((codigo, r["fallidos"], sorted(r["enviados"])), (200, [], ["iPhone-000001", "iPhone-000002", "iPhone-000003"]))
        token, cabeceras, cuerpo = self.apple.vistos[0]
        self.assertEqual(cuerpo["aps"], {"alert": {"title": "Monóxido en la cocina", "body": 'Con "comillas", \\ ysalto. @x'},
                                         "thread-id": "humo", "interruption-level": "time-sensitive", "sound": "default",
                                         "category": "humo"})
        self.assertEqual(cabeceras["apns-collapse-id"], "humo:Monoxido en la cocina")
        self.assertEqual((cabeceras["apns-topic"], cabeceras["apns-priority"]), (FICHA["topic"], "10"))
        self.comprobar_pase(cabeceras["authorization"].removeprefix("bearer "))

    def test_callado_llega_sin_sonar_y_lo_urgente_suena_siempre(self):
        self.apuntar(ficha(1))
        for cambios, suena in (({"urgente": 0, "callado": True}, False), ({"urgente": 0, "titulo": "b"}, True),
                               ({"callado": True, "titulo": "c"}, True)):
            self.assertEqual(self.enviar(humo(**cambios))[0], 200)
            self.assertEqual("sound" in self.apple.vistos[-1][2]["aps"], suena, cambios)

    def test_los_botones_van_con_la_clave(self):
        for clave, botones in (("plantas:hoy", "plantas"), ("atenta:pregunta:a1", "atenta"), ("atenta:hecho:a1", "atenta-hecho"),
                               ("atenta:visto:a1", None), ("puerta:x", None), ("alarma:triggered", "alarma"),
                               ("alarma:foto:camera.x", "alarma"), ("alarma:off", None)):
            aps = json.loads(avisos.carga(avisos.aviso(humo(clave=clave)), False))["aps"]
            self.assertEqual(aps.get("category"), botones, clave)

    def test_la_alarma_suena_segun_el_aparato(self):
        def aps(partes, **cambios):
            pedido = humo(categoria="alarma", **{"clave": "alarma:triggered", **cambios})
            return json.loads(avisos.carga(avisos.aviso(pedido), False, partes))["aps"]
        fuerte = {"critical": 1, "name": "alarma.caf", "volume": 1.0}
        for partes, sonido, nivel in (([], "default", "time-sensitive"), (["sirena"], "alarma.caf", "time-sensitive"),
                                      (["sirena", "critico"], fuerte, "critical")):
            r = aps(partes)
            self.assertEqual((r["sound"], r["interruption-level"]), (sonido, nivel), partes)
        for r in (aps(["sirena", "critico"], urgente=0), aps(["sirena", "critico"], clave="alarma:off")):
            self.assertEqual(r["sound"], "default")
            self.assertNotEqual(r["interruption-level"], "critical")
        r = json.loads(avisos.carga(avisos.aviso(humo()), False, ["sirena", "critico"]))["aps"]
        self.assertEqual(r["sound"], {**fuerte, "name": "default"})

    def test_al_repartir_cuenta_lo_que_dijo_cada_uno(self):
        self.apuntar(ficha(1), ficha(2, TODO + ",sirena"))
        self.enviar(humo(categoria="alarma", clave="alarma:triggered"))
        self.assertEqual({t[-1]: c["aps"]["sound"] for t, _, c in self.apple.vistos}, {"1": "default", "2": "alarma.caf"})

    def comprobar_pase(self, pase: str):
        def des(t):
            return base64.urlsafe_b64decode(t + "=" * (-len(t) % 4))
        cabeza, cuerpo, firma = pase.split(".")
        self.assertEqual(json.loads(des(cabeza)), {"alg": "ES256", "kid": FICHA["key_id"]})
        self.assertEqual(json.loads(des(cuerpo))["iss"], FICHA["team_id"])
        plana = des(firma)
        self.assertEqual(len(plana), 64)

        def numero(b):
            b = b.lstrip(b"\0") or b"\0"
            b = b"\0" + b if b[0] & 0x80 else b
            return bytes([2, len(b)]) + b
        der = numero(plana[:32]) + numero(plana[32:])
        carpeta = self.memoria.avisos.carpeta
        (self.carpeta / "firma").write_bytes(bytes([0x30, len(der)]) + der)
        publica = subprocess.run(["openssl", "pkey", "-in", str(carpeta / avisos.CLAVE), "-pubout"], capture_output=True, check=True)
        (self.carpeta / "publica").write_bytes(publica.stdout)
        r = subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(self.carpeta / "publica"), "-signature",
                            str(self.carpeta / "firma")], input=f"{cabeza}.{cuerpo}".encode(), capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_si_falla_uno_los_demas_salen(self):
        self.apuntar(ficha(1), ficha(2), ficha(3))
        self.apple.respuestas = {f"{1:064x}": [(500, "InternalServerError")], f"{2:064x}": [(410, "Unregistered")]}
        codigo, r = self.enviar(humo())
        self.assertEqual((codigo, r), (200, {"enviados": ["iPhone-000003"], "fallidos": ["iPhone-000001"],
                                             "apuntados": ["iPhone-000001", "iPhone-000003"]}))
        self.assertEqual(self.memoria.avisos.nombres(), ["iPhone-000001", "iPhone-000003"])     # el que ya no existe se quita
        self.assertNotIn(f"{2:064x}", (self.memoria.avisos.carpeta / avisos.APARATOS).read_text())

    def test_un_tropiezo_se_repite_y_un_pase_caducado_se_renueva(self):
        self.apuntar(ficha(1), ficha(2))
        self.apple.respuestas = {f"{1:064x}": [(503, "ServiceUnavailable"), (200, "")],
                                 f"{2:064x}": [(403, "ExpiredProviderToken"), (200, "")]}
        self.assertEqual(self.enviar(humo())[1]["fallidos"], [])

    def test_sin_red_no_dice_que_ha_llegado(self):
        self.apuntar(ficha(1))
        self.memoria.avisos.apple.servidores = {"production": "https://127.0.0.1:9"}
        self.assertEqual(self.enviar(humo()), (200, {"enviados": [], "fallidos": ["iPhone-000001"], "apuntados": ["iPhone-000001"]}))

    def test_pedido_por_dos_sitios_a_la_vez_suena_una_vez(self):
        self.apuntar(ficha(1), ficha(2))
        salidas = []
        hilos = [threading.Thread(target=lambda: salidas.append(self.enviar(humo()))) for _ in range(4)]
        [h.start() for h in hilos], [h.join() for h in hilos]
        self.assertEqual([sorted(r["enviados"]) for _, r in salidas], [["iPhone-000001", "iPhone-000002"]] * 4)
        self.assertEqual(len(self.apple.vistos), 2)
        self.enviar(humo(cuerpo="Detectado otra vez"))
        self.assertEqual(len(self.apple.vistos), 4)
        self.assertEqual(self.memoria.avisos._turnos, {})

    def test_al_repetir_solo_se_intenta_con_el_que_fallo(self):
        self.apuntar(ficha(1), ficha(2))
        self.apple.respuestas = {f"{1:064x}": [(400, "BadPath"), (200, "")]}
        self.assertEqual(self.enviar(humo())[1]["fallidos"], ["iPhone-000001"])
        r = self.enviar(humo())[1]
        self.assertEqual((sorted(r["enviados"]), r["fallidos"]), (["iPhone-000001", "iPhone-000002"], []))
        self.assertEqual(sorted(v[0][-1] for v in self.apple.vistos), ["1", "1", "2"])

    def test_si_no_ha_llegado_se_puede_repetir(self):
        self.apuntar(ficha(1))
        self.apple.respuestas = {f"{1:064x}": [(400, "BadPath"), (200, "")]}
        self.assertEqual(self.enviar(humo())[1]["enviados"], [])
        self.assertEqual(self.enviar(humo())[1]["enviados"], ["iPhone-000001"])

    def test_no_espera_a_la_base(self):
        """Con la base ocupada por las estadísticas, el humo sale igual."""
        self.apuntar(ficha(1))
        with self.memoria.base.escribir():
            inicio = time.monotonic()
            self.assertEqual(self.enviar(humo())[1]["enviados"], ["iPhone-000001"])
            self.assertLess(time.monotonic() - inicio, 3)

    def test_no_sale_ningun_identificador(self):
        self.apuntar(ficha(0xabcdef))
        self.enviar(humo())
        _, lista, _ = self.cliente.pedir("GET", "/v1/avisos")
        self.assertEqual(lista, {"estado": "preparados", "aparatos": 1, "nombres": ["iPhone-abcdef"]})
        self.assertNotIn(f"{0xabcdef:064x}", json.dumps([lista, self.memoria.estado()]))


class QuienPuede(ConApple):
    def ha(self):
        d = json.loads((self.memoria.avisos.carpeta / avisos.PARA_HA).read_text())
        return Cliente(self.cliente.puerto, d["clave"])

    def test_la_clave_de_home_assistant_solo_pide_avisos(self):
        self.apuntar(ficha(1))
        self.assertEqual(self.enviar(humo(), self.ha())[0], 200)
        for metodo, ruta, datos in (("GET", "/v1/avisos", None), ("GET", "/v1/estado", None), ("POST", "/v1/avisos/aparato", ficha(2)),
                                    ("GET", "/v1/sugerencias", None)):
            self.assertEqual(self.ha().pedir(metodo, ruta, datos)[0], 401, ruta)

    def test_sin_firma_repetido_o_de_antes_de_arrancar(self):
        self.apuntar(ficha(1))
        self.assertEqual(self.enviar(humo(), Cliente(self.cliente.puerto, "f" * 64))[0], 401)
        self.assertEqual(self.cliente.pedir("POST", "/v1/avisos/enviar", humo(), nonce="a" * 32)[0], 200)
        self.assertEqual(self.cliente.pedir("POST", "/v1/avisos/enviar", humo(), nonce="a" * 32)[0], 401)
        self.assertEqual(self.cliente.pedir("POST", "/v1/avisos/enviar", humo(), fecha=int(time.time()) - 200)[0], 401)
        self.assertEqual(len(self.apple.vistos), 1)

    def test_sin_clave_o_sin_aparatos_hay_que_ir_por_otro_lado(self):
        self.assertEqual(self.enviar(humo())[0], 503)
        self.apuntar(ficha(1))
        (self.memoria.avisos.carpeta / avisos.CLAVE).write_text("esto no es una clave")
        self.assertEqual(self.enviar(humo())[0], 503)
        (self.memoria.avisos.carpeta / avisos.CLAVE).unlink()
        self.assertEqual(self.enviar(humo())[0], 503)
        self.assertEqual(self.memoria.estado()["avisos"], {"estado": "falta la clave", "aparatos": 1})

    def test_lo_que_no_vale(self):
        for mal in ({"token": "x"}, {"token": "../../x" * 8}, {"dispositivo": "a b"}, {"entorno": "otro"}, {"avisos": 3}):
            self.assertEqual(self.cliente.pedir("POST", "/v1/avisos/aparato", {**ficha(1), **mal})[0], 400, mal)
        self.apuntar(ficha(1))
        for mal in ({"titulo": ""}, {"titulo": None}, {"clave": 3}, {"categoria": "A b"}, {"hora": "25:00"}, {"urgente": "sí"}):
            self.assertEqual(self.enviar(humo(**mal))[0], 400, mal)

    def test_permisos_y_se_recuerdan_los_aparatos(self):
        self.apuntar(ficha(1), {**ficha(2), "token": f"{1:064x}"})      # el mismo móvil con otro nombre no recibe dos
        a = self.memoria.avisos
        self.assertEqual(a.carpeta.stat().st_mode & 0o777, 0o700)
        for f in (avisos.APARATOS, avisos.PARA_HA):
            self.assertEqual((a.carpeta / f).stat().st_mode & 0o777, 0o600)
        otro = avisos.Avisos(self.carpeta, a.zona, self.memoria.certificado, 0)
        self.assertEqual((otro.nombres(), otro.clave_ha), (["iPhone-000002"], a.clave_ha))


class ElPropioCerebro(ConApple):
    AVISO = {"categoria": "seguridad", "clave": "sugerencia:1", "titulo": "Agua", "cuerpo": "x", "urgente": True}

    def probar(self, por_ha: str, respuestas: dict | None = None, **cambios) -> tuple[str, int]:
        """Qué dice `avisar` y cuántas veces ha tenido que ir por Home Assistant."""
        self.apple.respuestas = {f"{n:064x}": [r] for n, r in (respuestas or {}).items()}
        self.memoria.avisos._recientes = {}
        with mock.patch.object(self.memoria.conector, "avisar", return_value=por_ha) as ha:
            return self.memoria.avisar({**self.AVISO, **cambios}), ha.call_count

    def test_siempre_va_tambien_por_home_assistant(self):
        """Puede conocer a un aparato que aquí no se ha apuntado: que lleguen todos los de aquí no basta."""
        self.apuntar(ficha(1, ""), ficha(2, ""))
        mal = (500, "InternalServerError")
        for fallan in ({}, {1: mal}):
            for por_ha, dicho in (("entregado", "entregado"), ("sin_confirmar", "sin_confirmar"), ("", "sin_confirmar")):
                self.assertEqual(self.probar(por_ha, fallan), (dicho, 1))
        for por_ha in ("entregado", "sin_confirmar", ""):               # aquí no ha llegado a nadie: vale lo que diga el otro
            self.assertEqual(self.probar(por_ha, {1: mal, 2: mal}), (por_ha, 1))

    def test_al_volver_por_home_assistant_no_se_repite(self):
        """Home Assistant quita comillas y recorta antes de pedirlo aquí: tiene que reconocerse como el mismo."""
        self.apuntar(ficha(1, ""), ficha(2, ""))
        vueltas = []

        def home_assistant(datos):
            limpio = {"categoria": datos["categoria"], "urgente": True, **{
                k: texto_aviso(datos[k], n) for k, n in (("clave", 80), ("titulo", 80), ("cuerpo", 400))}}
            vueltas.append(self.memoria.avisos.enviar(avisos.aviso(limpio)))
            return "entregado"
        mal = (500, "InternalServerError")
        self.apple.respuestas = {f"{1:064x}": [mal, mal, (200, "")]}      # cada envío se intenta dos veces
        with mock.patch.object(self.memoria.conector, "avisar", side_effect=home_assistant):
            self.assertEqual(self.memoria.avisar({**self.AVISO, "titulo": "«Agua» en el 'baño'", "cuerpo": "x\n" * 300}), "entregado")
        self.assertEqual(sorted(v[0] for v in self.apple.vistos), [f"{1:064x}"] * 3 + [f"{2:064x}"])   # solo se repite el que falló
        self.assertEqual((sorted(vueltas[0]["enviados"]), vueltas[0]["fallidos"]), (["iPhone-000001", "iPhone-000002"], []))

    def test_sin_nadie_a_quien_mandar_no_cuenta_como_entregado(self):
        self.assertEqual(self.probar(""), ("", 1))                      # ningún aparato apuntado
        self.apuntar(ficha(1, ""))
        self.assertEqual(self.probar("", categoria="ideas", urgente=False), ("", 1))     # apuntado, pero no le toca
        self.assertEqual(self.apple.vistos, [])

    def test_un_aparato_dado_de_baja_no_es_un_fallo(self):
        self.apuntar(ficha(1), ficha(2))
        self.assertEqual(self.probar("entregado", {1: (410, "Unregistered")}), ("entregado", 1))
        self.assertEqual(self.memoria.avisos.nombres(), ["iPhone-000002"])
        self.assertEqual(self.probar("", {2: (400, "BadDeviceToken")}), ("", 1))         # era el último: no ha llegado a nadie
        self.assertEqual(self.memoria.avisos.nombres(), [])


class Reparto(unittest.TestCase):
    def test_a_quien_le_toca(self):
        for categoria, urgente, quiere, toca in (
                ("humo", False, "", True), ("agua", True, "", True), ("seguridad", True, "", True), ("nueva", False, "", True),
                ("alarma", True, "", True), ("alarma", False, "", False), ("ideas", True, "", False), ("ideas", False, "ideas", True),
                ("personas", False, "puertas", False)):
            self.assertEqual(avisos.le_toca(categoria, urgente, quiere.split(",")), toca, (categoria, urgente, quiere))

    def test_silencio_de_noche(self):
        for hora, callado in (("23:00", True), ("07:59", True), ("08:00", False), ("22:59", False)):
            self.assertEqual(avisos.en_silencio("ideas,silencio=23:00-08:00", hora), callado, hora)
        self.assertFalse(avisos.en_silencio("ideas", "03:00"))

    def test_callado_solo_si_se_pide(self):
        self.assertFalse(avisos.aviso(humo())["callado"])
        self.assertTrue(avisos.aviso(humo(callado=True))["callado"])
        with self.assertRaises(avisos.Invalido):
            avisos.aviso(humo(callado="sí"))

    def test_firma_rara(self):
        with self.assertRaises(ValueError):
            avisos.der_a_plana(b"\x30\x02\x02\x00")
        with self.assertRaises(Invalido):
            avisos.aviso([])
