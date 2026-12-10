# AGENTS.md — Biblioteca

## Stack

- **Runtime:** Python 3.11–3.14 (el extra `[ocr]` usa RapidOCR/onnxruntime; PaddleOCR no tenía wheels para 3.14)
- **API:** FastAPI + Uvicorn
- **DB:** SQLite + SQLAlchemy 2.0 (async-safe with `check_same_thread=False`)
- **Migrations:** Alembic
- **Bot:** python-telegram-bot v20+ (async)
- **Image processing:** OpenCV + Pyzbar (barcode), RapidOCR (OCR, lazy-loaded)
- **HTTP client:** httpx (async)
- **Validation:** Pydantic v2
- **Deps:** uv (pyproject.toml)
- **Lint:** ruff (E, F, I, UP rules, line-length 100)

## Project structure

```
app/
  config.py      # Settings via pydantic-settings, BIBLIOTECA_* env prefix
  database.py    # SQLAlchemy engine, SessionLocal, Base, get_db()
  models.py      # Book ORM model
  schemas.py     # Pydantic response/request models
  services.py    # Image processing pipeline + Open Library lookup
  api.py         # FastAPI app + endpoints: POST /api/books/process-image, POST /api/books/scan, POST /api/books, GET /api/books (q/limit/offset), GET /api/books/{id}, DELETE /api/books/{id}, DELETE /api/images
  bot.py         # Telegram bot: ConversationHandler (/nuevo->/listo) + /listar, /buscar, /eliminar, /cancelar (listado paginado con botones, edición previa a confirmar)
  cleanup.py     # Barrido de imagenes huerfanas: startup de la API + `python -m app.cleanup`
Dockers/desa/   # Docker dev: docker-compose.yml + Dockerfile
scripts/pc      # Wrapper podman compose: source .env + comandos (build/up/down/api/background)
.env            # Raíz: único archivo de env (no versionado)
tests/          # pytest: unit (services), integracion (api/bot), cleanup, fixtures con fotos reales
```

## Run commands

```bash
# Podman dev (flujo de este entorno) — usa scripts/pc, que hace source .env
./scripts/pc               # build + up (api + bot)
./scripts/pc api           # solo api
./scripts/pc background    # up -d (todo en background)
./scripts/pc api background # solo api en background
./scripts/pc down          # bajar todo

# Docker dev (alternativa)
docker compose -f Dockers/desa/docker-compose.yml build
docker compose -f Dockers/desa/docker-compose.yml up          # api + bot
docker compose -f Dockers/desa/docker-compose.yml up api      # solo api
docker compose -f Dockers/desa/docker-compose.yml run --rm api uv run pytest tests/ -v

# Sin Docker/containers
uv sync --extra dev        # pytest + ruff
uv sync --extra ocr        # RapidOCR + onnxruntime (1ª vez baja modelos ONNX)
BIBLIOTECA_TELEGRAM_BOT_TOKEN=xxx uv run uvicorn app.api:app --reload
BIBLIOTECA_TELEGRAM_BOT_TOKEN=xxx uv run python -m app.bot
uv run pytest tests/ -v
uv run ruff check app/ tests/
uv run python -m app.cleanup
uv run alembic revision --autogenerate -m "description"
uv run alembic upgrade head
```

## Key conventions

- **Env prefix:** All settings use `BIBLIOTECA_` prefix (e.g. `BIBLIOTECA_DATABASE_URL`)
- **Single `.env`:** Only the root `.env` exists (not versioned). The `podman compose` plugin needs the var exported/interpolated by the host — `scripts/pc` does `source .env`. The apt `podman-compose` package does NOT autoload `.env` for host interpolation; use `podman compose` (Docker Compose v2 plugin). Root `.dockerignore` excludes `.env` from the build context.
- **Image storage:** UUID-named files in `storage/images/`, paths stored as strings in DB
- **Image processing:** All images redimensionadas a 600px máximo lado más largo (manteniendo aspect ratio), codificadas como WebP calidad 85 — tamaño ~50-100 KB desde fotos de celular. `save_image` lanza `ValueError` si no puede decodificar o re-encodificar → la API responde `400` sin persistir nada
- **RapidOCR (PP-OCRv6):** It runs over the ALREADY-resized image (600px) saved by `save_image` (`image_path.read_bytes()`), never over raw upload bytes — raw camera photos cause OOM. Constructor `RapidOCR(params={"Rec.lang_type": "es"})` (Spanish rec model); engine is a lazy module-level singleton (`_get_ocr()`) because model loading is expensive. Uses onnxruntime CPU (extra `[ocr]`); opencv-python-headless so no libGL needed
- **Lazy imports:** RapidOCR is imported inside `_get_ocr()` only — heavy lib, never at module level
- **Flat package:** Single `app/` directory, no nested sub-packages
- **Barcodes:** Pyzbar tries raw image first, then preprocessed (blur + Otsu threshold). Accepts 10-digit (ISBN-10) and 13-digit (ISBN-13)
- **OCR fallback:** Only runs if barcode lookup didn't produce a title. Also extracts ISBN-10/ISBN-13 from OCR text (`extract_isbn`) and persists it when barcode is absent
- **Bot <-> API:** Bot calls API over HTTP (httpx), they run as separate processes

## Architecture decision: separate processes

Bot and API are independent processes communicating via HTTP. This keeps them decoupled and independently restartable. Do not embed the bot inside FastAPI's lifespan without a clear reason.
