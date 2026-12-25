"""El núcleo: guarda lo que llega, sabe la zona horaria de la casa y programa el trabajo de cada noche."""

import json
import os
import threading
import time
from collections import Counter

from . import almacen, avisos as avisos_, base as base_, claves, config, firma, gestor as gestor_, modelo as modelo_
from . import guardia as guardia_, informes as informes_, preferencias, resumen, tiempo, tls, vigia as vigia_
from .adguard import ConfiguracionAdGuard
from .ha import Configuracion, Conector
from .red import grupo_ip
from .validacion import Invalido, registro as validar_registro, medida as validar_medida

HORA_NOCHE = 3 * 60 + 30


class Memoria:
    def __init__(self, ajustes: config.Ajustes, con_modelo: bool = True):
        self.ajustes = ajustes
        self.base = base_.Base(ajustes.datos / "memoria.sqlite")
        # Clave de la API (derivada de la contraseña de Umbrel con una sal que se cambia desde la página).
        self.clave_api = claves.ClaveApi(ajustes.clave, ajustes.datos)
        # Certificado propio de la API (HTTPS); la app fija su huella, que va en /v1/estado.
        self.tls, self.certificado = tls.preparar(ajustes.datos / "tls")
        # Avisos a los móviles, directos a Apple.
        self.avisos = avisos_.Avisos(ajustes.datos, self.zona(), self.certificado, ajustes.puerto_api)
        self.config_ha = Configuracion(ajustes.datos)
        self.conector = Conector(self, self.config_ha)
        self.modelo = modelo_.Modelo(ajustes) if (con_modelo and ajustes.modelo) else None
        if not ajustes.modelo:
            modelo_.quitar(ajustes.carpeta_modelo)
        self.gestor = gestor_.Gestor(self)
        self.config_adguard = ConfiguracionAdGuard(ajustes.datos)
        self.vigia = vigia_.Vigia(self, self.config_adguard)
        self.guardia = guardia_.Guardia(self)
        self._conectado_desde: int | None = None
        self._cache_resumen: dict = {}
        self._cache_estado = (float("-inf"), {})
        self._purga_nonces = float("-inf")
        self._app_apuntada = float("-inf")
        self.parar = threading.Event()

    # ---------------------------------------------------------------- zona horaria
    def zona(self):
        for nombre in (self.base.ajuste("zona"), self.base.ajuste("zona_ha"), self.ajustes.zona, "Etc/UTC"):
            z = tiempo.zona(nombre)
            if z:
                return z

    def zona_ha(self, nombre: str) -> None:
        if tiempo.zona(nombre) and self.base.ajuste("zona_ha") != nombre:
            self.base.poner_ajuste("zona_ha", nombre)

    # ---------------------------------------------------------------- lo que llega de la app
    def nonce_nuevo(self, nonce: str) -> bool:
        """Nonces de un solo uso, guardados en la base para que sigan valiendo tras un reinicio.
        Los caducados se purgan como mucho una vez por minuto, no en cada petición."""
        ahora = tiempo.ahora_ms()
        purgar = time.monotonic() - self._purga_nonces > 60
        with self.base.escribir() as c:
            if purgar:
                c.execute("DELETE FROM nonces WHERE caduca < ?", (ahora,))
                self._purga_nonces = time.monotonic()
            return c.execute("INSERT OR IGNORE INTO nonces(nonce, caduca) VALUES(?, ?)",
                             (nonce, ahora + 2 * (firma.MARGEN_S + 60) * 1000)).rowcount == 1

    def app_vista(self, ip: str) -> None:
        """Apunta que Hogar ha hablado con la clave buena (lo enseña la página). Como mucho, una vez por minuto.

        Lo que llega de dentro del contenedor no es Hogar: es la comprobación de salud, que también firma."""
        if grupo_ip(ip).startswith("127."):
            return
        if time.monotonic() - self._app_apuntada > 60:
            self._app_apuntada = time.monotonic()
            self.base.poner_ajuste("hogar_visto", tiempo.ahora_ms())

    def registros(self, cuerpo: dict) -> dict:
        if not isinstance(cuerpo, dict):
            raise Invalido("cuerpo no válido")
        lista, medidas = cuerpo.get("registros") or [], cuerpo.get("medidas") or []
        if not isinstance(lista, list) or not isinstance(medidas, list) or len(lista) > 500 or len(medidas) > 2000:
            raise Invalido("demasiados registros")
        validos, rechazados = [], []
        for bruto in lista:
            try:
                validos.append(validar_registro(bruto))
            except Invalido as e:
                rid = bruto.get("id") if isinstance(bruto, dict) and isinstance(bruto.get("id"), str) else None
                rechazados.append({"id": (rid or "")[:64], "motivo": str(e)})
        buenas = []
        for bruta in medidas:
            try:
                buenas.append(validar_medida(bruta))
            except Invalido:
                pass  # una medida mala no tumba el lote
        zonas = Counter(r["zona"] for r in validos if r["zona"])
        if zonas:
            mas, veces = zonas.most_common(1)[0]
            if veces * 2 >= len(validos) and self.base.ajuste("zona") != mas:
                self.base.poner_ajuste("zona", mas)
        z, llegada = self.zona(), tiempo.ahora_ms()
        guardadas = 0
        with self.base.escribir() as c:
            for r in validos:
                almacen.guardar_registro(c, r, z, llegada)
            for m in buenas:
                sid = almacen.sujeto_por_clave(c, m["sujeto"])
                guardadas += almacen.guardar_medida(c, sid, m["metrica"], m["hora"], m["valor"])
        return {"recibidos": [r["id"] for r in validos], "rechazados": rechazados, "medidas": guardadas}

    def catalogo(self, cat: dict) -> dict:
        with self.base.escribir() as c:
            almacen.guardar_catalogo(c, cat, tiempo.ahora_ms())
        return {}

    def sugerencias(self) -> dict:
        return {"sugerencias": self.gestor.vivas()}

    def responder(self, sid: str, r: dict) -> bool:
        return self.gestor.responder(sid, r)

    def preferencias(self) -> dict:
        with self.base.leer() as c:
            return preferencias.lista(c)

    def preferir(self, sid: str, r: dict) -> bool:
        with self.base.escribir() as c:
            return preferencias.guardar(c, sid, r, tiempo.ahora_ms())

    def quitar_preferencia(self, cual: str) -> bool:
        with self.base.escribir() as c:
            return preferencias.quitar(c, cual)

    def guardar_informe(self, i: dict) -> None:
        with self.base.escribir() as c:
            informes_.guardar(c, i)
        self._cache_estado = (float("-inf"), {})

    def informes(self) -> list[dict]:
        with self.base.leer() as c:
            return informes_.lista(c)

    def informe(self, cual: str) -> dict | None:
        with self.base.leer() as c:
            return informes_.uno(c, cual)

    def informes_enteros(self, cuantos: int = informes_.MAXIMO) -> list[dict]:
        with self.base.leer() as c:
            return informes_.todos(c, cuantos)

    def resumen(self, dias: int) -> dict:
        ahora = time.monotonic()
        guardado = self._cache_resumen.get(dias)
        if guardado and ahora - guardado[0] < 60:
            return guardado[1]
        r = resumen.calcular(self.base, self.zona(), dias)
        self._cache_resumen[dias] = (ahora, r)
        return r

    def estado(self) -> dict:
        if time.monotonic() - self._cache_estado[0] < 15:
            datos = dict(self._cache_estado[1])
        else:
            with self.base.leer() as c:
                n_reg, desde = c.execute("SELECT COUNT(*), MIN(hora) FROM registros").fetchone()
                n_med = c.execute("SELECT COUNT(*) FROM medidas").fetchone()[0]
                n_inf = c.execute("SELECT COUNT(*) FROM informes").fetchone()[0]
            # Nada se borra con el tiempo (decisión de diseño): se dice cuánto ocupa y cuánto espacio queda.
            datos = {"registros": n_reg, "medidas": n_med, "informes": n_inf, "desde": desde, "tamano": self.base.tamano(),
                     "libre": self.espacio_libre()}
            self._cache_estado = (time.monotonic(), datos)
        modelo_estado = self.modelo.estado if self.modelo else "apagado"
        return {"version": config.VERSION, **datos,
                "ha": {"estado": self.conector.estado, "ultimo": self.conector.ultimo or self.base.ajuste("ha_ultimo")},
                "modelo": {"estado": modelo_estado, "nombre": config.MODELO_NOMBRE},
                "copia": self.base.ajuste("copia"), "certificado": self.certificado, "avisos": self.avisos.estado()}

    def espacio_libre(self) -> int:
        try:
            s = os.statvfs(self.ajustes.datos)
            return s.f_bavail * s.f_frsize
        except OSError:
            return 0

    def quitar_plano(self) -> None:
        # Las copias también lo llevaban: se quitan y se hace una nueva.
        with self.base.cerrojo_copia:
            self.guardia.quitar_plano()
            self.base.vaciar_wal()
            self.base.borrar_copias(self.ajustes.carpeta_copias)
        threading.Thread(target=self._copiar, daemon=True, name="copia").start()

    def borrar(self, tipo: str, valor) -> dict:
        # Con el cerrojo de las copias: si la de la noche estaba a medias, termina antes y se quita aquí.
        with self.base.cerrojo_copia:
            with self.base.escribir() as c:
                n = almacen.borrar(c, tipo, valor, self.zona())
            self._cache_resumen.clear()
            self._cache_estado = (float("-inf"), {})
            # Las copias guardaban lo borrado: se quitan todas.
            self.base.vaciar_wal()
            self.base.borrar_copias(self.ajustes.carpeta_copias)
            if tipo == "todo":
                self.guardia.olvidar()
                for clave in ("copia", "red_confirmado", "red_desde", "red_resumen"):
                    self.base.poner_ajuste(clave, None)
        if tipo != "todo":  # con «todo» no queda nada que copiar
            threading.Thread(target=self._copiar, daemon=True, name="copia").start()
        return {"borrados": n}

    # ---------------------------------------------------------------- lo que llega de Home Assistant
    def ingresar_ha(self, lotes: list) -> None:
        z, llegada = self.zona(), tiempo.ahora_ms()
        with self.base.escribir() as c:
            for lote in lotes:
                if lote[0] == "registro":
                    r = dict(lote[2])
                    r["sujeto"] = lote[1]
                    almacen.guardar_registro(c, r, z, llegada)
                elif lote[0] == "medida":
                    sid = almacen.sujeto_id(c, lote[1])
                    almacen.guardar_medida(c, sid, lote[2], lote[3], lote[4])
                elif lote[0] == "callado":
                    sid = almacen.sujeto_id(c, lote[1])
                    c.execute("UPDATE sujetos SET callado_desde = COALESCE(callado_desde, ?) WHERE id = ?", (lote[2], sid))
            # Lo que vuelve a dar señales deja de estar callado.
            vivos = {lote[1]["entidad"] for lote in lotes if lote[0] in ("registro", "medida", "vivo")}
            for entidad in vivos:
                c.execute("UPDATE sujetos SET callado_desde = NULL WHERE entidad = ? AND callado_desde IS NOT NULL",
                          (entidad,))

    def importado(self, n: int) -> None:
        if n > 500:
            self.base.poner_ajuste("analizar", True)

    def ha_conectado_desde(self) -> int | None:
        if self.conector.estado == "conectado":
            self._conectado_desde = self._conectado_desde or tiempo.ahora_ms()
        else:
            self._conectado_desde = None
        return self._conectado_desde

    def avisar(self, datos: dict) -> str:
        """Primero, directo a Apple; después, siempre también por Home Assistant, que conoce a los aparatos que aquí no se
        han apuntado y repite los que hayan fallado. A quien ya le ha llegado no se le repite (`avisos.enviar`).
        «entregado» solo si consta que ha llegado a todos; «sin_confirmar» si no se sabe o falta alguno; vacío si no ha
        salido."""
        directo = []
        try:
            directo = self.avisos.enviar(avisos_.aviso({"categoria": "ideas", "cuerpo": "", **datos}))["enviados"]
        except Invalido:
            return ""
        except Exception as e:
            if not isinstance(e, avisos_.SinPreparar):
                print(f"avisos: {type(e).__name__}", flush=True)
        # Sin Home Assistant no se sabe si falta alguien por apuntarse aquí: no se da por entregado.
        return self.conector.avisar(datos) or ("sin_confirmar" if directo else "")

    # ---------------------------------------------------------------- trabajo periódico
    def _copiar(self) -> None:
        try:
            self.base.poner_ajuste("copia", self.base.copiar(self.ajustes.carpeta_copias))
        except Exception as e:
            print(f"copia: no se pudo hacer ({type(e).__name__})", flush=True)

    def noche(self) -> None:
        """Una vez al día, de madrugada: limpieza, copia, análisis completo y textos."""
        ahora = tiempo.ahora_ms()
        with self.base.escribir() as c:
            # El texto de la voz se borra a los 90 días; queda qué se pidió y si funcionó.
            c.execute("""UPDATE registros SET datos = json_remove(datos, '$.texto') WHERE grupo = 'voz'
                         AND hora < ? AND json_extract(datos, '$.texto') IS NOT NULL""", (ahora - 90 * tiempo.DIA_MS,))
            c.execute("DELETE FROM nonces WHERE caduca < ?", (ahora,))
            informes_.limpiar(c)
        self.vigia.noche()
        self._copiar()
        self.gestor.noche()
        self._agrupar_voz()
        self.base.poner_ajuste("analizar", False)

    def _agrupar_voz(self) -> None:
        """Con el modelo activo: agrupa por temas las frases de voz no entendidas de la última semana."""
        if not self.modelo:
            return
        r = resumen.calcular(self.base, self.zona(), 7)
        frases = r["voz"]["no_entendido"][:12]
        if len(frases) < 3:
            return
        lista = [f["texto"] for f in frases]
        grupos = modelo_.validar_voz(self.modelo.json(modelo_.SISTEMA_VOZ, {"frases": [{"n": i + 1, "texto": t}
                                                                                      for i, t in enumerate(lista)]},
                                                      modelo_.esquema_voz(lista)), frases)
        if grupos:
            with self.base.escribir() as c:
                c.execute("INSERT INTO textos(clave, hora, cuerpo) VALUES('voz:temas', ?, ?) ON CONFLICT(clave) DO UPDATE "
                          "SET hora = excluded.hora, cuerpo = excluded.cuerpo",
                          (tiempo.ahora_ms(), json.dumps(grupos, ensure_ascii=False)))

    def bucle(self) -> None:
        """Cada minuto lo barato (`ahora`, `raro`, avisos); una vez al día, lo de madrugada."""
        while not self.parar.is_set():
            try:
                z = self.avisos.zona = self.zona()
                local = tiempo.local(tiempo.ahora_ms(), z)
                hoy = local.date().isoformat()
                if (local.hour * 60 + local.minute >= HORA_NOCHE and self.base.ajuste("noche") != hoy) \
                        or self.base.ajuste("analizar"):
                    self.base.poner_ajuste("noche", hoy)
                    self.noche()
                self.gestor.tick()
            except Exception as e:
                print(f"motor: {type(e).__name__}", flush=True)
            self.parar.wait(60)
