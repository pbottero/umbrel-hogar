# Seguridad

Si encuentras un fallo de seguridad, no abras una incidencia pública: usa «Report a vulnerability» en la
pestaña Security de este repositorio (aviso privado de GitHub).

Cómo está pensado:

- Los datos se guardan solo en el Umbrel. La única conexión hacia internet es la descarga opcional del modelo, de
  una revisión fija de Hugging Face y comprobada por su SHA-256.
- Entre la app y el Umbrel los datos viajan por la red de casa (o por la VPN), cifrados con TLS 1.2 o más. El
  certificado lo crea el servicio al primer arranque; la app lo fija la primera vez y solo lo acepta si la
  respuesta firmada de `/v1/estado` dice esa misma huella, así que un intermediario no puede colarse.
- Además, cada petición lleva una firma HMAC con la clave de la app, con hora y número de un solo uso, y las
  respuestas van firmadas. Hay freno por intentos fallidos (que no bloquea lo bien firmado) y límites de tamaño,
  tiempo y conexiones.
- Con Home Assistant se habla por la dirección que se ponga en la página. Si es `http://` y Home Assistant está en
  otro equipo, ese tráfico va sin cifrar por la red de casa; con `host.docker.internal` no sale del Umbrel.
- La página (puerto 8470) solo atiende al acceso de Umbrel, sin JavaScript, con CSP estricta y protección CSRF.
  El token de Home Assistant se guarda con permisos 600 y nunca se enseña.
- De Home Assistant solo se lee; la única escritura posible es `shell_command.hogar_enviar`. Solo se conecta a
  direcciones de la red de casa y no sigue redirecciones.
- Contenedores sin root, de solo lectura, sin capacidades y con límites de memoria y procesos. El del modelo no
  tiene puertos ni salida a internet.
- Imágenes y acciones de GitHub fijadas por su huella; sin dependencias de terceros en Python.
