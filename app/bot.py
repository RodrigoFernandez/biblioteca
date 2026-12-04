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

EDIT_FIELDS = {"title": "Título", "author": "Autor", "publisher": "Editorial", "isbn": "ISBN"}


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


def _scan_keyboard(token: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Confirmar", callback_data=f"confirm:{token}"),
                InlineKeyboardButton("Descartar", callback_data=f"discard:{token}"),
                InlineKeyboardButton("Editar", callback_data=f"edit:{token}"),
            ]
        ]
    )


def _edit_keyboard(token: str) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(label, callback_data=f"editfield:{token}:{field}")]
        for field, label in EDIT_FIELDS.items()
    ]
    rows.append([InlineKeyboardButton("Volver", callback_data=f"scan:{token}")])
    return InlineKeyboardMarkup(rows)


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
                await update.message.reply_text(  # type: ignore[union-attr]
                    _book_message(book, "Escaneado"), reply_markup=_scan_keyboard(token)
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


async def on_edit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Muestra el menu de campos editables de un escaneo pendiente."""
    query = update.callback_query
    await query.answer()  # type: ignore[union-attr]
    token = query.data.split(":", 1)[1]  # type: ignore[union-attr]
    book = context.user_data.get("pending", {}).get(token)
    if book is None:
        await query.edit_message_text("Este libro ya no está disponible.")  # type: ignore[union-attr]
        return
    await query.edit_message_text(  # type: ignore[union-attr]
        _book_message(book, "Editando"), reply_markup=_edit_keyboard(token)
    )


async def on_edit_field(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Pide el nuevo valor de un campo y recuerda el mensaje a editar."""
    query = update.callback_query
    await query.answer()  # type: ignore[union-attr]
    _, token, field = query.data.split(":", 2)  # type: ignore[union-attr]
    book = context.user_data.get("pending", {}).get(token)
    if book is None:
        await query.edit_message_text("Este libro ya no está disponible.")  # type: ignore[union-attr]
        return
    if field not in EDIT_FIELDS:
        return

    context.user_data["editing"] = {
        "token": token,
        "field": field,
        "chat_id": query.message.chat_id,  # type: ignore[union-attr]
        "message_id": query.message.message_id,  # type: ignore[union-attr]
    }
    await query.edit_message_text(  # type: ignore[union-attr]
        f"Enviá el nuevo {EDIT_FIELDS[field]} para este libro (o /cancelar)."
    )


async def receive_edit_value(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Aplica el texto enviado al campo en edicion y actualiza el mismo mensaje."""
    editing = context.user_data.get("editing")
    if not editing:
        return
    context.user_data.pop("editing", None)

    book = context.user_data.get("pending", {}).get(editing["token"])
    if book is None:
        await update.message.reply_text("Este libro ya no está disponible.")  # type: ignore[union-attr]
        return

    book[editing["field"]] = update.message.text.strip()  # type: ignore[union-attr]
    keyboard = _scan_keyboard(editing["token"])
    try:
        await context.bot.edit_message_text(
            chat_id=editing["chat_id"],
            message_id=editing["message_id"],
            text=_book_message(book, "Escaneado"),
            reply_markup=keyboard,
        )
    except Exception:
        log.warning("No se pudo editar el mensaje del escaneo", exc_info=True)
        await update.message.reply_text(  # type: ignore[union-attr]
            _book_message(book, "Escaneado"), reply_markup=keyboard
        )


async def on_back(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Vuelve del menu de edicion al mensaje del libro escaneado."""
    query = update.callback_query
    await query.answer()  # type: ignore[union-attr]
    token = query.data.split(":", 1)[1]  # type: ignore[union-attr]
    book = context.user_data.get("pending", {}).get(token)
    if book is None:
        await query.edit_message_text("Este libro ya no está disponible.")  # type: ignore[union-attr]
        return
    await query.edit_message_text(  # type: ignore[union-attr]
        _book_message(book, "Escaneado"), reply_markup=_scan_keyboard(token)
    )


async def cancelar_edicion(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Cancela la edicion de un campo pendiente."""
    context.user_data.pop("editing", None)
    await update.message.reply_text("Edición cancelada.")  # type: ignore[union-attr]


def _format_book(book: dict) -> str:
    return (
        f"[{book.get('id') or 'sin id'}] "
        f"{book.get('title') or 'No detectado'} — "
        f"{book.get('author') or 'No detectado'} "
        f"({book.get('isbn') or 'sin ISBN'})"
    )


PAGE_FETCH = 50
MAX_TEXT = 3900


async def _fetch_books(q: str | None = None, offset: int = 0) -> dict | None:
    """Pide una pagina del listado (opcionalmente filtrado por q). None si falla la red."""
    params: dict[str, str | int] = {"offset": offset, "limit": PAGE_FETCH}
    if q:
        params["q"] = q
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


def _render_page(data: dict) -> tuple[str, int]:
    """Arma el texto de una pagina recortando a MAX_TEXT. Devuelve (texto, mostrados)."""
    lines: list[str] = []
    length = 0
    for book in data.get("books", []):
        line = _format_book(book)
        if not lines and len(line) > MAX_TEXT:
            line = line[:MAX_TEXT]
        if lines and length + len(line) + 1 > MAX_TEXT:
            break
        lines.append(line)
        length += len(line) + 1
    return "\n".join(lines), len(lines)


def _new_page_state(context: ContextTypes.DEFAULT_TYPE, q: str | None) -> dict:
    state = {"token": uuid.uuid4().hex[:8], "q": q, "offset": 0, "stack": [], "next_offset": 0}
    context.user_data["page"] = state
    return state


async def _render(state: dict, send) -> None:
    """Pide y muestra la pagina actual; agrega los botones de navegacion."""
    data = await _fetch_books(state["q"], state["offset"])
    if data is None:
        await send("Error: no pude conectar con la API.")
        return

    books = data.get("books", [])
    if not books:
        if state["q"] is None:
            await send("No hay libros registrados.")
        else:
            await send(f"No se encontraron libros para '{state['q']}'.")
        return

    text, shown = _render_page(data)
    state["next_offset"] = state["offset"] + shown
    total = data.get("total")
    has_next = isinstance(total, int) and state["next_offset"] < total

    row = []
    if state["stack"]:
        row.append(
            InlineKeyboardButton("⬅ Anterior", callback_data=f"page:{state['token']}:prev")
        )
    if has_next:
        row.append(
            InlineKeyboardButton("Siguiente ➡", callback_data=f"page:{state['token']}:next")
        )
    keyboard = InlineKeyboardMarkup([row]) if row else None
    await send(text, reply_markup=keyboard)


async def listar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Lista los libros registrados, paginado con botones."""
    state = _new_page_state(context, None)
    await _render(state, update.message.reply_text)  # type: ignore[union-attr]


async def buscar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Busca libros por titulo, autor o ISBN, paginado con botones."""
    term = " ".join(context.args)
    if not term:
        await update.message.reply_text("Usa: /buscar <término>")  # type: ignore[union-attr]
        return

    state = _new_page_state(context, term)
    await _render(state, update.message.reply_text)  # type: ignore[union-attr]


async def on_page(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Navega la pagina anterior/siguiente de /listar o /buscar."""
    query = update.callback_query
    await query.answer()  # type: ignore[union-attr]
    _, token, action = query.data.split(":", 2)  # type: ignore[union-attr]
    state = context.user_data.get("page")
    if not state or state["token"] != token:
        await query.edit_message_text(  # type: ignore[union-attr]
            "Esta lista quedó vencida. Volvé a usar /listar o /buscar."
        )
        return

    if action == "next":
        state["stack"].append(state["offset"])
        state["offset"] = state["next_offset"]
    elif action == "prev" and state["stack"]:
        state["offset"] = state["stack"].pop()

    await _render(state, query.edit_message_text)  # type: ignore[union-attr]


async def eliminar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Elimina un libro (y su imagen) por id via DELETE /api/books/{id}."""
    if not context.args:
        await update.message.reply_text(  # type: ignore[union-attr]
            "Usa: /eliminar <id> (el id aparece en /listar)"
        )
        return

    book_id = context.args[0]
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.delete(f"{settings.api_base_url}/api/books/{book_id}")
    except httpx.HTTPError as e:
        log.warning("No se pudo conectar con la API: %s", e)
        await update.message.reply_text("Error: no pude conectar con la API.")  # type: ignore[union-attr]
        return

    if resp.status_code == 204:
        await update.message.reply_text("Libro eliminado.")  # type: ignore[union-attr]
    elif resp.status_code == 404:
        await update.message.reply_text("No existe un libro con ese id.")  # type: ignore[union-attr]
    else:
        await update.message.reply_text(  # type: ignore[union-attr]
            f"Error: no se pudo eliminar (HTTP {resp.status_code})."
        )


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
    application.add_handler(CommandHandler("eliminar", eliminar))
    application.add_handler(CallbackQueryHandler(on_confirm, pattern=r"^confirm:"))
    application.add_handler(CallbackQueryHandler(on_discard, pattern=r"^discard:"))
    application.add_handler(CallbackQueryHandler(on_edit, pattern=r"^edit:"))
    application.add_handler(CallbackQueryHandler(on_edit_field, pattern=r"^editfield:"))
    application.add_handler(CallbackQueryHandler(on_back, pattern=r"^scan:"))
    application.add_handler(CallbackQueryHandler(on_page, pattern=r"^page:"))
    application.add_handler(CommandHandler("cancelar", cancelar_edicion))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, receive_edit_value))
    log.info("Bot started — polling")
    application.run_polling()


if __name__ == "__main__":
    main()
