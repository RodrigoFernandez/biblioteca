"""Tests de los handlers del bot con fakes minimos (sin red ni Telegram real)."""

import asyncio

import httpx
from telegram.ext import ConversationHandler

from app import bot as bot_module


class FakeFile:
    def __init__(self, data: bytes):
        self._data = data

    async def download_as_bytearray(self):
        return bytearray(self._data)


class FakeBot:
    def __init__(self, files: dict[str, bytes]):
        self.files = {fid: FakeFile(data) for fid, data in files.items()}
        self.edits: list[dict] = []

    async def get_file(self, file_id: str):
        return self.files[file_id]

    async def edit_message_text(self, chat_id, message_id, text, reply_markup=None):
        self.edits.append(
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "text": text,
                "reply_markup": reply_markup,
            }
        )


class FakePhoto:
    def __init__(self, file_id: str):
        self.file_id = file_id


class FakeMessage:
    def __init__(
        self,
        photos: list[str] | None = None,
        media_group_id: str | None = None,
        text: str | None = None,
    ):
        self.replies: list[str] = []
        self.reply_markups: list = []
        self.photo = [FakePhoto(fid) for fid in (photos or [])]
        self.media_group_id = media_group_id
        self.text = text

    async def reply_text(self, text: str, reply_markup=None):
        self.replies.append(text)
        self.reply_markups.append(reply_markup)


class FakeUpdate:
    def __init__(self, message: FakeMessage | None = None, callback_query=None):
        self.message = message
        self.callback_query = callback_query


class FakeChatMessage:
    def __init__(self, message_id: int = 10, chat_id: int = 20):
        self.message_id = message_id
        self.chat_id = chat_id


class FakeCallbackQuery:
    def __init__(self, data: str):
        self.data = data
        self.answers = 0
        self.edits: list[str] = []
        self.edit_markups: list = []
        self.message = FakeChatMessage()

    async def answer(self):
        self.answers += 1

    async def edit_message_text(self, text: str, reply_markup=None):
        self.edits.append(text)
        self.edit_markups.append(reply_markup)


class FakeContext:
    def __init__(self, bot: FakeBot):
        self.bot = bot
        self.args: list[str] = []
        self.user_data: dict = {}


class FakeResponse:
    def __init__(self, data: dict | None = None, status_code: int = 200, text: str = ""):
        self._data = data
        self.status_code = status_code
        self.text = text

    def json(self) -> dict:
        if self._data is None:
            raise ValueError("Invalid JSON")
        return self._data


class FakeAsyncClient:
    def __init__(self, responses: list[FakeResponse]):
        self._responses = responses
        self.last_params = None
        self.calls: list[tuple] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, params=None):
        self.last_params = params
        self.calls.append(("get", url, params))
        return self._responses.pop(0)

    async def post(self, url, **kwargs):
        self.calls.append(("post", url, kwargs))
        return self._responses.pop(0)

    async def delete(self, url, params=None):
        self.last_params = params
        self.calls.append(("delete", url, params))
        return self._responses.pop(0)


class FailingAsyncClient(FakeAsyncClient):
    async def get(self, *args, **kwargs):
        raise httpx.ConnectError("connection refused")

    async def post(self, *args, **kwargs):
        raise httpx.ConnectError("connection refused")

    async def delete(self, *args, **kwargs):
        raise httpx.ConnectError("connection refused")


def _run(coro):
    return asyncio.run(coro)


def test_start_nuevo():
    msg = FakeMessage()
    update, ctx = FakeUpdate(msg), FakeContext(FakeBot({}))

    state = _run(bot_module.start_nuevo(update, ctx))

    assert state == bot_module.WAITING_PHOTO
    assert ctx.user_data["photos"] == []
    assert "Envia una o mas fotos" in msg.replies[0]


def test_receive_photo():
    bot = FakeBot({"fid1": b"img1", "fid2": b"img2"})
    msg = FakeMessage(photos=["fid1", "fid2"])
    update, ctx = FakeUpdate(msg), FakeContext(bot)
    ctx.user_data["photos"] = []

    state = _run(bot_module.receive_photo(update, ctx))

    assert state == bot_module.WAITING_PHOTO
    assert ctx.user_data["photos"] == [b"img2"]
    assert msg.replies[-1] == "Foto recibida (1). Puedes enviar otra o /listo para procesar."


def test_process_photos_success(monkeypatch):
    book = {
        "title": "El Aleph",
        "author": "Jorge Luis Borges",
        "publisher": "Editorial Sur",
        "isbn": "9789500000000",
        "image_path": "storage/images/a.webp",
    }
    client = FakeAsyncClient(
        [
            FakeResponse({"success": True, "book": book}),
            FakeResponse({"success": True, "book": {**book, "title": None}}),
        ]
    )
    monkeypatch.setattr(bot_module.httpx, "AsyncClient", lambda **k: client)

    msg = FakeMessage()
    update, ctx = FakeUpdate(msg), FakeContext(FakeBot({}))
    ctx.user_data["photos"] = [b"a", b"b"]

    state = _run(bot_module.process_photos(update, ctx))

    assert state == ConversationHandler.END
    assert msg.replies[0] == "Procesando 2 foto(s)..."
    assert "Escaneado:" in msg.replies[1]
    assert "Titulo: El Aleph" in msg.replies[1]
    assert "ISBN: 9789500000000" in msg.replies[1]
    assert "Titulo: No detectado" in msg.replies[2]
    assert msg.reply_markups[1] is not None
    assert msg.reply_markups[2] is not None
    assert len(ctx.user_data["pending"]) == 2
    assert ctx.user_data["photos"] == []

    assert client.calls[0][1].endswith("/api/books/scan")


def test_process_photos_api_error(monkeypatch):
    resp = FakeResponse({"success": False, "book": None, "message": "OCR fallo"})
    client = FakeAsyncClient([resp])
    monkeypatch.setattr(bot_module.httpx, "AsyncClient", lambda **k: client)

    msg = FakeMessage()
    update, ctx = FakeUpdate(msg), FakeContext(FakeBot({}))
    ctx.user_data["photos"] = [b"a"]

    state = _run(bot_module.process_photos(update, ctx))

    assert state == ConversationHandler.END
    assert msg.replies[-1] == "Error: OCR fallo"


def test_process_photos_sin_fotos():
    msg = FakeMessage()
    update, ctx = FakeUpdate(msg), FakeContext(FakeBot({}))

    state = _run(bot_module.process_photos(update, ctx))

    assert state == ConversationHandler.END
    assert msg.replies[0] == "No enviaste ninguna foto. Usa /nuevo para empezar."


def test_receive_photo_album_sin_reply():
    bot = FakeBot({"fid1": b"img1"})
    msg = FakeMessage(photos=["fid1"], media_group_id="album-1")
    update, ctx = FakeUpdate(msg), FakeContext(bot)
    ctx.user_data["photos"] = []

    state = _run(bot_module.receive_photo(update, ctx))

    assert state == bot_module.WAITING_PHOTO
    assert ctx.user_data["photos"] == [b"img1"]
    assert msg.replies == []


def test_process_photos_http_error_sin_json(monkeypatch):
    client = FakeAsyncClient([FakeResponse(status_code=500, text="Internal Server Error")])
    monkeypatch.setattr(bot_module.httpx, "AsyncClient", lambda **k: client)

    msg = FakeMessage()
    update, ctx = FakeUpdate(msg), FakeContext(FakeBot({}))
    ctx.user_data["photos"] = [b"a"]

    state = _run(bot_module.process_photos(update, ctx))

    assert state == ConversationHandler.END
    assert msg.replies[-1] == "Error 500: Internal Server Error"


def test_process_photos_error_de_red(monkeypatch):
    client = FailingAsyncClient([])
    monkeypatch.setattr(bot_module.httpx, "AsyncClient", lambda **k: client)

    msg = FakeMessage()
    update, ctx = FakeUpdate(msg), FakeContext(FakeBot({}))
    ctx.user_data["photos"] = [b"a"]

    state = _run(bot_module.process_photos(update, ctx))

    assert state == ConversationHandler.END
    assert msg.replies[-1] == "Error: no pude conectar con la API."


def test_listar_con_libros(monkeypatch):
    books = [
        {"id": "id-1", "title": "El Aleph", "author": "Borges", "isbn": "123"},
        {"id": "id-2", "title": None, "author": None, "isbn": None},
    ]
    data = {"books": books, "total": 2, "limit": 50, "offset": 0, "has_more": False}
    client = FakeAsyncClient([FakeResponse(data)])
    monkeypatch.setattr(bot_module.httpx, "AsyncClient", lambda **k: client)

    msg = FakeMessage()
    update, ctx = FakeUpdate(msg), FakeContext(FakeBot({}))

    _run(bot_module.listar(update, ctx))

    assert "[id-1] El Aleph — Borges (123)" in msg.replies[-1]
    assert "[id-2] No detectado — No detectado (sin ISBN)" in msg.replies[-1]
    assert "más" not in msg.replies[-1]


def test_listar_con_siguiente(monkeypatch):
    books = [{"id": "id-1", "title": "El Aleph", "author": "Borges", "isbn": "123"}]
    data = {"books": books, "total": 3, "limit": 50, "offset": 0, "has_more": True}
    client = FakeAsyncClient([FakeResponse(data)])
    monkeypatch.setattr(bot_module.httpx, "AsyncClient", lambda **k: client)

    msg = FakeMessage()
    update, ctx = FakeUpdate(msg), FakeContext(FakeBot({}))

    _run(bot_module.listar(update, ctx))

    assert ctx.user_data["page"]["next_offset"] == 1
    markup = msg.reply_markups[-1]
    assert markup is not None
    assert markup.inline_keyboard[0][0].callback_data.endswith(":next")


def test_listar_vacio(monkeypatch):
    client = FakeAsyncClient([FakeResponse({"books": []})])
    monkeypatch.setattr(bot_module.httpx, "AsyncClient", lambda **k: client)

    msg = FakeMessage()
    update, ctx = FakeUpdate(msg), FakeContext(FakeBot({}))

    _run(bot_module.listar(update, ctx))

    assert msg.replies[-1] == "No hay libros registrados."


def test_listar_error_de_red(monkeypatch):
    client = FailingAsyncClient([])
    monkeypatch.setattr(bot_module.httpx, "AsyncClient", lambda **k: client)

    msg = FakeMessage()
    update, ctx = FakeUpdate(msg), FakeContext(FakeBot({}))

    _run(bot_module.listar(update, ctx))

    assert msg.replies[-1] == "Error: no pude conectar con la API."


def test_render_page_recorta_por_chars():
    data = {
        "books": [
            {"id": "id-1", "title": "x" * 5000, "author": None, "isbn": None},
            {"id": "id-2", "title": "otro", "author": None, "isbn": None},
        ]
    }

    text, shown = bot_module._render_page(data)

    assert shown == 1
    assert len(text) <= bot_module.MAX_TEXT


def test_on_page_next(monkeypatch):
    books = [{"id": "id-2", "title": "Rayuela", "author": "Cortázar", "isbn": None}]
    data = {"books": books, "total": 3, "limit": 50, "offset": 1, "has_more": True}
    client = FakeAsyncClient([FakeResponse(data)])
    monkeypatch.setattr(bot_module.httpx, "AsyncClient", lambda **k: client)

    query = FakeCallbackQuery("page:tok:next")
    update, ctx = FakeUpdate(callback_query=query), FakeContext(FakeBot({}))
    ctx.user_data["page"] = {
        "token": "tok",
        "q": None,
        "offset": 0,
        "stack": [],
        "next_offset": 1,
    }

    _run(bot_module.on_page(update, ctx))

    assert query.answers == 1
    assert ctx.user_data["page"]["offset"] == 1
    assert ctx.user_data["page"]["stack"] == [0]
    assert client.last_params == {"offset": 1, "limit": 50}
    assert "[id-2] Rayuela — Cortázar (sin ISBN)" in query.edits[-1]


def test_on_page_prev(monkeypatch):
    books = [{"id": "id-1", "title": "El Aleph", "author": "Borges", "isbn": None}]
    data = {"books": books, "total": 3, "limit": 50, "offset": 0, "has_more": True}
    client = FakeAsyncClient([FakeResponse(data)])
    monkeypatch.setattr(bot_module.httpx, "AsyncClient", lambda **k: client)

    query = FakeCallbackQuery("page:tok:prev")
    update, ctx = FakeUpdate(callback_query=query), FakeContext(FakeBot({}))
    ctx.user_data["page"] = {
        "token": "tok",
        "q": None,
        "offset": 1,
        "stack": [0],
        "next_offset": 2,
    }

    _run(bot_module.on_page(update, ctx))

    assert ctx.user_data["page"]["offset"] == 0
    assert ctx.user_data["page"]["stack"] == []
    assert client.last_params == {"offset": 0, "limit": 50}


def test_on_page_vencida():
    query = FakeCallbackQuery("page:viejo:next")
    update, ctx = FakeUpdate(callback_query=query), FakeContext(FakeBot({}))
    ctx.user_data["page"] = {
        "token": "tok",
        "q": None,
        "offset": 0,
        "stack": [],
        "next_offset": 1,
    }

    _run(bot_module.on_page(update, ctx))

    assert query.edits[-1] == "Esta lista quedó vencida. Volvé a usar /listar o /buscar."


def test_buscar_filtra(monkeypatch):
    books = [{"id": "id-1", "title": "Rayuela", "author": "Cortázar", "isbn": None}]
    data = {"books": books, "total": 1, "limit": 50, "offset": 0, "has_more": False}
    client = FakeAsyncClient([FakeResponse(data)])
    monkeypatch.setattr(bot_module.httpx, "AsyncClient", lambda **k: client)

    msg = FakeMessage()
    update, ctx = FakeUpdate(msg), FakeContext(FakeBot({}))
    ctx.args = ["cortazar"]

    _run(bot_module.buscar(update, ctx))

    assert client.last_params == {"offset": 0, "limit": 50, "q": "cortazar"}
    assert "[id-1] Rayuela — Cortázar (sin ISBN)" in msg.replies[-1]


def test_buscar_sin_argumento(monkeypatch):
    msg = FakeMessage()
    update, ctx = FakeUpdate(msg), FakeContext(FakeBot({}))

    _run(bot_module.buscar(update, ctx))

    assert msg.replies[-1] == "Usa: /buscar <término>"


def test_buscar_sin_resultados(monkeypatch):
    client = FakeAsyncClient([FakeResponse({"books": []})])
    monkeypatch.setattr(bot_module.httpx, "AsyncClient", lambda **k: client)

    msg = FakeMessage()
    update, ctx = FakeUpdate(msg), FakeContext(FakeBot({}))
    ctx.args = ["zzz"]

    _run(bot_module.buscar(update, ctx))

    assert msg.replies[-1] == "No se encontraron libros para 'zzz'."


def _libro():
    return {
        "title": "El Aleph",
        "author": "Borges",
        "publisher": "Sur",
        "isbn": "123",
        "image_path": "storage/images/a.webp",
    }


def test_on_confirm_persiste(monkeypatch):
    book = _libro()
    client = FakeAsyncClient([FakeResponse({"id": "x", **book}, status_code=201)])
    monkeypatch.setattr(bot_module.httpx, "AsyncClient", lambda **k: client)

    query = FakeCallbackQuery("confirm:tok1")
    update, ctx = FakeUpdate(callback_query=query), FakeContext(FakeBot({}))
    ctx.user_data["pending"] = {"tok1": book}

    _run(bot_module.on_confirm(update, ctx))

    assert query.answers == 1
    assert query.edits[-1].startswith("Guardado:")
    assert "Titulo: El Aleph" in query.edits[-1]
    assert ctx.user_data["pending"] == {}
    method, url, kwargs = client.calls[0]
    assert method == "post"
    assert url.endswith("/api/books")
    assert kwargs["json"] == book


def test_on_confirm_token_expirado():
    query = FakeCallbackQuery("confirm:nope")
    update, ctx = FakeUpdate(callback_query=query), FakeContext(FakeBot({}))

    _run(bot_module.on_confirm(update, ctx))

    assert query.edits[-1] == "Este libro ya no está disponible."


def test_on_confirm_error_de_red(monkeypatch):
    client = FailingAsyncClient([])
    monkeypatch.setattr(bot_module.httpx, "AsyncClient", lambda **k: client)

    query = FakeCallbackQuery("confirm:tok1")
    update, ctx = FakeUpdate(callback_query=query), FakeContext(FakeBot({}))
    ctx.user_data["pending"] = {"tok1": _libro()}

    _run(bot_module.on_confirm(update, ctx))

    assert query.edits[-1] == "Error: no pude conectar con la API."


def test_on_confirm_http_error(monkeypatch):
    client = FakeAsyncClient([FakeResponse({"detail": "x"}, status_code=400)])
    monkeypatch.setattr(bot_module.httpx, "AsyncClient", lambda **k: client)

    query = FakeCallbackQuery("confirm:tok1")
    update, ctx = FakeUpdate(callback_query=query), FakeContext(FakeBot({}))
    ctx.user_data["pending"] = {"tok1": _libro()}

    _run(bot_module.on_confirm(update, ctx))

    assert query.edits[-1] == "Error: no se pudo guardar (HTTP 400)."


def test_on_discard_borra_imagen(monkeypatch):
    book = _libro()
    client = FakeAsyncClient([FakeResponse(status_code=204)])
    monkeypatch.setattr(bot_module.httpx, "AsyncClient", lambda **k: client)

    query = FakeCallbackQuery("discard:tok1")
    update, ctx = FakeUpdate(callback_query=query), FakeContext(FakeBot({}))
    ctx.user_data["pending"] = {"tok1": book}

    _run(bot_module.on_discard(update, ctx))

    assert query.answers == 1
    assert query.edits[-1] == "Libro descartado."
    assert ctx.user_data["pending"] == {}
    method, url, params = client.calls[0]
    assert method == "delete"
    assert url.endswith("/api/images")
    assert params == {"path": "storage/images/a.webp"}


def test_on_discard_token_expirado():
    query = FakeCallbackQuery("discard:nope")
    update, ctx = FakeUpdate(callback_query=query), FakeContext(FakeBot({}))

    _run(bot_module.on_discard(update, ctx))

    assert query.edits[-1] == "Este libro ya no está disponible."


def test_on_discard_error_de_red(monkeypatch):
    client = FailingAsyncClient([])
    monkeypatch.setattr(bot_module.httpx, "AsyncClient", lambda **k: client)

    query = FakeCallbackQuery("discard:tok1")
    update, ctx = FakeUpdate(callback_query=query), FakeContext(FakeBot({}))
    ctx.user_data["pending"] = {"tok1": _libro()}

    _run(bot_module.on_discard(update, ctx))

    assert query.edits[-1] == "Error: no pude conectar con la API."


def test_on_edit_muestra_campos():
    book = _libro()
    query = FakeCallbackQuery("edit:tok1")
    update, ctx = FakeUpdate(callback_query=query), FakeContext(FakeBot({}))
    ctx.user_data["pending"] = {"tok1": book}

    _run(bot_module.on_edit(update, ctx))

    assert query.edits[-1].startswith("Editando:")
    markup = query.edit_markups[-1]
    callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert "editfield:tok1:title" in callbacks
    assert "editfield:tok1:author" in callbacks
    assert "editfield:tok1:publisher" in callbacks
    assert "editfield:tok1:isbn" in callbacks
    assert "scan:tok1" in callbacks


def test_on_edit_field_pide_valor():
    book = _libro()
    query = FakeCallbackQuery("editfield:tok1:title")
    update, ctx = FakeUpdate(callback_query=query), FakeContext(FakeBot({}))
    ctx.user_data["pending"] = {"tok1": book}

    _run(bot_module.on_edit_field(update, ctx))

    assert query.edits[-1] == "Enviá el nuevo Título para este libro (o /cancelar)."
    assert ctx.user_data["editing"]["token"] == "tok1"
    assert ctx.user_data["editing"]["field"] == "title"
    assert ctx.user_data["editing"]["message_id"] == query.message.message_id


def test_receive_edit_value_actualiza_pending():
    book = _libro()
    bot = FakeBot({})
    msg = FakeMessage(text="Cien años de soledad")
    update, ctx = FakeUpdate(msg), FakeContext(bot)
    ctx.user_data["pending"] = {"tok1": book}
    ctx.user_data["editing"] = {
        "token": "tok1",
        "field": "title",
        "chat_id": 20,
        "message_id": 10,
    }

    _run(bot_module.receive_edit_value(update, ctx))

    assert book["title"] == "Cien años de soledad"
    assert "editing" not in ctx.user_data
    assert bot.edits[-1]["chat_id"] == 20
    assert bot.edits[-1]["message_id"] == 10
    assert "Titulo: Cien años de soledad" in bot.edits[-1]["text"]
    assert bot.edits[-1]["reply_markup"] is not None


def test_receive_edit_value_sin_editing_no_hace_nada():
    msg = FakeMessage(text="texto suelto")
    update, ctx = FakeUpdate(msg), FakeContext(FakeBot({}))

    _run(bot_module.receive_edit_value(update, ctx))

    assert msg.replies == []


def test_receive_edit_value_token_expirado():
    msg = FakeMessage(text="x")
    update, ctx = FakeUpdate(msg), FakeContext(FakeBot({}))
    ctx.user_data["editing"] = {
        "token": "nope",
        "field": "title",
        "chat_id": 20,
        "message_id": 10,
    }

    _run(bot_module.receive_edit_value(update, ctx))

    assert msg.replies[-1] == "Este libro ya no está disponible."
    assert "editing" not in ctx.user_data


def test_on_back_restaura_teclado():
    book = _libro()
    query = FakeCallbackQuery("scan:tok1")
    update, ctx = FakeUpdate(callback_query=query), FakeContext(FakeBot({}))
    ctx.user_data["pending"] = {"tok1": book}

    _run(bot_module.on_back(update, ctx))

    assert query.edits[-1].startswith("Escaneado:")
    callbacks = [b.callback_data for row in query.edit_markups[-1].inline_keyboard for b in row]
    assert "confirm:tok1" in callbacks
    assert "discard:tok1" in callbacks
    assert "edit:tok1" in callbacks


def test_cancelar_edicion():
    msg = FakeMessage()
    update, ctx = FakeUpdate(msg), FakeContext(FakeBot({}))
    ctx.user_data["editing"] = {"token": "tok1", "field": "title"}

    _run(bot_module.cancelar_edicion(update, ctx))

    assert "editing" not in ctx.user_data
    assert msg.replies[-1] == "Edición cancelada."


def test_eliminar_ok(monkeypatch):
    client = FakeAsyncClient([FakeResponse(status_code=204)])
    monkeypatch.setattr(bot_module.httpx, "AsyncClient", lambda **k: client)

    msg = FakeMessage()
    update, ctx = FakeUpdate(msg), FakeContext(FakeBot({}))
    ctx.args = ["id-1"]

    _run(bot_module.eliminar(update, ctx))

    assert msg.replies[-1] == "Libro eliminado."
    method, url, _ = client.calls[0]
    assert method == "delete"
    assert url.endswith("/api/books/id-1")


def test_eliminar_sin_argumento():
    msg = FakeMessage()
    update, ctx = FakeUpdate(msg), FakeContext(FakeBot({}))

    _run(bot_module.eliminar(update, ctx))

    assert msg.replies[-1] == "Usa: /eliminar <id> (el id aparece en /listar)"


def test_eliminar_404(monkeypatch):
    client = FakeAsyncClient([FakeResponse({"detail": "x"}, status_code=404)])
    monkeypatch.setattr(bot_module.httpx, "AsyncClient", lambda **k: client)

    msg = FakeMessage()
    update, ctx = FakeUpdate(msg), FakeContext(FakeBot({}))
    ctx.args = ["nope"]

    _run(bot_module.eliminar(update, ctx))

    assert msg.replies[-1] == "No existe un libro con ese id."


def test_eliminar_error_de_red(monkeypatch):
    client = FailingAsyncClient([])
    monkeypatch.setattr(bot_module.httpx, "AsyncClient", lambda **k: client)

    msg = FakeMessage()
    update, ctx = FakeUpdate(msg), FakeContext(FakeBot({}))
    ctx.args = ["id-1"]

    _run(bot_module.eliminar(update, ctx))

    assert msg.replies[-1] == "Error: no pude conectar con la API."
