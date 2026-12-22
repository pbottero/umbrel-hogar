"""API para Hogar: rutas fijas, todo firmado (peticiones y respuestas), errores sin detalles."""

import re
import threading
from urllib.parse import parse_qsl

from . import avisos, firma, guardia, informes, validacion, vigia
from .ha import SinPermiso
from .red import Peticion, Respuesta, Rechazo, error, json_respuesta

MAX_CUERPO = {"/v1/registros": 2 * 1024 * 1024, "/v1/catalogo": 1024 * 1024, "/v1/alarma/plano": 256 * 1024,
              "/v1/informes/guardar": informes.MAX_CUERPO}
MAX_CUERPO_PEQUENO = 16 * 1024
_RESPUESTA = re.compile(r"^/v1/sugerencias/([0-9a-fA-F-]{36})/respuesta$")
_PREFERENCIA = re.compile(r"^/v1/sugerencias/([0-9a-fA-F-]{36})/preferencia$")
RUTAS = {"/v1/registros": "POST", "/v1/catalogo": "PUT", "/v1/sugerencias": "GET", "/v1/resumen": "GET",
         "/v1/estado": "GET", "/v1/borrar": "POST", "/v1/preferencias": "GET", "/v1/preferencias/quitar": "POST",
         "/v1/red": "GET", "/v1/red/aparato": "GET", "/v1/red/servicios": "GET", "/v1/red/aparatos": "POST",
         "/v1/red/normal": "POST", "/v1/red/bloquear": "POST",
         "/v1/informes": "GET", "/v1/informes/guardar": "POST",
         "/v1/alarma": "GET", "/v1/alarma/plano": "PUT",
         "/v1/avisos": "GET", "/v1/avisos/aparato": "POST", "/v1/avisos/enviar": "POST"}
# Un aviso de humo no espera a nadie: estas rutas no tocan la base de datos, que puede estar ocupada.
SIN_BASE = {"/v1/avisos", "/v1/avisos/aparato", "/v1/avisos/enviar"}


class Api:
    def __init__(self, memoria, clave):
        """`clave`: la clave tal cual o una función que da la actual (se lee en cada petición: si cambia,
        la anterior deja de valer en el acto)."""
        self.m = memoria
        self._clave_actual = clave if callable(clave) else (lambda: clave)
        self.freno = firma.Freno()
        # Pocos cuerpos grandes a la vez: la memoria del contenedor es pequeña.
        self._grandes = threading.BoundedSemaphore(4)

    def atender(self, p: Peticion) -> Respuesta:
        # Una IP frenada (por ejemplo, porque alguien de la misma red prueba claves) no deja fuera a la app:
        # sigue pudiendo mandar peticiones pequeñas bien firmadas. Lo demás recibe 429 sin leerse.
        frenada = self.freno.frenada(p.ip)
        no_autorizado = 429 if frenada else 401
        fecha, nonce, firma_ = (p.cabeceras.get(k) for k in ("x-hogar-fecha", "x-hogar-nonce", "x-hogar-firma"))
        if not firma.cabeceras_validas(fecha, nonce, firma_):
            self.freno.fallo(p.ip)
            return error(no_autorizado)
        maximo = MAX_CUERPO_PEQUENO if frenada else MAX_CUERPO.get(p.ruta, MAX_CUERPO_PEQUENO)
        clave = self._clave_actual()
        largo = p.cabeceras.get("content-length", "0")
        grande = largo.isascii() and largo.isdecimal() and int(largo) > 65536
        if grande and not self._grandes.acquire(timeout=10):
            return error(503)
        try:
            try:
                cuerpo = p.leer_cuerpo(maximo)
            except Rechazo as r:
                return error(429 if frenada and r.codigo == 413 else r.codigo)
            buena = firma.firma_correcta(clave, p.metodo, p.objetivo, fecha, nonce, cuerpo, firma_)
            # Home Assistant tiene su propia clave, que solo sirve para pedir un aviso.
            if not buena and p.objetivo == "/v1/avisos/enviar":
                clave = self.m.avisos.clave_ha
                buena = firma.firma_correcta(clave, p.metodo, p.objetivo, fecha, nonce, cuerpo, firma_)
            if not buena:
                self.freno.fallo(p.ip)
                return error(no_autorizado)
            sin_base = p.ruta in SIN_BASE
            if not (self.m.avisos.nonces.nuevo(nonce, fecha) if sin_base else self.m.nonce_nuevo(nonce)):
                self.freno.fallo(p.ip)
                return error(no_autorizado)
            if not sin_base:
                self.m.app_vista(p.ip)
            codigo, datos = self._ruta(p, cuerpo)
        finally:
            if grande:
                self._grandes.release()
        r = json_respuesta(codigo, datos)
        return Respuesta(r.codigo, r.cuerpo,
                         {**r.cabeceras, "X-Hogar-Firma": firma.firmar_respuesta(clave, codigo, nonce, r.cuerpo)})

    def _ruta(self, p: Peticion, cuerpo: bytes) -> tuple[int, dict]:
        metodo_ok = RUTAS.get(p.ruta)
        m = _RESPUESTA.match(p.ruta)
        pref = _PREFERENCIA.match(p.ruta)
        if metodo_ok is None and m is None and pref is None:
            return 404, {"error": "no existe"}
        if ((m or pref) and p.metodo != "POST") or (metodo_ok and p.metodo != metodo_ok):
            return 405, {"error": "método no permitido"}
        try:
            consulta = dict(parse_qsl(p.consulta, keep_blank_values=True, strict_parsing=False, max_num_fields=10))
            if p.ruta == "/v1/estado":
                return 200, self.m.estado()
            if p.ruta == "/v1/sugerencias":
                if "aparato" in consulta:
                    validacion.identificador(consulta["aparato"], "aparato")
                if "persona" in consulta:
                    validacion.clave(consulta["persona"], "persona")
                return 200, self.m.sugerencias()
            if p.ruta == "/v1/resumen":
                dias = consulta.get("dias", "7")
                if dias not in ("7", "30", "365"):
                    return 400, {"error": "dias no válido"}
                return 200, self.m.resumen(int(dias))
            if p.ruta == "/v1/preferencias":
                return 200, self.m.preferencias()
            if p.ruta == "/v1/red":
                return 200, self.m.vigia.lista()
            if p.ruta == "/v1/red/aparato":
                dias = consulta.get("dias", "7")
                if dias not in ("1", "7", "30"):
                    return 400, {"error": "dias no válido"}
                ficha = self.m.vigia.ficha(vigia.id_valido(consulta.get("id")), int(dias))
                return (200, ficha) if ficha else (404, {"error": "no existe"})
            if p.ruta == "/v1/red/servicios":
                return 200, {"servicios": self.m.vigia.servicios()}
            if p.ruta == "/v1/informes":
                if "id" not in consulta:
                    return 200, {"informes": self.m.informes()}
                informe = self.m.informe(validacion.identificador(consulta["id"]))
                return (200, {"informe": informe}) if informe else (404, {"error": "no existe"})
            if p.ruta == "/v1/alarma":
                return 200, self.m.guardia.estado()
            if p.ruta == "/v1/avisos":
                return 200, {**self.m.avisos.estado(), "nombres": self.m.avisos.nombres()}
            datos = validacion.leer_json(cuerpo)
            if p.ruta == "/v1/avisos/aparato":
                return 200, self.m.avisos.apuntar(avisos.aparato(datos))
            if p.ruta == "/v1/avisos/enviar":
                return 200, self.m.avisos.enviar(avisos.aviso(datos))
            if p.ruta == "/v1/alarma/plano":
                if datos == {"quitar": True}:
                    self.m.quitar_plano()
                    return 200, self.m.guardia.estado()
                self.m.guardia.configurar(guardia.validar(datos))
                return 200, self.m.guardia.estado()
            if p.ruta == "/v1/red/aparatos":
                self.m.vigia.configurar(validacion.red_aparatos(datos))
                return 200, self.m.vigia.lista()
            if p.ruta == "/v1/red/normal":
                n = validacion.entero(validacion.objeto(datos, "aviso", True).get("n"), 1, 2**53, "n")
                return (200, {}) if self.m.vigia.es_normal(n) else (404, {"error": "no existe"})
            if p.ruta == "/v1/red/bloquear":
                self.m.vigia.bloquear(*validacion.red_bloqueo(datos))
                return 200, {}
            if p.ruta == "/v1/registros":
                return 200, self.m.registros(datos)
            if p.ruta == "/v1/informes/guardar":
                self.m.guardar_informe(informes.validar(datos))
                return 200, {}
            if p.ruta == "/v1/catalogo":
                return 200, self.m.catalogo(validacion.catalogo(datos))
            if p.ruta == "/v1/borrar":
                return 200, self.m.borrar(*validacion.borrado(datos))
            if p.ruta == "/v1/preferencias/quitar":
                cual = validacion.identificador(validacion.objeto(datos, "quitar", True).get("id"))
                return (200, {}) if self.m.quitar_preferencia(cual) else (404, {"error": "no existe"})
            if pref:
                bien = self.m.preferir(pref.group(1).lower(), validacion.preferencia(datos))
                return (200, {}) if bien else (404, {"error": "no existe"})
            r = validacion.respuesta(datos)  # su `id` es el de la respuesta (para no contarla dos veces)
            if not self.m.responder(m.group(1).lower(), r):
                return 404, {"error": "no existe"}
            return 200, {}
        except avisos.SinPreparar:
            return 503, {"error": "sin preparar"}
        except (vigia.NoSePuede, guardia.Sonando) as e:
            return 409, {"error": str(e)}
        except SinPermiso:
            self.m.vigia.estado = "sin permiso"
            return 409, {"error": "sin permiso"}
        except validacion.Invalido as e:
            return 400, {"error": str(e)[:80]}
        except ValueError:
            return 400, {"error": "petición no válida"}
        except Exception as e:
            print(f"api: error interno ({type(e).__name__})", flush=True)
            return 500, {"error": "error interno"}
