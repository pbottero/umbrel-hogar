import json
import tempfile
import time
import uuid
from pathlib import Path
from unittest import mock

from hogar_cerebro import almacen, base, validacion

from .ayuda import ZONA, catalogo, registro_casa
from .base_prueba import ConServicio


def ahora():
    return int(time.time() * 1000)


class Registros(ConServicio):
    def contar(self, sql="SELECT COUNT(*) FROM registros", p=()):
        with self.memoria.base.leer() as c:
            return c.execute(sql, p).fetchone()[0]

    def test_duplicados_por_id(self):
        r = registro_casa("luz.salon", "on", ahora() - 1000)
        for _ in range(2):
            codigo, datos, _ = self.cliente.pedir("POST", "/v1/registros", {"registros": [r]})
            self.assertEqual(codigo, 200)
            self.assertEqual(datos["recibidos"], [r["id"]])  # también los que ya tenía
        self.assertEqual(self.contar(), 1)

    def test_id_en_mayusculas_y_minusculas_es_el_mismo(self):
        r = registro_casa("luz.salon", "on", ahora() - 1000, grupo="uso")
        r["grupo"] = "uso"
        r2 = dict(r, id=r["id"].upper())
        self.memoria.registros({"registros": [r, r2]})
        self.assertEqual(self.contar(), 1)

    def test_rechazados_con_motivo(self):
        malos = [{"id": "abc"}, dict(registro_casa("x", "on", ahora()), grupo="otro"),
                 dict(registro_casa("x", "on", ahora()), datos={"t": "x" * 3000}),
                 dict(registro_casa("x", "on", ahora() + 3 * 86400000)),
                 dict(registro_casa("x", "on", ahora()), sujeto={"clave": "x", "entidad": "no vale"}),
                 dict(registro_casa("x", "on", ahora()), ok="si")]
        codigo, datos, _ = self.cliente.pedir("POST", "/v1/registros", {"registros": malos})
        self.assertEqual(codigo, 200)
        self.assertEqual(len(datos["rechazados"]), 6)
        self.assertTrue(all(x["motivo"] for x in datos["rechazados"]))
        self.assertEqual(self.contar(), 0)

    def test_textos_limpios_y_campos_desconocidos(self):
        r = registro_casa("luz\u202e.salon", "on", ahora(), nombre="Luz\x00 del salón\u200f", desconocido=1)
        self.memoria.registros({"registros": [r]})
        with self.memoria.base.leer() as c:
            self.assertEqual(c.execute("SELECT clave, nombre FROM sujetos").fetchone(), ("luz.salon", "Luz del salón"))

    def test_casa_repetida_de_dos_aparatos(self):
        h = ahora() - 600_000
        a = registro_casa("luz.salon", "on", h, origen="desconocido")
        b = registro_casa("luz.salon", "on", h + 60_000, origen="mano", persona="ana",
                          aparato={"id": "aparato-ipad-1", "nombre": "iPad", "tipo": "ipad"})
        self.memoria.registros({"registros": [a, b]})
        self.assertEqual(self.contar(), 1)
        with self.memoria.base.leer() as c:
            self.assertEqual(c.execute("SELECT origen, persona FROM registros").fetchone(), ("mano", "ana"))

    def test_casa_con_otro_valor_en_medio_no_se_junta(self):
        h = ahora() - 600_000
        self.memoria.registros({"registros": [registro_casa("luz.salon", "on", h),
                                              registro_casa("luz.salon", "off", h + 30_000),
                                              registro_casa("luz.salon", "on", h + 60_000)]})
        self.assertEqual(self.contar(), 3)
        with self.memoria.base.leer() as c:
            self.assertEqual(c.execute("SELECT valor FROM estados").fetchone()[0], "on")

    def test_casa_a_mas_de_120_s_no_se_junta(self):
        h = ahora() - 600_000
        self.memoria.registros({"registros": [registro_casa("luz.salon", "on", h),
                                              registro_casa("luz.salon", "on", h + 121_000)]})
        self.assertEqual(self.contar(), 2)

    def test_union_orden_y_resultado_por_contexto(self):
        h = ahora() - 600_000
        ctx = "01JF0000000000000000000000"
        orden = {"id": str(uuid.uuid4()), "hora": h, "zona": ZONA, "grupo": "orden", "accion": "encender",
                 "sujeto": {"clave": "luz.salon", "entidad": "light.salon"}, "valor": "on", "origen": "voz",
                 "contexto": ctx, "persona": "luis"}
        casa = registro_casa("light.salon", "on", h + 400, origen="mano", entidad="light.salon", contexto=ctx)
        self.memoria.registros({"registros": [casa]})
        self.memoria.registros({"registros": [orden]})
        with self.memoria.base.leer() as c:
            fila = c.execute("SELECT causa, origen, persona FROM registros WHERE grupo='casa'").fetchone()
        self.assertEqual(fila, (orden["id"], "voz", "luis"))

    def test_union_orden_y_resultado_por_tiempo(self):
        h = ahora() - 600_000
        orden = {"id": str(uuid.uuid4()), "hora": h, "zona": ZONA, "grupo": "orden", "accion": "apagar",
                 "sujeto": {"clave": "luz.salon"}, "valor": "off", "origen": "widget"}
        lejos = registro_casa("luz.salon", "off", h + 200_000, origen="desconocido")
        cerca = registro_casa("luz.salon", "off", h + 3_000, origen="desconocido")
        self.memoria.registros({"registros": [orden, lejos, cerca]})
        with self.memoria.base.leer() as c:
            filas = dict(c.execute("SELECT hora, causa FROM registros WHERE grupo='casa'").fetchall())
        self.assertEqual(filas[h + 3_000], orden["id"])
        self.assertIsNone(filas[h + 200_000])

    def test_fusion_de_sujeto_por_entidad(self):
        """Lo que llega de Home Assistant con su entidad se junta con la clave portátil del catálogo."""
        h = ahora() - 600_000
        self.memoria.ingresar_ha([("registro", {"clave": "light.salon", "entidad": "light.salon", "nombre": "Salón",
                                                "tipo": "light", "clase": None},
                                   {"id": str(uuid.uuid4()), "hora": h, "zona": None, "aparato": None, "persona": None,
                                    "grupo": "casa", "accion": "cambiar", "sujeto": None, "valor": "on", "antes": None,
                                    "origen": "desconocido", "causa": None, "contexto": None, "ok": None, "ms": None,
                                    "datos": None})])
        catalogo(self.memoria, [("Luz del salón (Salón)", "Luz del salón", "light", "light.salon")])
        with self.memoria.base.leer() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM sujetos").fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT clave, en_catalogo FROM sujetos").fetchone(),
                             ("Luz del salón (Salón)", 1))
        # Lo siguiente de Home Assistant ya cae en la misma cosa.
        with self.memoria.base.escribir() as c:
            sid = almacen.sujeto_id(c, {"clave": "light.salon", "entidad": "light.salon"})
        with self.memoria.base.leer() as c:
            self.assertEqual(c.execute("SELECT id FROM sujetos").fetchone()[0], sid)

    def test_fusion_cuando_la_clave_existia_antes(self):
        h = ahora() - 600_000
        self.memoria.registros({"registros": [registro_casa("Lámpara", "on", h)]})
        self.memoria.ingresar_ha([("medida", {"clave": "light.lampara", "entidad": "light.lampara"}, "brightness", h, 50)])
        catalogo(self.memoria, [("Lámpara", "Lámpara", "light", "light.lampara")])
        with self.memoria.base.leer() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM sujetos").fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM medidas").fetchone()[0], 1)

    def test_medidas(self):
        h = ahora()
        r = self.memoria.registros({"medidas": [{"sujeto": "termo", "metrica": "temperature", "hora": h, "valor": 21.5},
                                                {"sujeto": "termo", "metrica": "temperature", "hora": h, "valor": 21.5},
                                                {"sujeto": "termo", "metrica": "otra", "hora": h, "valor": 1},
                                                {"sujeto": "termo", "metrica": "humidity", "hora": h, "valor": float("nan")}]})
        self.assertEqual(r["medidas"], 1)

    def test_respuestas_propias_no_se_duplican(self):
        r = dict(registro_casa("sug", "si", ahora()), grupo="propuesta", datos={"fuente": "memoria"})
        self.memoria.registros({"registros": [r]})
        self.assertEqual(self.contar(), 0)

    def test_zona_de_los_registros(self):
        r = registro_casa("luz", "on", ahora())
        r["zona"] = "America/Bogota"
        self.memoria.registros({"registros": [r]})
        self.assertEqual(str(self.memoria.zona()), "America/Bogota")
        r2 = dict(registro_casa("luz", "off", ahora()), zona="../../etc/passwd")
        self.memoria.registros({"registros": [r2]})
        self.assertEqual(str(self.memoria.zona()), "America/Bogota")


class Borrado(ConServicio):
    def setUp(self):
        super().setUp()
        from datetime import date
        from .ayuda import ms
        self.dia = date(2026, 12, 10)
        eventos = [registro_casa("luz", "on", ms(self.dia, 10), persona="ana",
                                 aparato={"id": "aparato-a-1", "nombre": "A", "tipo": "iphone"}),
                   registro_casa("luz", "off", ms(self.dia, 23, 59), persona="luis"),
                   registro_casa("tele", "on", ms(date(2026, 12, 11), 0, 5), persona="ana"),
                   registro_casa("person.ana", "home", ms(date(2026, 12, 12), 9), tipo="person")]
        self.memoria.registros({"registros": eventos})
        self.memoria.registros({"medidas": [{"sujeto": "termo", "metrica": "temperature", "hora": ms(self.dia, 12), "valor": 20}]})

    def test_hace_falta_confirmar_y_una_sola_cosa(self):
        self.assertEqual(self.cliente.pedir("POST", "/v1/borrar", {"todo": True})[0], 400)
        self.assertEqual(self.cliente.pedir("POST", "/v1/borrar", {"todo": True, "dia": "2026-12-10",
                                                                    "confirmar": "BORRAR"})[0], 400)
        self.assertEqual(self.cliente.pedir("POST", "/v1/borrar", {"dia": "2026-13-40", "confirmar": "BORRAR"})[0], 400)

    def test_por_dia(self):
        codigo, datos, valida = self.cliente.pedir("POST", "/v1/borrar", {"dia": "2026-12-10", "confirmar": "BORRAR"})
        self.assertEqual((codigo, datos, valida), (200, {"borrados": 3}, True))

    def test_por_persona(self):
        _, datos, _ = self.cliente.pedir("POST", "/v1/borrar", {"persona": "ana", "confirmar": "BORRAR"})
        self.assertEqual(datos, {"borrados": 2})
        _, datos, _ = self.cliente.pedir("POST", "/v1/borrar", {"persona": "person.ana", "confirmar": "BORRAR"})
        self.assertEqual(datos, {"borrados": 1})

    def test_por_aparato_y_todo(self):
        _, datos, _ = self.cliente.pedir("POST", "/v1/borrar", {"aparato": "aparato-a-1", "confirmar": "BORRAR"})
        self.assertEqual(datos, {"borrados": 1})
        _, datos, _ = self.cliente.pedir("POST", "/v1/borrar", {"todo": True, "confirmar": "BORRAR"})
        self.assertEqual(datos, {"borrados": 4})
        with self.memoria.base.leer() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM sujetos").fetchone()[0], 0)

    def test_las_copias_viejas_se_quitan(self):
        copias = self.memoria.ajustes.carpeta_copias
        self.memoria.base.copiar(copias)
        vieja = next(copias.glob("memoria-*.sqlite"))
        self.cliente.pedir("POST", "/v1/borrar", {"todo": True, "confirmar": "BORRAR"})
        time.sleep(0.5)
        self.assertFalse(vieja.exists())


class BorradoCompleto(ConServicio):
    """B1: borrar una persona o un aparato no deja su rastro en ninguna tabla ni en las copias."""
    con_api = False

    def setUp(self):
        super().setUp()
        from datetime import date
        from .ayuda import ms
        dia = date(2026, 12, 10)
        movil = {"id": "aparato-movil-de-ana", "nombre": "iPhone de Ana", "tipo": "iphone"}
        self.memoria.registros({"registros": [
            registro_casa("luz", "on", ms(dia, 10), persona="ana", aparato=movil),
            registro_casa("lampara.ana", "on", ms(dia, 11), persona="ana", aparato=movil, nombre="Lámpara de Ana"),
            registro_casa("luz", "off", ms(dia, 23), persona="luis"),
            registro_casa("person.ana", "home", ms(dia, 9), tipo="person", nombre="Ana"),
            registro_casa("person.luis", "home", ms(dia, 9), tipo="person", nombre="Luis")]})
        self.memoria.registros({"medidas": [{"sujeto": "person.ana", "metrica": "battery", "hora": ms(dia, 12), "valor": 80},
                                            {"sujeto": "lampara.ana", "metrica": "power", "hora": ms(dia, 12), "valor": 9}]})
        catalogo(self.memoria, [("luz", "Luz del salón", "light")], personas=["person.ana", "person.luis"])
        ahora_ = ahora()
        with self.memoria.base.escribir() as c:
            for sid, cuerpo, partes, estado in (
                    ("s-ana", {"titulo": "¿Enciendo la luz cuando llega Ana?", "sujetos": ["luz"],
                               "rutina": {"disparador": {"tipo": "llegar", "sujeto": "person.ana"}}},
                     ["llegar|person.ana|luz"], "retirada"),
                    ("s-lampara", {"titulo": "¿Apago la lámpara?", "sujetos": ["lampara.ana"]}, ["duracion|lampara.ana"],
                     "viva"),
                    ("s-luz", {"titulo": "¿Apago la luz del salón?", "sujetos": ["luz"]}, ["duracion|luz"], "retirada")):
                c.execute("INSERT INTO sugerencias(id, clave, tipo, importancia, cuerpo, partes, creada, caduca, estado) "
                          "VALUES(?,?,?,?,?,?,?,?,?)", (sid, sid, "rutina", 1, json.dumps(cuerpo, ensure_ascii=False),
                                                        json.dumps(partes), ahora_, ahora_ + 1, estado))
            c.execute("INSERT INTO silencios(parte, hasta) VALUES('llegar|person.ana|luz', 1), ('duracion|luz', 1)")

    def volcado(self) -> str:
        self.memoria.base.vaciar_wal()
        with self.memoria.base.leer() as c:
            return "\n".join(c.iterdump())

    def test_persona_por_su_clave_de_casa(self):
        self.memoria.borrar("persona", "person.ana")
        texto = self.volcado()
        self.assertFalse("person.ana" in texto)
        self.assertFalse("Ana" in texto.replace("iPhone de Ana", "").replace("Lámpara de Ana", ""))
        self.assertTrue("person.luis" in texto)
        with self.memoria.base.leer() as c:
            self.assertEqual({x for x, in c.execute("SELECT id FROM sugerencias")}, {"s-lampara", "s-luz"})
            self.assertEqual({x for x, in c.execute("SELECT parte FROM silencios")}, {"duracion|luz"})
            self.assertEqual(c.execute("SELECT COUNT(*) FROM medidas WHERE metrica='battery'").fetchone()[0], 0)

    def test_persona_por_su_clave_libre_y_sus_aparatos(self):
        # El móvil que solo usaba ella se va con sus registros; lo que solo tocaba ella, también.
        self.memoria.borrar("persona", "ana")
        texto = self.volcado()
        for rastro in ("aparato-movil-de-ana", "iPhone de Ana", "lampara.ana", "Lámpara de Ana"):
            self.assertFalse(rastro in texto, rastro)
        with self.memoria.base.leer() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM medidas WHERE metrica='power'").fetchone()[0], 0)
            self.assertNotIn("s-lampara", {x for x, in c.execute("SELECT id FROM sugerencias")})

    def test_aparato_y_lo_que_solo_conocia_el(self):
        self.memoria.borrar("aparato", "aparato-movil-de-ana")
        texto = self.volcado()
        for rastro in ("aparato-movil-de-ana", "iPhone de Ana", "lampara.ana", "Lámpara de Ana"):
            self.assertFalse(rastro in texto, rastro)
        self.assertTrue("Luz del salón" in texto)  # lo que siguen conociendo otros se queda

    def test_todo_borra_tambien_las_copias(self):
        copias = self.memoria.ajustes.carpeta_copias
        self.memoria.base.copiar(copias)
        self.memoria.borrar("todo", True)
        time.sleep(0.5)
        self.assertEqual(list(copias.glob("memoria-*.sqlite")), [])

    def test_la_copia_nocturna_no_guarda_lo_recien_borrado(self):
        # La copia de la noche está a medias (ya copiada, sin renombrar) cuando llega el borrado.
        import sqlite3
        import threading
        from unittest import mock
        conectar = sqlite3.connect

        def lento(*a, **k):
            time.sleep(0.6)
            return conectar(*a, **k)
        copias = self.memoria.ajustes.carpeta_copias
        with mock.patch("hogar_cerebro.base.sqlite3.connect", side_effect=lento):
            noche = threading.Thread(target=self.memoria.base.copiar, args=(copias,))
            noche.start()
            time.sleep(0.2)
            self.memoria.borrar("persona", "ana")
            noche.join()
            time.sleep(1.5)  # la copia nueva que hace el borrado
        lista = list(copias.glob("memoria-*.sqlite"))
        self.assertTrue(lista)
        for f in lista:
            c = conectar(f)
            try:
                self.assertEqual(c.execute("SELECT COUNT(*) FROM registros WHERE persona='ana'").fetchone()[0], 0, f.name)
            finally:
                c.close()


class Copias(ConServicio):
    con_api = False

    def test_tres_ultimas_con_permisos_600(self):
        copias = self.memoria.ajustes.carpeta_copias
        for _ in range(5):
            self.memoria.base.copiar(copias)
            time.sleep(0.01)
        lista = list(copias.glob("memoria-*.sqlite"))
        self.assertEqual(len(lista), 3)
        self.assertTrue(all(oct(p.stat().st_mode & 0o777) == "0o600" for p in lista))
        self.assertEqual(oct((self.carpeta / "memoria.sqlite").stat().st_mode & 0o777), "0o600")

    def test_voz_a_los_90_dias(self):
        viejo = int(time.time() * 1000) - 91 * 86_400_000
        r = dict(registro_casa("asistente", "x", viejo), grupo="voz", datos={"texto": "pon la tele", "resuelto": "local"})
        nuevo = dict(registro_casa("asistente", "x", viejo + 2 * 86_400_000), grupo="voz",
                     datos={"texto": "apaga la luz", "resuelto": "no"})
        self.memoria.registros({"registros": [r, nuevo]})
        self.memoria.noche()
        with self.memoria.base.leer() as c:
            datos = [json.loads(d) for d, in c.execute("SELECT datos FROM registros ORDER BY hora")]
        self.assertEqual(datos[0], {"resuelto": "local"})
        self.assertEqual(datos[1]["texto"], "apaga la luz")

    def test_migraciones_con_version(self):
        with self.memoria.base.leer() as c:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], len(base.MIGRACIONES))
            self.assertEqual(c.execute("PRAGMA journal_mode").fetchone()[0], "wal")

    def test_una_base_de_la_1_1_se_pone_al_dia_sin_perder_nada(self):
        with tempfile.TemporaryDirectory() as d:
            ruta = Path(d) / "vieja.sqlite"
            with mock.patch.object(base, "MIGRACIONES", base.MIGRACIONES[:1]):
                vieja = base.Base(ruta)
                with vieja.escribir() as c:
                    c.execute("INSERT INTO silencios(parte, hasta, nunca) VALUES('duracion|luz', 5, 1)")
                vieja.cerrar()
            nueva = base.Base(ruta)
            with nueva.leer() as c:
                self.assertEqual(c.execute("SELECT hasta, nunca FROM silencios").fetchone(), (5, 1))
                self.assertEqual(c.execute("SELECT COUNT(*) FROM preferencias").fetchone()[0], 0)
            nueva.cerrar()


class Validacion(ConServicio):
    con_api = False

    def test_catalogo(self):
        cat = validacion.catalogo({"aparato": {"id": "aparato-1x", "nombre": "x" * 500, "tipo": "tostadora"},
                                   "cosas": [{"clave": "a", "nombre": "A", "puede": ["encender", 3, "x" * 50]}]})
        self.assertEqual(len(cat["aparato"]["nombre"]), 80)
        self.assertIsNone(cat["aparato"]["tipo"])
        self.assertEqual(cat["cosas"][0]["puede"], ["encender"])
        with self.assertRaises(validacion.Invalido):
            validacion.catalogo({"aparato": {"id": "a"}})
        with self.assertRaises(validacion.Invalido):
            validacion.catalogo({"aparato": {"id": "aparato-1x"}, "cosas": [{}] * 2001})

    def test_respuesta_y_borrado(self):
        with self.assertRaises(validacion.Invalido):
            validacion.respuesta({"id": "abcdefgh", "hora": 1, "respuesta": "si"})
        with self.assertRaises(validacion.Invalido):
            validacion.borrado({"todo": "si", "confirmar": "BORRAR"})
        self.assertEqual(validacion.borrado({"dia": "2026-02-28", "confirmar": "BORRAR"}), ("dia", 20260228))


class Arranque(ConServicio):
    con_api = False

    def test_sin_clave_no_arranca(self):
        from hogar_cerebro import config
        for clave in ("", "corta", " " + "a" * 40, "a" * 31, "a" * 40 + "\n"):
            with self.assertRaises(config.ErrorDeArranque):
                config.leer({"APP_PASSWORD": clave, "HOGAR_DATOS": str(self.carpeta)})
        a = config.leer({"APP_PASSWORD": "f" * 64, "HOGAR_DATOS": str(self.carpeta), "MODELO": "desactivado",
                         "HOGAR_PUERTO_API": "9000"})
        self.assertEqual((a.modelo, a.puerto_api, a.puerto_panel, a.zona), (False, 9000, 8470, "Etc/UTC"))
        with self.assertRaises(config.ErrorDeArranque):
            config.leer({"APP_PASSWORD": "f" * 64, "HOGAR_DATOS": str(self.carpeta), "HOGAR_PUERTO_API": "99999"})
