# Build context: repo root (no ./api) -- alembic.ini y db/migrations viven un
# nivel arriba de este directorio y el entrypoint los necesita para migrar.
# docker-compose.yml y el workflow de CI construyen con
# `context: .` + `dockerfile: api/Dockerfile`.
FROM python:3.12-slim

# Sin .pyc: el código es de root y el proceso no puede escribir junto a él
# (ver USER abajo), así que Python solo intentaría escribirlos y fallaría.
ENV PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY api/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY api/ .
COPY alembic.ini .
COPY db/ ./db/

RUN chmod +x entrypoint.sh

# El proceso corre sin root (orden B13). El código sigue siendo de root y solo
# legible para este usuario: si alguien toma el proceso, no puede reescribir la
# aplicación ni sus migraciones. Nada escribe en disco: `alembic upgrade head`
# solo habla con Postgres, los logs van a stdout y el buffer vive en Redis.
# uid fijo para que un volumen futuro pueda darle permisos con un número
# conocido.
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin app
USER app

ENTRYPOINT ["./entrypoint.sh"]
# Comando de producción: sin `--reload` (un vigilante de archivos no tiene nada
# que hacer en la imagen desplegada) y **sin `--workers`**: los vigilantes del
# buffer y el poll de la whitelist viven en memoria, en un solo proceso.
# Desarrollo recupera `--reload` desde el `command` de docker-compose.yml.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
