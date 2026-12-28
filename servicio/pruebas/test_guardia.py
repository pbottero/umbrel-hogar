"""La guardia: por dónde va quien ha entrado. Casa inventada: un pasillo con cuartos a los lados, sin sensores dentro."""

import copy
import time
from unittest import mock

from hogar_cerebro import guardia, tiempo
from hogar_cerebro.validacion import Invalido

from .base_prueba import ConServicio

T0 = 1_800_000_000_000


def caja(x1, y1, x2, y2):
    return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]


# Pasillo de 10 × 1 m. Arriba: Sala, Despacho y Alcoba (con su Aseo detrás). Abajo: Cocina, con puerta a la calle.
PLANO = {
    "habitaciones": [{"nombre": n, "esquinas": e} for n, e in {
        "Pasillo": caja(0, 4, 10, 5), "Sala": caja(0, 0, 3, 4), "Despacho": caja(3, 0, 6, 4), "Alcoba": caja(6, 0, 10, 4),
        "Aseo": caja(10, 0, 12, 4), "Cocina": caja(5, 5, 10, 8)}.items()],
    "puertas": [
        {"habitaciones": ["Pasillo"], "x": 0, "y": 4.5, "nombre": "Puerta de casa", "sensor": "binary_sensor.puerta"},
        {"habitaciones": ["Pasillo", "Sala"], "x": 1.5, "y": 4}, {"habitaciones": ["Pasillo", "Despacho"], "x": 4.5, "y": 4},
        {"habitaciones": ["Pasillo", "Alcoba"], "x": 8, "y": 4}, {"habitaciones": ["Alcoba", "Aseo"], "x": 10, "y": 2},
        {"habitaciones": ["Pasillo", "Cocina"], "x": 9.5, "y": 5},
        {"habitaciones": ["Cocina"], "x": 7, "y": 8, "nombre": "Puerta de la cocina", "sensor": "binary_sensor.puerta_cocina"}],
    "sensores": [
        {"zona": "Entrada", "tipo": "movimiento", "entidad": "binary_sensor.m1", "x": 0.2, "y": 4.5, "angulo": 0, "alcance": 5},
        {"zona": "Fondo", "tipo": "movimiento", "entidad": "binary_sensor.m2", "x": 9.8, "y": 4.5, "angulo": 180, "alcance": 5}],
    "alarma": "input_boolean.alarma", "puesta": "input_boolean.puesta", "robot": "vacuum.robot", "avisar": True}
RADARES = {**PLANO, "sensores": [
    {"zona": "Entrada", "tipo": "radar", "x": 0.2, "y": 4.5, "angulo": 0, "alcance": 6,
     "objetivos": [["sensor.r1_x", "sensor.r1_y"], ["sensor.r1_x2", "sensor.r1_y2"]]},
    {"zona": "Fondo", "tipo": "radar", "x": 9.8, "y": 4.5, "angulo": 180, "alcance": 6,
     "objetivos": [["sensor.r2_x", "sensor.r2_y"]]}]}


class Base(ConServicio):
    con_api = False
    plano = PLANO

    def setUp(self):
        super().setUp()
        self.avisos = []
        self.memoria.avisar = lambda d: self.avisos.append(d) or True
        self.g, self.t = self.memoria.guardia, T0
        with mock.patch.object(self.g, "_preguntar"):
            self.g.configurar(guardia.validar(copy.deepcopy(self.plano)))
        iniciales = {e: "off" for e in self.g._sigue if not e.startswith(("sensor.", "vacuum."))}
        self.g.inicial([{"entity_id": e, "state": v} for e, v in iniciales.items()] + [{"entity_id": "vacuum.robot", "state": "docked"}], T0)

    def pasa(self, entidad, valor, segundos=1.0, unidad=None):
        self.t += int(segundos * 1000)
        self.g.ver({"entity_id": entidad, "state": valor, "attributes": {"unit_of_measurement": unidad} if unidad else {}}, self.t)

    def salta(self):
        self.pasa("input_boolean.alarma", "on")

    def espera(self, segundos):
        self.t += int(segundos * 1000)
        self.g.latido(self.t)

    @property
    def i(self):
        return self.g.informes[0]


class AlarmaMuda(Base):
    """La alarma suena y no se lo dice a nadie (28-12-2026): se nota por quien se mueve con ella puesta."""
    plano = {**PLANO, "fuera": "input_boolean.fuera"}

    def fuera(self):
        self.pasa("input_boolean.puesta", "on")
        self.pasa("input_boolean.fuera", "on")

    def avisado(self, cuantos=1):
        limite = time.monotonic() + 2
        while (len(self.avisos) < cuantos or self.g._mandando) and time.monotonic() < limite:
            time.sleep(0.01)
        self.assertEqual(len(self.avisos), cuantos)
        return self.avisos[-1]

    def test_lo_del_28_de_diciembre(self):
        """Tres horas fuera, movimiento en el pasillo y casi un minuto hasta quitarla: a los treinta segundos, aviso."""
        self.fuera()
        self.pasa("binary_sensor.m1", "on", 3 * 3600)
        self.espera(20)
        self.assertEqual(self.g.informes, [])
        self.espera(10)
        a = self.avisado()
        self.assertEqual((a["titulo"], a["urgente"], self.i["motivo"]), ("Movimiento con la alarma puesta", True, "movimiento"))
        self.assertIn("en la entrada", a["cuerpo"])
        self.assertTrue(self.g.estado()["sonando"])
        self.pasa("input_boolean.puesta", "off", 25)
        self.assertIsNotNone(self.i["fin"])

    def test_llegar_y_quitarla_no_avisa(self):
        self.fuera()
        self.pasa("binary_sensor.m1", "on", 3600)
        self.pasa("input_boolean.puesta", "off", 20)
        self.espera(60)
        self.assertEqual((self.g.informes, self.avisos), ([], []))

    def test_ponerla_y_salir_no_avisa(self):
        self.fuera()
        self.pasa("binary_sensor.m1", "on", 60)
        self.espera(120)
        self.assertEqual(self.g.informes, [])

    def test_de_noche_moverse_no_cuenta_y_abrir_la_calle_si(self):
        self.pasa("input_boolean.puesta", "on")
        self.pasa("binary_sensor.m1", "on", 3600)
        self.espera(60)
        self.assertEqual(self.g.informes, [])
        self.pasa("binary_sensor.puerta_cocina", "on")
        self.espera(31)
        self.assertEqual(self.i["motivo"], "movimiento")

    def test_el_robot_no_avisa(self):
        self.fuera()
        self.pasa("vacuum.robot", "cleaning", 3600)
        self.pasa("binary_sensor.m1", "on")
        self.espera(60)
        self.assertEqual(self.g.informes, [])

    def test_si_luego_dice_que_suena_se_vuelve_a_avisar(self):
        self.fuera()
        self.pasa("binary_sensor.m1", "on", 3600)
        self.espera(31)
        self.avisado()
        self.salta()
        self.assertEqual(self.avisado(2)["titulo"], "¡Ha saltado la alarma!")
        self.assertEqual((len(self.g.informes), self.i["motivo"]), (1, "alarma"))

    def test_se_cierra_solo_si_nadie_se_mueve(self):
        self.fuera()
        self.pasa("binary_sensor.m1", "on", 3600)
        self.espera(31)
        self.espera(700)
        self.assertIsNone(self.i["fin"])       # sigue viendo a alguien
        self.pasa("binary_sensor.m1", "off")
        self.espera(1)
        self.assertIsNotNone(self.i["fin"])

    def test_sin_el_interruptor_de_fuera_todo_sigue_como_antes(self):
        plano = guardia.validar(copy.deepcopy(PLANO))
        self.assertIsNone(plano["fuera"])


class ConMovimiento(Base):
    def test_como_se_dice_cada_sitio(self):
        self.assertEqual([guardia._en(s) for s in ("Cocina", "Baño de Ana", "Ana")], ["en la cocina", "en el baño de Ana", "en Ana"])

    def test_lo_preguntado_no_pisa_lo_recien_oido(self):
        """La respuesta puede llegar después de que salte la alarma y decir aún «off»."""
        self.salta()
        self.g.inicial([{"entity_id": "input_boolean.alarma", "state": "off"}], self.t + 100, pedido=self.t - 50)
        self.assertIsNone(self.i["fin"])
        self.g.inicial([{"entity_id": "input_boolean.alarma", "state": "off"}], self.t + 900, pedido=self.t + 500)
        self.assertIsNotNone(self.i["fin"])

    def test_sin_alarma_no_cuenta_nada(self):
        self.pasa("binary_sensor.m1", "on")
        self.assertEqual(self.g.estado()["informes"], [])
        self.assertEqual(self.avisos, [])

    def test_entra_por_la_cocina(self):
        self.pasa("binary_sensor.puerta_cocina", "on")
        self.salta()
        self.assertEqual((self.i["pasos"][0]["zona"], self.i["pasos"][0]["causa"]), ("Cocina", "puerta"))
        self.assertIn("Puerta de la cocina", guardia.frase(self.i))

    def test_recorrido_y_donde_puede_estar(self):
        self.pasa("binary_sensor.puerta", "on")
        self.pasa("binary_sensor.m1", "on")
        self.salta()
        self.pasa("binary_sensor.m2", "on", 3)
        self.pasa("binary_sensor.m1", "off", 2)
        self.assertEqual(self.i["puede"], [])
        self.pasa("binary_sensor.m2", "off", 2)
        self.assertEqual([p["zona"] for p in self.i["pasos"]], ["Pasillo", "Entrada", "Fondo"])
        self.assertEqual(set(self.i["puede"]), {"Alcoba", "Aseo", "Cocina"})
        self.assertFalse(self.i["fuera"])
        self.assertFalse(self.i["seguro"])
        self.pasa("binary_sensor.m1", "on")
        self.assertEqual(self.i["puede"], [])

    def test_entrada_puede_haber_salido(self):
        self.salta()
        self.pasa("binary_sensor.m1", "on")
        self.pasa("binary_sensor.m1", "off")
        self.assertEqual((set(self.i["puede"]), self.i["fuera"]), ({"Sala", "Despacho"}, True))

    def test_lo_de_antes_de_ponerla_es_de_la_familia(self):
        self.pasa("binary_sensor.m1", "on")
        self.pasa("input_boolean.puesta", "on")
        self.salta()
        self.assertEqual(self.i["pasos"], [])

    def test_sin_respuesta_no_es_sin_alarma(self):
        self.salta()
        self.pasa("input_boolean.alarma", "unavailable")
        self.assertIsNone(self.i["fin"])
        self.pasa("input_boolean.alarma", "off")
        self.assertIsNotNone(self.i["fin"])

    def test_dos_alarmas_no_se_mezclan(self):
        self.pasa("binary_sensor.m1", "on")
        self.salta()
        self.pasa("input_boolean.alarma", "off")
        self.salta()
        self.assertEqual((len(self.g.informes), self.i["pasos"]), (2, []))

    def test_el_robot_no_cuenta_como_persona(self):
        self.pasa("vacuum.robot", "cleaning")
        self.salta()
        self.pasa("binary_sensor.m1", "on")
        self.pasa("binary_sensor.m1", "off")
        self.assertTrue(self.i["pasos"][0]["robot"])
        self.assertEqual(self.i["puede"], [])

    def test_sigue_tras_reiniciar(self):
        self.pasa("binary_sensor.m1", "on")
        self.salta()
        otra = guardia.Guardia(self.memoria)
        otra.inicial([{"entity_id": "input_boolean.alarma", "state": "on"}], self.t + 5000)
        self.assertEqual((len(otra.informes), otra.informe["id"]), (1, self.i["id"]))

    def test_avisa_sin_repetirse(self):
        self.salta()
        for _ in range(50):
            if self.avisos and not self.g._mandando:
                break
            time.sleep(0.01)
        self.espera(1)
        self.assertEqual(len(self.avisos), 1)
        self.assertEqual(self.avisos[0]["clave"], "alarma:triggered")

    def test_dice_si_el_aviso_ha_llegado(self):
        for dicho, aviso, veces in [("", "fallo", 2), ("sin_confirmar", "sin_confirmar", 1), ("entregado", "entregado", 1), (True, "entregado", 1)]:
            with self.subTest(dicho):
                avisos = []
                self.memoria.avisar = lambda d: avisos.append(d) or dicho
                self.salta()
                self._quieta(lambda: self.i["aviso"])
                self.assertEqual((self.g.estado()["informes"][0]["aviso"], avisos[0]["urgente"]), (aviso, True))
                # Pasado el rato, solo se repite el que no salió.
                self.g._dicho_en -= guardia.AVISO_S + 1
                self.espera(1)
                self._quieta(lambda: len(avisos) == veces)
                self.assertEqual(len(avisos), veces)
                self.pasa("input_boolean.alarma", "off")

    def _quieta(self, ya):
        for _ in range(100):
            if ya() and not self.g._mandando:
                return
            time.sleep(0.01)

    def test_solo_diez_y_treinta_dias(self):
        for _ in range(14):
            self.salta()
            self.pasa("input_boolean.alarma", "off")
        self.assertEqual(len(self.g.informes), guardia.INFORMES)
        self.t += 31 * tiempo.DIA_MS
        self.salta()
        self.assertEqual(len(self.g.informes), 1)


class ConRadar(Base):
    plano = RADARES

    def anda(self, radar, x, y, segundos=0.3, objetivo=""):
        """Pone a alguien en un punto de la casa, visto por ese radar (en milímetros, como lo manda el aparato)."""
        lateral, frente = ((y - 4.5), (x - 0.2)) if radar == "r1" else (-(y - 4.5), 9.8 - x)
        self.pasa(f"sensor.{radar}_x{objetivo}", str(round(lateral * 1000) or 1), segundos, "mm")
        self.pasa(f"sensor.{radar}_y{objetivo}", str(round(frente * 1000)), 0, "mm")

    def pierde(self, radar, objetivo=""):
        self.pasa(f"sensor.{radar}_x{objetivo}", "0", 0.3, "mm")
        self.pasa(f"sensor.{radar}_y{objetivo}", "0", 0, "mm")

    def test_dice_la_puerta_exacta(self):
        for puerta, x, y in (("Sala", 1.5, 4.2), ("Despacho", 4.4, 4.2)):
            with self.subTest(puerta):
                self.salta()
                self.anda("r1", 0.8, 4.5)
                self.anda("r1", x, y)
                self.pierde("r1")
                self.assertEqual(self.i["puede"], [])      # aún puede ser un parpadeo
                self.espera(2)
                self.assertEqual((self.i["puede"], self.i["seguro"]), ([puerta], True))
                self.pasa("input_boolean.alarma", "off")

    def test_alcoba_incluye_su_aseo(self):
        self.salta()
        self.anda("r2", 8, 4.2)
        self.pierde("r2")
        self.espera(2)
        self.assertEqual((self.i["puede"], self.i["seguro"]), (["Alcoba", "Aseo"], False))

    def test_en_mitad_del_pasillo_no_inventa(self):
        self.salta()
        self.anda("r1", 3, 4.8)
        self.pierde("r1")
        self.espera(2)
        self.assertEqual((self.i["puede"], self.i["fuera"]), ([], False))

    def test_pasar_de_un_radar_a_otro_no_es_perderse(self):
        self.salta()
        self.anda("r1", 4.6, 4.5)
        self.anda("r2", 4.9, 4.5)
        self.pierde("r1")
        self.anda("r2", 7, 4.5)
        self.espera(3)
        self.assertEqual(self.i["puede"], [])
        self.assertEqual([p["zona"] for p in self.i["pasos"]], ["Entrada", "Fondo"])

    def test_y_si_el_segundo_lo_ve_un_poco_despues(self):
        self.salta()
        self.anda("r1", 4.6, 4.5)
        self.pierde("r1")
        self.anda("r2", 5.2, 4.5, 0.6)
        self.espera(3)
        self.assertEqual(self.i["puede"], [])

    def test_dos_personas(self):
        self.salta()
        self.anda("r1", 1.5, 4.2)
        self.anda("r2", 9, 4.5)
        self.pierde("r1")
        self.espera(2)
        self.assertEqual(self.i["puede"], ["Sala"])
        pasos = len(self.i["pasos"])
        self.anda("r2", 8.5, 4.5)
        self.assertEqual((self.i["puede"], len(self.i["pasos"])), (["Sala"], pasos))
        self.assertEqual(len(self.g.estado()["ahora"]), 1)

    def test_desenchufar_el_radar_no_es_irse(self):
        self.salta()
        self.anda("r1", 1.5, 4.2)
        self.pasa("sensor.r1_x", "unavailable")
        self.pasa("sensor.r1_y", "unavailable")
        self.espera(3)
        self.assertEqual(self.i["puede"], [])

    def test_lo_que_cae_tras_la_pared_no_cuenta(self):
        self.salta()
        self.anda("r1", 2, 2.5)
        self.assertEqual((self.i["ruta"], self.i["pasos"]), ([], []))


class ElPlano(ConServicio):
    def test_api(self):
        self.memoria.avisar = lambda d: True
        self.assertEqual(self.cliente.pedir("GET", "/v1/alarma")[1]["configurada"], False)
        codigo, datos, firmada = self.cliente.pedir("PUT", "/v1/alarma/plano", PLANO)
        self.assertEqual((codigo, datos["configurada"], firmada), (200, True, True))
        self.memoria.guardia.ver({"entity_id": "input_boolean.alarma", "state": "on"})
        datos = self.cliente.pedir("GET", "/v1/alarma")[1]
        self.assertTrue(datos["sonando"])
        self.assertEqual(len(datos["informes"]), 1)
        self.assertEqual(self.cliente.pedir("POST", "/v1/alarma", {})[0], 405)

    def test_flujo_de_home_assistant(self):
        self.memoria.avisar = lambda d: True
        self.memoria.guardia.configurar(guardia.validar(PLANO))
        for e, v in (("binary_sensor.m1", "off"), ("binary_sensor.m1", "on"), ("input_boolean.alarma", "on")):
            self.memoria.conector._evento({"event_type": "state_changed", "data": {"new_state": {"entity_id": e, "state": v}}})
        self.assertEqual(self.memoria.guardia.informes[0]["pasos"][0]["zona"], "Entrada")

    def test_planos_malos(self):
        def con(**k):
            return {**copy.deepcopy(PLANO), **k}
        malos = [None, [], {}, con(alarma=None), con(alarma="x"), con(habitaciones=[]), con(puertas=[{"habitaciones": ["No existe"], "x": 0, "y": 0}]),
                 con(sensores=[{**PLANO["sensores"][0], "tipo": "camara"}]), con(sensores=PLANO["sensores"][:1] * 2),
                 con(sensores=[{**PLANO["sensores"][0], "x": True}]), con(sensores=[{**RADARES["sensores"][0], "objetivos": []}]),
                 con(habitaciones=[{"nombre": "A", "esquinas": [[0, 0], [1, 1]]}])]
        for m in malos:
            with self.subTest(str(m)[:60]), self.assertRaises(Invalido):
                guardia.validar(m)
        codigo, _, _ = self.cliente.pedir("PUT", "/v1/alarma/plano", con(alarma="x"))
        self.assertEqual(codigo, 400)

    def test_quitar_el_plano(self):
        self.memoria.avisar = lambda d: True
        ver = lambda v: self.memoria.guardia.ver({"entity_id": "input_boolean.alarma", "state": v})
        quitar = lambda: self.cliente.pedir("PUT", "/v1/alarma/plano", {"quitar": True})
        self.cliente.pedir("PUT", "/v1/alarma/plano", PLANO)
        ver("on")
        self.assertEqual(quitar()[0], 409)          # sonando no se deja de vigilar
        self.assertTrue(self.memoria.guardia.estado()["configurada"])
        ver("off")
        self.memoria.base.copiar(self.memoria.ajustes.carpeta_copias)
        viejas = set(self.memoria.ajustes.carpeta_copias.glob("*.sqlite"))
        codigo, datos, _ = quitar()
        self.assertEqual((codigo, datos["configurada"], datos["quitado"], datos["sensores"]), (200, False, True, []))
        self.assertEqual(len(datos["informes"]), 1)  # los recorridos van con «borrar todo»
        self.assertFalse(viejas & set(self.memoria.ajustes.carpeta_copias.glob("*.sqlite")))
        ver("on")
        self.assertFalse(self.memoria.guardia.estado()["sonando"])
        self.assertIsNone(self.memoria.base.ajuste("alarma_plano"))
        self.assertFalse(self.cliente.pedir("PUT", "/v1/alarma/plano", PLANO)[1]["quitado"])

    def test_borrar_todo_conserva_el_plano(self):
        self.memoria.guardia.configurar(guardia.validar(PLANO))
        self.assertEqual(self.cliente.pedir("POST", "/v1/borrar", {"confirmar": "BORRAR", "todo": True})[0], 200)
        self.assertTrue(self.memoria.guardia.estado()["configurada"])

    def test_borrar_todo_quita_los_recorridos(self):
        self.memoria.avisar = lambda d: True
        self.memoria.guardia.configurar(guardia.validar(PLANO))
        self.memoria.guardia.ver({"entity_id": "input_boolean.alarma", "state": "on"})
        self.memoria.guardia.olvidar()
        self.assertEqual(self.memoria.guardia.estado()["informes"], [])
