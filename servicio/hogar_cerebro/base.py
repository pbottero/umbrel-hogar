"""Base de datos SQLite: esquema con versión, migraciones, escritura en exclusiva y copias nocturnas."""

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from . import tiempo

# Cada migración lleva la base de la versión i a la i+1. Nunca se edita una ya publicada: se añade otra.
MIGRACIONES = [
    """
    CREATE TABLE ajustes(clave TEXT PRIMARY KEY, valor TEXT NOT NULL) WITHOUT ROWID;
    CREATE TABLE sujetos(
        id INTEGER PRIMARY KEY, clave TEXT NOT NULL UNIQUE, nombre TEXT, habitacion TEXT,
        entidad TEXT, tipo TEXT, clase TEXT, puede TEXT, en_catalogo INTEGER NOT NULL DEFAULT 0,
        callado_desde INTEGER);
    CREATE INDEX sujetos_entidad ON sujetos(entidad);
    CREATE TABLE aparatos(id TEXT PRIMARY KEY, nombre TEXT, tipo TEXT) WITHOUT ROWID;
    CREATE TABLE registros(
        n INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, hora INTEGER NOT NULL, llegada INTEGER NOT NULL,
        dia INTEGER NOT NULL, franja INTEGER NOT NULL, aparato TEXT, persona TEXT, grupo TEXT NOT NULL,
        accion TEXT, sujeto INTEGER, valor TEXT, antes TEXT, origen TEXT NOT NULL, causa TEXT,
        contexto TEXT, ok INTEGER, ms INTEGER, datos TEXT);
    CREATE INDEX registros_hora ON registros(hora);
    CREATE INDEX registros_sujeto ON registros(sujeto, hora);
    CREATE INDEX registros_grupo ON registros(grupo, hora);
    CREATE INDEX registros_dia ON registros(dia);
    CREATE INDEX registros_contexto ON registros(contexto) WHERE contexto IS NOT NULL;
    CREATE TABLE medidas(
        sujeto INTEGER NOT NULL, metrica TEXT NOT NULL, hora INTEGER NOT NULL, valor REAL NOT NULL,
        PRIMARY KEY(sujeto, metrica, hora)) WITHOUT ROWID;
    CREATE INDEX medidas_hora ON medidas(hora);
    CREATE TABLE estados(sujeto INTEGER PRIMARY KEY, valor TEXT NOT NULL, desde INTEGER NOT NULL, hora INTEGER NOT NULL);
    CREATE TABLE nonces(nonce TEXT PRIMARY KEY, caduca INTEGER NOT NULL) WITHOUT ROWID;
    CREATE TABLE catalogos(aparato TEXT PRIMARY KEY, hora INTEGER NOT NULL, cuerpo TEXT NOT NULL) WITHOUT ROWID;
    CREATE TABLE rutinas(clave TEXT PRIMARY KEY, nombre TEXT, vista_desde INTEGER NOT NULL) WITHOUT ROWID;
    CREATE TABLE modelos(clave TEXT PRIMARY KEY, cuerpo TEXT NOT NULL) WITHOUT ROWID;
    CREATE TABLE sugerencias(
        id TEXT PRIMARY KEY, clave TEXT NOT NULL, tipo TEXT NOT NULL, importancia INTEGER NOT NULL,
        cuerpo TEXT NOT NULL, partes TEXT NOT NULL, creada INTEGER NOT NULL, caduca INTEGER NOT NULL,
        estado TEXT NOT NULL, respuesta TEXT, respondida INTEGER, avisada INTEGER) WITHOUT ROWID;
    CREATE INDEX sugerencias_estado ON sugerencias(estado, creada);
    CREATE TABLE silencios(
        parte TEXT PRIMARY KEY, hasta INTEGER NOT NULL DEFAULT 0, noes REAL NOT NULL DEFAULT 0,
        sies INTEGER NOT NULL DEFAULT 0, nunca INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID;
    CREATE TABLE textos(clave TEXT PRIMARY KEY, hora INTEGER NOT NULL, cuerpo TEXT NOT NULL) WITHOUT ROWID;
    """,
    # 2 (1.2.0): lo que en casa se ha pedido cambiar de las sugerencias
    """
    CREATE TABLE preferencias(
        id TEXT PRIMARY KEY, hora INTEGER NOT NULL, partes TEXT NOT NULL, cuerpo TEXT NOT NULL,
        titulo TEXT NOT NULL, nota TEXT, aparato TEXT, persona TEXT) WITHOUT ROWID;
    """,
    # 3 (1.3.0): qué hace cada aparato de la red (AdGuard). Solo resúmenes por hora, 90 días
    """
    CREATE TABLE red_aparatos(
        id TEXT PRIMARY KEY, nombre TEXT NOT NULL, ip TEXT, tipo TEXT NOT NULL, vigilado INTEGER NOT NULL,
        protegido INTEGER NOT NULL, cursor INTEGER, desde INTEGER) WITHOUT ROWID;
    CREATE TABLE red_horas(
        aparato TEXT NOT NULL, hora INTEGER NOT NULL, dominio TEXT NOT NULL, consultas INTEGER NOT NULL,
        bloqueadas INTEGER NOT NULL, PRIMARY KEY(aparato, hora, dominio)) WITHOUT ROWID;
    CREATE TABLE red_destinos(
        aparato TEXT NOT NULL, dominio TEXT NOT NULL, primera INTEGER NOT NULL, ultima INTEGER NOT NULL,
        amenaza INTEGER, normal INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(aparato, dominio)) WITHOUT ROWID;
    CREATE TABLE red_presencia(aparato TEXT NOT NULL, hora INTEGER NOT NULL, PRIMARY KEY(aparato, hora)) WITHOUT ROWID;
    CREATE TABLE red_avisos(
        n INTEGER PRIMARY KEY AUTOINCREMENT, aparato TEXT NOT NULL, tipo TEXT NOT NULL, dominio TEXT NOT NULL,
        hora INTEGER NOT NULL, datos TEXT NOT NULL, estado TEXT NOT NULL, avisado INTEGER);
    CREATE INDEX red_avisos_aparato ON red_avisos(aparato, tipo, dominio);
    """,
    # 4 (1.6.0): informes de lo que se le pidió a Hogar y no salió bien, 90 días
    """
    CREATE TABLE informes(
        id TEXT PRIMARY KEY, hora INTEGER NOT NULL, aparato TEXT NOT NULL, persona TEXT, cuerpo TEXT NOT NULL) WITHOUT ROWID;
    CREATE INDEX informes_hora ON informes(hora);
    """,
]


class Base:
    """Una conexión para escribir (con cerrojo) y otra para leer, que en WAL no se bloquean."""

    def __init__(self, ruta: Path):
        self.ruta = ruta
        self._cerrojo = threading.RLock()
        self._cerrojo_lectura = threading.Lock()
        # Una copia entera (VACUUM, comprobación y renombrado) o un borrado, nunca a la vez: así una copia
        # empezada antes de borrar no puede guardarse después con lo borrado.
        self.cerrojo_copia = threading.Lock()
        self._c = self._abrir()
        self._migrar()
        self._l = self._abrir(solo_lectura=True)

    def _abrir(self, solo_lectura: bool = False) -> sqlite3.Connection:
        c = sqlite3.connect(self.ruta, timeout=30, isolation_level=None, check_same_thread=False)
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA secure_delete=ON")
        c.execute("PRAGMA busy_timeout=30000")
        if solo_lectura:
            c.execute("PRAGMA query_only=ON")
        os.chmod(self.ruta, 0o600)
        return c

    def _migrar(self) -> None:
        version = self._c.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRACIONES):
            raise RuntimeError("La base es de una versión más nueva del servicio")
        for i in range(version, len(MIGRACIONES)):
            with self.escribir() as c:
                for sentencia in _sentencias(MIGRACIONES[i]):
                    c.execute(sentencia)
                c.execute(f"PRAGMA user_version={i + 1}")

    @contextmanager
    def escribir(self):
        """Transacción de escritura exclusiva: o se guarda todo o nada."""
        with self._cerrojo:
            c = self._c
            c.execute("BEGIN IMMEDIATE")
            try:
                yield c
            except BaseException:
                c.execute("ROLLBACK")
                raise
            c.execute("COMMIT")

    @contextmanager
    def leer(self):
        with self._cerrojo_lectura:
            yield self._l

    # Ajustes pequeños (clave → JSON)
    def ajuste(self, clave: str, defecto=None):
        with self.leer() as c:
            fila = c.execute("SELECT valor FROM ajustes WHERE clave=?", (clave,)).fetchone()
        return json.loads(fila[0]) if fila else defecto

    def poner_ajuste(self, clave: str, valor) -> None:
        with self.escribir() as c:
            c.execute("INSERT INTO ajustes(clave, valor) VALUES(?, ?) ON CONFLICT(clave) DO UPDATE SET valor=excluded.valor",
                      (clave, json.dumps(valor)))

    def cerrar(self) -> None:
        with self._cerrojo, self._cerrojo_lectura:
            self._l.close()
            self._c.close()

    def tamano(self) -> int:
        total = 0
        for sufijo in ("", "-wal", "-shm"):
            try:
                total += Path(str(self.ruta) + sufijo).stat().st_size
            except OSError:
                pass
        return total

    def vaciar_wal(self) -> None:
        with self._cerrojo:
            self._c.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def copiar(self, carpeta: Path, quedan: int = 3) -> int:
        """Copia coherente (VACUUM INTO), comprobada, con permisos 600. Deja las `quedan` últimas."""
        with self.cerrojo_copia:
            return self._copiar(carpeta, quedan)

    def _copiar(self, carpeta: Path, quedan: int) -> int:
        carpeta.mkdir(mode=0o700, exist_ok=True)
        hora = tiempo.ahora_ms()
        destino = carpeta / f"memoria-{hora}.sqlite"
        temporal = carpeta / f".memoria-{hora}.tmp"
        temporal.unlink(missing_ok=True)
        with self._cerrojo:
            self._c.execute("VACUUM INTO ?", (str(temporal),))
        os.chmod(temporal, 0o600)
        prueba = sqlite3.connect(f"file:{temporal}?mode=ro", uri=True)
        try:
            if prueba.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("La copia no pasa la comprobación")
        finally:
            prueba.close()
        os.replace(temporal, destino)
        copias = sorted(carpeta.glob("memoria-*.sqlite"), key=lambda p: p.stat().st_mtime)
        for vieja in copias[:-quedan]:
            vieja.unlink(missing_ok=True)
        return hora

    def borrar_copias(self, carpeta: Path) -> None:
        for vieja in carpeta.glob("memoria-*.sqlite"):
            vieja.unlink(missing_ok=True)


def _sentencias(script: str):
    # executescript haría COMMIT por su cuenta; se ejecuta sentencia a sentencia dentro de la transacción.
    for trozo in script.split(";"):
        if trozo.strip():
            yield trozo.strip()
