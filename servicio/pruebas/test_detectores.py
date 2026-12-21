from datetime import date, timedelta

from hogar_cerebro import detectores as d, tiempo

from .ayuda import ms
from .base_prueba import ConServicio
from .simulacion import Z, Casa, exigencia_normal as ex

# Seis semanas que cruzan el cambio de hora de octubre (25/10/2026).
INICIO = date(2026, 10, 1)
DIAS = 42
AHORA = ms(INICIO + timedelta(days=DIAS), 12)


class Detectores(ConServicio):
    con_api = False

    def casa(self, semilla=1, dias=DIAS, inicio=INICIO):
        c = Casa(self.memoria, inicio, dias, semilla)
        c.cosa("luz.salon", "Luz del salón", "light")
        c.cosa("luz.techo", "Luz del techo", "light")
        c.cosa("tele", "Tele", "media_player")
        c.cosa("persiana.dormitorio", "Persiana del dormitorio", "cover")
        c.cosa("puerta.garaje", "Puerta del garaje", "cover", "garage")
        c.cosa("person.ana", "Ana", "person")
        c.cosa("person.luis", "Luis", "person")
        return c

    # ---------------------------------------------------------------- horas fijas
    def test_costumbre_de_laborables_y_cambio_de_hora(self):
        c = self.casa()
        for dia in c.dias_():
            if dia.weekday() < 5:
                c.poner(c.a_las(dia, 7, 30, ruido_min=12), "luz.salon", "on")
                c.poner(c.a_las(dia, 8, 15, ruido_min=10), "luz.salon", "off")
        cands = d.horas_fijas(c.guardar(AHORA), ex)
        encender = [x for x in cands if x.valor == "on"]
        self.assertEqual(len(encender), 1)
        x = encender[0]
        self.assertEqual((x.accion, x.datos["conjunto"]), ("encender", "laborables"))
        self.assertLessEqual(abs(x.datos["minuto"] - 450), 10)  # 07:30 también después del cambio de hora
        self.assertEqual(x.rutina["disparador"]["dias"], [1, 2, 3, 4, 5])
        self.assertEqual(x.rutina["condicion"], "alguien")
        self.assertGreaterEqual(x.veces, 20)

    def test_horas_al_azar_no_dan_costumbre(self):
        c = self.casa(semilla=7)
        for dia in c.dias_():
            for _ in range(2):
                h = c.azar.randint(8, 21)
                c.poner(c.a_las(dia, h, c.azar.randint(0, 59)), "luz.salon", "on")
                c.poner(c.a_las(dia, h, 40 + c.azar.randint(0, 19)), "luz.salon", "off")
        self.assertEqual([x for x in d.horas_fijas(c.guardar(AHORA), ex) if x.valor == "on"], [])

    def test_lo_que_hace_una_automatizacion_no_es_costumbre(self):
        c = self.casa()
        for dia in c.dias_():
            c.poner(c.a_las(dia, 7, 30), "luz.salon", "on", origen="automatizacion", datos={"automatizacion": "Mañanas"})
            c.poner(c.a_las(dia, 8, 30, ruido_min=10), "luz.salon", "off")
        self.assertEqual([x for x in d.horas_fijas(c.guardar(AHORA), ex) if x.valor == "on"], [])

    def test_demasiado_puntual_es_una_maquina(self):
        c = self.casa()
        for dia in c.dias_():
            c.poner(c.a_las(dia, 7, 30), "luz.salon", "on", origen="desconocido", persona=None)
            c.poner(c.a_las(dia, 8, 30, ruido_min=10), "luz.salon", "off")
        self.assertEqual([x for x in d.horas_fijas(c.guardar(AHORA), ex) if x.valor == "on"], [])

    def test_con_pocos_dias_se_calla(self):
        c = self.casa(dias=8, inicio=INICIO + timedelta(days=34))
        for dia in c.dias_():
            c.poner(c.a_las(dia, 7, 30, ruido_min=5), "luz.salon", "on")
            c.poner(c.a_las(dia, 8, 30, ruido_min=5), "luz.salon", "off")
        self.assertEqual(d.horas_fijas(c.guardar(AHORA), ex), [])

    def test_ordenes_deshechas_no_cuentan(self):
        c = self.casa()
        for dia in c.dias_():
            t = c.a_las(dia, 7, 30, ruido_min=10)
            c.poner(t, "luz.salon", "on")
            c.poner(t + 40_000, "luz.salon", "off")
        self.assertEqual(d.horas_fijas(c.guardar(AHORA), ex), [])

    def test_persiana_se_propone_cerrar_y_nunca_abrir(self):
        c = self.casa()
        for dia in c.dias_():
            c.poner(c.a_las(dia, 8, 0, ruido_min=10), "persiana.dormitorio", "open")
            c.poner(c.a_las(dia, 21, 30, ruido_min=10), "persiana.dormitorio", "closed")
            c.poner(c.a_las(dia, 8, 5, ruido_min=10), "puerta.garaje", "open")
            c.poner(c.a_las(dia, 8, 20, ruido_min=5), "puerta.garaje", "closed")
        cands = d.horas_fijas(c.guardar(AHORA), ex)
        self.assertEqual([(x.accion, x.valor) for x in cands], [("cerrar", "closed")])
        self.assertEqual(cands[0].datos["nombres"], ["Persiana del dormitorio"])

    def test_varias_cosas_a_la_vez_van_juntas(self):
        c = self.casa()
        for dia in c.dias_():
            t = c.a_las(dia, 23, 30, ruido_min=10)
            c.poner(t, "luz.salon", "off")
            c.poner(t + 20_000, "luz.techo", "off")
            c.poner(c.a_las(dia, 20, 0, ruido_min=30), "luz.salon", "on")
            c.poner(c.a_las(dia, 20, 0, ruido_min=30) + 1000, "luz.techo", "on")
        apagar = [x for x in d.horas_fijas(c.guardar(AHORA), ex) if x.accion == "apagar"]
        self.assertEqual(len(apagar), 1)
        self.assertEqual(sorted(apagar[0].datos["nombres"]), ["Luz del salón", "Luz del techo"])

    # ---------------------------------------------------------------- salir y llegar
    def presencias(self, c, dia, luis_sale=8 * 60 + 20, vuelve=19 * 60):
        c.poner(c.a_las(dia, 8, 0), "person.ana", "not_home", origen="desconocido", persona=None)
        c.poner(ms(dia, 0, luis_sale), "person.luis", "not_home", origen="desconocido", persona=None)
        c.poner(ms(dia, 0, vuelve), "person.ana", "home", origen="desconocido", persona=None)
        c.poner(ms(dia, 0, vuelve + 60), "person.luis", "home", origen="desconocido", persona=None)

    def test_al_salir_el_ultimo(self):
        c = self.casa()
        for dia in c.dias_():
            if dia.weekday() >= 5:
                continue
            sale = 8 * 60 + 20 + c.azar.randint(-40, 40)
            self.presencias(c, dia, luis_sale=sale)
            c.poner(c.a_las(dia, 7, 0), "luz.salon", "on")
            c.poner(ms(dia, 0, sale - c.azar.randint(1, 8)), "luz.salon", "off", persona="luis")
        h = c.guardar(AHORA)
        self.assertGreaterEqual(len(h.salidas), 20)
        cands = d.presencia(h, ex, llegar=False)
        self.assertEqual([(x.clase, x.accion, x.datos["nombres"]) for x in cands],
                         [("salir", "apagar", ["Luz del salón"])])
        # Nada se propone «al llegar» con estos datos.
        self.assertEqual(d.presencia(h, ex, llegar=True), [])

    def test_al_llegar_de_noche(self):
        c = self.casa()
        for dia in c.dias_():
            if dia.weekday() >= 5:
                continue
            vuelve = 19 * 60 + c.azar.randint(-20, 40)
            self.presencias(c, dia, vuelve=vuelve)
            c.poner(ms(dia, 0, vuelve + c.azar.randint(1, 6)), "luz.salon", "on")
            c.poner(ms(dia, 23, 30), "luz.salon", "off")
        cands = d.presencia(c.guardar(AHORA), ex, llegar=True)
        self.assertEqual(len(cands), 1)
        self.assertEqual((cands[0].accion, cands[0].rutina), ("encender", {"disparador": {"tipo": "llegar"},
                                                                        "condicion": "noche"}))

    # ---------------------------------------------------------------- «tras A, B»
    def test_tras_encender_la_tele_se_apaga_el_techo(self):
        c = self.casa()
        for dia in c.dias_():
            t = c.a_las(dia, 21, 0, ruido_min=60)
            c.poner(t - 40 * 60_000, "luz.techo", "on")
            c.poner(t, "tele", "on")
            c.poner(t + c.azar.randint(30, 180) * 1000, "luz.techo", "off")
            c.poner(t + 2 * 3_600_000, "tele", "off")
        cands = d.secuencias(c.guardar(AHORA), ex)
        self.assertEqual([x.partes for x in cands], [["tras|tele|on|luz.techo|off"]])
        self.assertEqual(cands[0].rutina["disparador"], {"tipo": "tras", "sujeto": "tele", "valor": "on"})

    def test_a_la_vez_es_una_escena_no_una_costumbre(self):
        c = self.casa()
        for dia in c.dias_():
            t = c.a_las(dia, 21, 0, ruido_min=60)
            c.poner(t - 40 * 60_000, "luz.techo", "on")
            c.poner(t, "tele", "on")
            c.poner(t + 1000, "luz.techo", "off")
        self.assertEqual(d.secuencias(c.guardar(AHORA), ex), [])

    def test_sin_relacion_no_hay_secuencia(self):
        c = self.casa(semilla=3)
        for dia in c.dias_():
            t = c.a_las(dia, 21, 0, ruido_min=60)
            c.poner(t, "tele", "on")
            c.poner(t + 2 * 3_600_000, "tele", "off")
            u = c.a_las(dia, 17, 0, ruido_min=240)
            c.poner(u, "luz.techo", "on")
            c.poner(u + 30 * 60_000, "luz.techo", "off")
        self.assertEqual(d.secuencias(c.guardar(AHORA), ex), [])

    # ---------------------------------------------------------------- duraciones, valores y correcciones
    def test_duracion_normal(self):
        c = self.casa()
        for dia in c.dias_():
            t = c.a_las(dia, 20, 0, ruido_min=60)
            c.poner(t, "luz.salon", "on")
            c.poner(t + c.azar.randint(30, 60) * 60_000, "luz.salon", "off")
        modelo = d.duraciones(c.guardar(AHORA))
        (_, m), = modelo.items()
        self.assertTrue(30 * 60_000 <= m["normal"] <= 60 * 60_000)
        self.assertGreaterEqual(m["limite"], m["normal"] + 60 * 60_000)

    def test_valores_normales_por_hora(self):
        import random
        azar = random.Random(2)
        filas = [(1, "temperature", ms(INICIO + timedelta(days=i), h), 21 + azar.uniform(-0.4, 0.4))
                 for i in range(20) for h in range(24)]
        modelo = d.normales(filas, Z)
        normal = modelo["1|temperature"][10]
        self.assertAlmostEqual(normal[0], 21, delta=0.3)
        self.assertTrue(d.fuera_de_lo_normal(normal, "temperature", 30))
        self.assertTrue(d.fuera_de_lo_normal(normal, "temperature", 12))
        self.assertFalse(d.fuera_de_lo_normal(normal, "temperature", 23))
        self.assertEqual(d.normales(filas[:24 * 5], Z), {})  # con 5 días no hay modelo

    def test_automatizacion_corregida_una_y_otra_vez(self):
        c = self.casa()
        for i, dia in enumerate(c.dias_()[:10]):
            t = c.a_las(dia, 22, 0)
            c.poner(t, "luz.salon", "on", origen="automatizacion", datos={"automatizacion": "Luz de noche"})
            if i % 5:
                c.poner(t + 3 * 60_000, "luz.salon", "off")
            else:
                c.poner(t + 3 * 3_600_000, "luz.salon", "off")
        cands = d.correcciones(c.guardar(AHORA))
        self.assertEqual(len(cands), 1)
        self.assertEqual((cands[0].veces, cands[0].de, cands[0].datos["automatizacion"]), (8, 10, "Luz de noche"))

    def test_automatizacion_que_nadie_corrige(self):
        c = self.casa()
        for dia in c.dias_()[:10]:
            t = c.a_las(dia, 22, 0)
            c.poner(t, "luz.salon", "on", origen="automatizacion", datos={"automatizacion": "Luz de noche"})
            c.poner(t + 3 * 3_600_000, "luz.salon", "off")
        self.assertEqual(d.correcciones(c.guardar(AHORA)), [])

    def test_rutinas_sin_uso(self):
        dia = tiempo.DIA_MS
        rutinas = [("buenas.noches", "Buenas noches", AHORA - 100 * dia), ("cine", "Cine", AHORA - 100 * dia),
                   ("nueva", "Nueva", AHORA - 10 * dia)]
        usos = {"buenas.noches": AHORA - 2 * dia}
        cands = d.rutinas_sin_uso(rutinas, usos, AHORA - 90 * dia, AHORA)
        self.assertEqual([x.partes for x in cands], [["sin_uso|cine"]])
        self.assertEqual(d.rutinas_sin_uso(rutinas, usos, AHORA - 20 * dia, AHORA), [])  # pocos datos de la app

    def test_analizar_no_repite_lo_mismo_por_hora_y_al_salir(self):
        c = self.casa()
        for dia in c.dias_():
            if dia.weekday() >= 5:
                continue
            sale = 8 * 60 + 20 + c.azar.randint(-5, 5)
            self.presencias(c, dia, luis_sale=sale)
            c.poner(c.a_las(dia, 7, 0, ruido_min=40), "luz.salon", "on")
            c.poner(ms(dia, 0, sale - 2), "luz.salon", "off", persona="luis")
        res = d.analizar(c.guardar(AHORA), ex)
        clases = sorted((x.clase, x.valor) for x in res["candidatos"])
        self.assertIn(("salir", "off"), clases)
        self.assertNotIn(("hora", "off"), clases)


class Tiempo(ConServicio):
    con_api = False

    def test_cambio_de_hora(self):
        # 25/10/2026 a las 03:00 vuelven a ser las 02:00: ese día tiene 25 horas.
        self.assertEqual(ms(date(2026, 10, 26), 0) - ms(date(2026, 10, 25), 0), 25 * 3_600_000)
        self.assertEqual(ms(date(2026, 3, 30), 0) - ms(date(2026, 3, 29), 0), 23 * 3_600_000)
        t = ms(date(2026, 10, 25), 7, 30)
        self.assertEqual(tiempo.local(t, Z).strftime("%H:%M"), "07:30")
        self.assertEqual(tiempo.dia_logico(t, Z), (date(2026, 10, 25), 450))
        # Una hora que no existe (02:30 del 29/03) no rompe nada.
        self.assertIsInstance(ms(date(2026, 3, 29), 2, 30), int)
        # Antes de las 4 de la mañana es todavía «el día anterior».
        self.assertEqual(tiempo.dia_logico(ms(date(2026, 10, 26), 1, 0), Z), (date(2026, 10, 25), 25 * 60))
