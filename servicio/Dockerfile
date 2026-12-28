# Cerebro de Hogar: solo la biblioteca estándar de Python, sin paquetes de Python. El certificado y la firma de los avisos los hace
# el `openssl` que ya trae la imagen base; los avisos salen con `curl`, porque Apple exige HTTP/2.
FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

RUN apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY hogar_cerebro /app/hogar_cerebro
# Sin pip en la imagen final; el código, precompilado y de solo lectura para el usuario.
RUN python -m compileall -q /app/hogar_cerebro \
    && python -c "import shutil, glob; [shutil.rmtree(p) for p in glob.glob('/usr/local/lib/python3.13/site-packages/pip*')]" \
    && find /usr/local/bin -name 'pip*' -delete \
    && chmod -R a-w /app

USER 1000:1000
EXPOSE 8470 8471
ENTRYPOINT ["python", "-m", "hogar_cerebro"]
