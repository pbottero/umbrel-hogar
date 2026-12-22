# Seguridad

Si encuentras un fallo de seguridad, no abras una incidencia pública: usa «Report a vulnerability» en la
pestaña Security de este repositorio (aviso privado de GitHub).

## Cómo está pensado

- Los datos se guardan solo en el Umbrel. Hacia internet solo hay dos conexiones, las dos opcionales: la descarga del
  modelo, de una revisión fija de Hugging Face y comprobada por su SHA-256, y los avisos, que van a Apple
  (`api.push.apple.com`) con su título y su texto.
- Entre la app y el Umbrel los datos viajan por la red de casa (o por la VPN), cifrados con TLS 1.2 o más. El
  certificado lo crea el servicio al primer arranque; la app lo fija la primera vez y solo lo acepta si la
  respuesta firmada de `/v1/estado` dice esa misma huella, así que un intermediario no puede colarse.
- Además, cada petición lleva una firma HMAC con la clave de la app, con hora y número de un solo uso, y las
  respuestas van firmadas. Hay freno por intentos fallidos (que no bloquea lo bien firmado) y límites de tamaño,
  tiempo y conexiones.
- La clave de la app no es la contraseña de Umbrel: sale de ella y de una sal al azar guardada en el Umbrel. La
  enseña la página de la app, que tiene un botón «Cambiar clave»: la anterior deja de valer en el acto.
- Con Home Assistant se habla por la dirección que se ponga en la página. Si es `http://` y Home Assistant está en
  otro equipo, ese tráfico va sin cifrar por la red de casa; con `host.docker.internal` no sale del Umbrel.
- De Home Assistant solo se lee; la única escritura posible es `shell_command.hogar_enviar`. Solo se conecta a
  direcciones de la red de casa y no sigue redirecciones.
- De AdGuard Home solo se leen los equipos, las reglas, los servicios y las consultas de un equipo concreto por su IP;
  solo se escriben las reglas propias y la ficha de un equipo, por orden firmada de la app. Lo protegido (router,
  servidor y lo que se marque) no se puede bloquear, y eso lo comprueba el servicio, no solo la app.
- Los avisos: la clave `.p8` la copia el dueño en `data/avisos` y el servicio solo la lee. Los identificadores de los
  aparatos se guardan ahí (600) y no salen en la página, en la API ni en el registro. `openssl` y `curl` reciben los
  datos por la entrada estándar, no como argumentos. Home Assistant tiene una clave propia que solo vale para
  `POST /v1/avisos/enviar`. Esas rutas no usan la base de datos: sus números de un solo uso van en memoria y, tras
  un reinicio, se rechaza lo firmado antes de arrancar.
- Contenedores sin root, de solo lectura, sin capacidades y con límites de memoria (sin intercambio) y procesos.
  El del modelo no tiene puertos ni salida a internet.
- Acciones de GitHub e imágenes de terceros fijadas por su huella; la imagen propia se fija en cuanto se publica
  (ver «Publicar»). Sin dependencias de terceros en Python.

## Lo que hay que saber

- **La página de la app confía en el propio Umbrel.** Solo atiende a lo que llega por la pasarela de Docker con
  las cabeceras que pone el acceso de Umbrel, y los cambios piden además el token CSRF. Pero cualquier programa que
  corra en el propio Umbrel con red del anfitrión puede imitar eso, leer la clave y cambiar la conexión con Home
  Assistant. Es el mismo modelo que el resto de apps de Umbrel: el equipo se da por fiable.
- **El token de Home Assistant tiene que ser de administrador.** Home Assistant solo deja seguir los cambios en
  directo (`/api/stream`) a un administrador, así que no se puede usar un usuario limitado. Con ese token se puede
  llamar a cualquier servicio de Home Assistant; este código solo deja llamar a `shell_command.hogar_enviar`, pero
  quien ejecute código dentro del contenedor podría usarlo. Conviene crear un usuario administrador propio para
  este servicio, para poder retirarle el token y ver lo que hace en el registro de Home Assistant. El token se
  guarda en `data/home-assistant.json` (600) y entra en las copias de seguridad de Umbrel.
- **La contraseña de AdGuard lo puede todo en AdGuard.** No tiene usuarios limitados. Se guarda en
  `data/adguard.json` (600), entra en las copias de Umbrel y no se vuelve a enseñar. Este código solo usa las rutas de
  arriba, pero quien ejecute código dentro del contenedor podría usarla para más.
- **Quien tenga la clave `.p8` puede mandar avisos a los aparatos apuntados.** Está en el Umbrel, sin cifrar, y entra en
  sus copias de seguridad. Si se pierde, se revoca en la cuenta de Apple Developer.
- **Nada se borra solo con el paso del tiempo** (salvo el texto de la voz, los informes de fallos y lo de la red, a los 90 días; dejar de
  mirar un aparato borra lo suyo). La página y
  `/v1/estado` dicen cuánto ocupan los datos y cuánto espacio queda.
- **Borrar** una persona, un aparato o un día lo quita de la base y de las copias propias del servicio. Las copias
  de seguridad que haga Umbrel por su cuenta no se tocan.
- **Borrar todo** quita también los recorridos de la alarma. El plano se conserva para que la vigilancia siga; se borra
  aparte, desde Hogar (Ajustes → Avisos → Vigilancia del Umbrel), y entonces deja de vigilar.

## Publicar

1. Etiquetar `vX.Y.Z` (igual que `VERSION` en `servicio/hogar_cerebro/config.py`). El flujo «Publicar imagen»
   construye la imagen para amd64 y arm64, firma su procedencia y deja la huella en su resumen.
2. Poner el paquete `hogar-cerebro` de GHCR como público.
3. Cambiar `@sha256:PENDIENTE` en `hogar-cerebro/docker-compose.yml` por esa huella. Hasta entonces la prueba
   `test_PENDIENTE_todas_las_imagenes_fijadas_por_su_huella` falla a propósito.
4. Comprobar: `gh attestation verify oci://ghcr.io/pbottero/hogar-cerebro@sha256:… --owner pbottero`.
