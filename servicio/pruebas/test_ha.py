import json
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from hogar_cerebro import casa_ha, ha
from hogar_cerebro.validacion import Invalido

from .base_prueba import ConServicio
from .ha_falso import TOKEN, HaFalso, estado, iso


class Direcciones(unittest.TestCase):
    def test_solo_red_de_casa(self):
        self.assertEqual(ha.validar_direccion("http://192.168.1.10:8123"), "http://192.168.1.10:8123")
        self.assertEqual(ha.validar_direccion("http://host.docker.internal:8123/"), "http://host.docker.internal:8123")
        self.assertEqual(ha.validar_direccion("https://10.0.0.2"), "https://10.0.0.2:443")
        self.assertEqual(ha.validar_direccion("http://100.64.10.20:8123"), "http://100.64.10.20:8123")  # VPN (CGNAT)
        for mala in ("http://8.8.8.8:8123", "http://127.0.0.1:8123", "http://169.254.169.254", "ftp://10.0.0.2",
                     "http://usuario:clave@10.0.0.2", "http://10.0.0.2/api", "http://10.0.0.2?x=1", "http://[::1]:8123",
                     "http://0.0.0.0", "javascript:alert(1)", "http://10.0.0.2:99999", "x" * 300):
            with self.assertRaises(Invalido, msg=mala):
                ha.validar_direccion(mala)

    def test_nombres_largos_sin_congelar_el_servicio(self):
        # M2: antes, 60 letras y un carácter no válido tardaban horas (ReDoS) y paraban todo el proceso.
        # Se prueba en otro proceso con plazo, para que un fallo no cuelgue las pruebas.
        import subprocess
        import sys
        codigo = ("import time\nfrom hogar_cerebro import ha\nfrom hogar_cerebro.validacion import Invalido\n"
                  "casos = ['http://' + 'a' * 60 + '_:8123', 'http://' + 'a-' * 90 + '_', 'http://' + 'a' * 10000 + '_',\n"
                  "         'http://' + ('a' * 61 + '.') * 3 + '_']\n"
                  "inicio = time.monotonic()\n"
                  "for c in casos:\n"
                  "    try:\n        ha.validar_direccion(c)\n        raise SystemExit('aceptada: ' + c[:40])\n"
                  "    except Invalido:\n        pass\n"
                  "for h in ('a' * 10000 + '_', ('a' * 63 + '.') * 160, 'a' + '-' * 9998 + '_'):\n"
                  "    assert not ha.host_valido(h)\n"
                  "print(time.monotonic() - inicio)\n")
        r = subprocess.run([sys.executable, "-c", codigo], cwd=Path(__file__).resolve().parents[1],
                           capture_output=True, text=True, timeout=10)
        self.assertEqual(r.returncode, 0, r.stderr[-300:])
        self.assertLess(float(r.stdout), 0.1)

    def test_nombres_validos_etiqueta_a_etiqueta(self):
        for bueno in ("host.docker.internal", "homeassistant", "ha-1.casa.lan", "a" * 63 + ".lan", "x1", "a"):
            self.assertTrue(ha.host_valido(bueno), bueno)
        for malo in ("-ha", "ha-", "ha..lan", "a" * 64, "ha_1", "ha.-x", "", ".", ("a" * 63 + ".") * 4 + "a"):
            self.assertFalse(ha.host_valido(malo), malo)

    def test_nombres_que_resuelven_fuera_no_conectan(self):
        with self.assertRaises(PermissionError):
            ha._conectar("localhost", 8123, 2)
        with mock.patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 80))]):
            with self.assertRaises(PermissionError):
                ha._conectar("casa.example", 80, 2)

    def test_ha_falso_escucha_solo_en_el_propio_equipo(self):
        from . import ha_falso
        self.assertEqual(ha_falso.argumentos([]).direccion, "127.0.0.1")

    def test_token(self):
        self.assertEqual(ha.validar_token(" " + TOKEN + " "), TOKEN)
        for malo in ("corto", "con espacios dentro de el token largo", "x" * 1001, "a\nb" * 10):
            with self.assertRaises(Invalido):
                ha.validar_token(malo)


class UnicaEscritura(unittest.TestCase):
    def test_solo_se_puede_llamar_a_hogar_enviar(self):
        c = ha.ClienteHA("http://10.0.0.2:8123", TOKEN)
        for metodo, ruta in (("POST", "/api/services/light/turn_on"), ("POST", "/api/services/shell_command/otro"),
                             ("POST", "/api/services/shell_command/hogar_enviar/../x"), ("DELETE", "/api/states"),
                             ("GET", "/api/states/../services"), ("GET", "/api/services"), ("PUT", ha.RUTA_AVISO),
                             ("GET", "/api/template"), ("GET", "/api/states\r\nX: y")):
            with self.assertRaises(PermissionError, msg=ruta):
                c._pedir(metodo, ruta)

    def test_en_el_codigo_solo_hay_una_puerta(self):
        fuente = (Path(ha.__file__)).read_text()
        self.assertEqual(fuente.count(".request("), 1)
        otros = [p for p in Path(ha.__file__).parent.glob("*.py") if p.name != "ha.py"]
        for p in otros:
            self.assertNotIn("/api/services", p.read_text(), p.name)

    def test_textos_del_aviso_sin_comillas_ni_plantillas(self):
        self.assertEqual(ha.texto_aviso('¿Apago "la luz"? {{ states }} `rm` $X \' ; ok', 80),
                         "¿Apago la luz? states rm X ; ok")


class Filtro(unittest.TestCase):
    def test_que_se_guarda_y_que_no(self):
        def v(e, s, a=None):
            return casa_ha.valor(estado(e, s, a))
        self.assertEqual(v("light.salon", "on"), "on")
        self.assertEqual(v("cover.persiana", "opening"), None)
        self.assertEqual(v("climate.salon", "heat"), "on")
        self.assertEqual(v("alarm_control_panel.casa", "armed_away"), "away")
        self.assertEqual(v("binary_sensor.puerta", "on", {"device_class": "door"}), "open")
        self.assertEqual(v("binary_sensor.wifi", "on", {"device_class": "connectivity"}), None)
        self.assertEqual(v("person.ana", "not_home"), "not_home")
        self.assertEqual(v("media_player.altavoz", "playing"), "on")
        for ruido in ("device_tracker.movil", "zone.home", "sun.sun", "image.x", "calendar.x", "update.x",
                      "button.x", "switch.adguard_proteccion", "light.router_led"):
            self.assertIsNone(v(ruido, "on"), ruido)
        self.assertIsNone(v("light.salon", "unavailable"))

    def test_medidas_y_unidades(self):
        self.assertEqual(casa_ha.medidas(estado("sensor.t", "70", {"device_class": "temperature",
                                                                   "unit_of_measurement": "°F"})), [("temperature", 21.111)])
        self.assertEqual(casa_ha.medidas(estado("sensor.p", "1.5", {"device_class": "power", "unit_of_measurement": "kW"})),
                         [("power", 1500.0)])
        self.assertEqual(casa_ha.medidas(estado("sensor.r", "12", {"device_class": "data_rate"})), [])
        self.assertEqual(casa_ha.medidas(estado("sensor.t", "nan", {"device_class": "temperature"})), [])
        self.assertEqual(casa_ha.medidas(estado("climate.s", "heat", {"current_temperature": 20, "temperature": 21})),
                         [("temperature", 20.0), ("target", 21.0)])
        # Nada de coordenadas.
        self.assertEqual(casa_ha.medidas(estado("person.ana", "home", {"latitude": 10, "longitude": 20})), [])

    def test_solo_si_cambian_de_verdad_o_pasa_una_hora(self):
        f = casa_ha.Filtro()
        self.assertTrue(f.pasa("sensor.t", "temperature", 0, 21.0))
        self.assertFalse(f.pasa("sensor.t", "temperature", 60_000, 21.1))
        self.assertTrue(f.pasa("sensor.t", "temperature", 120_000, 21.3))
        self.assertTrue(f.pasa("sensor.t", "temperature", 120_000 + 3_600_000, 21.3))
        self.assertTrue(f.pasa("sensor.p", "power", 0, 1000))
        self.assertFalse(f.pasa("sensor.p", "power", 1, 1040))


@mock.patch.object(ha, "ip_permitida", lambda t: t.startswith("127.") or t.startswith("10."))
class ConHomeAssistantFalso(ConServicio):
    con_api = False

    def setUp(self):
        super().setUp()
        self.ha = HaFalso().arrancar()
        self.direccion = f"http://127.0.0.1:{self.ha.server_address[1]}"

    def tearDown(self):
        self.ha.cortar()
        self.memoria.conector.parar.set()
        self.memoria.config_ha.cambio.set()
        self.ha.shutdown()
        self.ha.server_close()
        super().tearDown()

    def conectar(self, token=TOKEN):
        self.memoria.config_ha.guardar(self.direccion, token)
        self.memoria.conector.start()
        for _ in range(100):
            if self.memoria.conector.estado in ("conectado", "sin permiso"):
                break
            time.sleep(0.05)

    def esperar(self, condicion, plazo=5):
        fin = time.time() + plazo
        while time.time() < fin:
            if condicion():
                return True
            time.sleep(0.05)
        return False

    def filas(self, sql):
        with self.memoria.base.leer() as c:
            return c.execute(sql).fetchall()

    def test_token_guardado_con_permisos_600(self):
        self.memoria.config_ha.guardar(self.direccion, TOKEN)
        ruta = self.carpeta / "home-assistant.json"
        self.assertEqual(oct(ruta.stat().st_mode & 0o777), "0o600")
        # Con otra dirección hay que volver a dar el token: el guardado no viaja a otro sitio.
        with self.assertRaises(Invalido):
            self.memoria.config_ha.guardar("http://10.0.0.9:8123", "")
        self.memoria.config_ha.guardar(self.direccion, "")
        self.assertEqual(self.memoria.config_ha.leer(), (self.direccion, TOKEN))

    def test_flujo_en_directo_filtra_y_sabe_quien(self):
        self.conectar()
        self.assertEqual(self.memoria.conector.estado, "conectado")
        self.assertIn(("GET", "/api/stream?restrict=state_changed,call_service,automation_triggered,script_started"),
                      self.ha.vistos)
        auto = {"id": "01JFAUTO000000000000000000", "parent_id": "01JFPADRE00000000000000000", "user_id": None}
        self.ha.emitir("automation_triggered", {"name": "Luz al anochecer", "entity_id": "automation.luz"}, auto)
        self.ha.emitir("state_changed", {"entity_id": "light.salon", "old_state": estado("light.salon", "off"),
                                         "new_state": estado("light.salon", "on", {"brightness": 255})}, auto)
        persona = {"id": "01JFPERSONA000000000000000", "parent_id": None, "user_id": "abc"}
        self.ha.emitir("state_changed", {"entity_id": "switch.deshumidificador",
                                         "new_state": estado("switch.deshumidificador", "on")}, persona)
        for ruido in ("device_tracker.movil_ana", "sun.sun", "sensor.router_rx"):
            self.ha.emitir("state_changed", {"entity_id": ruido, "new_state": estado(ruido, "algo")})
        self.ha.emitir("state_changed", {"entity_id": "sensor.temperatura_salon",
                                         "new_state": estado("sensor.temperatura_salon", "22.5",
                                                             {"device_class": "temperature", "unit_of_measurement": "°C"})})
        self.assertTrue(self.esperar(lambda: len(self.filas("SELECT 1 FROM medidas")) >= 2))
        filas = self.filas("""SELECT s.entidad, r.valor, r.origen, r.datos FROM registros r JOIN sujetos s ON s.id = r.sujeto
                              ORDER BY r.n""")
        self.assertEqual(filas[0][:3], ("light.salon", "on", "automatizacion"))
        self.assertEqual(json.loads(filas[0][3]), {"automatizacion": "Luz al anochecer"})
        self.assertEqual(filas[1][:3], ("switch.deshumidificador", "on", "mano"))
        self.assertEqual(len(filas), 2)
        entidades = {e for e, in self.filas("SELECT entidad FROM sujetos")}
        self.assertFalse(entidades & {"device_tracker.movil_ana", "sun.sun", "sensor.router_rx"})
        self.assertEqual(str(self.memoria.zona()), "Europe/Madrid")

    def test_hueco_desde_el_historial_al_volver(self):
        antes = datetime.now(timezone.utc) - timedelta(hours=3)
        self.memoria.base.poner_ajuste("ha_ultimo", int((antes - timedelta(hours=1)).timestamp() * 1000))
        self.ha.historial = {"light.salon": [(iso(antes), "on"), (iso(antes + timedelta(minutes=30)), "off")],
                             "sensor.temperatura_salon": [(iso(antes), "20.0"), (iso(antes + timedelta(minutes=1)), "20.05")]}
        self.conectar()
        self.assertTrue(self.esperar(lambda: len(self.filas("SELECT 1 FROM registros")) == 2))
        self.assertEqual([v for v, in self.filas("SELECT valor FROM registros ORDER BY hora")], ["on", "off"])
        rutas = [r for _, r in self.ha.vistos if r.startswith("/api/history/period/")]
        self.assertTrue(rutas and all("minimal_response" in r and "no_attributes" in r for r in rutas))
        self.assertTrue(all("device_tracker" not in r and "sun.sun" not in r for r in rutas))
        # Lo mismo en directo después no se duplica (mismo id determinista).
        self.ha.emitir("state_changed", {"entity_id": "light.salon", "new_state": estado("light.salon", "on", cuando=antes)})
        time.sleep(0.5)
        self.assertEqual(len(self.filas("SELECT 1 FROM registros")), 2)

    def test_sin_permiso(self):
        self.conectar(token="otro-token-0123456789abcdef")
        self.assertEqual(self.memoria.conector.estado, "sin permiso")

    def test_estados_grandes_se_leen_uno_a_uno(self):
        # B4: un Home Assistant muy grande (unos 40 MB de /api/states) no se carga entero en memoria.
        import tracemalloc
        relleno = "x" * 10_000
        grandes = [estado(f"sensor.s{i}", "21.5", {"device_class": "temperature", "unit_of_measurement": "°C",
                                                  "friendly_name": f"Sensor {i}", "entity_picture": relleno})
                   for i in range(4000)]
        self.ha.cuerpo_estados = json.dumps(grandes).encode()
        del grandes
        self.assertGreater(len(self.ha.cuerpo_estados), 32 * 1024 * 1024)
        cliente = ha.ClienteHA(self.direccion, TOKEN)
        tracemalloc.start()
        try:
            estados = cliente.estados()
            _, pico = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertEqual(len(estados), 4000)
        self.assertEqual(estados[7]["attributes"], {"device_class": "temperature", "unit_of_measurement": "°C",
                                                    "friendly_name": "Sensor 7"})
        self.assertLess(pico, 16 * 1024 * 1024)

    def test_estados_con_un_elemento_enorme_o_sin_fin(self):
        cliente = ha.ClienteHA(self.direccion, TOKEN)
        self.ha.cuerpo_estados = json.dumps([estado("sensor.a", "1", {"x": "y" * (2 * 1024 * 1024)})]).encode()
        with self.assertRaises(ConnectionError):
            cliente.estados()
        self.ha.cuerpo_estados = b"[" + b"{\"entity_id\": \"sensor.a\"}," * 10
        with self.assertRaises((ConnectionError, ValueError)):
            cliente.estados()
        with mock.patch.object(ha, "MAX_ESTADOS", 1000):
            self.ha.cuerpo_estados = json.dumps([estado(f"sensor.s{i}", "1") for i in range(100)]).encode()
            with self.assertRaises(ConnectionError):
                cliente.estados()

    def test_redirecciones_no_se_siguen(self):
        self.ha.redirigir = True
        cliente = ha.ClienteHA(self.direccion, TOKEN)
        with self.assertRaises(ConnectionError):
            cliente.estados()
        self.assertEqual(len(self.ha.vistos), 1)

    def test_aviso(self):
        self.conectar()
        ok = self.memoria.conector.avisar({"clave": "sugerencia:1", "titulo": "¿Apago \"todo\"?", "cuerpo": "{{ x }}",
                                           "urgente": False})
        self.assertTrue(ok)
        self.assertEqual(self.ha.avisos, [{"categoria": "ideas", "clave": "sugerencia:1", "titulo": "¿Apago todo?",
                                           "cuerpo": "x", "urgente": 0}])

    def test_aviso_que_no_llega(self):
        """Home Assistant contesta bien aunque el programa falle: hay que mirar lo que dice."""
        self.conectar()
        a = {"clave": "alarma:triggered", "titulo": "T", "cuerpo": "C", "categoria": "alarma", "urgente": True}
        for programa, dicho in [({"stdout": "enviados: iPhone-1 iPad-2", "stderr": "", "returncode": 0}, "entregado"),
                                ({"stdout": "enviados: iPhone-1", "stderr": "iPad-2: 500", "returncode": 0}, "sin_confirmar"),
                                ({"stdout": "enviados:", "stderr": "iPhone-1: timed out", "returncode": 0}, ""),
                                ({"stdout": "", "stderr": "falta apns.json", "returncode": 1}, ""),
                                ({"stdout": "", "stderr": "", "returncode": 0}, "sin_confirmar"), (None, "sin_confirmar")]:
            self.ha.programa = programa
            self.assertEqual(self.memoria.avisar(a), dicho, programa)
        self.assertEqual({(x["categoria"], x["urgente"]) for x in self.ha.avisos}, {("alarma", 1)})
        with mock.patch.object(ha.ClienteHA, "_pedir", side_effect=ConnectionError):
            self.assertEqual(self.memoria.avisar(a), "")

    def test_escucha_antes_de_preguntar(self):
        """Lo que pase entre una cosa y la otra tiene que llegar por el flujo: podría ser la alarma."""
        self.conectar()
        rutas = [str(v) for v in self.ha.vistos]
        primera = lambda que: next(i for i, r in enumerate(rutas) if que in r)
        self.assertLess(primera("/api/stream"), primera("/api/states"))

    def test_con_la_alarma_a_su_cargo_vuelve_enseguida(self):
        c = self.memoria.conector
        for plano, tope in ((None, 300), ({"alarma": "input_boolean.alarma"}, 10)):
            esperas = []

            def esperar(s):
                esperas.append(s)
                if len(esperas) == 9:
                    c.parar.set()
                return False
            c.parar.clear()
            with (mock.patch.object(c, "cliente", return_value=object()), mock.patch.object(c, "_sesion", side_effect=ConnectionError),
                  mock.patch.object(self.memoria.guardia, "plano", plano), mock.patch.object(c.config, "cambio") as cambio):
                cambio.wait = esperar
                c.run()
            self.assertEqual(max(esperas), tope)

    def test_aviso_de_la_red_llega_con_su_categoria(self):
        self.conectar()
        for categoria in ("red", "alarma", "seguridad", "inventada"):
            self.assertTrue(self.memoria.conector.avisar({"categoria": categoria, "clave": "x", "titulo": "x", "cuerpo": "x"}))
        self.assertEqual([a["categoria"] for a in self.ha.avisos], ["red", "alarma", "seguridad", "ideas"])

    def test_sensor_callado(self):
        self.conectar()
        self.ha.emitir("state_changed", {"entity_id": "sensor.temperatura_salon",
                                         "new_state": estado("sensor.temperatura_salon", "unavailable",
                                                             {"device_class": "temperature"})})
        self.assertTrue(self.esperar(lambda: self.filas("SELECT callado_desde FROM sujetos WHERE callado_desde IS NOT NULL")))
        self.ha.emitir("state_changed", {"entity_id": "sensor.temperatura_salon",
                                         "new_state": estado("sensor.temperatura_salon", "21",
                                                             {"device_class": "temperature"})})
        self.assertTrue(self.esperar(lambda: not self.filas("SELECT 1 FROM sujetos WHERE callado_desde IS NOT NULL")))

    def test_un_mando_que_no_sabe_su_estado_no_esta_callado(self):
        # Los aires por infrarrojos de SwitchBot están siempre en «unknown»: mandan y no saben qué pasó.
        self.conectar()
        marcados = "SELECT 1 FROM sujetos WHERE callado_desde IS NOT NULL"
        self.ha.emitir("state_changed", {"entity_id": "switch.mando_aire",
                                         "new_state": estado("switch.mando_aire", "unavailable")})
        self.assertTrue(self.esperar(lambda: self.filas(marcados)))
        self.ha.emitir("state_changed", {"entity_id": "switch.mando_aire",
                                         "new_state": estado("switch.mando_aire", "unknown")})
        self.assertTrue(self.esperar(lambda: not self.filas(marcados)))
        # Una marca de una versión anterior se quita al volver a leer los estados.
        with self.memoria.base.escribir() as c:
            c.execute("UPDATE sujetos SET callado_desde = 1 WHERE entidad = 'switch.mando_aire'")
        self.assertTrue(self.filas(marcados))
        self.memoria.conector._estado_inicial([estado("switch.mando_aire", "unknown")])
        self.assertFalse(self.filas(marcados))
        # Un sensor sin lectura sí lo está.
        self.ha.emitir("state_changed", {"entity_id": "sensor.temperatura_salon",
                                         "new_state": estado("sensor.temperatura_salon", "unknown", {"device_class": "temperature"})})
        self.assertTrue(self.esperar(lambda: self.filas(marcados)))
