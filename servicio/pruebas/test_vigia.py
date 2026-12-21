"""La red: lo que se lee de AdGuard, lo que se avisa y lo que se bloquea. Casa y consultas inventadas."""

import json
import stat
from datetime import datetime
from unittest import mock

from hogar_cerebro import adguard, almacen, empresas, tiempo, vigia
from hogar_cerebro.adguard import ClienteAdGuard, ConfiguracionAdGuard
from hogar_cerebro.ha import ClienteHA, SinPermiso
from hogar_cerebro.validacion import Invalido

from .adguard_falso import CONTRASENA, USUARIO, AdGuardFalso, casa_de_ejemplo, ficha
from .base_prueba import ConServicio
from .ha_falso import TOKEN, HaFalso, estado

DIA, HORA = tiempo.DIA_MS, vigia.HORA_MS
TELE, ROBOT, CAMARA, ENCHUFE, HUE, UMBREL, MOVIL = (f"0200000000{n}" for n in ("11", "12", "13", "14", "10", "02", "30"))
ROUTER = "ip-192-168-50-1"
# Un mediodía fijo y reciente: ni la hora del resumen ni el cambio de día dependen de cuándo se pruebe.
AHORA = int(datetime.now(tiempo.zona("Europe/Madrid")).replace(hour=12, minute=0, second=0, microsecond=0).timestamp() * 1000)


class ConAdGuard(ConServicio):
    def setUp(self):
        super().setUp()
        p = mock.patch("hogar_cerebro.ha.ip_permitida", return_value=True)   # las pruebas van por 127.0.0.1
        p.start()
        self.addCleanup(p.stop)
        self.ad = AdGuardFalso().arrancar()
        self.addCleanup(self.ad.server_close)
        self.addCleanup(self.ad.shutdown)
        self.v = self.memoria.vigia
        self.cli = ClienteAdGuard(f"http://127.0.0.1:{self.ad.server_address[1]}", USUARIO, CONTRASENA)
        self.v._cliente_fijo = self.cli
        self.avisos = []
        self.memoria.avisar = lambda d: self.avisos.append(d) or True
        self.equipos = {}
        self.memoria.conector.equipos = lambda: self.equipos

    def elegir(self, *vigilados, **cambios):
        lista = self.v.lista(AHORA)["aparatos"]
        self.v.configurar([{"id": a["id"], "tipo": cambios.get(a["id"], a["tipo"]), "vigilado": a["id"] in vigilados,
                            "protegido": a["protegido"]} for a in lista])

    def casa(self, *vigilados):
        casa_de_ejemplo(self.ad, AHORA)
        self.v.vuelta(AHORA)
        self.elegir(*vigilados)
        self.v.vuelta(AHORA)

    def aviso(self, tipo):
        return [(a["aparato"], a["dominio"]) for a in self.v.lista(AHORA)["avisos"] if a["tipo"] == tipo]


class Leer(ConAdGuard):
    def test_no_se_lee_nada_hasta_elegir_y_luego_solo_lo_elegido(self):
        casa_de_ejemplo(self.ad, AHORA)
        self.v.vuelta(AHORA)
        self.assertFalse([p for p in self.ad.peticiones if "querylog" in p])
        self.elegir(ROBOT)
        self.v.vuelta(AHORA)
        pedidas = [p for p in self.ad.peticiones if "querylog" in p]
        self.assertTrue(pedidas)
        self.assertTrue(all("%22192.168.50.12%22" in p for p in pedidas))

    def test_un_movil_no_se_vigila_aunque_se_pida(self):
        self.casa(MOVIL, ROBOT)
        self.assertFalse([p for p in self.ad.peticiones if "50.30" in p])
        self.assertFalse(next(a for a in self.v.lista(AHORA)["aparatos"] if a["id"] == MOVIL)["vigilado"])
        with self.memoria.base.leer() as c:
            self.assertNotIn(("example.org",), c.execute("SELECT dominio FROM red_horas").fetchall())

    def test_suma_bien_por_paginas_y_no_cuenta_dos_veces(self):
        self.ad.clientes = [ficha("Robot", "192.168.50.12", "02:00:00:00:00:12")]
        self.v.vuelta(AHORA)
        self.elegir(ROBOT)
        for i in range(1203):   # tres páginas, varias en el mismo milisegundo
            self.ad.consulta("192.168.50.12", "eu.roborock.com", AHORA - 5000, extra_ns=i)
        self.v.vuelta(AHORA)
        self.v.vuelta(AHORA)
        self.assertEqual(self.v.ficha(ROBOT, 7, AHORA)["consultas"], 1203)
        self.ad.consulta("192.168.50.12", "eu.roborock.com", AHORA - 5000, extra_ns=1203)
        self.v.vuelta(AHORA)
        self.assertEqual(self.v.ficha(ROBOT, 7, AHORA)["consultas"], 1204)

    def test_solo_vale_la_ip_exacta(self):
        self.ad.clientes = [ficha("Robot", "192.168.50.12", "02:00:00:00:00:12")]
        self.v.vuelta(AHORA)
        self.elegir(ROBOT)
        self.ad.consulta("192.168.50.99", "192.168.50.12", AHORA)   # otro equipo pregunta por ese texto
        self.v.vuelta(AHORA)
        self.assertEqual(self.v.ficha(ROBOT, 7, AHORA)["consultas"], 0)

    def test_si_la_ip_es_ahora_de_otro_equipo_no_se_lee(self):
        self.equipos = {MOVIL: {"ip": "192.168.50.12", "conectado": True}}
        self.casa(ROBOT)
        self.assertFalse([p for p in self.ad.peticiones if "querylog" in p])
        self.assertEqual(next(a for a in self.v.lista(AHORA)["aparatos"] if a["id"] == ROBOT)["estado"], "direccion")

    def test_ficha(self):
        self.casa(TELE)
        f = self.v.ficha(TELE, 7, AHORA)
        grupos = {g["nombre"]: g for g in f["grupos"]}
        self.assertEqual(grupos["Netflix"]["para"], "Vídeo")
        self.assertEqual(grupos["Samsung · publicidad"]["bloqueadas"], grupos["Samsung · publicidad"]["consultas"])
        self.assertEqual(sum(f["horas"]), f["consultas"])
        self.assertEqual(len(f["horas"]), 24)
        self.assertIsNone(self.v.ficha(MOVIL, 7, AHORA))

    def test_dejar_de_vigilar_borra_lo_suyo(self):
        self.casa(ROBOT, TELE)
        self.elegir(TELE)
        with self.memoria.base.leer() as c:
            for t in ("red_horas", "red_destinos", "red_avisos"):
                self.assertEqual(c.execute(f"SELECT COUNT(*) FROM {t} WHERE aparato=?", (ROBOT,)).fetchone()[0], 0)

    def test_noche_y_borrar_todo(self):
        self.casa(ROBOT)
        with self.memoria.base.escribir() as c:
            c.execute("INSERT INTO red_horas VALUES(?, ?, 'viejo.com', 1, 0)", (ROBOT, AHORA - 100 * DIA))
        self.v.noche()
        with self.memoria.base.leer() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM red_horas WHERE dominio='viejo.com'").fetchone()[0], 0)
        with self.memoria.base.escribir() as c:
            almacen.borrar(c, "todo", True, self.memoria.zona())
        with self.memoria.base.leer() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM red_horas").fetchone()[0], 0)

    def consultas(self, cual):
        return self.v.ficha(cual, 7, AHORA)["consultas"]

    def pedidas(self, ip):
        return len([p for p in self.ad.peticiones if f"%22{ip}%22" in p])

    def test_uno_que_falla_siempre_no_para_a_los_demas(self):
        self.ad.rotas = {"192.168.50.12"}   # el robot, en medio
        self.casa(CAMARA, ROBOT, TELE)
        self.assertEqual([a["id"] for a in self.v._vigilados()].index(ROBOT), 1)
        self.assertEqual(self.v.estado, "conectado")
        self.assertGreater(self.consultas(CAMARA), 0)
        self.assertGreater(self.consultas(TELE), 0)
        self.assertEqual(self.consultas(ROBOT), 0)
        self.assertEqual(self.v.sin_leer(), ["Robot"])
        self.assertEqual({a["id"]: a["estado"] for a in self.v.lista(AHORA)["aparatos"]}[ROBOT], "no se lee")
        # Vueltas cada 5 minutos durante un día: los demás se leen siempre; él, a los 5, 10, 20, 40… minutos y luego cada 6 horas.
        robot, tele = self.pedidas("192.168.50.12"), self.pedidas("192.168.50.11")
        for i in range(1, 289):
            self.v.vuelta(AHORA + i * 300_000)
        self.assertEqual(self.pedidas("192.168.50.12") - robot, 9)
        self.assertEqual(self.pedidas("192.168.50.11") - tele, 288)
        # Cuando vuelve, se lee entero lo que faltaba y deja de salir.
        self.ad.rotas = set()
        self.v.vuelta(AHORA + DIA + 6 * HORA)
        self.assertGreater(self.consultas(ROBOT), 0)
        self.assertEqual(self.v.sin_leer(), [])

    def test_si_deja_de_mirarse_ya_no_falla(self):
        self.ad.rotas = {"192.168.50.12"}
        self.casa(ROBOT, TELE)
        self.elegir(TELE)
        self.assertEqual(self.v.sin_leer(), [])
        self.v.vuelta(AHORA)
        self.assertEqual(self.v._fallos, {})

    def test_contrasena_mala_no_insiste(self):
        self.v._cliente_fijo = ClienteAdGuard(f"http://127.0.0.1:{self.ad.server_address[1]}", USUARIO, "otra")
        with self.assertRaises(SinPermiso):
            self.v.vuelta(AHORA)
        self.v.start()
        import time
        time.sleep(0.5)
        self.assertEqual(self.v.estado, "sin permiso")
        n = len(self.ad.peticiones)
        self.assertEqual(self.cliente.pedir("GET", "/v1/red/servicios")[0], 409)
        self.assertEqual(len(self.ad.peticiones), n)


class Avisar(ConAdGuard):
    def test_casa_de_ejemplo(self):
        self.casa(ROBOT, CAMARA, TELE, HUE)
        self.assertEqual(self.aviso("amenaza"), [(ROBOT, "ejemplo-peligroso.com")])
        self.assertEqual(self.aviso("nuevo"), [(CAMARA, "ejemplo-raro.com")])
        self.assertEqual(self.aviso("mucho") + self.aviso("poco"), [])
        # La amenaza, al móvil ya; lo demás, la primera semana solo en la app.
        self.assertEqual([(a["titulo"], a["categoria"]) for a in self.avisos], [("Robot: destino peligroso", "red")])
        self.v.vuelta(AHORA + 1000)
        self.assertEqual(len(self.avisos), 1)

    def test_resumen_una_vez_al_dia_tras_la_primera_semana(self):
        self.casa(CAMARA)
        self.memoria.base.poner_ajuste("red_desde", AHORA - 8 * DIA)
        self.v.vuelta(AHORA)
        self.v.vuelta(AHORA + 60_000)
        self.assertEqual([(a["cuerpo"], a["categoria"]) for a in self.avisos], [("Cámara de la entrada: destino nuevo", "red")])

    def test_de_noche_no_hay_resumen(self):
        self.casa(CAMARA)
        self.memoria.base.poner_ajuste("red_desde", AHORA - 8 * DIA)
        self.v._resumen_del_dia(AHORA + 11 * HORA)
        self.assertEqual(self.avisos, [])

    def aparato(self, dias, por_hora=10):
        self.ad.clientes = [ficha("Cámara", "192.168.50.13", "02:00:00:00:00:13")]
        self.v.vuelta(AHORA)
        self.elegir(CAMARA)
        for d in dias:
            for h in range(24):
                for i in range(por_hora):
                    self.ad.consulta("192.168.50.13", "api.aqara.com", AHORA - d * DIA - h * HORA - i * 1000)

    def test_sin_una_semana_no_se_avisa(self):
        self.aparato(range(5))
        self.ad.consulta("192.168.50.13", "raro.com", AHORA)
        self.v.vuelta(AHORA)
        self.assertEqual(self.v.lista(AHORA)["avisos"], [])
        self.assertEqual(self.v.lista(AHORA)["aparatos"][0]["estado"], "aprendiendo")

    def test_lo_que_se_explica_solo_no_avisa(self):
        self.aparato(range(14))
        for d in ("pool.ntp.org", "s3.amazonaws.com", "cdn.aqara.cn"):   # hora, nube y su propia marca
            self.ad.consulta("192.168.50.13", d, AHORA)
        self.v.vuelta(AHORA)
        self.assertEqual(self.v.lista(AHORA)["avisos"], [])
        self.ad.consulta("192.168.50.13", "graph.facebook.com", AHORA + 1)   # conocida, pero nada que ver con una cámara
        self.v.vuelta(AHORA + 1)
        self.assertEqual(self.aviso("nuevo"), [(CAMARA, "facebook.com")])

    def test_es_normal(self):
        self.casa(CAMARA)
        n = self.v.lista(AHORA)["avisos"][0]["n"]
        self.assertEqual(self.cliente.pedir("POST", "/v1/red/normal", {"n": n})[0], 200)
        self.v.vuelta(AHORA)
        self.assertEqual(self.v.lista(AHORA)["avisos"], [])
        self.assertEqual(self.cliente.pedir("POST", "/v1/red/normal", {"n": 999})[0], 404)

    def test_mucho_mas_de_lo_normal(self):
        self.aparato(range(1, 14))
        for i in range(1500):
            self.ad.consulta("192.168.50.13", "api.aqara.com", AHORA - i * 1000)
        self.v.vuelta(AHORA)
        self.assertEqual(self.aviso("mucho"), [(CAMARA, None)])
        self.assertEqual(next(a for a in self.v.lista(AHORA)["avisos"])["normal"], 240)

    def test_insistir_en_algo_bloqueado_no_es_mucho(self):
        self.aparato(range(14))
        for i in range(3000):
            self.ad.consulta("192.168.50.13", "api.aqara.com", AHORA - i * 1000, "FilteredBlackList", 0)
        self.v.vuelta(AHORA)
        self.assertEqual(self.aviso("mucho"), [])

    def test_casi_no_pregunta_solo_si_estaba_encendido(self):
        self.aparato(range(1, 14))
        self.v.vuelta(AHORA)
        self.assertEqual(self.aviso("poco"), [])
        with self.memoria.base.escribir() as c:
            for h in range(24):
                c.execute("INSERT OR IGNORE INTO red_presencia VALUES(?, ?)", (CAMARA, AHORA - h * HORA))
        self.v.vuelta(AHORA)
        self.assertEqual(self.aviso("poco"), [(CAMARA, None)])

    def test_no_poder_leerlo_no_es_que_calle(self):
        self.aparato(range(1, 14))
        self.v.vuelta(AHORA)
        self.ad.rotas = {"192.168.50.13"}
        with self.memoria.base.escribir() as c:
            for h in range(24):
                c.execute("INSERT OR IGNORE INTO red_presencia VALUES(?, ?)", (CAMARA, AHORA - h * HORA))
        self.v.vuelta(AHORA)
        self.assertEqual(self.aviso("poco"), [])

    def test_si_callan_todos_no_es_culpa_suya(self):
        self.casa(ROBOT, CAMARA, HUE)
        luego = AHORA + 2 * DIA
        with self.memoria.base.escribir() as c:
            for a in (ROBOT, CAMARA, HUE):
                for h in range(24):
                    c.execute("INSERT OR IGNORE INTO red_presencia VALUES(?, ?)", (a, luego - h * HORA))
        self.v.revisar(luego)
        self.assertEqual([a for a in self.v.lista(luego)["avisos"] if a["tipo"] == "poco"], [])


class Frenar(ConAdGuard):
    def pedir(self, aparato, poner=True, **que):
        return self.cliente.pedir("POST", "/v1/red/bloquear", {"aparato": aparato, "bloquear": poner, "confirmado": True, **que})[:2]

    def test_dominio_ida_y_vuelta_sin_tocar_lo_demas(self):
        self.casa(TELE)
        antes = list(self.ad.reglas)
        self.assertEqual(self.pedir(TELE, dominio="samsungads.com")[0], 200)
        self.assertEqual(self.ad.reglas, antes + ["||samsungads.com^$client='Tele del salón'"])
        self.pedir(TELE, dominio="samsungads.com")
        self.assertEqual(len(self.ad.reglas), 3)
        self.assertEqual(self.v.ficha(TELE, 7, AHORA)["bloqueos"]["dominios"], ["samsungads.com"])
        self.assertEqual(self.pedir(TELE, False, dominio="samsungads.com")[0], 200)
        self.assertEqual(self.ad.reglas, antes)

    def test_ocupado_leyendo_dice_que_no_y_no_se_aplica_despues(self):
        self.casa(TELE)
        reglas = list(self.ad.reglas)
        with mock.patch.object(vigia, "ESPERA_BLOQUEO", 0.05), self.v._cerrojo:
            with self.assertRaisesRegex(vigia.NoSePuede, "ocupado"):
                self.v.bloquear(TELE, "cdn.samsungcloud.com", None, True)
        self.assertEqual(self.ad.reglas, reglas)
        self.v.bloquear(TELE, "cdn.samsungcloud.com", None, True)   # y al terminar, sí
        self.assertNotEqual(self.ad.reglas, reglas)

    def test_servicio_conserva_la_ficha_y_lo_general(self):
        self.casa(TELE)
        original = dict(next(c for c in self.ad.clientes if c["name"] == "Tele del salón"))
        self.assertEqual(self.pedir(TELE, servicio="youtube")[0], 200)
        nueva = next(c for c in self.ad.clientes if c["name"] == "Tele del salón")
        self.assertEqual(nueva, {**original, "use_global_blocked_services": False, "blocked_services": ["tiktok", "youtube"]})
        self.assertEqual(self.pedir(TELE, servicio="inventado"), (409, {"error": "no existe"}))

    def test_lo_protegido_no_se_frena(self):
        self.casa(TELE, HUE)
        for cual in (HUE, UMBREL, ROUTER):
            self.assertEqual(self.pedir(cual, dominio="ejemplo.com"), (409, {"error": "protegido"}))
        # El router y el Umbrel siguen protegidos aunque se pida lo contrario; y el router, por su dirección.
        self.v.configurar([{"id": UMBREL, "tipo": "servidor", "vigilado": True, "protegido": False},
                           {"id": ROUTER, "tipo": "enchufe", "vigilado": True, "protegido": False}])
        for cual in (UMBREL, ROUTER):
            self.assertEqual(self.pedir(cual, dominio="ejemplo.com"), (409, {"error": "protegido"}))
        self.assertEqual(self.ad.escrituras, [])

    def test_sin_confirmar_no_hay_bloqueo(self):
        casa_de_ejemplo(self.ad, AHORA)
        self.v.vuelta(AHORA)
        self.assertEqual(self.pedir(TELE, dominio="ejemplo.com"), (409, {"error": "sin confirmar"}))
        self.elegir(TELE)
        self.assertEqual(self.pedir(ROBOT, dominio="ejemplo.com"), (409, {"error": "sin vigilar"}))
        for malo in ({"dominio": "a.com", "confirmado": False}, {"dominio": "a.com^$important"}, {"dominio": "com"}, {},
                     {"dominio": "a.com", "servicio": "youtube"}, {"dominio": "a.com\n||b.com"}):
            self.assertEqual(self.pedir(TELE, **malo)[0], 400, malo)
        self.assertEqual(self.ad.escrituras, [])

    def test_si_no_queda_puesto_se_dice(self):
        self.casa(TELE)
        self.ad.se_pierde = True
        self.assertEqual(self.pedir(TELE, dominio="ejemplo.com"), (409, {"error": "sin comprobar"}))

    def test_nombres_con_comillas(self):
        self.assertEqual(vigia.regla("a.com", "Tele, de 'Ana'|x"), r"||a.com^$client='Tele\, de \'Ana\'\|x'")
        with self.assertRaises(vigia.NoSePuede):
            vigia.regla("a.com", "Tele\n||b.com^")


class Piezas(ConAdGuard):
    def test_puerta_unica(self):
        for metodo, ruta in (("GET", "/control/querylog"), ("GET", "/control/querylog?search=%22%22&limit=500"),
                             ("GET", "/control/querylog?limit=500"), ("POST", "/control/clients/delete"),
                             ("POST", "/control/protection"), ("GET", "/control/status")):
            with self.assertRaises(PermissionError):
                self.cli._pedir(metodo, ruta)

    def test_configuracion(self):
        c = ConfiguracionAdGuard(self.carpeta)
        c.guardar("http://192.168.50.2:8095", "ana", "secreta")
        self.assertEqual(stat.S_IMODE(c.ruta.stat().st_mode), 0o600)
        c.guardar("http://192.168.50.2:8095", "ana", "")
        self.assertEqual(c.leer()[2], "secreta")
        with self.assertRaises(Invalido):   # la contraseña no viaja a otra dirección
            c.guardar("http://192.168.50.3:8095", "ana", "")
        with self.assertRaises(Invalido):
            c.guardar("http://", "ana", "x")

    def test_principal_y_horas(self):
        for nombre, esperado in (("a.b.samsung.com.", "samsung.com"), ("x.tienda.co.uk", "tienda.co.uk"), ("co.uk", None),
                                 ("1.0.168.192.in-addr.arpa", None), ("robot.local", None), ("localhost", None)):
            self.assertEqual(empresas.principal(nombre), esperado)
        self.assertEqual(adguard.ns("2026-12-21T12:00:00.5+01:00"), adguard.ns("2026-12-21T11:00:00.500000000Z"))
        self.assertIsNone(adguard.ns("ayer"))

    def test_tipos(self):
        for nombre, tipo in (("Umbrel", "servidor"), ("iPad de la pared", "tableta"), ("MacBook", "ordenador"), ("SwitchBot Hub", "puente"),
                             ("Apple TV", "tele"), ("Conchita", "robot"), ("Cosa", "otro"), ("Nintendo Switch", "consola")):
            self.assertEqual(vigia.proponer_tipo(nombre), tipo, nombre)

    def nace(self, nombre):
        """Tipo, protegido y propuesto con los que aparece por primera vez un equipo con ese nombre."""
        self.ad.clientes = [ficha(nombre, "192.168.50.40", "02:00:00:00:00:40")]
        self.v.vuelta(AHORA)
        a = self.v.lista(AHORA)["aparatos"][0]
        self.ad.clientes = []
        self.v.vuelta(AHORA)
        return a["tipo"], a["protegido"], a["propuesto"]

    def test_la_pasarela_de_la_caldera_no_es_el_router(self):
        self.assertEqual(self.nace("Vaillant (pasarela)"), ("clima", True, True))
        self.assertEqual(self.nace("Pasarela del jardín"), ("puente", True, True))
        self.assertEqual(self.nace("Router del salón"), ("router", True, False))

    def test_lo_que_no_se_sabe_que_es_nace_protegido(self):
        for nombre in ("Biblioteca", "Buhardilla 2", "Terraza (Marca)"):   # altavoces con el nombre del cuarto
            self.assertEqual(self.nace(nombre), ("otro", True, False), nombre)
        self.assertEqual(self.nace("Enchufe de la terraza"), ("enchufe", False, True))

    def test_gw_con_numero_es_un_puente(self):
        for nombre in ("Marca (gw2)", "gw-3", "GW 1"):
            self.assertEqual(self.nace(nombre), ("puente", True, True), nombre)
        self.assertEqual(self.nace("Gwen"), ("otro", True, False))

    def test_lo_desconocido_se_puede_desproteger_en_casa(self):
        self.ad.clientes = [ficha("Biblioteca", "192.168.50.40", "02:00:00:00:00:40")]
        self.v.vuelta(AHORA)
        self.v.configurar([{"id": "020000000040", "tipo": "enchufe", "vigilado": True, "protegido": False}])
        self.v.vuelta(AHORA)
        a = self.v.lista(AHORA)["aparatos"][0]
        self.assertEqual((a["tipo"], a["protegido"]), ("enchufe", False))

    def test_equipos_del_router(self):
        ha = HaFalso()
        ha.server_close()
        lineas = json.dumps([estado("device_tracker.a", "home", {"mac": "02-00-00-00-00-12", "ip": "192.168.50.12", "host_name": "x"}),
                             estado("device_tracker.movil", "home", {"latitude": 1})]).encode()
        import io
        cliente = ClienteHA("http://192.168.50.2:8123", TOKEN)
        con = mock.Mock()
        with mock.patch.object(ClienteHA, "_pedir", return_value=(con, io.BytesIO(lineas))):
            self.assertEqual(cliente.equipos(), {ROBOT: {"ip": "192.168.50.12", "conectado": True}})

    def test_api(self):
        self.casa(ROBOT)
        codigo, d, firmada = self.cliente.pedir("GET", "/v1/red")
        self.assertEqual((codigo, firmada, d["estado"], d["confirmado"]), (200, True, "conectado", True))
        self.assertEqual(self.cliente.pedir("GET", f"/v1/red/aparato?id={ROBOT}&dias=7")[1]["nombre"], "Robot")
        self.assertEqual(self.cliente.pedir("GET", f"/v1/red/aparato?id={MOVIL}")[0], 404)
        self.assertEqual(self.cliente.pedir("GET", "/v1/red/aparato?id=../x")[0], 400)
        self.assertEqual(len(self.cliente.pedir("GET", "/v1/red/servicios")[1]["servicios"]), 3)
