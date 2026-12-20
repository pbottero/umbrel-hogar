# Seguridad

Si encuentras un fallo de seguridad, no abras una incidencia pública: usa «Report a vulnerability» en la
pestaña Security de este repositorio (aviso privado de GitHub).

Cómo está pensado:

- Los datos no salen del Umbrel. La única conexión hacia fuera es la descarga opcional del modelo, de una
  revisión fija de Hugging Face y comprobada por su SHA-256.
- La API (puerto 8471) exige una firma HMAC con la contraseña de la app en cada petición, con hora y número de un
  solo uso; las respuestas van firmadas. Hay freno por intentos fallidos y límites de tamaño, tiempo y conexiones.
- La página (puerto 8470) solo atiende al acceso de Umbrel, sin JavaScript, con CSP estricta y protección CSRF.
  El token de Home Assistant se guarda con permisos 600 y nunca se enseña.
- De Home Assistant solo se lee; la única escritura posible es `shell_command.hogar_enviar`. Solo se conecta a
  direcciones de la red de casa y no sigue redirecciones.
- Contenedores sin root, de solo lectura, sin capacidades y con límites de memoria y procesos. El del modelo no
  tiene puertos ni salida a internet.
- Imágenes y acciones de GitHub fijadas por su huella; sin dependencias de terceros en Python.
