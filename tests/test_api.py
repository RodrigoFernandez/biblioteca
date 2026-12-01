"""Integracion del endpoint process-image: pipeline completo con servicios mockeados."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import api as api_module
from app.database import Base, get_db
from app.models import Book


@pytest.fixture()
def db_session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(engine)
    testing_session = sessionmaker(bind=engine)

    def override_get_db():
        db = testing_session()
        try:
            yield db
        finally:
            db.close()

    api_module.app.dependency_overrides[get_db] = override_get_db
    yield testing_session
    api_module.app.dependency_overrides.clear()


@pytest.fixture()
def client(db_session):
    return TestClient(api_module.app)


def test_process_image_with_isbn(client, db_session, monkeypatch, tmp_path):
    """ISBN detectado: Open Library completa titulo/autor/editorial y se persiste en DB."""
    monkeypatch.setattr(api_module, "save_image", lambda b: tmp_path / "fake.webp")
    monkeypatch.setattr(api_module, "read_barcode", lambda b: "9789500000000")

    async def fake_lookup(isbn):
        return {"title": "El Aleph", "author": "Jorge Luis Borges", "publisher": "Editorial Sur"}

    monkeypatch.setattr(api_module, "lookup_open_library", fake_lookup)
    monkeypatch.setattr(api_module, "ocr_text", lambda b: "")

    files = {"file": ("foto.jpg", b"data", "image/jpeg")}
    resp = client.post("/api/books/process-image", files=files)

    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["book"]["title"] == "El Aleph"
    assert body["book"]["isbn"] == "9789500000000"
    assert body["book"]["image_path"] == str(tmp_path / "fake.webp")

    book = db_session().query(Book).one()
    assert book.title == "El Aleph"
    assert book.isbn == "9789500000000"


def test_process_image_ocr_fallback(client, db_session, monkeypatch, tmp_path):
    """Sin ISBN: el OCR provee titulo/autor y el ISBN se extrae del texto OCR."""
    fake_path = tmp_path / "fake.webp"
    fake_path.write_bytes(b"jpeg")
    monkeypatch.setattr(api_module, "save_image", lambda b: fake_path)
    monkeypatch.setattr(api_module, "read_barcode", lambda b: None)
    monkeypatch.setattr(api_module, "lookup_open_library", lambda isbn: None)
    text = "El Aleph\nJorge Luis Borges\nEditorial Sur\n9789500000000"
    monkeypatch.setattr(api_module, "ocr_text", lambda b: text)

    files = {"file": ("foto.jpg", b"data", "image/jpeg")}
    resp = client.post("/api/books/process-image", files=files)

    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["book"]["title"] == "El Aleph"
    assert body["book"]["author"] == "Jorge Luis Borges"

    book = db_session().query(Book).one()
    assert book.title == "El Aleph"
    assert book.author == "Jorge Luis Borges"
    assert book.isbn == "9789500000000"


def test_process_image_rejects_invalid_image(client, db_session):
    """Una imagen no decodificable da 400 y no persiste nada."""
    files = {"file": ("basura.jpg", b"no soy una imagen", "image/jpeg")}
    resp = client.post("/api/books/process-image", files=files)

    assert resp.status_code == 400
    assert resp.json()["detail"] == "Imagen no decodificable"
    assert db_session().query(Book).count() == 0


def test_list_books_empty(client):
    """Sin libros, el listado devuelve una lista vacia con la metadata de paginacion."""
    resp = client.get("/api/books")
    assert resp.status_code == 200
    assert resp.json() == {"books": [], "total": 0, "limit": 50, "offset": 0, "has_more": False}


def test_list_books_returns_books_ordered_by_creation(client, db_session):
    """Lista los libros, del mas reciente al mas antiguo."""
    from datetime import datetime, timedelta

    now = datetime(2024, 1, 1, 12, 0, 0)
    older = Book(title="Viejo", isbn="1", image_path="/a", created_at=now - timedelta(days=1))
    newer = Book(title="Nuevo", isbn="2", image_path="/b", created_at=now)
    db = db_session()
    db.add(older)
    db.add(newer)
    db.commit()

    resp = client.get("/api/books")
    assert resp.status_code == 200
    body = resp.json()
    assert [b["title"] for b in body["books"]] == ["Nuevo", "Viejo"]


def test_list_books_search_matches_title_author_isbn(client, db_session):
    """?q= filtra por titulo, autor o ISBN (substring, sin distinguir mayusculas)."""
    db = db_session()
    db.add(Book(title="El Aleph", author="Borges", isbn="9789500000000", image_path="/a"))
    db.add(Book(title="Rayuela", author="Cortázar", isbn="9788437604572", image_path="/b"))
    db.commit()

    def titles(q):
        resp = client.get("/api/books", params={"q": q})
        assert resp.status_code == 200
        return [b["title"] for b in resp.json()["books"]]

    assert titles("aleph") == ["El Aleph"]
    assert titles("borges") == ["El Aleph"]
    assert titles("8437604572") == ["Rayuela"]
    assert titles("zzz") == []


def test_list_books_pagination(client, db_session):
    """limit/offset devuelven la pagina correcta con total y has_more."""
    from datetime import datetime, timedelta

    now = datetime(2024, 1, 1, 12, 0, 0)
    db = db_session()
    for i in range(3):
        db.add(
            Book(
                title=f"Libro {i}",
                isbn=str(i),
                image_path=f"/{i}",
                created_at=now - timedelta(minutes=i),
            )
        )
    db.commit()

    first = client.get("/api/books", params={"limit": 2, "offset": 0}).json()
    assert [b["title"] for b in first["books"]] == ["Libro 0", "Libro 1"]
    assert (first["total"], first["limit"], first["offset"], first["has_more"]) == (
        3,
        2,
        0,
        True,
    )

    second = client.get("/api/books", params={"limit": 2, "offset": 2}).json()
    assert [b["title"] for b in second["books"]] == ["Libro 2"]
    assert second["has_more"] is False


def test_list_books_pagination_with_search(client, db_session):
    """Con q, total cuenta solo los libros que matchean."""
    db = db_session()
    db.add(Book(title="El Aleph", author="Borges", isbn="1", image_path="/a"))
    db.add(Book(title="Rayuela", author="Cortázar", isbn="2", image_path="/b"))
    db.add(Book(title="Ficciones", author="Borges", isbn="3", image_path="/c"))
    db.commit()

    body = client.get("/api/books", params={"q": "borges", "limit": 1}).json()

    assert len(body["books"]) == 1
    assert body["total"] == 2
    assert body["has_more"] is True


def test_list_books_pagination_invalid(client):
    """limit y offset fuera de rango devuelven 422."""
    assert client.get("/api/books", params={"limit": 0}).status_code == 422
    assert client.get("/api/books", params={"limit": 101}).status_code == 422
    assert client.get("/api/books", params={"offset": -1}).status_code == 422


def test_get_book_by_id(client, db_session):
    """Devuelve el libro con el id indicado."""
    book = Book(title="El Aleph", isbn="9789500000000", image_path="/a")
    db = db_session()
    db.add(book)
    db.commit()
    db.refresh(book)

    resp = client.get(f"/api/books/{book.id}")

    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == book.id
    assert body["title"] == "El Aleph"
    assert body["isbn"] == "9789500000000"


def test_get_book_not_found(client):
    """Id inexistente devuelve 404."""
    resp = client.get("/api/books/no-such-id")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Libro no encontrado"


def test_delete_book_removes_record_and_file(client, db_session, tmp_path):
    """Elimina el libro y su archivo de imagen."""
    image_file = tmp_path / "test.webp"
    image_file.write_bytes(b"fake")
    book = Book(title="El Aleph", isbn="9789500000000", image_path=str(image_file))
    db = db_session()
    db.add(book)
    db.commit()
    db.refresh(book)

    resp = client.delete(f"/api/books/{book.id}")

    assert resp.status_code == 204
    assert resp.content == b""
    assert db_session().query(Book).count() == 0
    assert not image_file.exists()


def test_delete_book_not_found(client):
    """Id inexistente devuelve 404 al eliminar."""
    resp = client.delete("/api/books/no-such-id")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Libro no encontrado"


def test_delete_book_missing_file_still_deletes_record(client, db_session, tmp_path):
    """Si el archivo no existe, igual elimina el registro."""
    missing_path = tmp_path / "missing.webp"
    book = Book(title="El Aleph", isbn="9789500000000", image_path=str(missing_path))
    db = db_session()
    db.add(book)
    db.commit()
    db.refresh(book)

    resp = client.delete(f"/api/books/{book.id}")

    assert resp.status_code == 204
    assert resp.content == b""
    assert db_session().query(Book).count() == 0

def test_scan_image_does_not_persist(client, db_session, monkeypatch, tmp_path):
    """El escaneo devuelve los datos detectados pero NO crea el libro en la DB."""
    fake_path = tmp_path / "fake.webp"
    fake_path.write_bytes(b"jpeg")
    monkeypatch.setattr(api_module, "save_image", lambda b: fake_path)
    monkeypatch.setattr(api_module, "read_barcode", lambda b: "9789500000000")

    async def fake_lookup(isbn):
        return {"title": "El Aleph", "author": "Borges", "publisher": "Sur"}

    monkeypatch.setattr(api_module, "lookup_open_library", fake_lookup)
    monkeypatch.setattr(api_module, "ocr_text", lambda b: "")

    files = {"file": ("foto.jpg", b"data", "image/jpeg")}
    resp = client.post("/api/books/scan", files=files)

    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["book"]["title"] == "El Aleph"
    assert body["book"]["isbn"] == "9789500000000"
    assert body["book"]["image_path"] == str(fake_path)
    assert db_session().query(Book).count() == 0


def test_scan_image_invalid(client):
    """Una imagen no decodificable da 400 en el escaneo."""
    files = {"file": ("basura.jpg", b"no soy una imagen", "image/jpeg")}
    resp = client.post("/api/books/scan", files=files)
    assert resp.status_code == 400
    assert resp.json()["detail"] == "Imagen no decodificable"


def test_create_book_persists(client, db_session, monkeypatch, tmp_path):
    """Confirmar un escaneo persiste el libro en la DB."""
    monkeypatch.setattr(api_module.settings, "storage_path", tmp_path)
    image = tmp_path / "img.webp"
    image.write_bytes(b"x")
    payload = {
        "title": "El Aleph",
        "author": "Borges",
        "publisher": "Sur",
        "isbn": "123",
        "image_path": str(image),
    }

    resp = client.post("/api/books", json=payload)

    assert resp.status_code == 201
    body = resp.json()
    assert body["title"] == "El Aleph"
    assert body["id"]
    assert db_session().query(Book).count() == 1


def test_create_book_rejects_path_outside_storage(client, db_session, monkeypatch, tmp_path):
    """No se puede persistir un libro apuntando a una imagen fuera del storage."""
    storage = tmp_path / "storage"
    storage.mkdir()
    monkeypatch.setattr(api_module.settings, "storage_path", storage)

    resp = client.post("/api/books", json={"title": "X", "image_path": "/etc/passwd"})

    assert resp.status_code == 400
    assert db_session().query(Book).count() == 0


def test_delete_image_removes_file(client, monkeypatch, tmp_path):
    """Descartar un escaneo borra su imagen temporal."""
    storage = tmp_path / "storage"
    storage.mkdir()
    monkeypatch.setattr(api_module.settings, "storage_path", storage)
    image = storage / "a.webp"
    image.write_bytes(b"x")

    resp = client.delete("/api/images", params={"path": str(image)})

    assert resp.status_code == 204
    assert not image.exists()


def test_delete_image_missing_file_ok(client, monkeypatch, tmp_path):
    """Si la imagen ya no existe, el descarte igual responde 204."""
    storage = tmp_path / "storage"
    storage.mkdir()
    monkeypatch.setattr(api_module.settings, "storage_path", storage)

    resp = client.delete("/api/images", params={"path": str(storage / "no.webp")})

    assert resp.status_code == 204


def test_delete_image_rejects_path_outside_storage(client, monkeypatch, tmp_path):
    """No se puede borrar un archivo fuera del storage."""
    storage = tmp_path / "storage"
    storage.mkdir()
    monkeypatch.setattr(api_module.settings, "storage_path", storage)

    resp = client.delete("/api/images", params={"path": "/etc/passwd"})

    assert resp.status_code == 400
