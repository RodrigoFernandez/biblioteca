from __future__ import annotations

import logging
import time
from pathlib import Path

from sqlalchemy.orm import Session

from app.config import settings
from app.database import SessionLocal
from app.models import Book

log = logging.getLogger(__name__)


def cleanup_orphan_images(
    db: Session, storage: Path, older_than_hours: float = 24
) -> list[Path]:
    """Borra imagenes del storage que ningun Book referencia y son mas viejas que el umbral."""
    referenced = {Path(p).name for (p,) in db.query(Book.image_path).all()}
    cutoff = time.time() - older_than_hours * 3600
    deleted: list[Path] = []
    for file in storage.glob("*.webp"):
        try:
            if file.name in referenced or file.stat().st_mtime >= cutoff:
                continue
            file.unlink()
            deleted.append(file)
        except OSError:
            log.warning("No se pudo borrar la imagen huerfana %s", file)
    return deleted


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    with SessionLocal() as db:
        removed = cleanup_orphan_images(db, settings.storage_path)
    print(f"{len(removed)} imagenes huerfanas eliminadas")


if __name__ == "__main__":
    main()
