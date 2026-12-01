from __future__ import annotations

import logging
import uuid

import httpx
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

from app.config import settings

log = logging.getLogger(__name__)

WAITING_PHOTO = 1


async def start_nuevo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entrada del flujo /nuevo: resetea las fotos acumuladas y pide las imagenes."""
    await update.message.reply_text(  # type: ignore[union-attr]
        "Envia una o mas fotos del libro (portada y/o contraportada con codigo de barras).\n"
        "Cuando termines, envia /listo."
    )
    context.user_data["photos"] = []
    return WAITING_PHOTO


async def receive_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Descarga la foto de mayor resolucion, la guarda en user_data y confirma el conteo."""
    photo = update.message.photo[-1]  # type: ignore[union-attr] — highest resolution
    file = await context.bot.get_file(photo.file_id)
    image_bytes = await file.download_as_bytearray()
    context.user_data["photos"].append(bytes(image_bytes))
    if update.message.media_group_id:  # type: ignore[union-attr]  # ponytail: album silencioso
        return WAITING_PHOTO
    count = len(context.user_data["photos"])
    await update.message.reply_text(  # type: ignore[union-attr]
        f"Foto recibida ({count}). Puedes enviar otra o /listo para procesar."
    )
    return WAITING_PHOTO


def _book_message(book: dict, status: str) -> str:
    return (
        f"{status}:\n"
        f"Titulo: {book.get('title') or 'No detectado'}\n"
        f"Autor: {book.get('author') or 'No detectado'}\n"
        f"Editorial: {book.get('publisher') or 'No detectada'}\n"
        f"ISBN: {book.get('isbn') or 'No detectado'}"
    )


async def process_photos(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Escanea cada foto (sin persistir) y muestra botones para confirmar o descartar."""
    photos: list[bytes] = context.user_data.get("photos", [])
    if not photos:
        await update.message.reply_text(  # type: ignore[union-attr]
            "No enviaste ninguna foto. Usa /nuevo para empezar."
        )
        return ConversationHandler.END

    await update.message.reply_text(  # type: ignore[union-attr]
        f"Procesando {len(photos)} foto(s)..."
    )

    pending = context.user_data.setdefault("pending", {})  # ponytail: in-memory, ver Pendientes
    async with httpx.AsyncClient(timeout=30) as client:
        for i, photo_bytes in enumerate(photos):
            try:
                resp = await client.post(
                    f"{settings.api_base_url}/api/books/scan",
                    files={"file": (f"photo_{i}.jpg", photo_bytes, "image/jpeg")},
                )
            except httpx.HTTPError as e:
                log.warning("No se pudo conectar con la API: %s", e)
                await update.message.reply_text(  # type: ignore[union-attr]
                    "Error: no pude conectar con la API."
                )
                continue

            try:
                data = resp.json()
            except ValueError:
                data = None

            if isinstance(data, dict) and data.get("success") and data.get("book"):
                book = data["book"]
                token = uuid.uuid4().hex[:8]
                pending[token] = book
                keyboard = InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton("Confirmar", callback_data=f"confirm:{token}"),
                            InlineKeyboardButton("Descartar", callback_data=f"discard:{token}"),
                        ]
                    ]
                )
                await update.message.reply_text(  # type: ignore[union-attr]
                    _book_message(book, "Escaneado"), reply_markup=keyboard
                )
            elif isinstance(data, dict):
                msg = f"Error: {data.get('detail') or data.get('message') or 'Error desconocido'}"
                await update.message.reply_text(msg)  # type: ignore[union-attr]
            else:
                msg = f"Error {resp.status_code}: {resp.text[:200] or 'respuesta inesperada'}"
                await update.message.reply_text(msg)  # type: ignore[union-attr]

    context.user_data["photos"] = []
    return ConversationHandler.END


async def on_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Confirma un escaneo: lo persiste via POST /api/books y cierra el mensaje."""
    query = update.callback_query
    await query.answer()
    token = query.data.split(":", 1)[1]
    book = context.user_data.get("pending", {}).pop(token, None)
    if book is None:
        await query.edit_message_text("Este libro ya no está disponible.")
        return

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(f"{settings.api_base_url}/api/books", json=book)
    except httpx.HTTPError as e:
        log.warning("No se pudo conectar con la API: %s", e)
        await query.edit_message_text("Error: no pude conectar con la API.")
        return

    if resp.status_code == 201:
        await query.edit_message_text(_book_message(book, "Guardado"))
    else:
        await query.edit_message_text(f"Error: no se pudo guardar (HTTP {resp.status_code}).")


async def on_discard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Descarta un escaneo: borra la imagen temporal y cierra el mensaje."""
    query = update.callback_query
    await query.answer()
    token = query.data.split(":", 1)[1]
    book = context.user_data.get("pending", {}).pop(token, None)
    if book is None:
        await query.edit_message_text("Este libro ya no está disponible.")
        return

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            await client.delete(
                f"{settings.api_base_url}/api/images",
                params={"path": book.get("image_path", "")},
            )
    except httpx.HTTPError as e:
        log.warning("No se pudo conectar con la API: %s", e)
        await query.edit_message_text("Error: no pude conectar con la API.")
        return

    await query.edit_message_text("Libro descartado.")


def _format_book(book: dict) -> str:
    return (
        f"{book.get('title') or 'No detectado'} — "
        f"{book.get('author') or 'No detectado'} "
        f"({book.get('isbn') or 'sin ISBN'})"
    )


async def _fetch_books(q: str | None = None) -> dict | None:
    """Pide el listado a la API (opcionalmente filtrado por q). None si falla la red."""
    params = {"q": q} if q else None
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.get(f"{settings.api_base_url}/api/books", params=params)
    except httpx.HTTPError as e:
        log.warning("No se pudo conectar con la API: %s", e)
        return None

    try:
        data = resp.json()
    except ValueError:
        return None
    return data if isinstance(data, dict) and "books" in data else None


def _with_more(text: str, data: dict) -> str:
    """Avisa cuantos libros quedaron fuera de la pagina (limite de la API)."""
    total = data.get("total")
    shown = len(data.get("books", []))
    if isinstance(total, int) and total > shown:
        note = f"\n… y {total - shown} más"
        return text[: 4000 - len(note)] + note
    return text[:4000]


async def listar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Lista todos los libros registrados."""
    data = await _fetch_books()
    if data is None:
        await update.message.reply_text("Error: no pude conectar con la API.")  # type: ignore[union-attr]
        return
    books = data["books"]
    if not books:
        await update.message.reply_text("No hay libros registrados.")  # type: ignore[union-attr]
        return

    lines = "\n".join(_format_book(b) for b in books)
    await update.message.reply_text(_with_more(lines, data))  # type: ignore[union-attr]


async def buscar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Busca libros por titulo, autor o ISBN."""
    term = " ".join(context.args)
    if not term:
        await update.message.reply_text("Usa: /buscar <término>")  # type: ignore[union-attr]
        return

    data = await _fetch_books(term)
    if data is None:
        await update.message.reply_text("Error: no pude conectar con la API.")  # type: ignore[union-attr]
        return
    books = data["books"]
    if not books:
        await update.message.reply_text(  # type: ignore[union-attr]
            f"No se encontraron libros para '{term}'."
        )
        return

    lines = "\n".join(_format_book(b) for b in books)
    await update.message.reply_text(_with_more(lines, data))  # type: ignore[union-attr]


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Fallback /cancel: finaliza la conversacion sin procesar nada."""
    await update.message.reply_text("Operacion cancelada.")  # type: ignore[union-attr]
    return ConversationHandler.END


def main() -> None:
    """Arma la aplicacion con el ConversationHandler (/nuevo -> fotos -> /listo) y el polling."""
    application = Application.builder().token(settings.telegram_bot_token).build()

    conv = ConversationHandler(
        entry_points=[CommandHandler("nuevo", start_nuevo)],
        states={
            WAITING_PHOTO: [
                MessageHandler(filters.PHOTO, receive_photo),
                CommandHandler("listo", process_photos),
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )

    application.add_handler(conv)
    application.add_handler(CommandHandler("listar", listar))
    application.add_handler(CommandHandler("buscar", buscar))
    application.add_handler(CallbackQueryHandler(on_confirm, pattern=r"^confirm:"))
    application.add_handler(CallbackQueryHandler(on_discard, pattern=r"^discard:"))
    log.info("Bot started — polling")
    application.run_polling()


if __name__ == "__main__":
    main()
