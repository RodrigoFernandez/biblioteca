import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, File, HTTPException, Query, Response, UploadFile
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.cleanup import cleanup_orphan_images
from app.config import settings
from app.database import Base, SessionLocal, engine, get_db
from app.models import Book
from app.schemas import (
    BookCreate,
    BookResponse,
    ImageProcessResponse,
    ListBooksResponse,
    ScanResponse,
)
from app.services import (
    extract_isbn,
    extract_structured_data,
    lookup_open_library,
    ocr_text,
    read_barcode,
    save_image,
)

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Al arrancar: crea las tablas en la BD y asegura que exista el directorio de storage."""
    Base.metadata.create_all(bind=engine)
    settings.storage_path.mkdir(parents=True, exist_ok=True)

    # ponytail: sweep al arranque; cron (python -m app.cleanup) si vive meses sin reiniciar
    try:
        with SessionLocal() as db:
            removed = cleanup_orphan_images(db, settings.storage_path)
        if removed:
            log.info("Limpiadas %d imagenes huerfanas", len(removed))
    except Exception:
        log.warning("No se pudo limpiar imagenes huerfanas", exc_info=True)
    yield


app = FastAPI(title="Biblioteca API", lifespan=lifespan)


@app.get("/api/books", response_model=ListBooksResponse)
def list_books(
    q: str | None = None,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
) -> ListBooksResponse:
    """Lista los libros subidos, del mas reciente al mas antiguo, paginado.

    Si se pasa `q`, filtra por titulo, autor o ISBN (substring, sin distinguir mayusculas).
    """
    query = db.query(Book)
    if q:
        like = f"%{q}%"
        query = query.filter(
            or_(Book.title.ilike(like), Book.author.ilike(like), Book.isbn.ilike(like))
        )
    total = query.count()
    books = query.order_by(Book.created_at.desc()).offset(offset).limit(limit).all()
    return ListBooksResponse(
        books=[BookResponse.model_validate(b) for b in books],
        total=total,
        limit=limit,
        offset=offset,
        has_more=offset + len(books) < total,
    )


@app.get("/api/books/{book_id}", response_model=BookResponse)
def get_book(book_id: str, db: Session = Depends(get_db)) -> BookResponse:
    """Devuelve un libro puntual por su id."""
    book = db.get(Book, book_id)
    if book is None:
        raise HTTPException(status_code=404, detail="Libro no encontrado")
    return BookResponse.model_validate(book)


@app.delete("/api/books/{book_id}", status_code=204)
def delete_book(book_id: str, db: Session = Depends(get_db)) -> Response:
    """Elimina un libro y su archivo de imagen."""
    book = db.get(Book, book_id)
    if book is None:
        raise HTTPException(status_code=404, detail="Libro no encontrado")

    try:
        Path(book.image_path).unlink(missing_ok=True)
    except OSError:
        log.warning("No se pudo eliminar el archivo de imagen %s", book.image_path)

    db.delete(book)
    db.commit()
    return Response(status_code=204)


async def _analyze(image_bytes: bytes) -> tuple[Path, dict[str, str | None]]:
    """Guarda la imagen, lee barcode + Open Library y cae a OCR. No persiste nada."""
    try:
        image_path = save_image(image_bytes)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    book_data: dict[str, str | None] = {
        "title": None,
        "author": None,
        "publisher": None,
        "isbn": None,
    }

    isbn = read_barcode(image_bytes)
    book_data["isbn"] = isbn

    if isbn:
        log.info("ISBN detected: %s — querying Open Library", isbn)
        lookup = await lookup_open_library(isbn)
        if lookup:
            book_data.update(lookup)

    if not book_data["title"]:
        raw_text = ocr_text(image_path.read_bytes())
        if raw_text:
            log.info("OCR fallback — extracting structured data")
            book_data.update(extract_structured_data(raw_text))
            if not book_data["isbn"]:
                book_data["isbn"] = extract_isbn(raw_text)

    return image_path, book_data


def _validate_storage_path(path: str) -> Path:
    """Devuelve el Path resuelto y valida que este dentro del storage."""
    p = Path(path).resolve()
    root = settings.storage_path.resolve()
    if p != root and root not in p.parents:
        raise HTTPException(status_code=400, detail="Ruta de imagen inválida")
    return p


@app.post("/api/books/process-image", response_model=ImageProcessResponse)
async def process_image(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
) -> ImageProcessResponse:
    """Procesa una imagen y registra el libro en la BD (auto-persistente)."""
    image_path, book_data = await _analyze(await file.read())

    book = Book(image_path=str(image_path), **book_data)
    db.add(book)
    db.commit()
    db.refresh(book)

    return ImageProcessResponse(
        success=True,
        book=BookResponse.model_validate(book),
        message="Libro registrado exitosamente",
    )


@app.post("/api/books/scan", response_model=ScanResponse)
async def scan_image(file: UploadFile = File(...)) -> ScanResponse:
    """Procesa una imagen sin persistir: devuelve los datos para confirmar/descartar."""
    image_path, book_data = await _analyze(await file.read())
    return ScanResponse(
        success=True,
        book=BookCreate(image_path=str(image_path), **book_data),
        message="Escaneado",
    )


@app.post("/api/books", response_model=BookResponse, status_code=201)
def create_book(payload: BookCreate, db: Session = Depends(get_db)) -> BookResponse:
    """Persiste un libro previamente escaneado (confirmacion desde el bot)."""
    _validate_storage_path(payload.image_path)
    book = Book(**payload.model_dump())
    db.add(book)
    db.commit()
    db.refresh(book)
    return BookResponse.model_validate(book)


@app.delete("/api/images", status_code=204)
def delete_image(path: str) -> Response:
    """Elimina una imagen escaneada y descartada (dentro del storage)."""
    _validate_storage_path(path)
    Path(path).unlink(missing_ok=True)
    return Response(status_code=204)


def main() -> None:
    """Levanta la API con Uvicorn en 0.0.0.0:8000."""
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)


if __name__ == "__main__":
    main()
