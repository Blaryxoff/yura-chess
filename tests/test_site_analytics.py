import re
from pathlib import Path

from fastapi.testclient import TestClient

from yura_chess.main import create_app
from yura_chess.presentation.website import ALICE_SKILL_URL
from yura_chess.settings import Settings

CAMPAIGN_COOKIE = "yurachess_campaign"
OPT_OUT_COOKIE = "yurachess_analytics_opt_out"
PREFERENCE_PATH = "/analytics/preference"


def test_tagged_landing_tracks_an_alice_click_after_internal_navigation(offline_settings: Settings) -> None:
    client = TestClient(create_app(offline_settings), base_url="https://testserver")

    tagged = client.get("/blindfold?source=tatarstan_federation_blindfold_1")
    assert tagged.headers["x-yurachess-campaign"] == "tatarstan_federation_blindfold_1"
    assert tagged.headers["cache-control"] == "private, no-store"
    assert "Max-Age=604800" in tagged.headers["set-cookie"]
    assert "HttpOnly" in tagged.headers["set-cookie"]
    assert "Secure" in tagged.headers["set-cookie"]

    guide = client.get("/how-to-play")
    assert "set-cookie" not in guide.headers
    assert guide.headers["cache-control"].startswith("public")
    assert "x-yurachess-campaign" not in guide.headers
    assert 'href="/go/alice?page=/how-to-play"' in guide.text

    launch = client.get("/go/alice?page=/how-to-play&url=https://example.com", follow_redirects=False)
    assert launch.status_code == 302
    assert launch.headers["location"] == ALICE_SKILL_URL
    assert launch.headers["x-yurachess-page"] == "/how-to-play"
    assert launch.headers["x-yurachess-campaign"] == "tatarstan_federation_blindfold_1"
    assert launch.headers["cache-control"] == "no-store"
    assert launch.headers["x-robots-tag"] == "noindex, nofollow"


def test_tagged_pages_ignore_invalid_sources_and_speculative_requests(offline_settings: Settings) -> None:
    client = TestClient(create_app(offline_settings), base_url="https://testserver")
    plain = client.get("/story")
    tagged = client.get("/story?utm_source=library_1", headers={"If-None-Match": plain.headers["etag"]})
    assert tagged.status_code == 200
    assert client.cookies.get(CAMPAIGN_COOKIE) == "library_1"

    request_options = (
        client.get("/story?source=https://example.com"),
        client.get("/story?source=" + "x" * 65),
        client.head("/story?source=head"),
        client.get("/story?source=prefetch", headers={"Sec-Purpose": "prefetch"}),
        client.get("/story?source=prerender", headers={"Purpose": "prerender"}),
        client.get("/story?source=chart", headers={"X-Requested-With": "statistics"}),
    )
    assert all("set-cookie" not in response.headers for response in request_options)
    assert all("x-yurachess-campaign" not in response.headers for response in request_options)
    assert client.cookies.get(CAMPAIGN_COOKIE) == "library_1"

    client.cookies.set(CAMPAIGN_COOKIE, "bad/source", domain="testserver.local")
    launch = client.get("/go/alice?page=//example.com", follow_redirects=False)
    assert launch.headers["location"] == ALICE_SKILL_URL
    assert "x-yurachess-campaign" not in launch.headers
    assert "x-yurachess-page" not in launch.headers


def test_analytics_opt_out_persists_and_can_be_undone(offline_settings: Settings) -> None:
    client = TestClient(create_app(offline_settings), base_url="https://testserver")
    client.get("/story?source=library_1")
    assert f'action="{PREFERENCE_PATH}?exclude=true"' in client.get(PREFERENCE_PATH).text

    excluded = client.post(f"{PREFERENCE_PATH}?exclude=true", follow_redirects=False)
    assert excluded.status_code == 303
    assert excluded.headers["location"] == PREFERENCE_PATH
    assert client.cookies.get(OPT_OUT_COOKIE) == "1"
    assert client.cookies.get(CAMPAIGN_COOKIE) is None
    assert f'action="{PREFERENCE_PATH}?exclude=false"' in client.get(PREFERENCE_PATH).text

    assert "set-cookie" not in client.get("/story?source=ignored").headers
    assert client.get("/go/alice?page=/story", follow_redirects=False).headers["location"] == ALICE_SKILL_URL
    rejected = client.post(f"{PREFERENCE_PATH}?exclude=false", headers={"Sec-Fetch-Site": "cross-site"})
    assert rejected.status_code == 403
    assert client.cookies.get(OPT_OUT_COOKIE) == "1"

    client.post(f"{PREFERENCE_PATH}?exclude=false")
    assert client.cookies.get(OPT_OUT_COOKIE) is None
    client.get("/story?source=library_2")
    assert client.cookies.get(CAMPAIGN_COOKIE) == "library_2"


def test_host_nginx_routes_launch_and_analytics_preferences() -> None:
    config = Path("deploy/nginx/yurachess.ru.conf").read_text()
    patterns = re.findall(r"location ~ (\S+) \{", config)
    assert any(re.fullmatch(pattern, "/go/alice") for pattern in patterns)
    assert "location = /analytics/preference {" in config
    assert "access_log /var/log/nginx/yurachess.ru.analytics.log" in config
