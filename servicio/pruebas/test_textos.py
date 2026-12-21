import unittest

from hogar_cerebro import textos
from hogar_cerebro.detectores import Candidato


def c(clase, tipo="rutina", accion=None, nombres=("Luz del salón",), veces=18, de=21, **datos):
    return Candidato(tipo=tipo, clase=clase, partes=[f"{clase}|{'+'.join(nombres)}"], sujetos=[1], accion=accion,
                     veces=veces, de=de, datos={"nombres": list(nombres), **datos})


def r(*a, **k):
    return textos.redactar(c(*a, **k))


class Concordancia(unittest.TestCase):
    def test_genero_y_numero(self):
        self.assertEqual(textos.nombre("Luz del salón"), textos.Nombre("la luz del salón", "f", False))
        self.assertEqual(textos.nombre("Focos del jardín").lo, "los")
        self.assertEqual(textos.nombre("Persianas").final("encendid"), "encendidas")
        self.assertEqual(textos.nombre("Radiador").lo, "lo")
        self.assertEqual(textos.nombre("Termo eléctrico").final("encendid"), "encendido")
        self.assertEqual(textos.nombre("Thermo-X 3000"), textos.Nombre("«Thermo-X 3000»", None, False))
        self.assertEqual(textos.varios(["Lámpara", "Luz del techo"]).lo, "las")
        self.assertEqual(textos.varios(["Lámpara", "Foco"]).lo, "los")
        self.assertEqual(textos.varios(["Lámpara", "Cosa rara"]).genero, None)

    def test_rutina_con_pronombre(self):
        t = r("hora", accion="apagar", minuto=1410, conjunto="laborables")
        self.assertTrue(t["titulo"].startswith("¿Apago la luz del salón"))
        self.assertIn("23:30", t["titulo"])
        self.assertIn("de lunes a viernes", t["titulo"])
        self.assertTrue(t["detalle"] in ("La apagas a esa hora de lunes a viernes: 18 de 21 veces.",
                                         "Lo has hecho 18 de 21 días, casi siempre hacia las 23:30."), t["detalle"])
        self.assertEqual(t["si"], "Crear rutina")

    def test_plural_y_desconocido(self):
        t = r("duracion", tipo="raro", accion="apagar", nombres=("Luces del porche",), lleva=3 * 3_600_000,
              normal=45 * 60_000)
        self.assertEqual(t["titulo"], "Las luces del porche llevan 3 horas encendidas")
        self.assertEqual(t["detalle"], "Lo normal son 45 minutos. ¿Las apago?")
        t = r("duracion", tipo="raro", accion="apagar", nombres=("Thermo-X",), lleva=3 * 3_600_000, normal=60_000)
        self.assertEqual(t["titulo"], "«Thermo-X» lleva 3 horas encendido")
        self.assertEqual(t["detalle"], "Lo normal es 1 minuto. ¿Apago «Thermo-X»?")
        t = r("ahora", tipo="ahora", accion="encender", nombres=("Thermo-X",), minuto=450, conjunto="todos")
        self.assertNotIn(" lo ", t["titulo"])

    def test_puerta_abierta_y_casa_vacia(self):
        t = r("duracion", tipo="raro", nombres=("Puerta de entrada",), lleva=47 * 60_000, normal=4 * 60_000, vacia=True)
        self.assertEqual(t["titulo"], "La puerta de entrada lleva 47 minutos abierta")
        self.assertEqual(t["detalle"], "Lo normal son 4 minutos. No queda nadie en casa.")
        self.assertEqual(t["si"], "Vale")

    def test_tras_y_al_salir(self):
        t = r("tras", accion="apagar", nombres=("Luz del techo",), nombre_a="Tele", disparo="on")
        self.assertEqual(t["titulo"], "¿Apago la luz del techo cuando se encienda la tele?")
        t = r("tras", accion="encender", nombres=("Luz del pasillo",), nombre_a="Sensores del pasillo", disparo="movimiento")
        self.assertEqual(t["titulo"], "¿Enciendo la luz del pasillo cuando los sensores del pasillo detecten movimiento?")
        t = r("salir", accion="apagar", nombres=("Lámpara", "Tele"))
        self.assertIn("Las apagas al salir: 18 de las últimas 21 veces", t["detalle"])

    def test_valores_y_seguridad(self):
        t = r("valor", tipo="raro", nombres=("Sensor del salón",), metrica="temperature", valor=29.4, normal=21.0,
              habitacion="Salón")
        self.assertEqual((t["titulo"], t["detalle"]), ("Hace 29,4 °C en el salón", "Lo normal a esta hora son 21 °C."))
        t = r("valor", tipo="raro", nombres=("Nevera",), metrica="power", valor=186, normal=168)
        self.assertEqual(t["titulo"], "La nevera gasta 186 W")
        t = r("seguridad", tipo="raro", nombres=("Sensor del baño",), sensor="moisture")
        self.assertEqual(t["titulo"], "El sensor del baño detecta agua")

    def test_cambios(self):
        t = r("correccion", tipo="cambio", veces=8, de=10, valor="on", automatizacion="Luz de noche")
        self.assertEqual(t["titulo"], "¿Cambio «Luz de noche»?")
        self.assertEqual(t["detalle"], "Enciende la luz del salón y la vuelves a apagar enseguida: 8 de 10 veces.")
        t = r("sin_uso", tipo="cambio", nombres=("Cine",), dias=60)
        self.assertEqual(t["titulo"], "¿Quito la rutina «Cine»?")

    def test_variedad_estable(self):
        frases = {r("hora", accion="apagar", nombres=(f"Lámpara {i}",), minuto=1410, conjunto="todos")["titulo"]
                  .split("lámpara")[1][3:8] for i in range(12)}
        self.assertGreater(len(frases), 1)
        a = r("hora", accion="apagar", minuto=1410, conjunto="todos")
        self.assertEqual(a, r("hora", accion="apagar", minuto=1410, conjunto="todos"))

    def test_nunca_ia_ni_dobles_espacios(self):
        casos = [r("hora", accion="cerrar", nombres=("Persiana",), minuto=1290, conjunto="d4"),
                 r("llegar", accion="encender", noche=True), r("callado", tipo="raro", lleva=2 * 86_400_000)]
        for t in casos:
            junto = t["titulo"] + t["detalle"]
            self.assertNotIn("IA", junto)
            self.assertNotIn("  ", junto)
            self.assertNotRegex(junto, r"\b1 veces")
        self.assertIn("cada viernes", casos[0]["titulo"])

    def test_resumen(self):
        self.assertEqual(textos.resumen({"total": 312, "dias": 7, "anterior": 264, "dia_top": 5,
                                         "cosas": [{"nombre": "Luz de la cocina", "total": 64},
                                                   {"nombre": "Persianas del salón", "total": 28}]}),
                         "Esta semana, 312 acciones, 48 más que el periodo anterior. Lo más usado: la luz de la "
                         "cocina (64 veces) y las persianas del salón (28). El día con más uso, el sábado.")
        self.assertEqual(textos.resumen({"total": 1, "dias": 30, "anterior": 0, "dia_top": 0,
                                         "cosas": [{"nombre": "Tele", "total": 1}]}),
                         "Estos 30 días, 1 acción. Lo más usado: la tele (1 vez). El día con más uso, el lunes.")
        self.assertIn("parecido", textos.resumen({"total": 100, "dias": 7, "anterior": 98, "cosas": []}))
