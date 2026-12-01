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

    async def get_file(self, file_id: str):
        return self.files[file_id]


class FakePhoto:
    def __init__(self, file_id: str):
        self.file_id = file_id


class FakeMessage:
    def __init__(self, photos: list[str] | None = None, media_group_id: str | None = None):
        self.replies: list[str] = []
        self.reply_markups: list = []
        self.photo = [FakePhoto(fid) for fid in (photos or [])]
        self.media_group_id = media_group_id

    async def reply_text(self, text: str, reply_markup=None):
        self.replies.append(text)
        self.reply_markups.append(reply_markup)


class FakeUpdate:
    def __init__(self, message: FakeMessage | None = None, callback_query=None):
        self.message = message
        self.callback_query = callback_query


class FakeCallbackQuery:
    def __init__(self, data: str):
        self.data = data
        self.answers = 0
        self.edits: list[str] = []

    async def answer(self):
        self.answers += 1

    async def edit_message_text(self, text: str):
        self.edits.append(text)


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
        {"title": "El Aleph", "author": "Borges", "isbn": "123"},
        {"title": None, "author": None, "isbn": None},
    ]
    data = {"books": books, "total": 2, "limit": 50, "offset": 0, "has_more": False}
    client = FakeAsyncClient([FakeResponse(data)])
    monkeypatch.setattr(bot_module.httpx, "AsyncClient", lambda **k: client)

    msg = FakeMessage()
    update, ctx = FakeUpdate(msg), FakeContext(FakeBot({}))

    _run(bot_module.listar(update, ctx))

    assert "El Aleph — Borges (123)" in msg.replies[-1]
    assert "No detectado — No detectado (sin ISBN)" in msg.replies[-1]
    assert "más" not in msg.replies[-1]


def test_listar_avisa_mas(monkeypatch):
    books = [{"title": "El Aleph", "author": "Borges", "isbn": "123"}]
    data = {"books": books, "total": 3, "limit": 50, "offset": 0, "has_more": True}
    client = FakeAsyncClient([FakeResponse(data)])
    monkeypatch.setattr(bot_module.httpx, "AsyncClient", lambda **k: client)

    msg = FakeMessage()
    update, ctx = FakeUpdate(msg), FakeContext(FakeBot({}))

    _run(bot_module.listar(update, ctx))

    assert msg.replies[-1].endswith("… y 2 más")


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


def test_buscar_filtra(monkeypatch):
    books = [{"title": "Rayuela", "author": "Cortázar", "isbn": None}]
    data = {"books": books, "total": 1, "limit": 50, "offset": 0, "has_more": False}
    client = FakeAsyncClient([FakeResponse(data)])
    monkeypatch.setattr(bot_module.httpx, "AsyncClient", lambda **k: client)

    msg = FakeMessage()
    update, ctx = FakeUpdate(msg), FakeContext(FakeBot({}))
    ctx.args = ["cortazar"]

    _run(bot_module.buscar(update, ctx))

    assert client.last_params == {"q": "cortazar"}
    assert "Rayuela — Cortázar (sin ISBN)" in msg.replies[-1]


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
