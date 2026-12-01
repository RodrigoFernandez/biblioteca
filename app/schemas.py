from datetime import datetime

from pydantic import BaseModel


class BookBase(BaseModel):
    title: str | None = None
    author: str | None = None
    publisher: str | None = None
    isbn: str | None = None


class BookCreate(BookBase):
    image_path: str


class BookResponse(BookBase):
    id: str
    image_path: str
    created_at: datetime

    model_config = {"from_attributes": True}


class ListBooksResponse(BaseModel):
    books: list[BookResponse]
    total: int
    limit: int
    offset: int
    has_more: bool


class ImageProcessResponse(BaseModel):
    success: bool
    book: BookResponse | None = None
    message: str


class ScanResponse(BaseModel):
    success: bool
    book: BookCreate | None = None
    message: str
