from __future__ import annotations

import re
import uuid
from pathlib import Path

import cv2
import httpx
import numpy as np
from pyzbar.pyzbar import decode as pyzbar_decode

from app.config import settings


def save_image(file_bytes: bytes) -> Path:
    """Decodifica la imagen, la redimensiona a max. 600px, la codifica como WebP calidad 85
    y la guarda en storage con nombre UUID."""
    nparr = np.frombuffer(file_bytes, np.uint8)
    img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("Imagen no decodificable")

    h, w = img.shape[:2]
    max_dim = 600
    if max(h, w) > max_dim:
        scale = max_dim / max(h, w)
        new_w = int(w * scale)
        new_h = int(h * scale)
        img = cv2.resize(img, (new_w, new_h), interpolation=cv2.INTER_AREA)

    success, encoded = cv2.imencode(".webp", img, [int(cv2.IMWRITE_WEBP_QUALITY), 85])
    if not success:
        raise ValueError("No se pudo re-encodificar la imagen")
    file_bytes = encoded.tobytes()

    filename = f"{uuid.uuid4()}.webp"
    path = settings.storage_path / filename
    path.write_bytes(file_bytes)
    return path


def read_barcode(image_bytes: bytes) -> str | None:
    """Lee el codigo de barras: primero sobre la imagen cruda y, si falla,
    con preprocesado (blur + umbral Otsu)."""
    nparr = np.frombuffer(image_bytes, np.uint8)
    img = cv2.imdecode(nparr, cv2.IMREAD_GRAYSCALE)
    if img is None:
        return None

    candidates = _decode_barcodes(img)
    if not candidates:
        blurred = cv2.GaussianBlur(img, (5, 5), 0)
        _, thresh = cv2.threshold(blurred, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        candidates = _decode_barcodes(thresh)

    return candidates[0] if candidates else None


def _decode_barcodes(img: np.ndarray) -> list[str]:
    """Decodifica los codigos de barras y filtra solo numericos de 10 o 13 digitos
    (ISBN-10/ISBN-13)."""
    results = pyzbar_decode(img)
    return [
        r.data.decode("utf-8")
        for r in results
        if r.data.decode("utf-8").replace("-", "").isdigit()
        and len(r.data.decode("utf-8").replace("-", "")) in (10, 13)
    ]


_ocr_engine = None


def _get_ocr():
    """RapidOCR singleton: crear el engine carga modelos, no hacerlo por request."""
    global _ocr_engine
    if _ocr_engine is None:
        from rapidocr import RapidOCR  # ponytail: heavy lib, lazy load

        _ocr_engine = RapidOCR(params={"Rec.lang_type": "es"})
    return _ocr_engine


def ocr_text(image_bytes: bytes) -> str:
    """Extrae el texto de la imagen con RapidOCR y lo devuelve como lineas separadas.
    Lazy import: el engine solo se carga en la primera llamada."""
    nparr = np.frombuffer(image_bytes, np.uint8)
    img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
    if img is None:
        return ""

    result = _get_ocr()(img)
    if not result or not result.txts:
        return ""

    return "\n".join(result.txts)


async def lookup_open_library(isbn: str) -> dict[str, str | None] | None:
    """Consulta Open Library por ISBN y devuelve titulo, editoriales y autores (hasta 3)."""
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(f"https://openlibrary.org/isbn/{isbn}.json")
        if resp.status_code != 200:
            return None
        data = resp.json()

    title = data.get("title")
    publishers = ", ".join(data["publishers"][:3]) if data.get("publishers") else None

    authors = None
    if data.get("authors"):
        names: list[str] = []
        for a in data["authors"][:3]:
            key = a.get("key", "")
            async with httpx.AsyncClient(timeout=10) as client:
                aresp = await client.get(f"https://openlibrary.org{key}.json")
                if aresp.status_code == 200:
                    names.append(aresp.json().get("name", ""))
        authors = ", ".join(n for n in names if n) or None

    return {"title": title, "author": authors, "publisher": publishers}


def extract_isbn(raw_text: str) -> str | None:
    """Extrae un ISBN-13 o ISBN-10 del texto OCR, admitiendo espacios o guiones."""
    for match in re.findall(r"\d[\d\- ]{8,17}\d", raw_text):
        digits = re.sub(r"[^\d]", "", match)
        if len(digits) in (13, 10):
            return digits
    return None


def extract_structured_data(raw_text: str) -> dict[str, str | None]:
    """Heuristica simple: las primeras 3 lineas no numericas del texto OCR se toman como
    titulo, autor y editorial respectivamente."""
    lines = [line.strip() for line in raw_text.split("\n") if line.strip()]
    text_lines = [line for line in lines if not line.replace(" ", "").isdigit()]

    result: dict[str, str | None] = {"title": None, "author": None, "publisher": None}
    if len(text_lines) >= 1:
        result["title"] = text_lines[0]
    if len(text_lines) >= 2:
        result["author"] = text_lines[1]
    if len(text_lines) >= 3:
        result["publisher"] = text_lines[2]
    return result
