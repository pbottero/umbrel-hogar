"""Casas inventadas: genera semanas de historial con costumbres (o sin ellas) para probar los detectores."""

import random
from datetime import date, timedelta

from hogar_memoria import historial, tiempo

from .ayuda import ZONA, catalogo, ms, registro_casa

Z = tiempo.zona(ZONA)


class Casa:
    def __init__(self, memoria, inicio: date, dias: int, semilla: int = 1):
        self.m, self.inicio, self.dias = memoria, inicio, dias
        self.azar = random.Random(semilla)
        self.eventos: list = []
        self.cosas: list = []

    def cosa(self, clave, nombre, tipo, clase=None):
        self.cosas.append((clave, nombre, tipo, None))
        self._clases = getattr(self, "_clases", {})
        self._clases[clave] = (tipo, clase)
        return clave

    def dias_(self):
        return [self.inicio + timedelta(days=i) for i in range(self.dias)]

    def poner(self, hora: int, clave: str, valor: str, origen="mano", persona="ana", **extra):
        tipo, clase = self._clases.get(clave, ("light", None))
        r = registro_casa(clave, valor, hora, origen=origen, tipo=tipo, nombre=dict((c[0], c[1]) for c in self.cosas).get(clave),
                          **({"persona": persona} if persona and origen not in ("automatizacion",) else {}), **extra)
        if clase:
            r["sujeto"]["clase"] = clase
        self.eventos.append(r)

    def a_las(self, d: date, h: int, m: int = 0, s: int = 0, ruido_min: int = 0) -> int:
        desvio = self.azar.randint(-ruido_min, ruido_min) if ruido_min else 0
        return ms(d, h, m + desvio, s)

    def guardar(self, ahora: int):
        """Guarda todo y añade una medida por hora (como un sensor conectado), para que los días cuenten."""
        catalogo(self.m, self.cosas)
        self.eventos.sort(key=lambda r: r["hora"])
        for i in range(0, len(self.eventos), 500):
            self.m.registros({"registros": self.eventos[i:i + 500]})
        medidas = []
        t = ms(self.inicio, 0)
        while t < ahora:
            medidas.append({"sujeto": "sensor.temperatura", "metrica": "temperature", "hora": t,
                            "valor": round(21 + self.azar.uniform(-0.3, 0.3), 2)})
            t += 3_600_000
        for i in range(0, len(medidas), 2000):
            self.m.registros({"medidas": medidas[i:i + 2000]})
        return historial.cargar(self.m.base, Z, 90, ahora)


def exigencia_normal(tipo, _tipo_sugerencia):
    from hogar_memoria import reglas
    return reglas.exigencia(tipo)
