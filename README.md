# Hogar para Umbrel

Tienda de apps de Umbrel con una sola app: **Cerebro de Hogar**, el servicio que acompaña a la app Hogar.

## Qué hace

- Guarda, solo en el Umbrel, lo que pasa en casa: lo que cuenta Home Assistant en directo y lo que manda la app.
- Busca costumbres claras (a la misma hora, al salir o al llegar, una cosa detrás de otra) y propone sugerencias
  prudentes. Avisa de lo que se sale de lo normal: algo encendido mucho más de lo habitual, una temperatura rara,
  un sensor que deja de dar señales.
- Prepara las estadísticas de uso que enseña Hogar en Ajustes.

- Con AdGuard Home conectado (opcional), resume con qué servicios habla cada aparato de la red, avisa de destinos
  peligrosos, nuevos o de un uso raro, y bloquea a un aparato lo que se confirme en la app.

En casa nunca acciona nada: solo propone, y la app pregunta antes. Nunca propone abrir, desbloquear ni quitar la alarma.
La única escritura en Home Assistant es llamar a `shell_command.hogar_enviar` para mandar un aviso.

Inteligencia artificial local opcional (desactivada por defecto): un modelo pequeño en llama.cpp, sin salida a
internet, que solo reescribe el texto de sugerencias ya elegidas y agrupa frases de voz no entendidas. Qué se
propone y en qué orden lo decide siempre el código. Todo lo que escribe se comprueba; si algo no cuadra, se usa
la frase preparada.

## Instalar

1. En Umbrel, App Store → menú → Tiendas de la comunidad, añade `https://github.com/pbottero/umbrel-hogar`.
2. Instala **Cerebro de Hogar**.
3. Ábrela y conecta Home Assistant (dirección de la red de casa y un token de larga duración de un administrador).
4. Si quieres ver qué hacen los aparatos de la red, conecta también AdGuard en esa página (usuario y contraseña).
5. En la app Hogar, pon la dirección del Umbrel, el puerto **8471** y la clave que enseña la página de la app
   (no la contraseña de Umbrel). La primera vez, Hogar fija el certificado del servicio comprobándolo con esa clave.

| Puerto | Para qué |
|---|---|
| 8470 | Página de la app, detrás del acceso de Umbrel |
| 8471 | API para la app Hogar, por HTTPS con certificado propio que la app fija; cada petición y cada respuesta, firmadas |

## La red, con AdGuard

AdGuard ve a qué nombres pregunta cada aparato: no el contenido, ni cuántos datos envía. Un aparato con su propio
DNS (o con DNS cifrado) se lo salta, y entonces ni se ve ni se puede bloquear así.

- Solo se piden las consultas de los aparatos elegidos en la app, uno a uno. Móviles, tabletas y ordenadores no se
  pueden elegir.
- Hacen falta equipos con nombre en AdGuard (Ajustes → Clientes), con su IP y mejor también su MAC.
- Aprende una semana de cada aparato antes de decir que algo suyo es raro (aprovecha lo que AdGuard ya guarda).
- Los bloqueos son reglas propias de AdGuard (`||dominio^$client='Nombre'`) y servicios bloqueados del equipo: se
  ven y se quitan también desde la web de AdGuard. Si allí se cambia el nombre del equipo, sus reglas dejan de valer.

`python3.13 -m pruebas.adguard_falso` levanta un AdGuard inventado para probar.

## Si salta la alarma

Hogar manda el plano de la casa, dónde está cada sensor y cuál es en Home Assistant. Con la alarma sonando, el servicio
apunta por dónde se ha entrado, sigue el recorrido y avisa a los móviles, sin depender de que haya un iPad encendido.

- Con sensores de movimiento dice en qué zona se ha visto a alguien y por qué puertas ha podido salir de ella.
- Con radares de posición (los que dan X e Y) dice junto a qué puerta ha desaparecido. No hace falta ninguno en los cuartos.
- Lo visto y lo deducido van separados. Con el robot en marcha, el movimiento se marca como suyo.
- El plano y los recorridos se quedan en el Umbrel. Se guardan los diez últimos, treinta días como mucho.
- Borrar toda la memoria quita los recorridos y conserva el plano, para que la vigilancia siga. El plano se borra aparte,
  desde Hogar, y con la alarma sonando no se puede.
- No toca la alarma ni ningún aparato: solo mira y avisa.
- El aviso va como urgente y `/v1/alarma` dice si ha llegado (`aviso`): si no consta, la app lo manda también por su cuenta.

## Avisos a los móviles

Opcional. Con la clave de Apple, los avisos de Hogar salen de aquí directos a Apple, y además se piden a Home Assistant, que
los manda a quien falte. Que haya dos salidas es a propósito: un aviso de humo no puede depender de una sola. La clave va
la última: es lo que enciende los avisos directos, y antes de eso Home Assistant tiene que saber preguntar aquí, o sonarían dos veces.

1. Copia `data/avisos/para-home-assistant.json` (lo crea el servicio al arrancar) a la carpeta de avisos de Home Assistant con
   el nombre `cerebro.json`. Lleva una clave que solo sirve para pedir un aviso.
2. Abre Hogar una vez en cada aparato: se apunta solo.
3. Copia en `data/avisos` un `apns.json` como este, con tus datos, y la clave `AuthKey.p8`:
   `{"key_id": "ABCDE12345", "team_id": "FGHIJ67890", "topic": "com.ejemplo.app"}`.

Quien pide un aviso tiene que tener otra salida: `503` o ningún enviado quieren decir que aquí no se ha podido.

## Informes de fallos

La app manda aquí lo que se le pidió y no salió bien: la frase, qué intentó, qué contestó cada cosa y el error. Se ven en la
página de la app, se descargan todos juntos y sirven para arreglar Hogar sin tener el aparato delante. Se guardan 90 días,
500 como mucho, y se borran también con el día, la persona, el aparato o toda la memoria.

## Desarrollo

Solo biblioteca estándar de Python 3.13, sin dependencias de Python. El certificado de la API y la firma de los avisos los hace
el programa `openssl` de la imagen base; los avisos salen con `curl`, porque Apple exige HTTP/2.

```
cd servicio
python3.13 -m unittest discover -s pruebas -t .
```

Las imágenes se publican en `ghcr.io/pbottero/hogar-cerebro` al etiquetar una versión (`v1.0.0`); los pasos
están en [SECURITY.md](SECURITY.md#publicar). Hasta fijar la huella de la imagen en `docker-compose.yml`, una
prueba falla a propósito (`test_PENDIENTE_…`).

`servicio/pruebas/cliente_prueba.py` es un cliente de ejemplo que hace lo mismo que la app: HTTPS con el
certificado fijado según el contrato y cada petición firmada.

## Licencia

MIT. Ver [LICENSE](LICENSE). Seguridad: ver [SECURITY.md](SECURITY.md).
