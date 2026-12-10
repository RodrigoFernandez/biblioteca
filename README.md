# biblioteca

Gestion de inventario de libros via procesamiento inteligente de imagenes. FastAPI + Telegram Bot.

## Stack

| Componente | Tecnologia |
|------------|-----------|
| API | FastAPI + Uvicorn |
| Bot | python-telegram-bot v20+ |
| DB | SQLite + SQLAlchemy 2.0 |
| Migraciones | Alembic |
| Vision | Pyzbar (barras) + RapidOCR (texto) + OpenCV (redimension WebP) |
| Dependencias | uv |

## Estructura

```
app/
  config.py      # Settings (BIBLIOTECA_* env vars)
  database.py    # SQLAlchemy engine + session
  models.py      # Book model
  schemas.py     # Pydantic schemas
  services.py    # Pipeline: barcode -> Open Library -> OCR (+ ISBN desde texto)
  api.py         # FastAPI: process-image/scan, alta de libros, listado paginado, detalle, deletes
  bot.py         # Telegram: /nuevo /listo /cancel /listar /buscar /eliminar /cancelar (listado paginado, edición)
  cleanup.py     # Barrido de imagenes huerfanas (startup + python -m app.cleanup)
Dockers/desa/    # Docker para desarrollo (compose + Dockerfile)
storage/images/  # Imagenes guardadas (UUID .webp)
data/            # SQLite persistente (bind mount en el host)
tests/           # Unit, integracion (API/bot) y cleanup, fixtures con fotos reales de libros
```

## Para correr

### Con Docker (recomendado para desarrollo)

```bash
# Crear .env con tu token
echo "BIBLIOTECA_TELEGRAM_BOT_TOKEN=tu_token" > .env

# Construir
docker compose -f Dockers/desa/docker-compose.yml build

# Levantar todo
docker compose -f Dockers/desa/docker-compose.yml up
```

Ver `docs/Docker para desarrollo.md` para más detalles (tests, lint, comandos útiles).

### Con Podman

Alternativa a Docker en este entorno (usa el script `scripts/pc`, que hace `source .env` y corre desde la raíz):

```bash
# Crear .env con tu token (raíz del proyecto)
echo "BIBLIOTECA_TELEGRAM_BOT_TOKEN=tu_token" > .env

# Build + levantar todo
./scripts/pc

# Solo API
./scripts/pc api

# Todo en background / solo API en background
./scripts/pc background
./scripts/pc api background

# Bajar
./scripts/pc down
```

Requiere el plugin `podman compose` (`sudo apt install docker-compose-v2`) y el socket de Podman activo (`systemctl --user enable --now podman.socket`). Ver `docs/Docker para desarrollo.md`.

### Sin Docker (instalación local)

```bash
# Instalar dependencias
uv sync
uv sync --extra ocr    # RapidOCR + onnxruntime (baja modelos ONNX la 1ª vez)

# API
BIBLIOTECA_TELEGRAM_BOT_TOKEN=tu_token uv run uvicorn app.api:app --reload

# Bot (otra terminal)
BIBLIOTECA_TELEGRAM_BOT_TOKEN=tu_token uv run python -m app.bot

# Tests
uv run pytest tests/ -v

# Lint
uv run ruff check app/ tests/

# Alembic está configurado pero aún no hay revisiones: las tablas las crea
# el lifespan de la API con Base.metadata.create_all al arrancar.
# Para empezar a versionar el esquema:
uv run alembic revision --autogenerate -m "init"
uv run alembic upgrade head
```

### Comandos del bot

| Comando | Qué hace |
|---------|----------|
| `/nuevo` | Inicia el registro de un libro (enviar fotos) |
| `/listo` | Procesa las fotos y muestra `Confirmar` / `Descartar` / `Editar` por cada una |
| `/cancel` | Cancela el flujo en curso |
| `/cancelar` | Cancela la edición de un campo |
| `/listar` | Lista los libros registrados (paginado con botones) |
| `/buscar <término>` | Busca por titulo, autor o ISBN (paginado con botones) |
| `/eliminar <id>` | Borra un libro y su imagen (el id aparece en `/listar`) |

Cuando un listado no entra en un mensaje, `/listar` y `/buscar` muestran botones `⬅ Anterior` / `Siguiente ➡`.

## Tests

Los tests no requieren que la API ni el bot esten corriendo. Solo la primera corrida de `test_fixtures` con el extra `[ocr]` necesita red (descarga modelos ONNX).

```bash
# Correr toda la suite
uv run pytest tests/ -v

# Lint
uv run ruff check app/ tests/
```

`tests/test_services.py`:

- `test_save_image_rejects_invalid_data` — datos no decodificables: `ValueError`, no se guarda basura
- `test_save_image_resizes_and_compresses_real_photos` — fotos reales: max 600px, WebP y ≥10x de compresion
- `test_read_barcode_returns_none_on_blank` — imagen sin codigo de barras devuelve `None`
- `test_extract_isbn` — extrae ISBN-10/13 del texto OCR (admite espacios/guiones)
- `test_extract_structured_data` — texto completo se mapea a titulo, autor y editorial
- `test_extract_structured_data_minimal` — una sola linea solo completa el titulo
- `test_extract_structured_data_skips_numeric_lines` — lineas numericas no se toman como titulo
- `test_lookup_open_library` — consulta a Open Library (mockeada) y caso de no-encontrado

`tests/test_api.py`: integracion de `process-image`, `scan`, `POST /api/books`, `GET /api/books` (incluye `q`/paginacion), `GET /api/books/{id}`, `DELETE /api/books/{id}` y `DELETE /api/images` (pipeline completo con mocks). Incluye `400` cuando la imagen no es decodificable (sin persistencia) y los tests de DELETE: borra registro + archivo, 404 y archivo faltante igual borra el registro.

`tests/test_bot.py`: handlers con fakes (sin Telegram real ni red): flujo `/nuevo`→fotos→`/listo`, confirmar/descartar, edición de campos antes de confirmar, `/listar`, `/buscar`, `/eliminar`, paginacion (`Siguiente`/`Anterior`, lista vencida) y errores de red/HTTP.

`tests/test_cleanup.py`: borra solo imagenes huerfanas mas viejas que el umbral y conserva las referenciadas y las recientes.

`tests/test_fixtures.py`: procesa las fotos reales de `tests/fixtures/` (2 libros x 3 fotos) y verifica que se extrae el ISBN. Requiere el extra `[ocr]` (RapidOCR); **se salta** si no esta instalado — correrlos dentro del contenedor Docker o con `uv sync --extra ocr`.
