# Tienda Hogar para Umbrel

Tienda de apps de Umbrel con una sola app: **Memoria de Hogar**, el servicio que acompaña a la app Hogar.

## Qué hace

- Guarda, solo en el Umbrel, lo que pasa en casa: lo que cuenta Home Assistant en directo y lo que manda la app.
- Busca costumbres claras (a la misma hora, al salir o al llegar, una cosa detrás de otra) y propone sugerencias
  prudentes. Avisa de lo que se sale de lo normal: algo encendido mucho más de lo habitual, una temperatura rara,
  un sensor que deja de dar señales.
- Prepara las estadísticas de uso que enseña Hogar en Ajustes.

Nunca acciona nada: solo propone, y la app pregunta antes. Nunca propone abrir, desbloquear ni quitar la alarma.
La única escritura en Home Assistant es llamar a `shell_command.hogar_enviar` para mandar un aviso.

Inteligencia artificial local opcional (desactivada por defecto): un modelo pequeño en llama.cpp, sin salida a
internet, que solo reescribe el texto de sugerencias ya elegidas y agrupa frases de voz no entendidas. Qué se
propone y en qué orden lo decide siempre el código. Todo lo que escribe se comprueba; si algo no cuadra, se usa
la frase preparada.

## Instalar

1. En Umbrel, App Store → menú → Tiendas de la comunidad, añade `https://github.com/pbottero/tienda-hogar`.
2. Instala **Memoria de Hogar**.
3. Ábrela y conecta Home Assistant (dirección de la red de casa y un token de larga duración de un administrador).
4. En la app Hogar, pon la dirección del Umbrel, el puerto **8471** y la clave que enseña la página de la app
   (no la contraseña de Umbrel). La primera vez, Hogar fija el certificado del servicio comprobándolo con esa clave.

| Puerto | Para qué |
|---|---|
| 8470 | Página de la app, detrás del acceso de Umbrel |
| 8471 | API para la app Hogar, por HTTPS con certificado propio que la app fija; cada petición y cada respuesta, firmadas |

## Desarrollo

Solo biblioteca estándar de Python 3.13, sin dependencias. El certificado de la API lo crea el programa `openssl` de la imagen base.

```
cd servicio
python3.13 -m unittest discover -s pruebas -t .
```

Las imágenes se publican en `ghcr.io/pbottero/hogar-memoria` al etiquetar una versión (`v1.0.0`); los pasos
están en [SECURITY.md](SECURITY.md#publicar). Hasta fijar la huella de la imagen en `docker-compose.yml`, una
prueba falla a propósito (`test_PENDIENTE_…`).

`servicio/pruebas/cliente_prueba.py` es un cliente de ejemplo que hace lo mismo que la app: HTTPS con el
certificado fijado según el contrato y cada petición firmada.

## Licencia

MIT. Ver [LICENSE](LICENSE). Seguridad: ver [SECURITY.md](SECURITY.md).
