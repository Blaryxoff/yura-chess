import re

from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from yura_chess.presentation.website import (
    ALICE_LAUNCH_PATH,
    ALICE_SKILL_URL,
    ANALYTICS_PREFERENCE_PATH,
    SITEMAP_ENTRIES,
    render_analytics_preference,
)

CAMPAIGN_COOKIE = "yurachess_campaign"
OPT_OUT_COOKIE = "yurachess_analytics_opt_out"
CAMPAIGN_MAX_AGE = 7 * 24 * 60 * 60
OPT_OUT_MAX_AGE = 365 * 24 * 60 * 60
ANALYTICS_HEADERS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"}
CAMPAIGN_TAG = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")
PAGE_PATHS = {path for path, _ in SITEMAP_ENTRIES}

router = APIRouter(include_in_schema=False)


def opted_out(request: Request) -> bool:
    return request.cookies.get(OPT_OUT_COOKIE) == "1"


def _campaign_tag(value: str | None) -> str | None:
    return value if value is not None and CAMPAIGN_TAG.fullmatch(value) else None


def _speculative(request: Request) -> bool:
    purpose = f"{request.headers.get('sec-purpose', '')} {request.headers.get('purpose', '')}".lower()
    return "prefetch" in purpose or "prerender" in purpose


def page_campaign(request: Request) -> str | None:
    if (
        request.method != "GET"
        or opted_out(request)
        or _speculative(request)
        or request.headers.get("x-requested-with", "").lower() == "statistics"
    ):
        return None
    return _campaign_tag(request.query_params.get("source")) or _campaign_tag(request.query_params.get("utm_source"))


def set_page_campaign(response: Response, campaign: str | None) -> None:
    if campaign is None:
        return
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Yurachess-Campaign"] = campaign
    response.set_cookie(CAMPAIGN_COOKIE, campaign, max_age=CAMPAIGN_MAX_AGE, secure=True, httponly=True)


@router.api_route(ALICE_LAUNCH_PATH, methods=["GET", "HEAD"])
async def launch_alice(request: Request, page: str = "") -> RedirectResponse:
    headers = {**ANALYTICS_HEADERS, "Referrer-Policy": "no-referrer"}
    if request.method == "GET" and not opted_out(request) and not _speculative(request) and page in PAGE_PATHS:
        headers["X-Yurachess-Page"] = page
        if campaign := _campaign_tag(request.cookies.get(CAMPAIGN_COOKIE)):
            headers["X-Yurachess-Campaign"] = campaign
    return RedirectResponse(ALICE_SKILL_URL, status_code=302, headers=headers)


@router.api_route(ANALYTICS_PREFERENCE_PATH, methods=["GET", "HEAD"])
async def analytics_preference(request: Request) -> HTMLResponse:
    return HTMLResponse(render_analytics_preference(opted_out(request)), headers=ANALYTICS_HEADERS)


@router.post(ANALYTICS_PREFERENCE_PATH)
async def save_analytics_preference(request: Request, exclude: bool) -> Response:
    origin = request.headers.get("origin")
    if request.headers.get("sec-fetch-site") in {"cross-site", "same-site"} or (
        origin is not None and origin not in {f"https://{request.url.netloc}", f"http://{request.url.netloc}"}
    ):
        return Response(status_code=403, headers=ANALYTICS_HEADERS)
    response = RedirectResponse(ANALYTICS_PREFERENCE_PATH, status_code=303, headers=ANALYTICS_HEADERS)
    if exclude:
        response.set_cookie(OPT_OUT_COOKIE, "1", max_age=OPT_OUT_MAX_AGE, secure=True, httponly=True)
        response.delete_cookie(CAMPAIGN_COOKIE, secure=True, httponly=True)
    else:
        response.delete_cookie(OPT_OUT_COOKIE, secure=True, httponly=True)
    return response
