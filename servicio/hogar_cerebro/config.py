"""Ajustes del servicio: todo lo que llega por variables de entorno, y el modelo, en un solo sitio."""

import os
from dataclasses import dataclass
from pathlib import Path

VERSION = "1.7.2"

# Modelo local, apagado por defecto (MODELO=activado para usarlo). Cambiarlo es cambiar estas constantes:
# el fichero se descarga de una revisión fija y se comprueba su SHA-256 antes de usarlo.
MODELO_NOMBRE = "Gemma 4 E2B (Q4_0)"
MODELO_URL = (
    "https://huggingface.co/ggml-org/gemma-4-E2B-it-GGUF/resolve/"
    "2a8538c2e2d4687953a86c422c7c623cfd022880/gemma-4-E2B-it-Q4_0.gguf"
)
MODELO_SHA256 = "8e30dff3ac4c8434c49a7036fa15564bdbb6044e42bf04550bf1a096ad7e6a52"
MODELO_BYTES = 2_841_481_184
# Solo se descarga de estos sitios (Hugging Face redirige a su red de descargas).
MODELO_HOSTS = ("huggingface.co", "hf.co")
# Memoria libre mínima del equipo para cargarlo.
MODELO_MEMORIA_MINIMA = int(3.5 * 1024**3)


class ErrorDeArranque(Exception):
    pass


@dataclass(frozen=True)
class Ajustes:
    clave: str
    datos: Path
    puerto_api: int
    puerto_panel: int
    zona: str
    modelo: bool
    modelo_servidor: str
    # Quién puede abrir el panel: «pasarela» (solo el acceso de Umbrel) o una lista de IP.
    panel_permitidos: str

    @property
    def carpeta_modelo(self) -> Path:
        return self.datos / "modelo"

    @property
    def carpeta_copias(self) -> Path:
        return self.datos / "copias"


def _puerto(entorno, nombre: str, defecto: int) -> int:
    texto = entorno.get(nombre, str(defecto))
    if not texto.isdecimal() or not 1 <= int(texto) <= 65535:
        raise ErrorDeArranque(f"{nombre} no es un puerto válido")
    return int(texto)


def leer(entorno=os.environ) -> Ajustes:
    clave = entorno.get("APP_PASSWORD", "")
    # La contraseña de Umbrel son 64 caracteres hexadecimales; con menos de 32 no se arranca.
    if len(clave) < 32 or not clave.isprintable() or clave.strip() != clave:
        raise ErrorDeArranque("Falta APP_PASSWORD o es demasiado corta")
    datos = Path(entorno.get("HOGAR_DATOS", "/data"))
    if not datos.is_dir():
        raise ErrorDeArranque("No existe la carpeta de datos")
    return Ajustes(
        clave=clave,
        datos=datos,
        puerto_api=_puerto(entorno, "HOGAR_PUERTO_API", 8471),
        puerto_panel=_puerto(entorno, "HOGAR_PUERTO_PANEL", 8470),
        zona=entorno.get("TZ", "") or "Etc/UTC",
        modelo=entorno.get("MODELO", "desactivado").strip().lower() == "activado",
        modelo_servidor=entorno.get("HOGAR_MODELO_SERVIDOR", "modelo:8080"),
        panel_permitidos=entorno.get("HOGAR_PANEL_PERMITIDOS", "pasarela"),
    )
