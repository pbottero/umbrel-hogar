"""El reloj monótono cuenta desde que arranca el equipo: nada puede dar por hecho que ya lleva un rato en marcha."""

from unittest import mock

from hogar_cerebro import panel
from .base_prueba import ConServicio


class RecienEncendido(ConServicio):
    def test_el_panel_reconoce_la_pasarela(self):
        with mock.patch.object(panel, "time") as reloj, mock.patch.object(panel, "pasarelas", return_value={"172.18.0.1"}):
            reloj.monotonic.return_value = 5.0
            self.assertTrue(panel.permitidas("pasarela")("172.18.0.1"))

    def test_estado_completo_y_purga(self):
        from hogar_cerebro import servicio
        memoria = servicio.Memoria(self.memoria.ajustes)
        self.addCleanup(memoria.base.cerrar)
        with memoria.base.escribir() as c:
            c.execute("INSERT INTO nonces(nonce, caduca) VALUES('viejo', 1)")
        with mock.patch.object(servicio, "time") as reloj:
            reloj.monotonic.return_value = 5.0
            self.assertIn("registros", memoria.estado())
            self.assertTrue(memoria.nonce_nuevo("e" * 32))
        with memoria.base.leer() as c:
            self.assertIsNone(c.execute("SELECT 1 FROM nonces WHERE nonce='viejo'").fetchone())
