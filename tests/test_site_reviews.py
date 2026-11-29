import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from yura_chess import feedback_report
from yura_chess.main import create_app
from yura_chess.settings import Settings


@pytest.mark.parametrize("rating", [None, 5], ids=["text-only", "previous-form"])
def test_website_review_is_saved_and_read_by_the_operator(
    rating: int | None,
    offline_settings: Settings,
    session_factory: sessionmaker[Session],
    database_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = create_app(offline_settings)
    app.state.session_factory = session_factory
    client = TestClient(app)
    message = f"Удобно играть голосом ♟️\nСпасибо! 🐴 {uuid4()}"
    data = {"message": f"  {message}  "}
    if rating is not None:
        data["rating"] = str(rating)

    response = client.post(
        "/reviews/submit",
        data=data,
        headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/reviews/submitted#review-form"
    confirmation = client.get(response.headers["location"])
    assert confirmation.status_code == 200
    assert confirmation.headers["cache-control"] == "no-store"
    assert confirmation.headers["x-robots-tag"] == "noindex, nofollow"
    assert "Спасибо за отзыв!" in confirmation.text
    assert message not in confirmation.text
    assert message not in client.get("/reviews").text
    assert client.get(response.headers["location"]).status_code == 200

    monkeypatch.setattr(feedback_report, "get_settings", lambda: offline_settings)
    monkeypatch.setattr(feedback_report, "create_database_engine", lambda settings: database_engine)
    feedback_report.main(["list-website"])
    entries = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [entry["rating"] for entry in entries if entry["message"] == message] == [rating]


@pytest.mark.parametrize(
    ("data", "headers", "status"),
    [
        ("rating=6&message=test", {}, 422),
        ("message=+++", {}, 422),
        ("message=" + "a" * 1001, {}, 422),
        ("message=%00", {}, 422),
        ("message=%FF", {}, 400),
        ("rating=4&rating=5&message=test", {}, 400),
        ("message=" + "a" * 16384, {}, 413),
        ("message=test", {"Origin": "https://example.org"}, 403),
        ("message=test", {"Sec-Fetch-Site": "cross-site"}, 403),
        ('{"message":"test"}', {"Content-Type": "application/json"}, 415),
    ],
    ids=[
        "invalid-rating",
        "blank-message",
        "long-message",
        "null-byte",
        "invalid-utf8",
        "duplicate-rating",
        "oversized-body",
        "cross-origin",
        "cross-site",
        "unsupported-content-type",
    ],
)
def test_review_submission_rejects_invalid_requests(
    offline_settings: Settings, data: str, headers: dict[str, str], status: int
) -> None:
    client = TestClient(create_app(offline_settings))

    response = client.post(
        "/reviews/submit",
        content=data,
        headers={"Content-Type": "application/x-www-form-urlencoded", **headers},
    )

    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"


def test_review_storage_failure_preserves_the_escaped_draft(
    offline_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: object) -> None:
        raise SQLAlchemyError("database fail")

    app = create_app(offline_settings)
    monkeypatch.setattr("yura_chess.adapters.site_reviews.session_scope", fail)
    app.state.session_factory = object()
    response = TestClient(app).post("/reviews/submit", data={"message": "</textarea><b>Отзыв</b>"})

    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert 'role="alert"' in response.text
    assert 'name="rating"' not in response.text
    assert "</textarea><b>" not in response.text
    assert "&lt;/textarea&gt;&lt;b&gt;Отзыв&lt;/b&gt;" in response.text


def test_invalid_review_redisplays_draft_only_in_post_response(offline_settings: Settings) -> None:
    client = TestClient(create_app(offline_settings))
    response = client.post("/reviews/submit", data={"rating": "bad", "message": "Черновик"})

    assert response.status_code == 422
    assert "Черновик" in response.text
    assert "Черновик" not in client.get("/reviews").text
