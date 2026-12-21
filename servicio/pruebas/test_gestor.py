import json
from datetime import date, timedelta
from unittest import mock

from hogar_cerebro import tiempo
from hogar_cerebro.detectores import Candidato

from .ayuda import catalogo, ms, registro_casa
from .base_prueba import ConServicio
from .simulacion import Z, Casa


def hoy() -> date:
    return tiempo.local(tiempo.ahora_ms(), Z).date()


class Gestor(ConServicio):
    def casa_con_costumbre(self, dias=43, automatizaciones=()):
        """Enciende la luz del salón hacia las 7:30 de lunes a viernes; la apaga a horas sueltas."""
        c = Casa(self.memoria, hoy() - timedelta(days=dias), dias, 4)
        c.cosa("luz.salon", "Luz del salón", "light")
        c.cosa("cerradura", "Cerradura", "lock")
        for dia in c.dias_():
            if dia.weekday() < 5:
                c.poner(c.a_las(dia, 7, 30, ruido_min=10), "luz.salon", "on")
                c.poner(c.a_las(dia, c.azar.randint(9, 22), c.azar.randint(0, 59)), "luz.salon", "off")
        c.guardar(tiempo.ahora_ms())
        if automatizaciones:
            catalogo(self.memoria, [(x[0], x[1], x[2]) for x in c.cosas], automatizaciones=automatizaciones)

    def vivas(self):
        return self.memoria.gestor.vivas()

    def test_de_madrugada_propone_la_rutina(self):
        self.casa_con_costumbre()
        self.memoria.gestor.noche()
        vivas = self.vivas()
        self.assertEqual(len(vivas), 1)
        s = vivas[0]
        self.assertEqual(s["tipo"], "rutina")
        self.assertEqual(s["acciones"], [{"sujeto": "luz.salon", "orden": "encender"}])
        self.assertEqual(s["rutina"]["disparador"]["dias"], [1, 2, 3, 4, 5])
        self.assertGreaterEqual(s["pruebas"]["veces"], 20)
        self.assertEqual(s["redactada"], "plantilla")
        self.assertTrue(s["titulo"].startswith("¿Enciendo la luz del salón"), s["titulo"])
        self.assertIn("7:", s["titulo"])
        self.assertNotIn("IA", s["titulo"] + s["detalle"])
        # La firma y la forma, como las ve la app.
        codigo, datos, valida = self.cliente.pedir("GET", "/v1/sugerencias")
        self.assertEqual((codigo, valida, len(datos["sugerencias"])), (200, True, 1))

    def test_con_pocos_datos_se_calla(self):
        self.casa_con_costumbre(dias=6)
        self.memoria.gestor.noche()
        self.assertEqual(self.vivas(), [])

    def test_si_ya_lo_hace_una_automatizacion_no_se_propone(self):
        self.casa_con_costumbre(automatizaciones=[("Luz del salón por la mañana",
                                                   "Enciende Luz del salón a las 7:30 de lunes a viernes")])
        self.memoria.gestor.noche()
        self.assertEqual(self.vivas(), [])

    def test_un_no_la_calla_y_un_nunca_para_siempre(self):
        self.casa_con_costumbre()
        self.memoria.gestor.noche()
        s = self.vivas()[0]
        r = {"id": "11111111-2222-4333-8444-555555555555", "hora": tiempo.ahora_ms(), "respuesta": "no", "persona": "ana"}
        codigo, _, valida = self.cliente.pedir("POST", f"/v1/sugerencias/{s['id']}/respuesta", r)
        self.assertEqual((codigo, valida), (200, True))
        # Contestada en otro aparato: la segunda respuesta no cambia nada.
        r2 = dict(r, id="11111111-2222-4333-8444-666666666666", respuesta="si")
        self.assertEqual(self.cliente.pedir("POST", f"/v1/sugerencias/{s['id']}/respuesta", r2)[0], 200)
        with self.memoria.base.leer() as c:
            self.assertEqual(c.execute("SELECT respuesta FROM sugerencias").fetchone()[0], "no")
            self.assertEqual(c.execute("SELECT COUNT(*) FROM registros WHERE grupo='propuesta'").fetchone()[0], 1)
        with self.memoria.base.escribir() as c:
            c.execute("UPDATE sugerencias SET creada = creada - 30 * 86400000")  # que no cuente como reciente
        self.memoria.gestor.noche()
        self.assertEqual(self.vivas(), [])
        with self.memoria.base.leer() as c:
            hasta = c.execute("SELECT hasta FROM silencios").fetchone()[0]
        self.assertAlmostEqual((hasta - tiempo.ahora_ms()) / tiempo.DIA_MS, 3, delta=0.1)

    def test_nunca_mas_de_tres_y_nunca_acciones_peligrosas(self):
        with self.memoria.base.escribir() as c:
            from hogar_cerebro import almacen
            sids = [almacen.sujeto_id(c, {"clave": f"luz.{i}", "nombre": f"Luz {i}", "tipo": "light"}) for i in range(5)]
            cerradura = almacen.sujeto_id(c, {"clave": "cerradura", "nombre": "Cerradura", "tipo": "lock"})
        ahora = tiempo.ahora_ms()
        peligrosa = Candidato(tipo="raro", clase="duracion", partes=["duracion|cerradura"], sujetos=[cerradura],
                              accion="apagar", valor="off", fuerza=0.99, datos={"nombres": ["Cerradura"], "lleva": 1, "normal": 1})
        cands = [Candidato(tipo="raro", clase="duracion", partes=[f"duracion|luz.{i}"], sujetos=[s], accion="apagar",
                           valor="off", fuerza=0.7 - i / 100, datos={"nombres": [f"Luz {i}"], "lleva": 7_200_000,
                                                                     "normal": 1_800_000}) for i, s in enumerate(sids)]
        self.memoria.gestor.publicar([peligrosa] + cands, ahora)
        vivas = self.vivas()
        self.assertEqual(len(vivas), 3)
        self.assertNotIn("cerradura", json.dumps(vivas))
        # Lo de seguridad entra aunque ya haya tres, y sale la menos importante.
        agua = Candidato(tipo="raro", clase="seguridad", partes=["seguridad|fuga|1"], sujetos=[sids[4]], fuerza=1,
                         importancia=3, datos={"nombres": ["Sensor de agua"]})
        self.memoria.gestor.publicar([agua], ahora)
        vivas = self.vivas()
        self.assertEqual(len(vivas), 3)
        self.assertEqual(vivas[0]["importancia"], 3)

    def test_ahora_con_la_costumbre_del_dia(self):
        with self.memoria.base.escribir() as c:
            c.execute("INSERT INTO modelos(clave, cuerpo) VALUES('habitos', ?)", (json.dumps([{
                "parte": "ahora|luz.salon|on|2", "sid": 1, "valor": "on", "accion": "encender", "minuto": 450,
                "conjunto": "todos", "nombre": "Luz del salón", "fuerza": 0.8, "veces": 20, "de": 22}]),))
        dia = hoy() - timedelta(days=1)
        self.memoria.registros({"registros": [registro_casa("luz.salon", "off", ms(dia, 0, 30))]})
        catalogo(self.memoria, [("luz.salon", "Luz del salón", "light")])
        cands = self.memoria.gestor._ahora(ms(dia, 8, 10))
        self.assertEqual([(x.tipo, x.accion) for x in cands], [("ahora", "encender")])
        self.assertEqual(self.memoria.gestor._ahora(ms(dia, 7, 40)), [])   # aún no toca
        self.assertEqual(self.memoria.gestor._ahora(ms(dia, 9, 0)), [])    # ya pasó
        # Si ya está encendida, nada.
        self.memoria.registros({"registros": [registro_casa("luz.salon", "on", ms(dia, 7, 0))]})
        self.assertEqual(self.memoria.gestor._ahora(ms(dia, 8, 10)), [])

    def test_raro_duracion_y_seguridad(self):
        ahora = tiempo.ahora_ms()
        self.memoria.registros({"registros": [
            registro_casa("luz.salon", "on", ahora - 5 * 3_600_000),
            registro_casa("binary_sensor.fuga", "on", ahora - 60_000, tipo="binary_sensor", origen="desconocido")]})
        with self.memoria.base.escribir() as c:
            c.execute("UPDATE sujetos SET clase='moisture' WHERE clave='binary_sensor.fuga'")
            sid = c.execute("SELECT id FROM sujetos WHERE clave='luz.salon'").fetchone()[0]
            c.execute("INSERT INTO modelos(clave, cuerpo) VALUES('duraciones', ?)",
                      (json.dumps({str(sid): {"normal": 1_800_000, "limite": 7_200_000, "n": 20}}),))
        catalogo(self.memoria, [("luz.salon", "Luz del salón", "light")])
        with mock.patch.object(self.memoria, "avisar", return_value=True) as avisar:
            self.memoria.gestor.tick()
        clases = sorted((s["tipo"], s["importancia"]) for s in self.vivas())
        self.assertEqual(clases, [("raro", 1), ("raro", 3)])
        # El de seguridad se avisa enseguida; el otro espera 2 minutos por si se ve en la app.
        self.assertEqual(avisar.call_count, 1)
        self.assertTrue(avisar.call_args[0][0]["urgente"])
        # Si alguien apaga la luz, la sugerencia se retira sola.
        self.memoria.registros({"registros": [registro_casa("luz.salon", "off", tiempo.ahora_ms())]})
        with mock.patch.object(self.memoria, "avisar", return_value=True):
            self.memoria.gestor.tick()
        self.assertEqual([s["importancia"] for s in self.vivas()], [3])

    def test_avisos_con_horario_y_limite(self):
        dia = hoy()
        with self.memoria.base.escribir() as c:
            for i in range(5):
                c.execute("INSERT INTO sugerencias(id, clave, tipo, importancia, cuerpo, partes, creada, caduca, estado) "
                          "VALUES(?,?,?,?,?,?,?,?, 'viva')",
                          (f"id-{i}", f"k{i}", "raro", 1, json.dumps({"titulo": "T", "detalle": "D"}), "[]",
                           ms(dia, 0), ms(dia, 23, 59)))
        with mock.patch.object(self.memoria, "avisar", return_value=True) as avisar:
            self.memoria.gestor.avisar(ms(dia, 3, 0))
            self.assertEqual(avisar.call_count, 0)  # de madrugada, nada
            self.memoria.gestor.avisar(ms(dia, 10, 0))
            self.memoria.gestor.avisar(ms(dia, 11, 0))
            self.assertEqual(avisar.call_count, 3)  # como mucho 3 al día

    def test_resumen(self):
        self.casa_con_costumbre(dias=10)
        codigo, r, valida = self.cliente.pedir("GET", "/v1/resumen?dias=7")
        self.assertEqual((codigo, valida), (200, True))
        self.assertEqual(r["por_dia"][-1]["dia"], hoy().isoformat())
        self.assertEqual(len(r["por_dia"]), 7)
        self.assertEqual(len(r["mapa"]), 7)
        self.assertGreater(r["total"], 0)
        self.assertEqual(r["redactado"], "plantilla")
        self.assertNotIn("IA", r["texto"])
