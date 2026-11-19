## Pendientes

### Infraestructura
- [x] Dockerfile + docker-compose.yml con volumes (imagen dev, live reload)
- [x] Docs de despliegue casero + registro del bot (docs/Telegram bot.md)
- [x] Flujo Podman para desarrollo: script `scripts/pc` (wrapper `source .env` + `podman compose`), plugin `docker-compose-v2`, socket de Podman, `.env` único en la raíz, `.dockerignore` que excluye el `.env` del build context
- [ ] Agregar `restart: unless-stopped` al docker-compose para que sobreviva reinicios del servidor (hoy se hace a mano)
- [ ] Automatizar backups del volumen `storage_data` y del dir `data/` (SQLite en host) (cron/script) — hoy el respaldo es manual
- [ ] Dockerfile multi-stage para producción (imagen optimizada, sin volúmenes de código)
- [ ] Configurar logging dedicado de la app (niveles, formato, salida a archivo/rotación para api y bot)
- [ ] CI/CD: GitHub Actions con ruff + pytest

### Seguridad
- [x] Excluir el `.env` del build context (`.dockerignore` en la raíz) para que el token no entre en la imagen
- [ ] Autenticación en el endpoint `/api/books/process-image` (API key o JWT)
- [ ] Rate limiting en la API

### OCR
- [ ] Pre-warming de PaddleOCR en background thread al startup de la API (evitar latencia en primera llamada)
- [x] Extraer ISBN del texto OCR (`extract_isbn`) — ISBN-10/ISBN-13 con espacios/guiones
- [ ] Revisitar `enable_mkldnn=False` en `ocr_text()` y re-habilitarlo al subir paddlepaddle (bug PIR/oneDNN en 3.3.x CPU, `NotImplementedError`)
- [ ] Mejorar heurística `extract_structured_data` — detectar patrones de editorial, año
- [ ] Soporte para múltiples idiomas en OCR (configurable)

### API
- [x] Endpoint GET `/api/books` para listar libros registrados
- [x] Endpoint GET `/api/books/{id}` para detalle
- [x] Endpoint DELETE `/api/books/{id}`
- [ ] Paginación en listado
- [ ] Endpoint GET `/api/books/report.pdf` — reporte PDF de libros con **ReportLab** (`platypus.SimpleDocTemplate` + `Table`), sobre el listado de libros

### Bot
- [ ] Comando `/listar` para ver libros registrados
- [ ] Comando `/buscar <término>` para búsqueda por título/autor/ISBN
- [ ] Botones inline para confirmar o descartar antes de persistir
- [ ] Agrupar fotos enviadas como álbum en un solo mensaje (`media_group_id`) (hoy se acumulan fotos sueltas y se procesan con `/listo`)

### Prueba local del bot (2 terminales)

- [ ] Crear un bot de prueba aparte con @BotFather (`/newbot`, username `biblioteca_test_<usuario>_bot`); es el único paso que requiere Telegram: no necesita servidor, dominio ni IP pública porque usa polling. Token solo en el `.env` de la raíz (o exportado en la sesión), nunca en el repo. Al terminar se revoca con `/revoke`.
- [ ] Verificar el token: `curl -s https://api.telegram.org/bot<TOKEN>/getMe`
- [ ] Instalar `uv sync --extra ocr` (obligatorio): las imágenes se prueban por su título, no por código de barras; sin barcode el pipeline va a `ocr_text()` y sin `paddleocr` la API responde 500. La primera inferencia descarga modelos (~15-20 s).
- [ ] Terminal 1: `uv run uvicorn app.api:app --reload` — API en `localhost:8000`, BD `./biblioteca.db`, imágenes en `storage/images`.
- [ ] Terminal 2: `set -a; source .env; set +a; uv run python -m app.bot` — `BIBLIOTECA_API_BASE_URL` ya apunta a `http://127.0.0.1:8000`; esperar el log `Bot started — polling`.
- [ ] En el chat privado del bot de prueba: `/nuevo` → enviar fotos reales que contengan el **nombre del libro** (p. ej. `tests/fixtures/matematica_discreta/*.jpg`), sin asumir código de barras ni ISBN impreso → `/listo`. Esperado: "Libro registrado" con `Titulo` detectado; `ISBN: No detectado` es válido si ninguna foto trae ISBN. Revisar también `curl -s localhost:8000/api/books`.
- [ ] Si alguna foto trae el ISBN **impreso** (sin código de barras), verificar que `extract_isbn` lo persiste; solo si hay código de barras se consulta Open Library y hace falta internet (`lookup_open_library` no maneja errores de red).
- [ ] Probar `/cancel` y una imagen inválida (esperado `400`, sin persistencia).
- [ ] Cerrar con Ctrl+C en ambas terminales; solo un polling por token: parar el de prueba antes de levantar el bot definitivo.

### Testing
- [x] Tests de integración para el endpoint (TestClient de FastAPI)
- [x] Test del pipeline completo con imagen real de libro (`tests/test_fixtures.py`, requiere `[ocr]`)
- [x] Mock de Open Library para tests offline
- [x] Tests de los handlers del bot con fakes (sin Telegram real)
- [ ] Test de `_decode_barcodes` con imagen real de código de barras (ISBN-13)
- [ ] Reconciliar `EXPECTED_ISBN` de `miguel_angel`: 8434581477 no aparece en las fotos — el OCR del colofón detecta 8434581450
