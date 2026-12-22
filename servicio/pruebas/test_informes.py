import json
import uuid

from hogar_cerebro import informes, tiempo

from . import test_panel


def informe(**cambios) -> dict:
    return {"id": str(uuid.uuid4()), "hora": tiempo.ahora_ms(), "ms": 1200, "persona": "person.ana", "origen": "app",
            "aparato": {"id": "aparato-de-prueba-1", "nombre": "iPhone de Ana", "tipo": "iphone"}, "version": "0.6.61 (1)",
            "resultado": "error", "texto": "apaga <la cocina>", "casa": "20 aparatos", "notas": [],
            "pasos": [{"herramienta": "controlar", "entrada": "{}", "resultado": "No responde", "fallo": True}],
            "respuestas": ["No he podido.\nPrueba luego."], "hecho": [], "errores": ["Sin conexión"], **cambios}


class Informes(test_panel.ConPanel):
    def mandar(self, i):
        codigo, _, firmada = self.cliente.pedir("POST", "/v1/informes/guardar", i)
        self.assertTrue(firmada)
        return codigo

    def lista(self):
        return self.cliente.pedir("GET", "/v1/informes")[1]["informes"]

    def test_se_guarda_se_lista_y_se_lee_entero(self):
        viejo, nuevo = informe(hora=tiempo.ahora_ms() - 5000), informe(texto="otra")
        self.assertEqual((self.mandar(nuevo), self.mandar(viejo)), (200, 200))
        self.assertEqual([i["id"] for i in self.lista()], [nuevo["id"], viejo["id"]])
        self.assertNotIn("pasos", self.lista()[0])
        entero = self.cliente.pedir("GET", f"/v1/informes?id={viejo['id'].upper()}")[1]["informe"]
        self.assertEqual(entero["pasos"], viejo["pasos"])
        self.assertEqual(entero["respuestas"], viejo["respuestas"])          # con su salto de línea
        self.assertEqual(self.cliente.pedir("GET", f"/v1/informes?id={uuid.uuid4()}")[0], 404)
        self.assertEqual(self.cliente.pedir("GET", "/v1/estado")[1]["informes"], 2)

    def test_repetido_sustituye(self):
        i = informe(resultado="sin terminar", errores=[])
        self.mandar(i)
        self.mandar({**i, "resultado": "error", "errores": ["Ahora sí"]})
        self.assertEqual([x["errores"] for x in self.lista()], [["Ahora sí"]])

    def test_lo_que_no_vale_se_rechaza(self):
        for malo in ({"resultado": "bien"}, {"origen": "otro"}, {"id": "x"}, {"aparato": None}, {"errores": "a"}, {"errores": [1]},
                     {"pasos": [{"herramienta": "a"}]}, {"pasos": [{}] * 61}, {"hora": 5}, {"ms": -1}):
            self.assertEqual(self.mandar(informe(**malo)), 400, malo)
        self.assertEqual(self.cliente.pedir("POST", "/v1/informes/guardar", informe(texto="a" * informes.MAX_CUERPO))[0], 413)
        self.assertEqual(self.lista(), [])

    def test_caducan_y_no_pasan_del_tope(self):
        self.mandar(informe(hora=tiempo.ahora_ms() - 91 * tiempo.DIA_MS))
        self.assertEqual(self.lista(), [])
        with self.memoria.base.escribir() as c:
            for n in range(informes.MAXIMO + 3):
                i = informes.validar(informe(hora=tiempo.ahora_ms() - 1000 * n))
                c.execute("INSERT INTO informes VALUES(?,?,?,?,?)", (i["id"], i["hora"], i["aparato"]["id"], None, json.dumps(i)))
            informes.limpiar(c)
        self.assertEqual(self.memoria.estado()["informes"], informes.MAXIMO)

    def test_se_borran_con_lo_demas(self):
        for tipo, valor in (("todo", True), ("persona", "person.ana"), ("aparato", "aparato-de-prueba-1"),
                            ("dia", tiempo.local(tiempo.ahora_ms(), self.memoria.zona()).date().isoformat())):
            self.mandar(informe())
            otro = informe(persona="person.luis", hora=tiempo.ahora_ms() - 3 * tiempo.DIA_MS,
                           aparato={"id": "aparato-de-prueba-2", "nombre": "Otro", "tipo": "ipad"})
            self.mandar(otro)
            codigo, r, _ = self.cliente.pedir("POST", "/v1/borrar", {"confirmar": "BORRAR", tipo: valor})
            self.assertEqual((codigo, r["borrados"]), (200, 2 if tipo == "todo" else 1), tipo)
            self.assertEqual([i["id"] for i in self.lista()], [] if tipo == "todo" else [otro["id"]], tipo)
            self.memoria.borrar("todo", True)

    def test_salen_en_la_pagina_y_se_descargan(self):
        self.assertNotIn("informes.json", self.pedir("GET", "/")[2])
        i = informe()
        self.mandar(i)
        html = self.pedir("GET", "/")[2]
        self.assertIn("apaga &lt;la cocina&gt;", html)
        self.assertIn("controlar: No responde", html)
        self.assertIn("1 guardado", html)
        codigo, h, cuerpo = self.pedir("GET", "/informes.json")
        self.assertEqual((codigo, h["Cache-Control"]), (200, "no-store"))
        self.assertIn("attachment", h["Content-Disposition"])
        self.assertEqual([x["id"] for x in json.loads(cuerpo)["informes"]], [i["id"]])
        self.assertEqual(self.pedir("GET", "/informes.json", cabeceras={"X-Forwarded-For": None})[0], 403)
