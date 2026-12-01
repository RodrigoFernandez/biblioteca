"""Tests de la limpieza de imagenes huerfanas."""

import os
import time

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.cleanup import cleanup_orphan_images
from app.database import Base
from app.models import Book


def test_cleanup_borra_solo_huerfanas_viejas(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(engine)
    testing_session = sessionmaker(bind=engine)

    storage = tmp_path / "images"
    storage.mkdir()
    keep = storage / "keep.webp"
    keep.write_bytes(b"x")
    orphan = storage / "orphan.webp"
    orphan.write_bytes(b"x")
    recent = storage / "recent.webp"
    recent.write_bytes(b"x")
    old = time.time() - 48 * 3600
    os.utime(orphan, (old, old))

    with testing_session() as db:
        db.add(Book(image_path=str(keep)))
        db.commit()

    with testing_session() as db:
        removed = cleanup_orphan_images(db, storage, older_than_hours=24)

    assert removed == [orphan]
    assert not orphan.exists()
    assert keep.exists()
    assert recent.exists()
