"""Lo que se ve en el panel: una sola página, sin JavaScript. Aquí no se decide nada; eso lo hace panel.py."""

import html
import re
from datetime import datetime, timedelta

from . import config, tiempo

CSS = """
:root{color-scheme:light dark;--fondo:#e3e3e5;--ficha:#eeeef0;--pieza:#f9f9fa;--pista:#dcdcdf;--texto:#1c1c1e;--suave:#5c5c62;--tono:#77777d;
--tinta:#2b2b2e;--sobre:#fff;--bien:#1f7a3d;--ojo:#9a3f0e;--mal:#b3241a}
@media(prefers-color-scheme:dark){:root{--fondo:#0e0e10;--ficha:#18181a;--pieza:#212124;--pista:#2e2e32;--texto:#f5f5f7;--suave:#a0a0a7;--tono:#7d7d84;
--tinta:#ececee;--sobre:#1c1c1e;--bien:#5bd07f;--ojo:#f0a070;--mal:#ff7b70}}
*{box-sizing:border-box}
body{font:17px/1.5 system-ui,sans-serif;background:var(--fondo);color:var(--texto);margin:0 auto;max-width:44rem;padding:2.5rem 1.25rem 4rem}
header{display:flex;align-items:center;gap:1.1rem;margin:0 0 2rem}
header img{width:64px;height:64px;border-radius:15px}
h1{font-size:clamp(2rem,8vw,3rem);font-weight:500;letter-spacing:-.045em;line-height:1.05;margin:0}h1 span{color:var(--tono)}
h2{font-size:1.3rem;font-weight:500;letter-spacing:-.025em;line-height:1.3;margin:0}
p{margin:.5rem 0}.suave,small{color:var(--suave)}small{font-size:.88rem;display:block}
section{background:var(--ficha);border-radius:30px;padding:1.4rem;margin:0 0 1.1rem}
.titulo{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:.4rem 1rem}
.estado{display:inline-flex;align-items:center;gap:.5rem;font-size:.92rem;font-weight:600;background:var(--pieza);border-radius:20px;padding:.35rem .9rem}
.estado::before{content:"";width:.55rem;height:.55rem;border-radius:50%;background:currentColor}
.bien{color:var(--bien)}.ojo{color:var(--ojo)}.mal{color:var(--mal)}
.cifras{display:grid;grid-template-columns:repeat(3,1fr);gap:.6rem;margin:1.2rem 0 0}
.cifras div{display:flex;flex-direction:column-reverse;justify-content:flex-end;background:var(--pieza);border-radius:22px;padding:.9rem 1rem}
.cifras dt{color:var(--suave);font-size:.85rem;line-height:1.3}
.cifras dd{margin:0;font-size:clamp(1.1rem,5vw,1.8rem);font-weight:500;letter-spacing:-.04em;font-variant-numeric:tabular-nums;line-height:1.3}
.aviso{background:var(--pieza);border-radius:22px;padding:.9rem 1.2rem;margin:0 0 1.1rem;font-weight:600}
ol{margin:.75rem 0;padding-left:1.4rem}li{margin:.35rem 0}a{color:inherit;text-underline-offset:.15em}
label{display:block;font-weight:600;margin:1.1rem 0 .4rem}
input{width:100%;min-height:50px;padding:.6rem 1.1rem;font:inherit;color:inherit;background:var(--fondo);border:1px solid var(--tono);border-radius:25px}
button{min-height:52px;margin-top:1.1rem;padding:.5rem 1.7rem;font:inherit;font-weight:600;border:0;border-radius:26px;background:var(--tinta);color:var(--sobre);cursor:pointer}
.cuidado{background:var(--pista);color:var(--mal)}
details{background:var(--pieza);border-radius:22px;margin-top:.6rem;padding:0 1.1rem}details[open]{padding-bottom:1.1rem}
summary{display:flex;justify-content:space-between;align-items:center;gap:1rem;min-height:54px;font-weight:600;cursor:pointer;list-style:none}
summary::-webkit-details-marker{display:none}
summary::after{content:"";flex:none;width:.5rem;height:.5rem;margin:0 .3rem;border:solid var(--suave);border-width:0 2px 2px 0;transform:rotate(45deg)}
[open]>summary::after{transform:rotate(225deg)}
.solo{padding:.6rem}.solo>details{margin:0}
:focus-visible{outline:3px solid var(--tinta);outline-offset:3px;border-radius:22px}
code{font:.92rem/1.6 ui-monospace,monospace;overflow-wrap:anywhere}
.clave{display:block;padding:.9rem 1.1rem;background:var(--fondo);border-radius:18px;-webkit-user-select:all;user-select:all}
.datos{margin:0}.datos div{padding:.55rem 0;border-top:1px solid var(--pista)}.datos div:first-child{border:0}
.datos dt{color:var(--suave);font-size:.88rem}.datos dd{margin:0}
"""
# Mensaje de vuelta tras cada botón: texto y si es un problema.
MENSAJES = {"ok": ("Guardado.", False), "quitado": ("Conexión quitada.", False),
            "clave": ("Clave cambiada. La anterior ya no vale: pega la nueva en Hogar en cada aparato.", False),
            "token": ("Falta el token: con una dirección nueva hay que volver a ponerlo.", True),
            "direccion": ("La dirección no vale. Usa la de la red de casa, por ejemplo http://host.docker.internal:8123.", True),
            "adguard": ("AdGuard guardado. Ahora elige en Hogar, en Red, qué aparatos mirar.", False),
            "adguard-quitado": ("AdGuard quitado. Los bloqueos que hubiera puestos siguen en AdGuard.", False),
            "adguard-mal": ("Revisa la dirección, el usuario y la contraseña de AdGuard.", True),
            "invalido": ("Revisa los datos.", True)}
DIRECCION_ADGUARD = "http://host.docker.internal:8095"
RED = {"conectado": ("bien", "Conectado"), "conectando": ("ojo", "Conectando…"), "sin conexion": ("mal", "Sin conexión"),
       "sin permiso": ("mal", "Contraseña no válida"), "falta": ("ojo", "Sin conectar")}
INFORMES = 20      # los que se ven en la página; en la descarga van todos
DIRECCION = "http://host.docker.internal:8123"
MODELO = {"apagado": "Apagado", "descargando": "Descargando", "listo": "Listo",
          "sin memoria": "En espera (poca memoria libre)", "error": "Error al preparar"}
MESES = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
# Estado de Home Assistant: color, dos palabras para su tarjeta, y titular y explicación para la de arriba.
CASA = {
    "conectado": ("bien", "Conectado", "Está aprendiendo de tu casa",
                  "Mira lo que pasa en casa y busca costumbres. Cuando ve una clara, te la propone en la app Hogar."),
    "esperando": ("ojo", "Conectando…", "Conectando con Home Assistant", "Tarda unos segundos. Esta página se actualiza sola."),
    "sin conexion": ("mal", "Sin conexión", "No llega a Home Assistant",
                     "Lo sigue intentando solo. Mira que Home Assistant esté encendido y que la dirección sea la buena."),
    "sin permiso": ("mal", "Sin permiso", "Home Assistant no acepta el token",
                    "Crea un token nuevo con un usuario administrador y guárdalo aquí abajo."),
    "falta": ("ojo", "Sin conectar", "Falta conectar Home Assistant",
              "Es de donde aprende: hasta que lo conectes, no recoge nada. Son dos minutos."),
}

# Detrás de «Cerebro», cómo está.
TONO = {"conectado": "aprendiendo", "esperando": "conectando", "sin conexion": "sin conexión", "sin permiso": "sin permiso", "falta": "sin conectar"}


def _numero(n) -> str:
    return f"{int(n or 0):,}".replace(",", ".")


def _tamano(n) -> str:
    n = int(n or 0)
    for unidad, base in (("GB", 1024**3), ("MB", 1024**2)):
        if n >= base:
            return f"{n / base:.1f} {unidad}".replace(".", ",")
    return f"{max(1, round(n / 1024))} KB"


def _agrupada(huella: str | None) -> str:
    """Huella del certificado en grupos de 2 (como la enseñan los navegadores), para compararla a ojo."""
    return ":".join(huella[i:i + 2] for i in range(0, len(huella), 2)).upper() if huella else ""


def _cuando(ms, zona, ahora: datetime) -> str:
    if not ms:
        return "nunca"
    t = datetime.fromtimestamp(ms / 1000, tz=zona)
    if t.date() == ahora.date():
        return f"hoy, {t:%H:%M}"
    if t.date() == ahora.date() - timedelta(days=1):
        return f"ayer, {t:%H:%M}"
    return f"{t.day} {MESES[t.month - 1]}" + (f" {t.year}" if t.year != ahora.year else f", {t:%H:%M}")


def _perfil(equipo: str) -> str:
    """Enlace al perfil de Home Assistant, que en Umbrel está en el mismo equipo que esta página."""
    m = re.fullmatch(r"([A-Za-z0-9.-]{1,253})(?::\d{1,5})?", equipo)
    if not m:
        return "En Home Assistant, abre tu perfil y entra en <b>Seguridad</b>."
    return (f'Abre <a href="http://{html.escape(m[1])}:8123/profile/security" target="_blank" rel="noopener">tu perfil de '
            "Home Assistant, en Seguridad</a>.")


def _boton(ruta: str, csrf: str, texto: str) -> str:
    return (f'<form method="post" action="{ruta}"><input type="hidden" name="csrf" value="{csrf}">'
            f'<button class="cuidado">{texto}</button></form>')


def _informe(i: dict, zona, ahora: datetime) -> str:
    e_ = html.escape
    fallos = i["errores"] + [f'{p["herramienta"]}: {p["resultado"]}' for p in i["pasos"] if p["fallo"]]
    if i["resultado"] == "sin terminar":
        fallos.append("Se quedó sin terminar.")
    partes = (("Qué falló", fallos), ("Qué hizo", i["hecho"]), ("Qué contestó", i["respuestas"]))
    datos = "".join(f'<div><dt>{t}</dt><dd>{"<br>".join(e_(x[:600]) for x in xs)}</dd></div>' for t, xs in partes if xs)
    donde = " · ".join(x for x in (i["aparato"]["nombre"], _cuando(i["hora"], zona, ahora), i["version"]) if x)
    return (f'<details><summary>{e_(i["texto"][:120] or "Sin texto")}</summary><small>{e_(donde)}</small>'
            f'<dl class="datos">{datos}</dl></details>')


def dibujar(e: dict, *, zona, direccion: str | None, clave: str, hogar: int | None, puerto: int, csrf: str,
            equipo: str, mensaje: str | None, adguard: tuple = (None, None), red: str = "falta",
            sin_leer: tuple | list = (), informes: tuple | list = ()) -> str:
    e_ = html.escape
    ahora = datetime.fromtimestamp(tiempo.ahora_ms() / 1000, tz=zona)
    estado = e["ha"]["estado"]
    if direccion is None:
        estado = "falta"
    elif estado not in ("conectado", "sin conexion", "sin permiso"):
        estado = "esperando"
    color, corto, titular, explicacion = CASA[estado]
    aviso, problema = "", False
    if mensaje in MENSAJES:
        texto, problema = MENSAJES[mensaje]
        aviso = f'<p class="aviso {"mal" if problema else "bien"}" role="{"alert" if problema else "status"}">{e_(texto)}</p>'
    dias = max(1, (ahora.date() - datetime.fromtimestamp(e["desde"] / 1000, tz=zona).date()).days + 1) if e.get("desde") else 0
    cifras = f"""<dl class="cifras"><div><dt>{"día guardado" if dias == 1 else "días guardados"}</dt><dd>{_numero(dias)}</dd></div>
<div><dt>cambios en casa</dt><dd>{_numero(e["registros"])}</dd></div>
<div><dt>último cambio</dt><dd>{e_(_cuando(e["ha"]["ultimo"], zona, ahora).removeprefix("hoy, "))}</dd></div></dl>""" if e["registros"] else ""

    formulario = f"""<form method="post" action="/guardar"><input type="hidden" name="csrf" value="{csrf}">
<label for="d">Dirección de Home Assistant</label>
<input id="d" name="direccion" inputmode="url" autocapitalize="none" spellcheck="false" value="{e_(direccion or DIRECCION)}" autocomplete="off">
<small>Si Home Assistant está en este mismo Umbrel, déjala como está.</small>
<label for="t">Token de acceso de larga duración</label>
<input id="t" name="token" type="password" autocomplete="off" placeholder="{"Ya guardado" if direccion else "Pégalo aquí"}">
{"<small>Déjalo vacío para mantener el de ahora.</small>" if direccion else ""}
<button>{"Guardar" if direccion else "Conectar"}</button></form>"""
    pasos = f"""<ol><li>{_perfil(equipo)} Tu usuario tiene que ser administrador.</li>
<li>Abajo del todo, en <b>Tokens de acceso de larga duración</b>, pulsa <b>Crear token</b> y llámalo «Cerebro de Hogar».</li>
<li>Cópialo: solo se enseña esa vez. Pégalo aquí.</li></ol>"""
    if direccion:
        abierto = " open" if problema or estado == "sin permiso" else ""
        casa = f"""<details{abierto}><summary>Cambiar la conexión</summary>{pasos}{formulario}</details>
<details><summary>Quitar la conexión</summary><p>Dejará de aprender hasta que la vuelvas a poner. Lo guardado no se borra.</p>
{_boton("/quitar", csrf, "Quitar conexión")}</details>"""
    else:
        casa = pasos + formulario
    if adguard[0] is None:
        red = "falta"
    elif red == "falta":
        red = "conectando"
    red_color, red_corto = RED.get(red, RED["conectando"])
    red_fallos = ""
    if sin_leer and red == "conectado":
        red_color, red_corto = "ojo", "Falla un aparato" if len(sin_leer) == 1 else f"Fallan {len(sin_leer)} aparatos"
        red_fallos = f"""<p class="aviso mal" role="status">No se puede leer: {e_(", ".join(sin_leer))}. Se vuelve a probar solo.</p>"""
    formulario_red = f"""<form method="post" action="/adguard"><input type="hidden" name="csrf" value="{csrf}">
<label for="ad">Dirección de AdGuard</label>
<input id="ad" name="direccion" inputmode="url" autocapitalize="none" spellcheck="false" value="{e_(adguard[0] or DIRECCION_ADGUARD)}" autocomplete="off">
<small>Si AdGuard está en este mismo Umbrel, déjala como está.</small>
<label for="au">Usuario de AdGuard</label>
<input id="au" name="usuario" autocapitalize="none" spellcheck="false" value="{e_(adguard[1] or "")}" autocomplete="off">
<label for="ac">Contraseña de AdGuard</label>
<input id="ac" name="contrasena" type="password" autocomplete="off" placeholder="{"Ya guardada" if adguard[0] else ""}">
<small>Se guarda solo en este Umbrel. AdGuard no tiene claves limitadas: con esta se puede cambiar todo en él.</small>
<button>{"Guardar" if adguard[0] else "Conectar"}</button></form>"""
    if adguard[0]:
        red_casa = f"""<details{" open" if red == "sin permiso" else ""}><summary>Cambiar la conexión</summary>{formulario_red}</details>
<details><summary>Quitar la conexión</summary><p>Dejará de mirar los aparatos. Los bloqueos ya puestos siguen en AdGuard.</p>
{_boton("/adguard-quitar", csrf, "Quitar AdGuard")}</details>"""
    else:
        red_casa = f"<details><summary>Conectar</summary>{formulario_red}</details>"
    if hogar:
        hogar_color, hogar_corto = "bien", "Conectada"
        hogar_texto = f"Última vez que habló con esta página: {_cuando(hogar, zona, ahora)}."
    else:
        hogar_color, hogar_corto = "ojo", "Sin conectar"
        hogar_texto = "Es donde verás las ideas. Se conecta con una clave, que se pega en cada aparato."
    avisos = e["avisos"]
    if avisos["estado"] == "preparados":
        n = avisos["aparatos"]
        av_color, av_corto = "bien", "Preparados"
        av_texto = f"Los avisos de Hogar salen de aquí directos a {n} aparato{'' if n == 1 else 's'}. Si esto fallara, los manda Home Assistant."
    elif avisos["estado"] == "sin aparatos":
        av_color, av_corto = "ojo", "Sin aparatos"
        av_texto = "La clave de Apple está. Falta abrir Hogar una vez en cada aparato para que se apunte. Mientras, los manda Home Assistant."
    else:
        av_color, av_corto = "ojo", "Por Home Assistant"
        n = avisos["aparatos"]
        av_texto = ("Los avisos salen por Home Assistant. Para que salgan de aquí falta la clave de Apple. "
                    f"Aparatos ya apuntados: {n}.")
    n = e["informes"]
    inf_corto = "Ninguno" if not n else f"{_numero(n)} guardado{'' if n == 1 else 's'}"
    lista_informes = "".join(_informe(i, zona, ahora) for i in informes)
    if n:
        lista_informes += '<p><a href="/informes.json" download>Descargar todos</a></p>'
    # Mientras conecta, la página se vuelve a pedir sola (no hay JavaScript); en los demás casos no, por si se está escribiendo.
    refresco = '<meta http-equiv="refresh" content="4;url=/">' if estado == "esperando" and not problema else ""
    return f"""<!doctype html><html lang="es"><head><meta charset="utf-8">{refresco}
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Cerebro de Hogar</title>
<link rel="icon" type="image/png" href="/icono.png"><link rel="apple-touch-icon" href="/icono.png">
<style>{CSS}</style></head><body>
<header><img src="/icono.png" alt="" width="64" height="64"><h1>Cerebro <span>{TONO[estado]}</span></h1></header>
<main>{aviso}
<section>{"" if estado == "conectado" else f'<h2 class="{color}">{titular}</h2>'}<p>{explicacion}</p>{cifras}</section>
<section><div class="titulo"><h2>Home Assistant</h2><span class="estado {color}">{corto}</span></div>
<p class="suave">De aquí sale lo que pasa en casa. Solo lee y manda avisos: nunca enciende ni apaga nada.</p>{casa}</section>
<section><div class="titulo"><h2>AdGuard</h2><span class="estado {red_color}">{red_corto}</span></div>
<p class="suave">Para ver con quién habla cada aparato de la red. Solo mira los que elijas en Hogar, y solo bloquea lo que confirmes allí.</p>{red_fallos}{red_casa}</section>
<section><div class="titulo"><h2>App Hogar</h2><span class="estado {hogar_color}">{hogar_corto}</span></div>
<p class="suave">{e_(hogar_texto)}</p>
<details><summary>Ver la clave para Hogar</summary>
<ol><li>Pulsa la clave para seleccionarla entera y cópiala.</li>
<li>En Hogar, abre <b>Ajustes › Sistema › Cerebro y estadísticas</b> y pégala. Si no ves esa pantalla, actualiza Hogar.</li></ol>
<code class="clave">{e_(clave)}</code><small>No se la des a nadie: con ella se puede leer lo que se guarda aquí.</small></details>
<details><summary>Cambiar la clave</summary>
<p>Hazlo si crees que alguien la ha visto. La de ahora deja de valer en el acto y tendrás que pegar la nueva en cada aparato.</p>
{_boton("/clave", csrf, "Cambiar clave")}</details></section>
<section><div class="titulo"><h2>Avisos al móvil</h2><span class="estado {av_color}">{av_corto}</span></div>
<p class="suave">{av_texto}</p>
<details><summary>Poner la clave de Apple</summary>
<ol><li>Antes, abre Hogar una vez en cada aparato y mira aquí que estén todos apuntados.</li>
<li>En <b>Archivos</b> de Umbrel, copia <code>AuthKey.p8</code> y <code>apns.json</code> de la carpeta de avisos de Home Assistant.</li>
<li>Pégalos en la carpeta <code>data/avisos</code> de Cerebro de Hogar. Cópialos, no los muevas: Home Assistant los sigue necesitando.</li></ol>
<small>No abras la clave ni se la des a nadie: con ella se pueden mandar avisos a tus aparatos.</small></details></section>
<section><div class="titulo"><h2>Informes</h2><span class="estado {"ojo" if n else "bien"}">{inf_corto}</span></div>
<p class="suave">Lo que se le pidió a Hogar y no salió bien, de todos los aparatos. Se borran a los 90 días.</p>{lista_informes}</section>
<section class="solo"><details><summary>Detalles técnicos</summary><dl class="datos">
<div><dt>Versión</dt><dd>{e_(config.VERSION)}</dd></div>
<div><dt>Medidas guardadas</dt><dd>{_numero(e["medidas"])}</dd></div>
<div><dt>Ocupan</dt><dd>{_tamano(e["tamano"])} · quedan libres {_tamano(e["libre"])}</dd></div>
<div><dt>Última copia</dt><dd>{e_(_cuando(e["copia"], zona, ahora))}</dd></div>
<div><dt>Inteligencia artificial</dt><dd>{e_(MODELO.get(e["modelo"]["estado"], ""))}. Se cambia en los ajustes de la app en Umbrel.</dd></div>
<div><dt>Puerto para Hogar</dt><dd>{puerto} (HTTPS)</dd></div>
<div><dt>Certificado</dt><dd><code>{e_(_agrupada(e["certificado"]))}</code></dd></div></dl></details></section>
</main></body></html>"""
