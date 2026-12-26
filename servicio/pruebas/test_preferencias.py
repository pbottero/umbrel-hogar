import json
import uuid
from datetime import datetime
from unittest import mock

from hogar_cerebro import almacen, preferencias, tiempo
from hogar_cerebro.detectores import Candidato

from .base_prueba import ConServicio
from .simulacion import Z


def a_las(hora: int, minuto: int = 0, dia: int = 14) -> int:
    """Diciembre de 2026: el 14 es lunes."""
    return int(datetime(2026, 12, dia, hora, minuto, tzinfo=Z).timestamp() * 1000)


class Preferencias(ConServicio):
    def setUp(self):
        super().setUp()
        with self.memoria.base.escribir() as c:
            self.sids = [almacen.sujeto_id(c, {"clave": f"luz.{i}", "nombre": f"Luz {i}", "tipo": "light"}) for i in range(3)]

    def cand(self, i=0, clase="duracion", **mas) -> Candidato:
        return Candidato(**{"tipo": "raro", "clase": clase, "partes": [f"{clase}|luz.{i}"], "sujetos": [self.sids[i]],
                            "accion": "apagar", "valor": "off", "fuerza": 0.7,
                            "datos": {"nombres": [f"Luz {i}"], "lleva": 7_200_000, "normal": 1_800_000, "vacia": False}, **mas})

    def publicar(self, *cands) -> list[dict]:
        self.memoria.gestor.publicar(list(cands), tiempo.ahora_ms())
        return self.memoria.gestor.vivas()

    def pedir(self, sid: str, codigo=200, **datos) -> str:
        datos = {"id": str(uuid.uuid4()), "nota": "Un cambio", **datos}
        r = self.cliente.pedir("POST", f"/v1/sugerencias/{sid}/preferencia", datos)
        self.assertEqual((r[0], r[2]), (codigo, True), r[1])
        return datos["id"]

    def contestar(self, sid: str, **datos) -> None:
        r = self.cliente.pedir("POST", f"/v1/sugerencias/{sid}/respuesta",
                               {"id": str(uuid.uuid4()), "hora": tiempo.ahora_ms(), "respuesta": "no", **datos})
        self.assertEqual(r[0], 200)

    def lista(self) -> dict:
        codigo, datos, valida = self.cliente.pedir("GET", "/v1/preferencias")
        self.assertEqual((codigo, valida), (200, True))
        return datos

    def permitida(self, cand: Candidato, ahora: int) -> bool:
        return bool(self.memoria.gestor._permitidas([cand], ahora))

    def test_no_es_util_calla_mas_que_ahora_no_y_guarda_el_motivo(self):
        s = self.publicar(self.cand())[0]
        self.contestar(s["id"], util=False, motivo="Es la luz de noche del pasillo", persona="ana")
        with self.memoria.base.leer() as c:
            hasta = c.execute("SELECT hasta FROM silencios").fetchone()[0]
        self.assertAlmostEqual((hasta - tiempo.ahora_ms()) / tiempo.DIA_MS, 21, delta=0.1)
        contestada = self.lista()["contestadas"][0]
        self.assertEqual((contestada["id"], contestada["motivo"], contestada["respuesta"]),
                         (s["id"], "Es la luz de noche del pasillo", "no"))
        # Al borrar lo de esa persona se va también lo que escribió.
        self.assertEqual(self.cliente.pedir("POST", "/v1/borrar", {"confirmar": "BORRAR", "persona": "ana"})[0], 200)
        with self.memoria.base.leer() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM registros WHERE datos LIKE '%pasillo%'").fetchone()[0], 0)

    def test_solo_a_ciertas_horas_y_vuelve_a_salir(self):
        s = self.publicar(self.cand())[0]
        self.contestar(s["id"], respuesta="nunca")
        self.pedir(s["id"], solo={"desde": "22:00", "hasta": "07:00", "dias": [5]})
        with self.memoria.base.leer() as c:
            self.assertEqual(c.execute("SELECT hasta, nunca FROM silencios").fetchone(), (0, 0))
        viernes, sabado = 18, 19
        self.assertTrue(self.permitida(self.cand(), a_las(23, dia=viernes)))
        self.assertTrue(self.permitida(self.cand(), a_las(3, dia=sabado)))      # sigue siendo la noche del viernes
        self.assertFalse(self.permitida(self.cand(), a_las(3, dia=viernes)))
        self.assertFalse(self.permitida(self.cand(), a_las(12, dia=viernes)))
        self.assertFalse(self.permitida(self.cand(), a_las(23, dia=sabado)))
        self.assertTrue(self.permitida(self.cand(1), a_las(12, dia=viernes)))   # las demás, igual que siempre

    def test_solo_con_la_casa_vacia(self):
        s = self.publicar(self.cand())[0]
        self.pedir(s["id"], solo={"casa": "vacia"})
        self.assertEqual(self.memoria.gestor.vivas(), [])
        self.assertFalse(self.permitida(self.cand(), a_las(12)))                # no se sabe: se calla
        for estado, sale in (("home", False), ("not_home", True)):
            with self.memoria.base.escribir() as c:
                p = almacen.sujeto_id(c, {"clave": "person.ana", "nombre": "Ana", "tipo": "person"})
                c.execute("INSERT OR REPLACE INTO estados VALUES(?,?,1,1)", (p, estado))
            self.assertEqual(self.permitida(self.cand(), a_las(12)), sale)

    def test_callar_una_cosa_entera_y_deshacerlo(self):
        vivas = self.publicar(self.cand(), self.cand(1))
        s = next(x for x in vivas if x["sujetos"] == ["luz.0"])
        cual = self.pedir(s["id"], alcance="cosa", callar="siempre")
        self.assertEqual([x["sujetos"] for x in self.memoria.gestor.vivas()], [["luz.1"]])
        otra = self.cand(clase="hora", tipo="rutina")
        self.assertFalse(self.permitida(otra, a_las(12)))
        # Lo de seguridad sale aunque se haya callado la cosa.
        self.assertTrue(self.permitida(self.cand(clase="seguridad", importancia=3), a_las(12)))
        self.assertEqual(self.lista()["preferencias"][0]["id"], cual)
        self.assertEqual(self.cliente.pedir("POST", "/v1/preferencias/quitar", {"id": cual})[0], 200)
        self.assertTrue(self.permitida(otra, a_las(12)))
        self.assertEqual(self.cliente.pedir("POST", "/v1/preferencias/quitar", {"id": cual})[0], 404)

    def test_quitar_un_nunca(self):
        s = self.publicar(self.cand())[0]
        self.contestar(s["id"], respuesta="nunca")
        self.assertTrue(self.memoria.gestor._silenciada(["duracion|luz.0"], tiempo.ahora_ms()))
        self.assertTrue(self.lista()["contestadas"][0]["callada"])
        self.assertEqual(self.cliente.pedir("POST", "/v1/preferencias/quitar", {"id": s["id"]})[0], 200)
        self.assertFalse(self.memoria.gestor._silenciada(["duracion|luz.0"], tiempo.ahora_ms()))
        self.assertFalse(self.lista()["contestadas"][0]["callada"])

    def test_callar_unos_dias_y_manda_lo_ultimo(self):
        s = self.publicar(self.cand())[0]
        self.pedir(s["id"], callar=10)
        ahora = tiempo.ahora_ms()
        self.assertFalse(self.permitida(self.cand(), ahora + 9 * tiempo.DIA_MS))
        self.assertTrue(self.permitida(self.cand(), ahora + 11 * tiempo.DIA_MS))
        self.pedir(s["id"], callar="siempre")
        self.assertEqual(len(self.lista()["preferencias"]), 1)
        self.assertFalse(self.permitida(self.cand(), ahora + 11 * tiempo.DIA_MS))

    def test_esperar_mas(self):
        s = self.publicar(self.cand())[0]
        self.pedir(s["id"], espera=60)
        ahora = tiempo.ahora_ms()
        with self.memoria.base.escribir() as c:
            c.execute("INSERT INTO modelos(clave, cuerpo) VALUES('duraciones', ?)",
                      (json.dumps({str(self.sids[0]): {"limite": 30 * 60_000, "normal": 20 * 60_000}}),))
        for minutos, sale in ((45, False), (89, False), (95, True)):
            with self.memoria.base.escribir() as c:
                c.execute("INSERT OR REPLACE INTO estados VALUES(?, 'on', ?, ?)", (self.sids[0], ahora - minutos * 60_000, ahora))
            self.assertEqual(any(x.clase == "duracion" for x in self.memoria.gestor._raros(ahora)), sale, minutos)

    def test_lo_que_no_vale(self):
        s = self.publicar(self.cand())[0]
        for datos in ({}, {"callar": 0}, {"callar": True}, {"callar": "nunca"}, {"espera": 1000}, {"solo": {}},
                      {"solo": {"desde": "22:00"}}, {"solo": {"desde": "9:00", "hasta": "10:00"}}, {"solo": {"dias": [0]}},
                      {"solo": {"dias": []}}, {"solo": {"casa": "llena"}}, {"callar": 1, "alcance": "todo"},
                      {"solo": {"desde": "10:00", "hasta": "10:00"}}):
            self.pedir(s["id"], codigo=400, **datos)
        self.pedir(str(uuid.uuid4()), codigo=404, callar=1)
        self.assertEqual(self.cliente.pedir("GET", f"/v1/sugerencias/{s['id']}/preferencia")[0], 405)
        with self.memoria.base.escribir() as c:
            c.execute("UPDATE sugerencias SET importancia=3")
        self.pedir(s["id"], codigo=400, callar="siempre")
        with self.memoria.base.escribir() as c:
            c.execute("UPDATE sugerencias SET importancia=1, tipo='rutina'")
        self.pedir(s["id"], codigo=400, espera=30)
        self.pedir(s["id"], callar="siempre")

    def test_borrar_se_lleva_las_preferencias(self):
        s = self.publicar(self.cand())[0]
        self.pedir(s["id"], callar=5, persona="ana")
        self.assertEqual(self.cliente.pedir("POST", "/v1/borrar", {"confirmar": "BORRAR", "persona": "ana"})[0], 200)
        self.assertEqual(self.lista()["preferencias"], [])

    def test_una_bateria_que_no_cambia_no_esta_callada(self):
        """La pila de un mando da la misma cifra semanas: solo lo que mide a menudo se echa de menos."""
        ahora = tiempo.ahora_ms()
        with self.memoria.base.escribir() as c:
            pila = almacen.sujeto_id(c, {"clave": "sensor.pila", "nombre": "Pila", "tipo": "sensor", "clase": "battery"})
            termo = almacen.sujeto_id(c, {"clave": "sensor.termo", "nombre": "Termo", "tipo": "sensor", "clase": "temperature"})
            for sid, metrica in ((pila, "battery"), (termo, "temperature")):
                c.execute("INSERT INTO medidas(sujeto, metrica, hora, valor) VALUES(?,?,?,?)", (sid, metrica, ahora - 5 * tiempo.DIA_MS, 80))
        self.memoria.ha_conectado_desde = lambda: ahora - tiempo.DIA_MS
        with self.memoria.base.leer() as c:
            cosas = self.memoria.gestor._cosas(c)
        self.assertEqual(cosas[pila][5], "battery")
        latidos = {"latidos": {str(pila): 3_600_000, str(termo): 3_600_000}}
        callados = [x.sujetos for x in self.memoria.gestor._raros_lentos(ahora, latidos, cosas) if x.clase == "callado"]
        self.assertEqual(callados, [[termo]])

    def test_enterado_de_lo_callado_dura_un_mes(self):
        for clase, dias in (("callado", 30), ("duracion", 20 / 24)):
            s = self.publicar(self.cand(clase=clase))[0]
            self.contestar(s["id"], respuesta="si")
            with self.memoria.base.leer() as c:
                hasta = c.execute("SELECT hasta FROM silencios WHERE parte=?", (f"{clase}|luz.0",)).fetchone()[0]
            self.assertAlmostEqual((hasta - tiempo.ahora_ms()) / tiempo.DIA_MS, dias, delta=0.1)

    def avisados(self, ahora: int) -> list[str]:
        with mock.patch.object(self.memoria, "avisar", return_value=True) as avisar:
            self.memoria.gestor.avisar(ahora)
        return [x[0][0]["titulo"] for x in avisar.call_args_list]

    def a_las_diez(self) -> int:
        """Las diez del día en que se corre la prueba, siempre después de publicar."""
        ahora = tiempo.local(tiempo.ahora_ms(), self.memoria.zona())
        return int(ahora.replace(hour=10, minute=0, second=0).timestamp() * 1000) + tiempo.DIA_MS

    def test_lo_callado_no_va_al_movil_salvo_un_detector(self):
        with self.memoria.base.escribir() as c:
            humo = almacen.sujeto_id(c, {"clave": "binary_sensor.humo", "nombre": "Humo", "tipo": "binary_sensor", "clase": "smoke"})
        self.publicar(self.cand(clase="callado", accion=None, valor=None),
                      self.cand(clase="callado", accion=None, valor=None, partes=["callado|binary_sensor.humo"], sujetos=[humo],
                                datos={"nombres": ["Humo"], "lleva": 2 * tiempo.DIA_MS}),
                      self.cand(1))
        self.assertEqual(len(self.memoria.gestor.vivas()), 3)     # en la app salen las tres
        titulos = self.avisados(self.a_las_diez())
        self.assertEqual(len(titulos), 2)
        self.assertEqual([t for t in titulos if "señales" in t], [t for t in titulos if "Humo" in t or "humo" in t])

    def test_lo_encendido_de_noche_se_avisa_con_las_horas_de_entonces(self):
        self.publicar(self.cand())
        despues = self.cand(datos={"nombres": ["Luz 0"], "lleva": 11 * 3_600_000, "normal": 1_800_000, "vacia": False})
        self.memoria.gestor._al_dia([despues])
        titulo, = self.avisados(self.a_las_diez())
        self.assertIn("11 horas", titulo)
        # Ya avisado, no se cambia.
        self.memoria.gestor._al_dia([self.cand()])
        self.assertIn("11 horas", self.memoria.gestor.vivas()[0]["titulo"])
