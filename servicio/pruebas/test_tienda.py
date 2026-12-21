"""Comprobaciones de los ficheros de la tienda y de los flujos de GitHub (sin dependencias: texto y regex)."""

import base64
import os
import re
import unittest
from pathlib import Path

from hogar_cerebro import config

RAIZ = Path(__file__).resolve().parents[2]
APP = RAIZ / "hogar-cerebro"


class Tienda(unittest.TestCase):
    def setUp(self):
        if not (RAIZ / "umbrel-app-store.yml").exists():
            self.skipTest("fuera del repositorio")
        self.manifiesto = (APP / "umbrel-app.yml").read_text()
        self.compose = (APP / "docker-compose.yml").read_text()

    def test_ids_y_version(self):
        self.assertIn("id: hogar\n", (RAIZ / "umbrel-app-store.yml").read_text())
        self.assertIn("id: hogar-cerebro\n", self.manifiesto)
        self.assertIn(f'version: "{config.VERSION}"', self.manifiesto)
        self.assertIn(f"image: ghcr.io/pbottero/hogar-cerebro:{config.VERSION}", self.compose)
        self.assertIn("deterministicPassword: true", self.manifiesto)
        self.assertIn('defaultUsername: ""', self.manifiesto)
        self.assertIn("permissions: []", self.manifiesto)

    # ------------------------------------------------------------------------------------------------------
    # PENDIENTE A PROPÓSITO: falla hasta que se ponga en docker-compose.yml la huella real de la imagen publicada
    # (la deja el flujo «Publicar imagen» en su resumen). Solo se salta mientras se publica (HOGAR_PUBLICANDO=1).
    # ------------------------------------------------------------------------------------------------------
    @unittest.skipIf(os.environ.get("HOGAR_PUBLICANDO") == "1", "al publicar todavía no existe la huella")
    def test_PENDIENTE_todas_las_imagenes_fijadas_por_su_huella(self):
        imagenes = re.findall(r"^\s*image:\s*(\S+)", self.compose, re.M)
        self.assertEqual(len(imagenes), 2)
        for imagen in imagenes:
            self.assertRegex(imagen, r"@sha256:[0-9a-f]{64}$",
                             f"PENDIENTE: fijar la huella de {imagen.split('@')[0]} (está en el resumen del flujo)")

    def test_la_imagen_principal_espera_su_huella(self):
        self.assertRegex(self.compose, rf"image: ghcr\.io/pbottero/hogar-cerebro:{re.escape(config.VERSION)}"
                                       r"@sha256:(PENDIENTE|[0-9a-f]{64})\n")

    def test_publicar_deja_la_huella_y_la_atestacion(self):
        flujo = (RAIZ / ".github" / "workflows" / "publicar.yml").read_text()
        self.assertIn("HOGAR_PUBLICANDO: \"1\"", flujo)
        self.assertIn("uses: actions/attest-build-provenance@", flujo)
        self.assertIn("push-to-registry: true", flujo)
        self.assertIn("id-token: write", flujo)
        self.assertIn("attestations: write", flujo)
        self.assertIn("GITHUB_STEP_SUMMARY", flujo)
        dependabot = (RAIZ / ".github" / "dependabot.yml").read_text()
        for ecosistema, carpeta in (("github-actions", "/"), ("docker", "/servicio")):
            self.assertRegex(dependabot, rf"package-ecosystem: {ecosistema}\n\s+directory: {carpeta}\n")

    def test_icono_es_el_svg_del_repositorio(self):
        icono = re.search(r"^icon: data:image/svg\+xml;base64,(\S+)$", self.manifiesto, re.M).group(1)
        self.assertEqual(base64.b64decode(icono), (APP / "icono.svg").read_bytes())

    def test_modelo_desactivado_por_defecto_y_fijado(self):
        self.assertEqual(self.compose.count("MODELO: desactivado"), 2)
        self.assertIn('default: "desactivado"', self.manifiesto)
        self.assertRegex(self.compose, r"image: ghcr\.io/ggml-org/llama\.cpp@sha256:[0-9a-f]{64}\n")
        self.assertIn("--reasoning off --reasoning-budget 0", self.compose)
        self.assertIn("internal: true", self.compose)
        bloque_modelo = self.compose.split("  modelo:\n", 1)[1].split("\nnetworks:", 1)[0]
        self.assertNotIn("ports:", bloque_modelo)

    def test_el_modelo_solo_arranca_un_fichero_de_su_carpeta(self):
        # Informativo: en el `case`, `*` también admite «/»; se rechaza antes cualquier nombre con «/».
        import os
        import subprocess
        import tempfile
        orden = self.compose.split("      - |\n", 1)[1].split("    healthcheck:", 1)[0]
        orden = "\n".join(l[8:] for l in orden.splitlines()).replace("$$", "$")
        with tempfile.TemporaryDirectory() as d:
            orden = orden.replace("/modelos", d).replace("sleep 30", "exit 3")
            orden = orden.split("exec /app/llama-server", 1)[0] + 'echo "lanza $f"\n'
            os.makedirs(f"{d}/modelo-0")
            for nombre in ("modelo-ab12.gguf", "clave", "modelo-0/x.gguf"):
                with open(f"{d}/{nombre}", "w") as f:
                    f.write("x")
            for activo, lanza in (("modelo-ab12.gguf", True), ("modelo-0/x.gguf", False), ("modelo-.gguf", False),
                                  ("../modelo-ab12.gguf", False), ("modelo-zz.gguf", False)):
                with open(f"{d}/activo", "w") as f:
                    f.write(activo)
                r = subprocess.run(["/bin/sh", "-c", orden], env={"MODELO": "activado", "PATH": "/usr/bin:/bin"},
                                   capture_output=True, text=True, timeout=10)
                self.assertEqual(r.returncode == 0 and "lanza" in r.stdout, lanza, (activo, r.stdout, r.stderr))

    def test_contenedores_endurecidos(self):
        for servicio in ("servicio", "modelo"):
            bloque = self.compose.split(f"  {servicio}:\n", 1)[1].split("\n\n", 1)[0]
            for linea in ('user: "1000:1000"', "read_only: true", "- ALL", "no-new-privileges:true", "mem_limit:", "memswap_limit:",
                          "pids_limit:", "cpus:", "healthcheck:"):
                self.assertIn(linea, bloque, f"{servicio}: {linea}")

    def test_flujos_de_github(self):
        for flujo in (RAIZ / ".github" / "workflows").glob("*.yml"):
            texto = flujo.read_text()
            self.assertNotIn("pull_request_target", texto)
            self.assertIn("permissions: {}", texto)
            for uso in re.findall(r"uses: (\S+)", texto):
                self.assertRegex(uso, r"@[0-9a-f]{40}$", f"{flujo.name}: {uso}")
            self.assertEqual(set(re.findall(r"secrets\.(\w+)", texto)) - {"GITHUB_TOKEN"}, set())
            # Nada de ${{ … }} dentro de `run`: se pasa por variables de entorno.
            for bloque in re.findall(r"run: \|?\n?((?:.*\n)*?)(?=\s*- |\s*$)", texto):
                self.assertNotIn("${{", bloque, flujo.name)
            for linea in texto.splitlines():
                if linea.strip().startswith("run:"):
                    self.assertNotIn("${{", linea, flujo.name)
