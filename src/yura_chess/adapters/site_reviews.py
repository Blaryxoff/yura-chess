import logging
from urllib.parse import parse_qs

from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from yura_chess.presentation.website import (
    REVIEW_MESSAGE_MAX_LENGTH,
    REVIEW_SUBMIT_PATH,
    REVIEW_SUBMITTED_PATH,
    render_reviews_page,
)
from yura_chess.storage.database import session_scope
from yura_chess.storage.feedback_repository import FeedbackRepository

logger = logging.getLogger(__name__)
router = APIRouter(include_in_schema=False)
REVIEW_HEADERS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"}
MAX_REVIEW_BODY_BYTES = 16 * 1024
RATINGS = {"1", "2", "3", "4", "5"}
SUBMITTED_PAGE_HTML = render_reviews_page(submitted=True)


def _review_error(code: int, error: str, *, rating: str = "", message: str = "") -> HTMLResponse:
    return HTMLResponse(
        render_reviews_page(rating=rating, message=message, error=error), status_code=code, headers=REVIEW_HEADERS
    )


@router.api_route(REVIEW_SUBMITTED_PATH, methods=["GET", "HEAD"])
async def website_review_submitted() -> HTMLResponse:
    return HTMLResponse(SUBMITTED_PAGE_HTML, headers=REVIEW_HEADERS)


@router.post(REVIEW_SUBMIT_PATH)
async def submit_website_review(request: Request) -> Response:
    origin = request.headers.get("origin")
    if request.headers.get("sec-fetch-site") in {"cross-site", "same-site"} or (
        origin is not None and origin not in {f"https://{request.url.netloc}", f"http://{request.url.netloc}"}
    ):
        return _review_error(403, "Откройте страницу отзывов на этом сайте и попробуйте ещё раз.")

    content_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if content_type != "application/x-www-form-urlencoded":
        return _review_error(415, "Используйте форму на этой странице.")

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_REVIEW_BODY_BYTES:
            return _review_error(413, f"Сократите отзыв до {REVIEW_MESSAGE_MAX_LENGTH} символов.")
        body.extend(chunk)

    try:
        fields = parse_qs(
            body.decode("utf-8"), keep_blank_values=True, strict_parsing=True, errors="strict", max_num_fields=2
        )
        (rating,) = fields.get("rating", [""])
        (message,) = fields.get("message", [""])
    except ValueError:
        return _review_error(400, "Не удалось прочитать данные формы. Заполните её ещё раз.")

    message = message.replace("\r\n", "\n").replace("\r", "\n").strip()
    if rating not in RATINGS:
        return _review_error(422, "Выберите оценку от 1 до 5.", message=message.replace("\x00", ""))
    if not message or "\x00" in message or len(message) > REVIEW_MESSAGE_MAX_LENGTH:
        return _review_error(
            422,
            f"Введите текст отзыва длиной до {REVIEW_MESSAGE_MAX_LENGTH} символов.",
            rating=rating,
            message=message.replace("\x00", ""),
        )

    def save() -> None:
        with session_scope(request.app.state.session_factory) as session:
            FeedbackRepository(session).record_website_review(int(rating), message)

    try:
        await run_in_threadpool(save)
    except SQLAlchemyError as error:
        logger.warning("website review storage unavailable (%s)", type(error).__name__)
        return _review_error(
            503, "Не удалось сохранить отзыв. Попробуйте отправить его ещё раз.", rating=rating, message=message
        )

    return RedirectResponse(f"{REVIEW_SUBMITTED_PATH}#review-form", status_code=303, headers=REVIEW_HEADERS)
