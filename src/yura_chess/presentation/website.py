"""Public website shown to players, moderators and Yandex Webmaster."""

from __future__ import annotations

import json
from html import escape
from pathlib import Path
from typing import Any

from yura_chess.domain.puzzle import catalogue, daily_catalogue
from yura_chess.presentation.dashboard import DASHBOARD_CSS
from yura_chess.presentation.dashboard import STATISTICS_PATH as DASHBOARD_STATISTICS_PATH
from yura_chess.presentation.social_card import CARD_HEIGHT, CARD_WIDTH, SOCIAL_CARD_ALT, SOCIAL_CARD_PATH

# One node of the schema.org graph embedded in every page.
Schema = dict[str, Any]
STATISTICS_PATH = DASHBOARD_STATISTICS_PATH

WEBMASTER_VERIFICATION_PATH = "/yandex_67cb474818f8d2b2.html"
# IndexNow proves host control by serving the key from the site itself, which lets
# Yandex and Bing be told about a change instead of waiting for their next crawl.
# The key is a public identifier, not a credential.
INDEXNOW_KEY = "3e123263cd3a154a8aa32da5bc28cebd"
INDEXNOW_KEY_PATH = f"/{INDEXNOW_KEY}.txt"
ROBOTS_PATH = "/robots.txt"
SITEMAP_PATH = "/sitemap.xml"
PUBLIC_SITE_URL = "https://yurachess.ru/"
ALICE_SKILL_URL = "https://alice.yandex.ru/skill/1778b5e3-d1d2-487e-bcb2-cb335c1e0e5d/"
ALICE_LAUNCH_PATH = "/go/alice"
ANALYTICS_PREFERENCE_PATH = "/analytics/preference"
YANDEX_DIALOG_URL = "https://dialogs.yandex.ru/store/skills/9ec272d2-shahmaty-s-yuroj"
YANDEX_REVIEW_URL = f"{YANDEX_DIALOG_URL}#ratings"
LANDING_PATH = "/"
STORY_PATH = "/story"
HOW_TO_PLAY_PATH = "/how-to-play"
COMMANDS_PATH = "/commands"
REVIEWS_PATH = "/reviews"
REVIEW_SUBMIT_PATH = f"{REVIEWS_PATH}/submit"
REVIEW_SUBMITTED_PATH = f"{REVIEWS_PATH}/submitted"
REVIEW_MESSAGE_MAX_LENGTH = 1000
COACH_PATH = "/coach"
PUZZLES_PATH = "/puzzles"
ACCESSIBILITY_PATH = "/accessibility"
BLINDFOLD_PATH = "/blindfold"
FAVICON_PATH = "/favicon.svg"
FAVICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
  <rect width="64" height="64" rx="15" fill="#171a17"/>
  <circle cx="32" cy="32" r="24" fill="#9bd36a"/>
  <text x="32" y="45" text-anchor="middle" font-family="Georgia,serif" font-size="40" fill="#121412">♞</text>
</svg>"""
WEBMASTER_VERIFICATION_HTML = """<html>
    <head>
        <meta http-equiv="Content-Type" content="text/html; charset=UTF-8">
    </head>
    <body>Verification: 67cb474818f8d2b2</body>
</html>"""
ROBOTS_TEXT = f"""User-agent: *
Allow: /
Disallow: /alice/
Disallow: /webhooks/
Disallow: /health/
Clean-param: source&utm_source&period /
Sitemap: {PUBLIC_SITE_URL}sitemap.xml
"""

# Every indexable page, with the weight given to it relative to the landing page.
SITEMAP_ENTRIES: tuple[tuple[str, str], ...] = (
    (LANDING_PATH, "1.0"),
    (STORY_PATH, "0.7"),
    (STATISTICS_PATH, "0.7"),
    (HOW_TO_PLAY_PATH, "0.8"),
    (COMMANDS_PATH, "0.8"),
    (REVIEWS_PATH, "0.6"),
    (ACCESSIBILITY_PATH, "0.8"),
    (BLINDFOLD_PATH, "0.7"),
    (COACH_PATH, "0.7"),
    (PUZZLES_PATH, "0.7"),
)
# No <lastmod>: no stable, truthful per-page content-change date exists to report.
SITEMAP_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
    + "".join(
        f"""  <url>
    <loc>{PUBLIC_SITE_URL.rstrip("/")}{path}</loc>
    <changefreq>weekly</changefreq>
    <priority>{priority}</priority>
  </url>\n"""
        for path, priority in SITEMAP_ENTRIES
    )
    + "</urlset>\n"
)

SITE_CSS = (
    """
    :root {
      color-scheme: dark;
      --bg: #171613;
      --panel: #24221e;
      --text: #f6f0e3;
      --muted: #c9c0ae;
      --gold: #e8bd66;
      --line: #3c3830;
    }
    * { box-sizing: border-box; }
    html { background: var(--bg); }
    body {
      margin: 0;
      background:
        radial-gradient(circle at 20% 0%, #3a2f1f 0, transparent 36rem),
        var(--bg);
      color: var(--text);
      font: 17px/1.6 system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }
    main {
      display: flex;
      width: min(1080px, calc(100% - 32px));
      min-height: 100vh;
      margin: 0 auto;
      flex-direction: column;
    }
    .site-top { display: flex; justify-content: center; padding-top: 18px; }
    .site-nav {
      display: inline-flex;
      justify-content: center;
      flex-wrap: wrap;
      gap: 4px;
      margin: 0;
      padding: 5px;
      border: 1px solid var(--line);
      border-radius: 16px;
      background: #1d1c19e8;
      box-shadow: 0 12px 34px #00000026;
    }
    .site-nav a {
      padding: 7px 11px;
      border: 1px solid transparent;
      border-radius: 11px;
      color: var(--muted);
      font-size: 15px;
      font-weight: 700;
      text-decoration: none;
      transition: border-color 180ms ease, background 180ms ease, color 180ms ease;
    }
    .site-nav a:hover { border-color: #5a513f; background: #29261f; color: var(--text); }
    .site-nav a:focus-visible { outline: 2px solid var(--gold); outline-offset: 2px; }
    .site-nav a[aria-current="page"] {
      border-color: #e8bd6659;
      background: linear-gradient(135deg, #e8bd662e, #e8bd6614);
      color: var(--text);
    }
    /* Tied to viewport height so the hero never fills a short screen on its own:
       the next section has to peek above the fold, or nothing invites a scroll. */
    header { padding: clamp(28px, 5vh, 52px) 0 clamp(28px, 5vh, 52px); text-align: center; }
    .piece { color: var(--gold); font-size: clamp(72px, 12vw, 126px); line-height: 1; }
    h1 { margin: 18px 0 12px; font-size: clamp(38px, 7vw, 72px); line-height: 1.05; }
    h2 { margin: 0 0 18px; font-size: clamp(26px, 4vw, 38px); }
    h3 { margin: 26px 0 10px; font-size: clamp(20px, 2.6vw, 24px); color: var(--gold); }
    section > h2:not(:first-child) { margin-top: 26px; }
    .lead { max-width: 900px; margin: 0 auto; color: var(--muted); font-size: clamp(19px, 3vw, 24px); }
    .puzzle-hero {
      max-width: 900px;
      margin: 0 auto;
    }
    .puzzle-hero .lead {
      max-width: 680px;
      margin: 22px auto 0;
      font-size: clamp(18px, 2.4vw, 21px);
      line-height: 1.5;
    }
    .puzzle-catalog-note {
      margin: 24px 0 0;
      padding: 14px 18px;
      border-left: 2px solid var(--gold);
      color: var(--muted);
      font-size: 17px;
    }
    .puzzle-catalog-note strong {
      color: var(--text);
    }
    .puzzle-hero ~ .article > * { max-inline-size: 48rem; }
    .daily {
      --space: clamp(1rem, 3vw, 2rem);
      --rule: 1px solid var(--line);
      container-type: inline-size;
      padding: 0;
      overflow: clip;
      font-size: 1rem;
      line-height: 1.45;
      overflow-wrap: anywhere;
    }
    .daily-intro {
      position: relative;
      isolation: isolate;
      padding: var(--space);
      background: linear-gradient(105deg, #382d1c, #29241c 60%, #45351f);
      border-block-end: var(--rule);
    }
    .daily-intro::before {
      content: "";
      position: absolute;
      inset: 0;
      z-index: -1;
      background: repeating-conic-gradient(#f4cc7620 0 25%, transparent 0 50%) right top / 5rem 5rem;
      mask-image: linear-gradient(90deg, transparent 50%, black);
    }
    .daily-intro svg {
      position: absolute;
      inset-inline-end: 8%;
      inset-block-start: 50%;
      translate: 0 -50%;
      inline-size: min(20%, 8rem);
      z-index: -1;
    }
    .daily h2 { margin: 0; line-height: 1.2; }
    .daily-intro p { margin: .55rem 0 0; max-inline-size: min(65%, 35rem); }
    .daily-intro small { display: block; color: var(--gold); margin-block-start: .75rem; font-size: .9rem; }
    .daily-guide {
      display: grid;
      grid-template-columns: 1fr 1fr;
      padding: var(--space);
      gap: var(--space);
    }
    .daily h3 { margin: 0 0 1rem; color: var(--text); font-size: 1.35rem; }
    .daily-rules { border-inline-end: var(--rule); padding-inline-end: var(--space); }
    .daily-rules ul { list-style: none; padding: 0; margin-block-end: 1.25rem; }
    .daily-rules li { display: flex; gap: .75rem; }
    .daily-rules li + li { margin-block-start: .85rem; }
    .daily-rules li svg {
      flex: none;
      inline-size: 1.5rem;
      block-size: 1.5rem;
      stroke-width: 2.5;
      border-radius: 50%;
      background: #304236;
      color: #a8e5bb;
    }
    .daily-rules li:last-child svg { color: #ffb799; background: #50352b; }
    .daily details { border-block-start: var(--rule); }
    .daily summary {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding-block: .85rem;
      color: var(--gold);
      cursor: pointer;
      font-weight: 600;
    }
    .daily summary::-webkit-details-marker { display: none; }
    .daily summary::after { content: "+" / ""; font-size: 1.4rem; line-height: 1; }
    .daily details[open] summary::after { content: "−" / ""; }
    .daily summary:hover { color: var(--text); }
    .daily summary:focus-visible { outline: 2px solid var(--gold); outline-offset: 2px; }
    .daily details p { margin: 0 0 1rem; color: var(--muted); }
    .puzzle-commands { margin: 0; }
    .puzzle-commands > div { position: relative; padding-inline-start: 2.25rem; }
    .puzzle-commands > div + div { margin-block-start: .85rem; }
    .puzzle-commands svg { position: absolute; inset-inline-start: 0; inset-block-start: .1rem; color: var(--gold); }
    .puzzle-commands code { font-weight: 650; }
    .puzzle-commands dd { margin: .15rem 0 0; color: var(--muted); font-size: .95rem; }
    @container (max-width: 46rem) {
      .daily-guide { grid-template-columns: 1fr; }
      .daily-rules { border: 0; padding: 0; border-block-end: var(--rule); }
      .daily-intro svg { inset-inline-end: 4%; inset-block-start: 1rem; translate: none; }
      .daily-intro p { max-inline-size: 75%; }
    }
    .puzzle-hero .hero-actions {
      justify-content: center;
      margin-top: 26px;
    }
    .hero-actions {
      display: flex;
      justify-content: center;
      align-items: center;
      gap: 18px 24px;
      flex-wrap: wrap;
      margin-top: 30px;
    }
    .launch {
      display: grid;
      gap: 4px;
      width: min(100%, 440px);
      padding: 5px 0 5px 16px;
      border-left: 2px solid var(--gold);
      text-align: left;
    }
    .hero-actions .launch:only-child {
      width: fit-content;
      max-width: 100%;
    }
    .launch-action {
      display: inline-flex;
      min-width: min(100%, 210px);
      min-height: 50px;
      align-items: center;
      justify-content: center;
      padding: 13px 24px;
      border: 1px solid #f0ca7a;
      border-radius: 999px;
      background: var(--gold);
      box-shadow: 0 12px 30px #e8b85424;
      color: #171613;
      font-size: 17px;
      font-weight: 800;
      text-decoration: none;
      transition: transform 520ms var(--spring), box-shadow 220ms ease, background 180ms ease;
    }
    .launch-action:hover {
      background: #f3ca78;
      transform: translateY(-3px) scale(1.025);
      box-shadow: 0 16px 36px #e8b85433;
    }
    .launch-action:focus-visible { outline: 2px solid var(--text); outline-offset: 4px; }
    .launch-label {
      display: block;
      color: var(--muted);
      font-size: 12px;
      font-weight: 800;
      letter-spacing: .1em;
      text-transform: uppercase;
    }
    .launch-command { display: block; color: var(--gold); font-weight: 700; }
    section {
      margin: 0 0 24px;
      padding: 34px;
      border: 1px solid var(--line);
      border-radius: 24px;
      background: var(--panel);
    }
    .grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 16px; }
    .feature { padding: 22px; border-radius: 18px; background: #1d1c19; }
    .feature strong { display: block; margin-bottom: 7px; color: var(--gold); font-size: 19px; }
    .voice-demo {
      display: grid;
      grid-template-columns: minmax(0, 1fr) 42px minmax(0, 1fr);
      align-items: center;
      gap: 14px;
      margin: 0 0 22px;
      padding: 18px;
      border: 1px solid #55472f;
      border-radius: 18px;
      background: linear-gradient(135deg, #1b1915, #211d16);
    }
    .voice-turn { min-width: 0; }
    .voice-speaker {
      display: block;
      margin-bottom: 4px;
      color: var(--gold);
      font-size: 13px;
      font-weight: 800;
      letter-spacing: .08em;
      text-transform: uppercase;
    }
    .voice-phrase { color: var(--text); font-weight: 700; }
    .voice-signal { display: flex; justify-content: center; align-items: center; gap: 4px; color: var(--gold); }
    .voice-signal span { width: 3px; border-radius: 999px; background: currentColor; }
    .voice-signal span:nth-child(1), .voice-signal span:nth-child(5) { height: 8px; opacity: .45; }
    .voice-signal span:nth-child(2), .voice-signal span:nth-child(4) { height: 18px; opacity: .7; }
    .voice-signal span:nth-child(3) { height: 28px; }
    .faq { display: grid; grid-template-columns: repeat(2, 1fr); gap: 0 32px; margin: 0; }
    .faq div { padding: 18px 0; border-top: 1px solid var(--line); }
    .faq dt { color: var(--gold); font-weight: 700; }
    .faq dd { margin: 8px 0 0; color: var(--muted); }
    ul { margin: 0; padding-left: 22px; }
    li + li { margin-top: 8px; }
    .section-intro { margin: -6px 0 20px; color: var(--muted); }
    .command-list { columns: 2; column-gap: 48px; }
    .command-list li { break-inside: avoid; }
    code { color: var(--gold); font: inherit; font-weight: 400; }
    a { color: var(--gold); }
    a.piece {
      display: inline-block;
      text-decoration: none;
      transition: transform 520ms var(--spring);
    }
    a.piece:hover { transform: translateY(-5px) scale(1.05); }
    a.piece:focus-visible { outline: 2px solid var(--gold); outline-offset: 8px; border-radius: 12px; }
    .article p { color: var(--muted); }
    .article > * { max-width: 72ch; margin-inline: auto; }
    .article p:first-of-type { margin-top: 0; }
    .article li { color: var(--muted); }
    .article strong { color: var(--text); }
    .review-form { display: grid; gap: 18px; }
    .review-form label { display: block; margin-bottom: 6px; font-weight: 700; }
    .review-form textarea {
      display: block;
      width: 100%;
      min-height: 44px;
      padding: 9px 12px;
      border: 1px solid var(--muted);
      border-radius: 10px;
      background: var(--bg);
      color: var(--text);
      font: inherit;
      resize: vertical;
    }
    .review-form textarea:focus-visible { outline: 2px solid var(--gold); outline-offset: 2px; }
    .review-form small { display: block; margin-top: 6px; color: var(--muted); }
    .review-form button { justify-self: start; cursor: pointer; font-family: inherit; }
    .article .review-error { color: #ffb9a9; }
    .story-hero {
      display: grid;
      grid-template-columns: minmax(0, 1fr) minmax(320px, .82fr);
      gap: clamp(28px, 5vw, 64px);
      align-items: center;
      padding: 42px 0 56px;
      text-align: left;
    }
    .story-hero h1 { max-width: 10ch; }
    .story-lead { max-width: 31ch; color: var(--muted); font-size: clamp(20px, 2.4vw, 26px); line-height: 1.4; }
    .story-hero-image, .story-photo { margin: 0; }
    .story-hero-image { transform: rotate(2deg); }
    .story-hero-image img, .story-photo img {
      display: block;
      width: 100%;
      height: auto;
      border-radius: 3px;
      box-shadow: 0 24px 50px #0006;
    }
    .story-chapter { padding: clamp(24px, 4vw, 44px); }
    .story-chapter p { max-width: 65ch; color: var(--muted); }
    .story-chapter p:last-child { margin-bottom: 0; }
    .story-chapter--split {
      display: grid;
      grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
      gap: clamp(24px, 4vw, 48px);
      align-items: center;
    }
    .story-chapter--split .story-photo { align-self: center; }
    .story-chapter--split.story-chapter--reverse .story-photo { order: -1; }
    .story-photo-pair { display: grid; grid-template-columns: 1.25fr .8fr; gap: 22px; align-items: start; }
    .story-photo-pair .story-photo:last-child { margin-top: 64px; }
    .story-photo-pair .story-photo:last-child img { transform: rotate(2deg); }
    .story-photo-pair .story-photo:first-child img { transform: rotate(-1deg); }
    .story-source-note { font-size: 14px; }
    .story-source-note a { text-underline-offset: 3px; }
    .story-recording {
      border-color: #6c5738;
      background: linear-gradient(145deg, #302719, #24221e 68%);
    }
    .story-recording audio { display: block; width: 100%; max-width: 680px; margin: 24px 0 8px; }
    .story-recording-caption { font-size: 14px; }
    .story-transcript { margin-top: 28px; border-top: 1px solid var(--line); }
    .story-transcript summary {
      width: fit-content;
      padding: 17px 0;
      color: var(--gold);
      font-weight: 700;
      cursor: pointer;
    }
    .story-transcript summary:focus-visible { outline: 2px solid var(--gold); outline-offset: 3px; }
    .story-transcript-body { padding: 12px 0 4px; }
    .story-transcript-body p { margin: 0 0 15px; font-size: 15px; line-height: 1.65; }
    .story-transcript-body strong { color: var(--gold); }
    .story-transcript-time { margin-right: 9px; color: var(--gold); font-variant-numeric: tabular-nums; }
    @supports (interpolate-size: allow-keywords) and selector(details::details-content) {
      .story-transcript { interpolate-size: allow-keywords; }
      .story-transcript::details-content {
        block-size: 0;
        opacity: 0;
        overflow: clip;
        transition: block-size 420ms ease, opacity 280ms ease,
                    content-visibility 420ms allow-discrete;
      }
      .story-transcript[open]::details-content { block-size: auto; opacity: 1; }
    }
    @media (prefers-reduced-motion: reduce) {
      .story-transcript::details-content { transition: none; }
    }
    .steps { padding-left: 22px; }
    .steps li { margin-top: 14px; }
    .steps li strong { display: block; color: var(--gold); }
    .support {
      display: grid;
      grid-template-columns: minmax(0, 1fr) minmax(320px, 360px);
      gap: clamp(34px, 6vw, 72px);
      align-items: center;
      border-color: #69542f;
      background: linear-gradient(135deg, #2a251b, var(--panel) 64%);
      text-align: left;
    }
    .support-copy { max-width: 620px; }
    .support h2 { text-wrap: balance; }
    .support .support-intro {
      max-width: 620px;
      margin: 0;
      color: var(--muted);
      font-size: 16px;
      text-wrap: pretty;
    }
    .support-actions { display: flex; width: 100%; align-items: center; flex-direction: column; justify-self: end; }
    .support-action {
      display: inline-flex;
      width: min(100%, 360px);
      min-height: 52px;
      align-items: center;
      justify-content: center;
      padding: 14px 24px;
      border: 1px solid #f0ca7a;
      border-radius: 999px;
      background: var(--gold);
      box-shadow: 0 12px 30px #e8b85424;
      color: #171613;
      font-size: 16px;
      font-weight: 800;
      text-decoration: none;
      transition: transform 520ms var(--spring), box-shadow 220ms ease, background 180ms ease;
    }
    .support-action:hover {
      background: #f3ca78;
      transform: translateY(-3px) scale(1.025);
      box-shadow: 0 14px 34px #e8b8542e;
    }
    .support-action:focus-visible { outline: 2px solid var(--text); outline-offset: 4px; }
    .support-donation { margin-top: 16px; }
    .support-donation-link {
      display: inline-flex;
      min-height: 44px;
      align-items: center;
      padding: 7px 10px;
      color: var(--gold);
      font-size: 16px;
      font-weight: 700;
      text-decoration-color: #806d47;
      text-underline-offset: 4px;
    }
    .support-donation-link:hover { color: #f3ca78; text-decoration-color: currentColor; }
    .support-donation-link:focus-visible { outline: 2px solid var(--gold); outline-offset: 4px; }
    footer {
      display: grid;
      grid-template-columns: minmax(220px, .7fr) minmax(0, 1.3fr);
      gap: 34px;
      align-items: start;
      margin-top: auto;
      padding: 26px 4px 32px;
      border-top: 1px solid var(--line);
      color: var(--muted);
    }
    .footer-brand { display: flex; align-items: center; gap: 13px; color: var(--text); text-decoration: none; }
    .footer-piece {
      display: grid;
      width: 44px;
      height: 44px;
      place-items: center;
      flex: 0 0 auto;
      border: 1px solid #69542f;
      border-radius: 13px;
      background: #242018;
      color: var(--gold);
      font: 28px/1 Georgia, serif;
    }
    .footer-brand-copy strong { display: block; font-size: 17px; }
    .footer-brand-copy span { display: block; margin-top: 2px; color: var(--muted); font-size: 14px; }
    .footer-nav { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 20px; }
    main > section:last-of-type { margin-bottom: 52px; }
    .footer-nav a {
      color: var(--muted);
      text-decoration-color: #6d5d3d;
      text-underline-offset: 4px;
      transition: color 180ms ease, text-decoration-color 180ms ease;
    }
    .footer-nav a:hover { color: var(--gold); text-decoration-color: currentColor; }
    .footer-brand:focus-visible, .footer-nav a:focus-visible { outline: 2px solid var(--gold); outline-offset: 4px; }
    :root {
      --spring: linear(
        0, .009, .035 2.1%, .141 4.4%, .723 12.9%, .938 16.7%, 1.017 20.4%,
        1.051 24.7%, 1.019 30.1%, .995 36%, 1.002 43%, 1
      );
    }
    .feature, section {
      transition: transform 520ms var(--spring), border-color 220ms ease, box-shadow 220ms ease;
    }
    .has-motion .motion-item { opacity: 0; filter: blur(4px); transform: translateY(28px) scale(.985); }
    /* The visible state is set outright, never by the animation alone. `--spring`
       is a linear() easing: where that is unsupported the var() substitution makes
       the whole `animation` declaration invalid, and a page whose reveal lived only
       in that declaration would stay blank for good. */
    .has-motion .motion-item.is-visible { opacity: 1; filter: none; transform: none; }
    @supports (animation-timing-function: linear(0, 1)) {
      .has-motion .motion-item.is-visible {
        animation: page-reveal 760ms var(--spring) both;
        animation-delay: var(--motion-delay, 0ms);
      }
    }
    @keyframes page-reveal {
      from { opacity: 0; filter: blur(4px); transform: translateY(28px) scale(.985); }
      to { opacity: 1; filter: none; transform: none; }
    }
    @media (hover: hover) and (prefers-reduced-motion: no-preference) {
      .feature:hover {
        border-color: #e8b85466;
        transform: translateY(-4px);
        box-shadow: 0 18px 42px #0000002e;
      }
    }
    /* Colour-only hover for anyone who asked not to be moved. */
    @media (hover: hover) and (prefers-reduced-motion: reduce) {
      .feature:hover { border-color: #e8b85466; }
    }
    @media (prefers-reduced-motion: reduce) {
      *, *::before, *::after {
        scroll-behavior: auto !important;
        animation: none !important;
        transition: none !important;
      }
      .motion-item, .stats-card, .stats-bar, .stats-bar-value {
        opacity: 1 !important;
        filter: none !important;
        transform: none !important;
      }
      /* Killing the transition alone leaves the displacement — it just arrives
         instantly instead of gliding, which is the jump the setting asks to avoid. */
      a.piece:hover, .launch-action:hover, .support-action:hover, .stats-tab:hover { transform: none !important; }
    }
    @media (min-width: 761px) {
      .site-top { position: sticky; top: -12px; z-index: 20; }
      .site-nav { background: #1d1c19; }
      #review-form { scroll-margin-top: 72px; }
      .daily { scroll-margin-block-start: 7rem; }
    }
    @media (max-width: 900px) {
      .support { grid-template-columns: 1fr; gap: 24px; text-align: center; }
      .support-copy { max-width: 720px; margin: 0 auto; }
      .support .support-intro { max-width: 720px; margin: 0 auto; }
      .support-actions { max-width: 360px; justify-self: center; }
    }
    @media (max-width: 760px) {
      .story-hero, .story-chapter--split { grid-template-columns: 1fr; }
      .story-hero { gap: 28px; padding: 32px 8px 48px; }
      .story-hero h1 { max-width: none; }
      .story-hero-image { width: min(100%, 520px); margin-inline: auto; transform: rotate(1deg); }
      .story-chapter--split.story-chapter--reverse .story-photo { order: 0; }
      .story-photo-pair { gap: 12px; }
      .story-photo-pair .story-photo:last-child { margin-top: 34px; }
      .site-top { padding-top: 12px; }
      .site-nav { display: flex; width: 100%; }
      .site-nav a {
        display: flex;
        min-height: 40px;
        align-items: center;
        justify-content: center;
        padding: 7px 6px;
        font-size: 14px;
      }
      header { padding-top: 32px; }
      .hero-actions { gap: 18px; }
      .launch { width: min(100%, 320px); padding-left: 14px; }
      .launch-action { width: min(100%, 320px); }
      section { padding: 18px; }
      .grid { grid-template-columns: 1fr; }
      .faq { grid-template-columns: 1fr; }
      .voice-demo { grid-template-columns: 1fr; gap: 12px; text-align: left; }
      .voice-signal { justify-content: center; height: 28px; }
      .command-list { columns: 1; }
      footer { grid-template-columns: 1fr; gap: 24px; padding-inline: 2px; }
      .footer-nav { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px 18px; }
      main > section:last-of-type { margin-bottom: 42px; }
    }
    @media (max-width: 520px) {
      main { width: min(1080px, calc(100% - 20px)); }
      section { padding: 14px; margin-bottom: 18px; }
      .story-photo-pair { grid-template-columns: 1fr; gap: 16px; }
      .story-photo-pair .story-photo:last-child {
        width: 72%;
        justify-self: end;
        margin-top: 0;
      }
      .feature { padding: 16px; }
      .support { padding: 18px 14px; }
    }
"""
    + DASHBOARD_CSS
)

SITE_SCRIPT = """
    (() => {
      const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      const showLatest = (root = document) => {
        const chart = root.querySelector(".stats-chart");
        if (chart) chart.scrollLeft = chart.scrollWidth - chart.clientWidth;
      };
      requestAnimationFrame(() => showLatest());
      window.addEventListener("load", () => showLatest(), { once: true });

      const formatter = new Intl.NumberFormat("ru-RU");
      // Only the aria-hidden layer is animated; the figure a screen reader reads
      // is the server-rendered one and never passes through "0".
      const animateCounter = (element) => {
        const target = Number(element.dataset.count || 0);
        const started = performance.now();
        const duration = 900;
        const tick = (now) => {
          const progress = Math.min((now - started) / duration, 1);
          const eased = 1 - Math.pow(1 - progress, 3);
          element.textContent = formatter.format(Math.round(target * eased));
          if (progress < 1) requestAnimationFrame(tick);
        };
        element.textContent = "0";
        requestAnimationFrame(tick);
      };

      let reveal;
      const prepareStatistics = (section) => {
        if (!section) return;
        requestAnimationFrame(() => showLatest(section));
        // Switching the period replaces the section, and with it every hint listener.
        wireTooltips(section);
        if (!reveal) return;
        section.querySelectorAll(".stats-cards, .stats-chart").forEach((element) => reveal.observe(element));
      };
      const syncPeriodLinks = (url) => {
        const metric = url.searchParams.get("metric");
        if (!metric) return;
        document.querySelectorAll("a.stats-tab").forEach((tab) => {
          const target = new URL(tab.href);
          target.searchParams.set("metric", metric);
          tab.href = target.toString();
        });
      };
      // Clicking two periods quickly used to let the slower answer win and leave
      // the section disagreeing with the address bar. The period redraws the whole
      // section; the metric redraws the chart panel alone, so the totals beside it
      // are neither discarded nor counted up a second time.
      let statisticsRequest = 0;
      const loadStatistics = async (url, selector = "#statistics", updateHistory = true) => {
        const current = document.querySelector(selector);
        if (!current) return;
        const request = ++statisticsRequest;
        current.setAttribute("aria-busy", "true");
        try {
          const response = await fetch(url, { headers: { "X-Requested-With": "statistics" } });
          if (!response.ok) throw new Error(`Statistics request failed: ${response.status}`);
          const page = new DOMParser().parseFromString(await response.text(), "text/html");
          const replacement = page.querySelector(selector);
          if (!replacement) throw new Error("Statistics section is missing");
          if (request !== statisticsRequest) return;
          const scrollPosition = window.scrollY;
          const focused = document.activeElement?.classList?.contains("stats-tab")
            ? ".stats-tab.active"
            : document.activeElement?.classList?.contains("stats-metric") ? ".stats-metric" : null;
          // A view transition morphs the heading and the metric pill across the
          // swap; without one they would blink out and back at a new width.
          const swap = () => {
            current.replaceWith(replacement);
            if (focused) document.querySelector(focused)?.focus({ preventScroll: true });
          };
          if (reducedMotion || !document.startViewTransition) swap();
          else await document.startViewTransition(swap).updateCallbackDone;
          if (updateHistory) history.pushState({ statistics: true }, "", url);
          window.scrollTo({ top: scrollPosition });
          // The period links live outside the chart panel, so a metric-only swap
          // leaves them pointing at the metric the reader has just left behind.
          syncPeriodLinks(new URL(url, window.location.href));
          prepareStatistics(replacement);
        } catch (error) {
          if (request !== statisticsRequest) return;
          window.location.assign(url);
        } finally {
          if (request === statisticsRequest) {
            document.querySelector(selector)?.setAttribute("aria-busy", "false");
          }
        }
      };
      // The tooltip sits under the card so it never covers the number it explains,
      // and flips only when the side it is on has less room than the other.
      const placeTooltip = (hint) => {
        const card = hint.closest(".stats-card");
        const tip = hint.nextElementSibling;
        if (!card || !tip) return;
        card.classList.remove("tip-above");
        const box = card.getBoundingClientRect();
        const needed = tip.offsetHeight + 24;
        const below = window.innerHeight - box.bottom;
        if (below < needed && box.top > below) card.classList.add("tip-above");
      };
      const openTooltip = (hint) => {
        placeTooltip(hint);
        hint.setAttribute("aria-expanded", "true");
      };
      const closeTooltip = (hint) => hint.setAttribute("aria-expanded", "false");
      const openHints = () => document.querySelectorAll('.stats-hint[aria-expanded="true"]');
      const wireTooltips = (root) => {
        (root || document).querySelectorAll(".stats-hint").forEach((hint) => {
          hint.addEventListener("pointerenter", () => placeTooltip(hint));
          hint.addEventListener("focus", () => openTooltip(hint));
          hint.addEventListener("blur", () => closeTooltip(hint));
          // Touch has no hover, so the tap has to toggle. Pressing the button also
          // focuses it, and focus opens the panel — so the state is read on
          // pointerdown, before that happens, or every tap would close what it opened.
          let wasOpen = false;
          hint.addEventListener("pointerdown", () => {
            wasOpen = hint.getAttribute("aria-expanded") === "true";
          });
          hint.addEventListener("click", (event) => {
            event.preventDefault();
            wasOpen ? closeTooltip(hint) : openTooltip(hint);
            wasOpen = false;
          });
        });
      };
      wireTooltips(document);

      // Escape must close the panel without throwing focus away — losing your
      // place in the page is a worse outcome than the panel staying open.
      document.addEventListener("keydown", (event) => {
        if (event.key !== "Escape") return;
        openHints().forEach(closeTooltip);
      });
      // An open panel is positioned against a box that scrolling and resizing move.
      ["resize", "scroll"].forEach((event) =>
        window.addEventListener(event, () => openHints().forEach(placeTooltip), { passive: true })
      );

      document.addEventListener("click", (event) => {
        const tab = event.target.closest(".stats-tab");
        if (!tab || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        loadStatistics(tab.href);
      });
      document.addEventListener("change", (event) => {
        const select = event.target.closest(".stats-metric");
        if (!select || !select.form) return;
        const url = new URL(select.form.action, window.location.href);
        url.search = new URLSearchParams(new FormData(select.form)).toString();
        url.hash = "statistics";
        loadStatistics(url.toString(), "#statistics-chart");
      });
      window.addEventListener("popstate", () => loadStatistics(window.location.href, "#statistics", false));

      if (reducedMotion) return;
      document.documentElement.classList.add("has-motion");

      const groupArticleContent = () => {
        const sections = [...document.querySelectorAll("main > section")];
        if (sections.length !== 1) return [];
        const groups = [];
        let group;
        [...sections[0].children].forEach((element) => {
          if (element.matches("h2, h3")) {
            group = [];
            groups.push(group);
          }
          if (group) group.push(element);
        });
        return groups;
      };
      const revealGroups = new WeakMap();

      reveal = new IntersectionObserver((entries, observer) => {
        entries.forEach((entry) => {
          if (!entry.isIntersecting) return;
          const targets = revealGroups.get(entry.target) || [entry.target];
          targets.forEach((target) => target.classList.add("is-visible"));
          if (entry.target.classList.contains("stats-cards")) {
            entry.target.querySelectorAll(".stats-value-shown[data-count]").forEach(animateCounter);
          }
          observer.unobserve(entry.target);
        });
      // A ratio threshold is unreachable for a section taller than a few screens:
      // the strip visible at the fold is a small fraction of it, so it would stay
      // invisible until scrolled and the page would look like it ends at the hero.
      // Firing on first contact, held off the very bottom edge, works at any height.
      }, { threshold: 0, rootMargin: "0px 0px -10%" });

      const contentGroups = groupArticleContent();
      const motionGroups = contentGroups.length
        ? [[document.querySelector("main > header")], ...contentGroups]
        : [...document.querySelectorAll("main > header, main > section, .feature, .faq > div")].map(
            (element) => [element]
          );
      motionGroups.forEach((elements, index) => {
        const targets = elements.filter(Boolean);
        targets.forEach((element) => {
          element.classList.add("motion-item");
          element.style.setProperty("--motion-delay", `${(index % 4) * 45}ms`);
        });
        revealGroups.set(targets[0], targets);
        reveal.observe(targets[0]);
      });
      prepareStatistics(document.querySelector("#statistics"));
    })();
"""

NAV_ITEMS: tuple[tuple[str, str], ...] = (
    (LANDING_PATH, "Навык"),
    (HOW_TO_PLAY_PATH, "Как играть"),
    (COMMANDS_PATH, "Команды"),
    (COACH_PATH, "Тренер"),
    (PUZZLES_PATH, "Задачи"),
    (ACCESSIBILITY_PATH, "Без экрана"),
    (BLINDFOLD_PATH, "Вслепую"),
    (STATISTICS_PATH, "Статистика"),
    (STORY_PATH, "История Юры"),
    (REVIEWS_PATH, "Оставить отзыв"),
)


def _nav(current: str) -> str:
    """Internal links are how a crawler reaches the secondary pages, and how a reader leaves one."""
    links = "\n        ".join(
        f'<a href="{path}"{' aria-current="page"' if path == current else ""}>{label}</a>' for path, label in NAV_ITEMS
    )
    return f"""<nav class="site-nav" aria-label="Разделы сайта">
        {links}
      </nav>"""


# Longer anchor text than the top nav: the same pages, described the way people
# search for them.
FOOTER_HTML = f"""<footer>
    <a class="footer-brand" href="{LANDING_PATH}">
      <span class="footer-piece" aria-hidden="true">♞</span>
      <span class="footer-brand-copy">
        <strong>Шахматы с Юрой</strong>
        <span>Голосовая игра с Алисой</span>
      </span>
    </a>
    <nav class="footer-nav" aria-label="Дополнительные страницы">
      <a href="{REVIEWS_PATH}">Оставить отзыв</a>
      <a href="{HOW_TO_PLAY_PATH}">Как играть в шахматы голосом</a>
      <a href="{STORY_PATH}">История Юры</a>
      <a href="{COMMANDS_PATH}">Голосовые команды</a>
      <a href="{COACH_PATH}">Шахматный тренер голосом</a>
      <a href="{PUZZLES_PATH}">Шахматные задачи</a>
      <a href="{ACCESSIBILITY_PATH}">Шахматы для незрячих</a>
      <a href="{BLINDFOLD_PATH}">Игра вслепую</a>
      <a href="{STATISTICS_PATH}">Вся статистика</a>
    </nav>
  </footer>"""


WEBSITE_SCHEMA: Schema = {
    "@type": "WebSite",
    "@id": f"{PUBLIC_SITE_URL}#website",
    "url": PUBLIC_SITE_URL,
    "name": "Шахматы с Юрой",
    "description": "Голосовые шахматы с Алисой против Stockfish",
    "inLanguage": "ru-RU",
}


def _absolute(path: str) -> str:
    return f"{PUBLIC_SITE_URL.rstrip('/')}{path}"


def _breadcrumb_schema(title: str, path: str) -> Schema:
    """Search results get the trail; the page itself does not.

    A visible trail above the hero orphaned a line of small text over the glyph
    and broke the composition. The nav below the hero already says where you are
    (`aria-current`) and how to leave (the glyph and «Навык»), so the trail only
    ever earned its place in the SERP.
    """
    return {
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Шахматы с Юрой", "item": PUBLIC_SITE_URL},
            {"@type": "ListItem", "position": 2, "name": title, "item": _absolute(path)},
        ],
    }


def _page_schema(name: str, path: str) -> Schema:
    return {
        "@type": "WebPage",
        "@id": _absolute(path),
        "url": _absolute(path),
        "name": name,
        "inLanguage": "ru-RU",
        "isPartOf": {"@id": f"{PUBLIC_SITE_URL}#website"},
        "about": {"@id": f"{PUBLIC_SITE_URL}#skill"},
    }


def _document(*, title: str, description: str, path: str, structured_data: list[Schema], body: str) -> str:
    canonical = _absolute(path) if path != LANDING_PATH else PUBLIC_SITE_URL
    # Serialised rather than hand-written: a stray newline inside a JSON string
    # silently invalidates the whole graph for a crawler.
    graph = json.dumps(
        {"@context": "https://schema.org", "@graph": [WEBSITE_SCHEMA, *structured_data]},
        ensure_ascii=False,
        indent=2,
    )
    return f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="description" content="{description}">
  <meta name="robots" content="index,follow,max-image-preview:large,max-snippet:-1,max-video-preview:-1">
  <meta name="theme-color" content="#171613">
  <link rel="canonical" href="{canonical}">
  <link rel="alternate" hreflang="ru-RU" href="{canonical}">
  <link rel="alternate" hreflang="x-default" href="{canonical}">
  <link rel="icon" href="{FAVICON_PATH}" type="image/svg+xml">
  <title>{title}</title>
  <meta property="og:type" content="website">
  <meta property="og:locale" content="ru_RU">
  <meta property="og:site_name" content="Шахматы с Юрой">
  <meta property="og:title" content="{title}">
  <meta property="og:description" content="{description}">
  <meta property="og:url" content="{canonical}">
  <meta property="og:image" content="{_absolute(SOCIAL_CARD_PATH)}">
  <meta property="og:image:width" content="{CARD_WIDTH}">
  <meta property="og:image:height" content="{CARD_HEIGHT}">
  <meta property="og:image:alt" content="{SOCIAL_CARD_ALT}">
  <meta name="twitter:card" content="summary_large_image">
  <meta name="twitter:title" content="{title}">
  <meta name="twitter:description" content="{description}">
  <meta name="twitter:image" content="{_absolute(SOCIAL_CARD_PATH)}">
  <meta name="twitter:image:alt" content="{SOCIAL_CARD_ALT}">
  <script type="application/ld+json">
{graph}
  </script>
  <style>{SITE_CSS}
  </style>
</head>
<body>
  <main>
    <div class="site-top">
      {_nav(path)}
    </div>
{body}
  {FOOTER_HTML}
  </main>
  <script>{SITE_SCRIPT}
  </script>
</body>
</html>"""


SKILL_SCHEMA: Schema = {
    "@type": "SoftwareApplication",
    "@id": f"{PUBLIC_SITE_URL}#skill",
    "url": PUBLIC_SITE_URL,
    "name": "Шахматы с Юрой",
    "alternateName": "Шахматы с Алисой",
    "description": "Голосовой навык Алисы: партии против Stockfish, тренер, разбор игр и шахматные задачи без экрана.",
    "applicationCategory": "GameApplication",
    "operatingSystem": "Яндекс Алиса",
    "installUrl": ALICE_SKILL_URL,
    "sameAs": [YANDEX_DIALOG_URL],
    "inLanguage": "ru-RU",
    "isAccessibleForFree": True,
    "accessibilityFeature": ["fullAudioDescription", "structuralNavigation", "synchronizedAudioText"],
    "accessibilityHazard": "none",
    "accessMode": ["auditory"],
    "accessModeSufficient": ["auditory"],
    "featureList": [
        "Голосовые шахматные партии против Stockfish",
        "Режим тренера с оценкой, вариантами и подсказками",
        "Разбор завершённых партий и PGN",
        "Голосовые шахматные задачи и серии решений",
        "Полная игра без экрана для незрячих и слабовидящих",
    ],
    "offers": {"@type": "Offer", "price": "0", "priceCurrency": "RUB"},
}

# One source for the visible FAQ and its schema: a rich result is dropped when
# the marked-up answer is not the answer on the page.
LANDING_FAQ: tuple[tuple[str, str], ...] = (
    (
        "Как играть в шахматы с Алисой?",
        "Скажите «Алиса, запусти навык Шахматы с Юрой», затем «новая игра белыми уровень пять» "
        "и называйте ходы голосом: «пешка е два е четыре».",
    ),
    (
        "Умеет ли Алиса играть в шахматы?",
        "Сама Алиса партию не ведёт, но навык «Шахматы с Юрой» добавляет ей полноценные шахматы "
        "против движка Stockfish с уровнями сложности от 0 до 20.",
    ),
    (
        "Нужен ли экран, чтобы играть?",
        "Нет. Все обязательные действия доступны голосом: навык читает позицию, историю ходов "
        "и результат. Экранная доска — только дополнение.",
    ),
    (
        "Сколько стоит навык?",
        "Навык бесплатный: нет покупок, рекламы и платных функций. Поддержка проекта добровольная "
        "и не даёт преимуществ в игре.",
    ),
    (
        "Есть ли режим тренера и разбор партии?",
        "Да. Тренер оценивает позицию, предлагает варианты и подсказывает — сначала намёком, "
        "затем конкретным ходом. После партии навык находит перелом, главную ошибку и показывает запись в PGN.",
    ),
    (
        "Как узнать все команды?",
        "Скажите «что ты умеешь?» для короткого меню или «все команды» для полного списка. "
        "Полный список есть и на странице «Все команды».",
    ),
)

LANDING_FAQ_SCHEMA: Schema = {
    "@type": "FAQPage",
    "mainEntity": [
        {"@type": "Question", "name": question, "acceptedAnswer": {"@type": "Answer", "text": answer}}
        for question, answer in LANDING_FAQ
    ],
}

_LANDING_FAQ_COMMANDS = (
    "Алиса, запусти навык Шахматы с Юрой",
    "новая игра белыми уровень пять",
    "пешка е два е четыре",
    "что ты умеешь?",
    "все команды",
)


def _highlight_landing_faq_commands(answer: str) -> str:
    for command in _LANDING_FAQ_COMMANDS:
        phrase = f"«{command}»"
        answer = answer.replace(phrase, f"<code>{phrase}</code>")
    return answer


def _launch_cta(page: str, label: str = "Ещё не играли? Скажите Алисе") -> str:
    return f"""      <div class="hero-actions">
        <div class="launch">
          <span class="launch-label">{label}</span>
          <span class="launch-command">«Запусти навык Шахматы с Юрой»</span>
        </div>
        <a class="launch-action" href="{ALICE_LAUNCH_PATH}?page={page}" target="_blank" rel="noopener noreferrer">
          Запустить в браузере
        </a>
      </div>
"""


LANDING_FAQ_HTML = "\n".join(
    f"""        <div>
          <dt>{question}</dt>
          <dd>{_highlight_landing_faq_commands(answer)}</dd>
        </div>"""
    for question, answer in LANDING_FAQ
)

LANDING_BODY = f"""    <header>
      <div class="piece" aria-hidden="true">♞</div>
      <h1>Шахматы с Юрой</h1>
      <p class="lead">
        Играйте в шахматы голосом с Алисой против сильного движка Stockfish. Называйте ходы обычными
        словами, получайте понятные объяснения и продолжайте сохранённую партию позже. Экран не нужен.
      </p>
{_launch_cta(LANDING_PATH, "Скажите Алисе")}
    </header>

    <section>
      <h2>Настоящие шахматы в Алисе</h2>
      <div class="voice-demo" aria-label="Пример голосовой партии">
        <div class="voice-turn">
          <span class="voice-speaker">Вы</span>
          <span class="voice-phrase">«Новая игра белыми, уровень пять»</span>
        </div>
        <div class="voice-signal" aria-hidden="true">
          <span></span><span></span><span></span><span></span><span></span>
        </div>
        <div class="voice-turn">
          <span class="voice-speaker">Алиса</span>
          <span class="voice-phrase">«Вы играете белыми, я — чёрными. Ваш ход»</span>
        </div>
      </div>
      <div class="grid">
        <div class="feature">
          <strong>Говорите естественно</strong>
          <code>«Пешка е два е четыре»</code>, <code>«конь эф три»</code>,
          <code>«короткая рокировка»</code> — навык понимает разные формы шахматной речи.
        </div>
        <div class="feature">
          <strong>Играйте на своём уровне</strong>
          Выбирайте цвет и силу Stockfish от спокойной партии до серьёзной тренировки. Хотите учиться,
          а не только играть — включите <a href="{COACH_PATH}">тренера с оценкой позиции и подсказками</a>.
        </div>
        <div class="feature">
          <strong>Продолжайте позже</strong>
          Незаконченная партия сохраняется. При следующем запуске Алиса напомнит последние два хода.
        </div>
        <div class="feature">
          <strong>Получайте объяснения</strong>
          Если ход невозможен, Алиса объяснит причину и не изменит позицию.
        </div>
        <div class="feature">
          <strong>Спрашивайте о доске</strong>
          Узнавайте, что находится на клетке, где стоят фигуры, чей ход и что произошло несколько ходов назад.
          Хотите попробовать играть, не слушая всю позицию, — начните с
          <a href="{BLINDFOLD_PATH}">упражнения для игры вслепую</a>.
        </div>
        <div class="feature">
          <strong>Играйте без экрана</strong>
          Навык создавался для незрячих и слабовидящих игроков: вся партия доступна на слух.
          <a href="{ACCESSIBILITY_PATH}">Подробнее о доступности</a>.
        </div>
      </div>
    </section>

    <section id="story" class="article" aria-labelledby="story-title">
      <h2 id="story-title">Почему «Шахматы с Юрой»</h2>
      <p>
        Юра — мой дедушка, Юрий Акакьевич Ичкитидзе. Он играл в шахматы с 1956 года, участвовал в турнирах
        и много лет учил школьников. Я назвал навык в его честь.
      </p>
      <p><a href="{STORY_PATH}">История Юры и фотографии из семейного архива →</a></p>
    </section>

    <section>
      <h2>Что можно сказать</h2>
      <p class="section-intro">
        Это только примеры. Скажите <code>«что ты умеешь?»</code> или <code>«все команды»</code>,
        чтобы услышать полный список,
        либо откройте <a href="{COMMANDS_PATH}">полный список голосовых команд</a>.
      </p>
      <ul class="command-list">
        <li><code>«Пешка е два е четыре»</code></li>
        <li><code>«Какая позиция?»</code></li>
        <li><code>«Что на эф три?»</code></li>
        <li><code>«Где белые слоны?»</code></li>
        <li><code>«Могу ли я сделать рокировку?»</code></li>
        <li><code>«Какой дебют?»</code></li>
        <li><code>«Включи режим тренера»</code></li>
        <li><code>«Оцени позицию»</code></li>
        <li><code>«Что будет, если я сыграю коня эф три?»</code></li>
        <li><code>«Подскажи»</code></li>
        <li><code>«Разбери партию»</code></li>
        <li><code>«Покажи PGN»</code></li>
        <li><code>«Сыграть эту позицию заново»</code></li>
        <li><code>«Решить задачу»</code></li>
        <li><code>«Задача дня»</code></li>
        <li><code>«Задача на мат в два хода»</code></li>
        <li><code>«Моя серия»</code></li>
        <li><code>«Моя статистика»</code></li>
        <li><code>«Повтори медленно»</code></li>
      </ul>
    </section>

    <section>
      <h2>Как играть в голосовые шахматы с Алисой</h2>
      <p class="section-intro">
        Короткие ответы на частые вопросы. Пошаговая инструкция —
        на странице <a href="{HOW_TO_PLAY_PATH}">«Как играть»</a>.
      </p>
      <dl class="faq">
{LANDING_FAQ_HTML}
      </dl>
    </section>

    <section id="support" class="support">
      <div class="support-copy">
        <h2>Как вам «Шахматы с&nbsp;Юрой»?</h2>
        <p class="support-intro">
          Поделитесь впечатлениями в Яндекс Диалогах. Ваш отзыв поможет другим игрокам найти навык.
        </p>
      </div>
      <div class="support-actions">
        <a
          class="support-action"
          href="{REVIEWS_PATH}/dialogs?source=landing"
          target="_blank"
          rel="noopener noreferrer"
        >Оставить отзыв в Яндексе</a>
        <div class="support-donation">
          <a
            class="support-donation-link"
            href="https://pay.cloudtips.ru/p/f604e20f"
            target="_blank"
            rel="noopener noreferrer nofollow"
          >Поддержать работу навыка</a>
        </div>
      </div>
    </section>

    {{{{ statistics_summary }}}}

    <section>
      <h2>Конфиденциальность</h2>
      <p>
        Навык хранит состояние партий и технические данные, необходимые для продолжения игры и защиты от повторных
        запросов. Мы не храним исходный идентификатор Алисы и не можем восстановить его из сохранённых данных.
        Обезличенные счётчики использования сохраняются без срока для статистики, а текст распознанных команд —
        до 30 дней для улучшения качества распознавания.
      </p>
      <p>Навык не использует покупки, рекламу или привязку сторонних аккаунтов. Исходный код проекта доступен на <a href="https://github.com/0xblaryx/yura-chess">GitHub</a>.</p>
      <p><a href="{ANALYTICS_PREFERENCE_PATH}">Настроить статистику посещений сайта</a></p>
    </section>
"""

LANDING_PAGE_HTML = _document(
    title="Шахматы с Юрой — играть в шахматы голосом с Алисой",
    description=(
        "Играйте в шахматы с Алисой бесплатно и без экрана. Скажите: «Алиса, запусти навык "
        "Шахматы с Юрой» — уровни сложности от 0 до 20, тренер и задачи."
    ),
    path=LANDING_PATH,
    structured_data=[SKILL_SCHEMA, LANDING_FAQ_SCHEMA],
    body=LANDING_BODY,
)

STORY_TRANSCRIPT_HTML = (Path(__file__).parent / "assets" / "yura-ransis-2017-transcript.html").read_text(
    encoding="utf-8"
)

STORY_BODY = f"""    <header class="story-hero">
      <div class="story-hero-copy">
        <h1>Мой дедушка Юра</h1>
        <p class="story-lead">Юрий Акакьевич Ичкитидзе — мой дедушка. Он играл в шахматы,
          выступал на турнирах и учил других. Здесь можно увидеть его за доской
          и услышать его голос.</p>
      </div>
      <figure class="story-hero-image">
        <img src="/story/media/yura-at-board.webp" width="1321" height="848"
             alt="Юрий Акакьевич сосредоточенно смотрит на шахматную доску"
             fetchpriority="high">
      </figure>
    </header>

    <section class="story-chapter story-chapter--split">
      <div>
        <h2>Шахматы с 1956 года</h2>
        <p>В шестидесятые Юра проходил московские четвертьфиналы и полуфиналы.
          Позднее, уже в радиостудии, дедушка вспоминал,
          как трижды становился чемпионом Москвы. Он стал кандидатом в мастера спорта
          и продолжал выступать на соревнованиях Всероссийского общества слепых.</p>
      </div>
      <figure class="story-photo">
        <img src="/story/media/yura-young-portrait.webp" width="570" height="898"
             alt="Юрий Акакьевич в молодости, чёрно-белый портрет" loading="lazy">
      </figure>
    </section>

    <section class="story-chapter">
      <h2>Ставрополь, октябрь 1981 года</h2>
      <div class="story-photo-pair">
        <figure class="story-photo">
          <img src="/story/media/yura-stavropol-1981-game.webp" width="1384" height="932"
               alt="Юрий Акакьевич играет с соперником на шахматном турнире в Ставрополе" loading="lazy">
        </figure>
        <figure class="story-photo">
          <img src="/story/media/yura-stavropol-1981-portrait.webp" width="767" height="1086"
               alt="Юрий Акакьевич склонился над шахматной доской в разгар партии" loading="lazy">
        </figure>
      </div>
    </section>

    <section class="story-chapter story-chapter--split story-chapter--reverse">
      <div>
        <h2>Петербург, 1993</h2>
        <p>20 декабря Юра играл на первом открытом чемпионате среди инвалидов
          в Санкт-Петербурге.</p>
      </div>
      <figure class="story-photo">
        <img src="/story/media/yura-petersburg-1993.webp" width="1400" height="960"
             alt="Юрий Акакьевич обдумывает ход на шахматном турнире в Санкт-Петербурге" loading="lazy">
      </figure>
    </section>

    <section class="story-chapter story-chapter--split">
      <div>
        <h2>За доской снова и снова</h2>
        <p>Дедушка продолжал выступать спустя шестьдесят лет после первых партий:
          играл в чемпионатах России среди незрячих шахматистов в 2016 и 2017 годах,
          а в 2018-м — в Moscow Open.</p>
      </div>
      <figure class="story-photo">
        <img src="/story/media/yura-tournament-table.webp" width="1367" height="871"
             alt="Юрий Акакьевич за шахматной доской; на столе видна табличка с его фамилией" loading="lazy">
      </figure>
    </section>

    <section class="story-chapter">
      <h2>Он учил играть других</h2>
      <p>В московской школе-интернате № 1 дедушка вёл шахматный кружок. За семь лет
        он подготовил семерых перворазрядников. Среди его учеников — Алексей Комиссаров
        и Даниил Гаранин. В 2017 году Даниил ещё учился в десятом классе, но уже стал
        кандидатом в мастера спорта и выступал на международных соревнованиях.</p>
      <p>Дедушка объяснял, что шахматы учат незрячего ребёнка держать позицию в памяти
        и ориентироваться в пространстве. Он связывал занятия за доской с повседневной
        самостоятельностью: умением ориентироваться в классе, школе, во дворе.</p>
    </section>

    <section class="story-chapter story-recording">
      <h2>Послушать дедушку</h2>
      <p>21 мая 2017 года дедушка был гостем Радио РАНСиС. С ведущим Алексеем Клыковым
        он говорил об учениках, соревнованиях и о том, как устроен шахматный спорт
        для незрячих. Здесь — полная запись разговора.</p>
      <audio controls preload="none" aria-label="Беседа с Юрием Акакьевичем Ичкитидзе на Радио РАНСиС">
        <source src="/story/media/yura-ransis-2017.mp3" type="audio/mpeg">
        Ваш браузер не поддерживает аудиоплеер.
      </audio>
      <p class="story-recording-caption">Радио РАНСиС, 21 мая 2017 года · 35 минут ·
        <a href="https://www.radiopage.ransis.org/index.php?name=Files&amp;op=view_file&amp;lid=1602">
          страница записи</a></p>
      <details class="story-transcript">
        <summary>Полная расшифровка беседы</summary>
        <div class="story-transcript-body">
          {STORY_TRANSCRIPT_HTML}
        </div>
      </details>
    </section>

    <section class="story-chapter">
      <h2>Как появилась игра</h2>
      <p>Дедушке было трудно пользоваться шахматными программами на компьютере, хотя позицию
        он привык держать в памяти. Мне хотелось, чтобы дома он мог просто назвать ход вслух
        и услышать ответ. Эта идея появилась у меня ещё в 2020 году, а сделать её самому
        получилось в 2026-м.</p>
      <p>Дедушка попробовал навык, начал несколько партий и подсказал, что можно улучшить.
        К тому времени он уже решил закончить активную шахматную жизнь. Навык я назвал
        «Шахматы с Юрой» — в его честь.</p>
      <p class="story-source-note">О шахматной карьере Юры:
        <a href="https://ratings.ruchess.ru/people/15710/tournaments">турнирная карточка ФШР</a> и
        <a href="https://www.fss.org.ru/userfiles/ufiles/spisok_sbornoy_2015_leto.pdf">
          список Федерации спорта слепых</a>.
        Все фотографии — из семейного архива.</p>
    </section>
"""

STORY_PAGE_HTML = _document(
    title="Мой дедушка Юра — история Юрия Акакьевича Ичкитидзе",
    description="История Юрия Акакьевича Ичкитидзе: шахматные турниры, ученики и фотографии из семейного архива.",
    path=STORY_PATH,
    structured_data=[
        _page_schema("Мой дедушка Юра", STORY_PATH),
        _breadcrumb_schema("История Юры", STORY_PATH),
    ],
    body=STORY_BODY,
)

STATISTICS_PAGE_HTML = _document(
    title="Статистика навыка «Шахматы с Юрой»",
    description=(
        "Публичная обезличенная статистика навыка «Шахматы с Юрой»: игроки, партии, ходы, сессии и шахматные задачи."
    ),
    path=STATISTICS_PATH,
    structured_data=[
        _page_schema("Статистика навыка «Шахматы с Юрой»", STATISTICS_PATH),
        _breadcrumb_schema("Статистика", STATISTICS_PATH),
    ],
    body="""    <header>
      <a class="piece home" href="/" aria-label="На главную «Шахматы с Юрой»">♞</a>
      <h1>Статистика навыка</h1>
"""
    + _launch_cta(STATISTICS_PATH)
    + """    </header>

    {{ dashboard }}
""",
)

_HOW_TO_PLAY_TITLE = "Как играть в шахматы с Алисой голосом"
_HOW_TO_PLAY_CRUMB_SCHEMA = _breadcrumb_schema(_HOW_TO_PLAY_TITLE, HOW_TO_PLAY_PATH)

HOW_TO_PLAY_PAGE_HTML = _document(
    title="Как играть в шахматы с Алисой голосом — пошаговая инструкция",
    description=(
        "Пошагово: как запустить навык «Шахматы с Юрой», начать партию, называть ходы голосом, "
        "выбрать уровень Stockfish, вернуться к незаконченной игре и включить тренера."
    ),
    path=HOW_TO_PLAY_PATH,
    structured_data=[
        {
            "@type": "HowTo",
            "name": _HOW_TO_PLAY_TITLE,
            "inLanguage": "ru-RU",
            "totalTime": "PT2M",
            "step": [
                {
                    "@type": "HowToStep",
                    "name": "Запустить навык",
                    "text": "Скажите: «Алиса, запусти навык Шахматы с Юрой».",
                },
                {
                    "@type": "HowToStep",
                    "name": "Начать партию",
                    "text": "Скажите: «новая игра белыми уровень пять». Уровень — от нуля до двадцати.",
                },
                {
                    "@type": "HowToStep",
                    "name": "Назвать ход",
                    "text": "Скажите ход обычными словами: «пешка е два е четыре» или просто «е два е четыре».",
                },
                {
                    "@type": "HowToStep",
                    "name": "Уточнить позицию",
                    "text": "Спросите «какая позиция», «что на эф три» или «какой был последний ход».",
                },
                {
                    "@type": "HowToStep",
                    "name": "Продолжить позже",
                    "text": "Партия сохраняется: при следующем запуске скажите «продолжить последнюю партию».",
                },
            ],
        },
        _HOW_TO_PLAY_CRUMB_SCHEMA,
    ],
    body=f"""    <header>
      <a class="piece home" href="{LANDING_PATH}" aria-label="На главную «Шахматы с Юрой»">♟</a>
      <h1>{_HOW_TO_PLAY_TITLE}</h1>
      <p class="lead">
        Пять шагов от запуска навыка до первой партии против Stockfish. Ничего запоминать не нужно:
        навык понимает обычную шахматную речь и сам подсказывает, что сказать дальше.
      </p>
{_launch_cta(HOW_TO_PLAY_PATH)}
    </header>

    <section class="article">
      <h2>Пошаговая инструкция</h2>
      <ol class="steps">
        <li>
          <strong>Запустите навык</strong>
          Скажите <code>«Алиса, запусти навык Шахматы с Юрой»</code>. Навык бесплатный,
          устанавливать ничего не нужно.
        </li>
        <li>
          <strong>Начните партию</strong>
          Скажите <code>«новая игра белыми уровень пять»</code> или <code>«новая игра чёрными»</code>.
          Уровень Stockfish — от нуля до двадцати: ноль подходит начинающим, двадцать — максимальный уровень.
        </li>
        <li>
          <strong>Называйте ходы обычными словами</strong>
          Подойдут <code>«пешка е два е четыре»</code>, <code>«конь эф три»</code>
          или просто <code>«е два е четыре»</code>. Когда позиция позволяет, можно сказать
          <code>«слон берёт на аш семь»</code> или <code>«короткая рокировка»</code>.
          Если фраза допускает несколько ходов, навык переспросит
          и не станет ходить наугад.
        </li>
        <li>
          <strong>Спрашивайте о доске</strong>
          <code>«Какая позиция»</code> читает доску по горизонталям, <code>«что на эф три»</code> называет
          фигуру на клетке. Можно спросить <code>«где белые слоны»</code>, <code>«чей ход»</code>,
          <code>«есть ли шах»</code> или <code>«какой был последний ход»</code> — всё доступно на слух.
        </li>
        <li>
          <strong>Возвращайтесь к партии</strong>
          Незаконченная игра сохраняется. При следующем запуске скажите
          <code>«продолжить последнюю партию»</code>:
          Алиса напомнит последние ходы и продолжит с той же позиции.
        </li>
      </ol>

      <h3>Короткий пример: запуск, первый ход, возврат к партии</h3>
      <p>
        Вот несколько коротких фраз, которые пригодятся во время партии.
      </p>
      <ul>
        <li>
          <code>«Давай поиграем в шахматы»</code>
          Если не называть цвет и уровень отдельно, навык всё равно начинает партию сразу:
          белыми и на уровне сложности по умолчанию.
        </li>
        <li>
          <code>«Конь эф три»</code>
          Ход можно назвать коротко: слова «с» и «на» произносить не обязательно.
        </li>
        <li>
          <code>«Алиса, твой ход»</code>
          Если кажется, что колонка задумалась или пропустила ответ, эта фраза не начинает партию
          заново — она просит Алису ответить или напомнить, чей сейчас ход.
        </li>
      </ul>
      <p>
        Хотите играть с подсказками? Посмотрите, <a href="{COACH_PATH}">как работает режим тренера</a>.
        Для тренировки без доски попробуйте <a href="{BLINDFOLD_PATH}">упражнение на десять ходов</a>.
      </p>

      <h3>Если ход не приняли</h3>
      <p>
        Навык никогда не меняет позицию молча. Если ход невозможен, он назовёт конкретную причину:
        поле занято, путь перекрыт, фигура так не ходит, рокировка недоступна или король останется под шахом.
        Если Алиса неточно распознала фразу, скажите <code>«что ты услышала»</code> или
        <code>«повтори координаты по буквам»</code>.
      </p>

      <h3>Как выбрать уровень Stockfish</h3>
      <p>
        Уровень Stockfish можно выбрать от 0 до 20. Начните с уровня 5, а затем подберите удобную сложность.
        Спросите <code>«какой уровень»</code>, чтобы узнать текущий, и скажите
        <code>«сыграем сложнее»</code>, чтобы поднять сложность в следующей партии.
      </p>

      <h3>Тренер, разбор и задачи</h3>
      <p>
        Скажите <code>«включи режим тренера»</code>, чтобы получать оценку позиции, несколько подходящих ходов
        и подсказки от общего намёка к конкретному ходу. После партии команда
        <code>«разбери партию»</code> найдёт перелом и главную ошибку, а <code>«решить задачу»</code> откроет
        голосовые шахматные задачи: мат в один и два хода, вилка, связка, сквозной удар.
        Полный перечень — на странице <a href="{COMMANDS_PATH}">«Все команды»</a>.
      </p>

      <h3>Где можно играть</h3>
      <p>
        В карточке навыка Яндекс указывает Станции и другие умные колонки, телефоны, Навигатор, Карты,
        Яндекс Авто и компьютеры с Windows. <a href="{YANDEX_DIALOG_URL}#surfaces">Актуальный список устройств</a>
        хранится там же. Экран для игры не нужен: доска на нём только дополняет голосовые ответы.
      </p>
    </section>
""",
)

_DAILY_STREAK_DESCRIPTION = "Например, «Ваша серия — 7 дней. Впереди вас 3 игрока»."
_PERSONAL_STATS_DESCRIPTION = "Итоги партий (победы, поражения, ничьи), ваши ходы, решённые задачи и серия."

_DAILY_HELP_NOTICE = """      <p>
        Ошибки и повтор позиции не влияют на серию.
        Перед первой подсказкой или показом решения Алиса переспросит.
        <strong>«Нет» — решаете дальше сами.</strong>
        <strong>«Да» — серия прервётся.</strong> День уже не засчитается, даже если начать заново.
      </p>
      <p>Следующие подсказки Алиса даёт сразу. На тренировке подтверждение не нужно.</p>"""

_COMMANDS_TITLE = "Голосовые команды для шахмат с Алисой"
_COMMANDS_CRUMB_SCHEMA = _breadcrumb_schema(_COMMANDS_TITLE, COMMANDS_PATH)

COMMANDS_PAGE_HTML = _document(
    title="Голосовые команды для шахмат с Алисой — полный список",
    description=(
        "Полный список голосовых команд навыка «Шахматы с Юрой»: ходы, вопросы о позиции и партии, "
        "настройки речи, режим тренера, разбор партии и шахматные задачи."
    ),
    path=COMMANDS_PATH,
    structured_data=[_page_schema(_COMMANDS_TITLE, COMMANDS_PATH), _COMMANDS_CRUMB_SCHEMA],
    body=f"""    <header>
      <a class="piece home" href="{LANDING_PATH}" aria-label="На главную «Шахматы с Юрой»">♜</a>
      <h1>{_COMMANDS_TITLE}</h1>
      <p class="lead">
        Дословно запоминать команды не нужно — навык понимает разные формулировки. Здесь собраны примеры того,
        о чём можно попросить. Эти же разделы Алиса прочитает по запросу <code>«все команды»</code>.
      </p>
{_launch_cta(COMMANDS_PATH)}
    </header>

    <section class="article">
      <h2>Ходы</h2>
      <ul>
        <li><code>«пешка е два е четыре»</code>, <code>«конь эф три»</code>, <code>«е два е четыре»</code> — ход</li>
        <li><code>«слон берёт на аш семь»</code> — взятие</li>
        <li><code>«короткая рокировка»</code>, <code>«длинная рокировка»</code></li>
        <li><code>«отмени ход»</code>, <code>«отмени три полных хода»</code></li>
      </ul>

      <h2>Позиция</h2>
      <ul>
        <li><code>«какая позиция»</code> — чтение доски по горизонталям, дальше — <code>«дальше»</code></li>
        <li><code>«что на е четыре»</code>, <code>«где белые слоны»</code>, <code>«чей ход»</code>,
            <code>«есть ли шах»</code></li>
        <li><code>«какой был последний ход»</code>, <code>«что делали чёрные четыре хода назад»</code></li>
      </ul>

      <h2>Факты о партии</h2>
      <ul>
        <li><code>«за кого я играю»</code>, <code>«какой сейчас ход»</code>,
            <code>«сколько ходов мы сыграли»</code></li>
        <li><code>«какие фигуры съедены»</code>, <code>«могу ли я сделать рокировку»</code>,
            <code>«кто даёт шах»</code></li>
        <li><code>«какой дебют»</code>, <code>«какая стадия партии»</code>,
            <code>«что изменил последний ход»</code></li>
      </ul>

      <h2>Управление партией</h2>
      <ul>
        <li><code>«новая игра чёрными, уровень десять»</code> — уровень от нуля до двадцати</li>
        <li><code>«продолжить последнюю партию»</code>, <code>«какой уровень»</code></li>
        <li><code>«предлагаю ничью»</code>, <code>«сдаюсь»</code></li>
        <li><code>«реванш другим цветом»</code>, <code>«сыграем сложнее»</code></li>
      </ul>

      <h2>Настройки речи и доски</h2>
      <ul>
        <li><code>«говори кратко»</code>, <code>«говори обычно»</code>,
            <code>«говори подробно»</code></li>
        <li><code>«говори медленнее»</code>, <code>«говори быстрее»</code> — паузы между фразами</li>
        <li><code>«короткая нотация»</code>, <code>«полная нотация»</code></li>
        <li><code>«доска всегда за белых»</code>, <code>«доска всегда за чёрных»</code>,
            <code>«доска по моему цвету»</code></li>
      </ul>

      <h2>Режим тренера</h2>
      <ul>
        <li><code>«включи режим тренера»</code>, <code>«выключи тренера»</code></li>
        <li><code>«оцени позицию»</code>, <code>«назови оценку числом»</code>, <code>«чем ты угрожаешь»</code>,
            <code>«какие ходы хорошие»</code></li>
        <li><code>«почему ты так сходил»</code>,
            <code>«что будет, если я сыграю коня эф три»</code> — разбор без хода</li>
        <li><code>«подскажи»</code>, <code>«где я ошибся»</code>, <code>«оставить мой ход»</code></li>
      </ul>

      <h2>Разбор сыгранной партии</h2>
      <ul>
        <li><code>«разбери партию»</code>, <code>«продолжить разбор»</code>, <code>«выйти из разбора»</code></li>
        <li><code>«где перелом»</code>, <code>«главная ошибка»</code>, <code>«сколько раз я ошибся»</code>,
            <code>«сколько ошибок я сделал»</code>, <code>«сколько у меня ошибок»</code></li>
        <li><code>«продиктуй ходы»</code>, <code>«покажи PGN»</code>, <code>«сыграть эту позицию заново»</code></li>
      </ul>

      <h2>Шахматные задачи</h2>
      <ul>
        <li><code>«задача дня»</code> — мат в один ход, одна позиция для всех. Меняется в полночь по Москве.</li>
        <li><code>«решить задачу»</code>, <code>«задача на мат в два хода»</code> — темы: мат в один ход,
            мат в два хода, вилка, связка, сквозной удар</li>
        <li><code>«повтори задачу»</code>, <code>«подскажи»</code>, <code>«покажи решение»</code>.
            Команда <code>«следующая задача»</code> открывает тренировку.</li>
        <li>Чтобы продолжить игру, скажите <code>«вернуться к партии»</code>, затем <code>«продолжить»</code>.</li>
      </ul>
{_DAILY_HELP_NOTICE}

      <h2>Личные результаты</h2>
      <ul>
        <li><code>«Моя серия»</code>. {_DAILY_STREAK_DESCRIPTION}</li>
        <li><code>«Моя статистика»</code> — {_PERSONAL_STATS_DESCRIPTION.lower()}</li>
      </ul>
      <p>Алиса учитывает партии, которые закончились матом или ничьей, а ваши ходы считает во всех партиях.
        Каждая решённая задача учитывается один раз.</p>

      <h2>Если Алиса не расслышала</h2>
      <p>Во время партии можно проверить, что услышала Алиса, или попросить повторить ответ.</p>
      <ul>
        <li><code>«что ты услышала»</code> — повтор распознанной фразы</li>
        <li><code>«повтори ответ»</code>, <code>«повтори последнюю фразу»</code>, <code>«повтори медленно»</code></li>
        <li><code>«повтори координаты по буквам»</code></li>
      </ul>

      <h2>Справка голосом</h2>
      <p>
        Скажите <code>«что ты умеешь»</code> для короткого меню, <code>«все команды»</code> для полного списка
        или назовите раздел. Пока справка открыта, можно сказать <code>«ходы»</code>, <code>«позиция»</code>,
        <code>«факты»</code>, <code>«партия»</code>, <code>«настройки»</code>, <code>«тренер»</code>,
        <code>«разбор»</code> или <code>«задачи»</code>. Перемещаться по открытой справке помогают
        <code>«дальше»</code>, <code>«назад»</code> и <code>«сначала»</code>.
        Если вы здесь впервые, начните с инструкции
        <a href="{HOW_TO_PLAY_PATH}">«Как играть в шахматы с Алисой голосом»</a>.
      </p>

      <h2>Отзывы о навыке</h2>
      <ul>
        <li><code>«Где оставить отзыв?»</code> — инструкция голосом и ссылка на устройствах с экраном</li>
        <li><code>«Не напоминай мне об отзывах»</code> — отключить напоминания об отзыве</li>
      </ul>
      <p>Пошаговая инструкция доступна на странице <a href="{REVIEWS_PATH}">«Оставить отзыв»</a>.</p>
    </section>
""",
)

_REVIEWS_TITLE = "Оставить отзыв о «Шахматах с Юрой»"

_REVIEWS_PAGE_BODY = f"""    <header>
      <a class="piece home" href="{LANDING_PATH}" aria-label="На главную «Шахматы с Юрой»">♞</a>
      <h1>Оставить отзыв о<br>«Шахматах с Юрой»</h1>
      <p class="lead">
        Ваш отзыв в Яндекс Диалогах поможет другим игрокам найти навык.
      </p>
      <div class="hero-actions">
        <a class="launch-action" href="{REVIEWS_PATH}/dialogs?source=guide">Оставить отзыв в Яндексе</a>
      </div>
    </header>

    <section class="article">
      <h2 id="skill-review-heading">Отзыв о навыке в Яндекс Диалогах</h2>
      <ol class="steps">
        <li><strong>Откройте карточку навыка</strong>
            Нажмите кнопку «Оставить отзыв в Яндексе» выше.
            Откроется карточка «Шахматы с Юрой» в каталоге Яндекс Диалогов.</li>
        <li><strong>Войдите в Яндекс</strong>
            Войдите с вашим Яндекс ID, если Яндекс попросит авторизоваться.</li>
        <li><strong>Выберите оценку</strong>
            Найдите раздел «Оцените “Шахматы с Юрой”» и выберите число звёзд.
            Если раздел не виден сразу, прокрутите карточку вниз.</li>
        <li><strong>Напишите отзыв</strong>
            Следуйте подсказкам формы Яндекса: напишите впечатления об игре и отправьте отзыв.</li>
      </ol>
      <p>
        Можно рассказать, на каком устройстве вы играли, удобно ли называть ходы и слушать ответы,
        что хотелось бы изменить. Пишите о собственном опыте — любая честная оценка полезна.
      </p>
      <h2 id="website-review-heading">Отзыв о сайте в Яндекс Браузере</h2>
      <p>
        Через значок щита у адреса можно оценить <strong>сайт yurachess.ru</strong>.
        Эти отзывы хранятся отдельно от отзывов о навыке в Яндекс Диалогах
        и не увеличивают число оценок навыка.
      </p>
      <ol class="steps">
        <li><strong>Откройте сайт в Яндекс Браузере</strong>
            Откройте yurachess.ru в Яндекс Браузере на компьютере.</li>
        <li><strong>Откройте панель защиты</strong>
            Нажмите значок щита слева от адреса — откроется панель «Нейропротект».</li>
        <li><strong>Перейдите к отзывам</strong>
            Выберите строку «Нет отзывов» или строку с количеством отзывов,
            затем «Оставить отзыв».</li>
        <li><strong>Отправьте отзыв</strong>
            Выберите звёзды, напишите впечатления о сайте и нажмите «Отправить».</li>
      </ol>
      <p>
        Вид панели зависит от версии браузера. Если на телефоне нет такой строки,
        используйте <a href="https://browser.yandex.ru/help/ru/recommendation/review">
        справку Яндекс Браузера об отзывах</a>.
      </p>
    </section>

    <section class="article" id="review-form" tabindex="-1"
             aria-labelledby="review-form-heading"{{review_description}}>
{{review_form}}
    </section>
"""


def render_reviews_page(*, message: str = "", error: str = "", submitted: bool = False) -> str:
    description = ' aria-describedby="review-form-notice"' if submitted or error else ""
    if submitted:
        form = f"""      <h2 id="review-form-heading">Спасибо за отзыв!</h2>
      <p id="review-form-notice">Ваш отзыв отправлен команде проекта.</p>
      <p><a href="{REVIEWS_PATH}">Вернуться на страницу отзывов</a></p>"""
    else:
        notice = (
            f'\n      <p id="review-form-notice" class="review-error" role="alert">{escape(error)}</p>' if error else ""
        )
        form = f"""      <h2 id="review-form-heading">Оценить навык</h2>{notice}
      <p>Публичный отзыв в Яндекс Диалогах помогает навыку стать заметнее, а другим игрокам — найти его.
        Если хотите поделиться отзывом без публикации, напишите мне через форму ниже.</p>
      <form class="review-form" method="post" action="{REVIEW_SUBMIT_PATH}#review-form">
        <div>
          <label for="review-message">Отзыв</label>
          <textarea id="review-message" name="message" rows="5" maxlength="{REVIEW_MESSAGE_MAX_LENGTH}"
                    aria-describedby="review-message-hint" required>
{escape(message)}</textarea>
          <small id="review-message-hint">До {REVIEW_MESSAGE_MAX_LENGTH} символов.</small>
        </div>
        <button class="launch-action" type="submit">Отправить отзыв</button>
      </form>"""
    return _document(
        title=_REVIEWS_TITLE,
        description=(
            "Оставьте отзыв о «Шахматах с Юрой» в Яндекс Диалогах. "
            "Если не получилось, отправьте отзыв команде проекта через форму на сайте."
        ),
        path=REVIEWS_PATH,
        structured_data=[_page_schema(_REVIEWS_TITLE, REVIEWS_PATH), _breadcrumb_schema(_REVIEWS_TITLE, REVIEWS_PATH)],
        body=_REVIEWS_PAGE_BODY.replace("{review_description}", description, 1).replace("{review_form}", form, 1),
    )


REVIEWS_PAGE_HTML = render_reviews_page()

_ACCESSIBILITY_TITLE = "Шахматы для незрячих и слабовидящих голосом"
_ACCESSIBILITY_CRUMB_SCHEMA = _breadcrumb_schema(_ACCESSIBILITY_TITLE, ACCESSIBILITY_PATH)

ACCESSIBILITY_PAGE_HTML = _document(
    title="Шахматы для незрячих голосом — играть с Алисой без экрана",
    description=(
        "Навык «Шахматы с Юрой» создавался для незрячих и слабовидящих игроков: партия, позиция, "
        "история ходов, тренер и задачи полностью доступны на слух, без экрана и без доски."
    ),
    path=ACCESSIBILITY_PATH,
    structured_data=[_page_schema(_ACCESSIBILITY_TITLE, ACCESSIBILITY_PATH), _ACCESSIBILITY_CRUMB_SCHEMA],
    body=f"""    <header>
      <a class="piece home" href="{LANDING_PATH}" aria-label="На главную «Шахматы с Юрой»">♚</a>
      <h1>{_ACCESSIBILITY_TITLE}</h1>
      <p class="lead">
        «Шахматы с Юрой» создавались в первую очередь для незрячих и слабовидящих игроков.
        Экран не нужен ни для одного действия: вся партия ведётся голосом.
      </p>
{_launch_cta(ACCESSIBILITY_PATH)}
    </header>

    <section class="article">
      <h2>Почему навык подходит для игры без зрения</h2>
      <p>
        Обычные шахматные приложения предполагают, что игрок видит доску: ход делают касанием, позицию
        оценивают взглядом. Здесь наоборот — экран считается дополнением, а не источником информации.
        Любое действие, нужное для партии, выполняется голосом, и любой ответ навыка звучит целиком,
        а не дублирует картинку.
      </p>

      <h3>Позицию можно услышать целиком</h3>
      <p>
        Команда <code>«какая позиция»</code> читает доску по две горизонтали за раз, чтобы их было легче
        запомнить на слух; <code>«дальше»</code> продолжает чтение. Отдельные вопросы уточняют детали:
        <code>«что на е четыре»</code>, <code>«где белые слоны»</code>, <code>«чей ход»</code>,
        <code>«есть ли шах»</code>, <code>«какие фигуры съедены»</code>.
      </p>

      <h3>Историю партии не нужно держать в голове</h3>
      <p>
        <code>«Какой был последний ход»</code>, <code>«что делали чёрные четыре хода назад»</code>,
        <code>«сколько ходов мы сыграли»</code>, <code>«что изменил последний ход»</code> — навык помнит
        партию целиком и отвечает на слух. Незаконченная игра сохраняется между сессиями:
        <code>«продолжить последнюю партию»</code> вернёт позицию и напомнит последние ходы.
      </p>

      <h3>Распознавание можно проверить</h3>
      <p>
        Ошибка распознавания не приводит к случайному ходу. Если фразу можно понять по-разному,
        навык переспрашивает и не меняет позицию. Во время партии команда <code>«что ты услышала»</code>
        повторяет распознанную фразу, команды <code>«повтори ответ»</code> и <code>«повтори медленно»</code>
        повторяют предыдущий ответ, а <code>«повтори координаты по буквам»</code> проговаривает поле по буквам —
        на случай, когда Алиса путает «б» и «п».
      </p>

      <h3>Темп и подробность настраиваются</h3>
      <p>
        <code>«Говори кратко»</code> и <code>«говори подробно»</code> меняют объём ответов,
        <code>«говори медленнее»</code> добавляет паузы между фразами, а <code>«короткая нотация»</code>
        и <code>«полная нотация»</code> меняют стиль произнесения ходов. Настройки сохраняются между партиями,
        поэтому подбирать их заново не нужно.
      </p>

      <h2>Тренер и задачи тоже без экрана</h2>
      <p>
        <a href="{COACH_PATH}">Режим тренера</a> озвучивает оценку позиции, хорошие ходы, угрозы
        и подсказки от общего намёка к конкретному ходу. Разбор сыгранной партии называет перелом
        и главную ошибку. В <a href="{PUZZLES_PATH}">голосовых задачах</a> позиция и подсказки звучат
        вслух, а готовое решение можно попросить отдельно. Ничего из этого не требует зрительного контакта с доской.
      </p>
      <p>
        Зрячим игрокам тот же режим даёт тренировку игры вслепую — об этом отдельная страница
        <a href="{BLINDFOLD_PATH}">«Шахматы вслепую»</a>.
      </p>

      <h2>Как начать</h2>
      <p>
        Скажите <code>«Алиса, запусти навык Шахматы с Юрой»</code>, затем
        <code>«новая игра белыми уровень пять»</code>.
        Пошаговая инструкция — на странице <a href="{HOW_TO_PLAY_PATH}">«Как играть»</a>,
        полный перечень фраз — в <a href="{COMMANDS_PATH}">списке голосовых команд</a>.
      </p>
    </section>
""",
)


_COACH_TITLE = "Шахматный тренер голосом в Алисе"
_COACH_CRUMB_SCHEMA = _breadcrumb_schema(_COACH_TITLE, COACH_PATH)

COACH_PAGE_HTML = _document(
    title="Шахматный тренер голосом — оценка позиции и разбор партии с Алисой",
    description=(
        "Режим тренера в навыке «Шахматы с Юрой»: оценка позиции словами и числом, хорошие ходы, "
        "угрозы, подсказки от намёка к ходу и разбор сыгранной партии — всё голосом."
    ),
    path=COACH_PATH,
    structured_data=[_page_schema(_COACH_TITLE, COACH_PATH), _COACH_CRUMB_SCHEMA],
    body=f"""    <header>
      <a class="piece home" href="{LANDING_PATH}" aria-label="На главную «Шахматы с Юрой»">♛</a>
      <h1>{_COACH_TITLE}</h1>
      <p class="lead">
        В обычном режиме навык не подсказывает. Если нужна помощь, тренера можно включить одной фразой,
        получить объяснение позиции обычными словами, а затем снова выключить.
      </p>
{_launch_cta(COACH_PATH)}
    </header>

    <section class="article">
      <h2>Как включить тренера</h2>
      <p>
        Скажите <code>«включи режим тренера»</code> — прямо посреди партии, терять позицию не нужно.
        Команда <code>«выключи тренера»</code> возвращает обычную игру без оценок и подсказок.
      </p>

      <h2>Пример: один голосовой цикл целиком</h2>
      <p>
        Если попросить оценку при выключенном тренере, навык сначала предложит включить его.
        После ответа <code>«да»</code> тренер сразу оценит позицию. Например:
      </p>
      <ul>
        <li>
          <strong>Вы:</strong> <code>«оцени позицию»</code> — тренер пока выключен.
          <strong>Навык:</strong> Сейчас играем без подсказок. Включить режим тренера и ответить
          на ваш вопрос? Его можно снова выключить в любой момент. Скажите <code>«да»</code> или <code>«нет»</code>.
        </li>
        <li>
          <strong>Вы:</strong> <code>«да»</code>.
          <strong>Навык:</strong> Включаю режим тренера. У вас небольшой перевес.
          Скажите <code>«назови оценку числом»</code>, если нужна цифра.
        </li>
      </ul>

      <h2>Оценка позиции словами и числом</h2>
      <p>
        <code>«Оцени позицию»</code> отвечает по-человечески: у кого перевес, насколько он велик
        и за счёт чего он возник. <code>«Назови оценку числом»</code> даёт привычную шахматистам числовую
        оценку. Между этими двумя формами можно переключаться сколько угодно раз — позиция не меняется.
      </p>

      <h2>Ходы-кандидаты и угрозы</h2>
      <ul>
        <li><code>«Какие ходы хорошие»</code> — до трёх ходов-кандидатов, от лучшего к слабейшему</li>
        <li><code>«Чем ты угрожаешь»</code> — что готовит движок в ответ</li>
        <li><code>«Почему ты так сходил»</code> — цель последнего хода Алисы</li>
      </ul>

      <h2>Разбор варианта без хода</h2>
      <p>
        Вопрос <code>«что будет, если я сыграю коня эф три»</code> разбирает ход, но не играет его:
        позиция на доске не меняется. Так можно проверить идею до того, как сделать этот ход в партии.
      </p>

      <h2>Подсказки: от намёка к ходу</h2>
      <p>
        <code>«Подскажи»</code> не выдаёт готовый ход сразу. Сначала тренер намекает на идею, затем
        называет участок доски и лишь после этого предлагает ход. Можно остановиться, как только подсказки достаточно.
        Вопрос <code>«где я ошибся»</code> находит последнюю существенную ошибку в партии.
      </p>

      <h2>Предупреждение о грубой ошибке</h2>
      <p>
        Если ход заметно испортил позицию, тренер скажет об этом сразу после него и назовёт цену
        ошибки в пешках. Решение остаётся за игроком: <code>«оставить мой ход»</code> подтверждает
        ход как есть, <code>«вернуть ход»</code> отменяет его. Навык не переигрывает за вас
        и не отменяет ход молча.
      </p>

      <h2>Разбор сыгранной партии</h2>
      <p>
        После партии скажите <code>«разбери партию»</code>. Навык назовёт результат, перелом партии,
        главную ошибку, лучший практический ход и число неточностей. <code>«Где перелом»</code>,
        <code>«главная ошибка»</code> и <code>«сколько ошибок я сделал»</code> спрашивают о том же по частям,
        <code>«продиктуй ходы»</code> читает партию постранично, <code>«покажи pgn»</code> выдаёт запись,
        а <code>«сыграть эту позицию заново»</code> начинает тренировку от переломного момента.
      </p>
      <p>
        Разобрать можно и партию, сыгранную без тренера. После её завершения навык оценит ваши ходы
        и назовёт ключевые ошибки.
      </p>

      <h2>Что дальше</h2>
      <p>
        Полный перечень фраз — в <a href="{COMMANDS_PATH}">списке голосовых команд</a>.
        Если вы ещё не начинали, откройте <a href="{HOW_TO_PLAY_PATH}">инструкцию по первой партии</a>,
        а для отработки счёта вариантов посмотрите <a href="{PUZZLES_PATH}">голосовые шахматные задачи</a>.
      </p>
    </section>
""",
)

_PUZZLE_TOTAL = len({p.id for p in (*catalogue(), *daily_catalogue())})
_PUZZLES_TITLE = "Шахматные задачи голосом"
_PUZZLES_CRUMB_SCHEMA = _breadcrumb_schema(_PUZZLES_TITLE, PUZZLES_PATH)


def _puzzle_icon(path: str) -> str:
    return (
        '<svg aria-hidden="true" width="22" height="22" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">'
        f'<path d="{path}"/></svg>'
    )


PUZZLES_PAGE_HTML = _document(
    title="Шахматные задачи голосом с Алисой — задача дня и тренировка",
    description=(
        "Найдите мат в один ход на слух в навыке «Шахматы с Юрой». Решайте задачу дня без подсказок, "
        "сравнивайте серии и тренируйте мат в два хода, вилки и связки."
    ),
    path=PUZZLES_PATH,
    structured_data=[_page_schema(_PUZZLES_TITLE, PUZZLES_PATH), _PUZZLES_CRUMB_SCHEMA],
    body=f"""    <header class="puzzle-hero">
      <a class="piece home" href="{LANDING_PATH}" aria-label="На главную «Шахматы с Юрой»">♝</a>
      <h1>{_PUZZLES_TITLE}</h1>
      <p class="lead">
        Сможете найти мат в один ход на слух? Запустите навык и скажите <code>«Задача дня»</code>.
      </p>
{_launch_cta(PUZZLES_PATH, "Скажите Алисе")}
    </header>

    <section class="daily" id="daily" aria-labelledby="daily-title">
      <div class="daily-intro">
        <svg aria-hidden="true" viewBox="0 0 120 120" fill="none">
          <defs>
            <linearGradient id="brass">
              <stop stop-color="#edb75d"/><stop offset=".32" stop-color="#ffedbf"/>
              <stop offset=".65" stop-color="#eab65e"/><stop offset="1" stop-color="#a26427"/>
            </linearGradient>
          </defs>
          <ellipse cx="60" cy="106" rx="50" ry="6" fill="#171613" opacity=".5"/>
          <g fill="url(#brass)" stroke="#372211" stroke-width="2" stroke-linejoin="round">
            <path d="M27 12h14v12h11V12h16v12h11V12h14v23l-12 9H39l-12-9Z"/>
            <path d="M42 47h36q0 27 10 36H32q10-9 10-36Z"/>
            <rect x="36" y="41" width="48" height="8" rx="4"/>
            <rect x="29" y="81" width="62" height="9" rx="4"/>
            <path d="M29 90h62q9 5 8 14H21q-1-9 8-14Z"/>
          </g>
          <path d="M9 50h14m-7-7v14m81-48h14m-7-7v14" stroke="#ffe4aa" stroke-width="2"/>
        </svg>
        <h2 id="daily-title">Задача дня</h2>
        <p>На доске от четырёх до восьми фигур. Алиса опишет позицию и скажет, чей ход. Найдите мат в один ход.</p>
        <small>Одна позиция для всех · Новая в полночь по Москве</small>
      </div>
      <div class="daily-guide">
        <div class="daily-rules">
          <h3>Как сохранить серию</h3>
          <ul>
            <li>{_puzzle_icon("M6.5 12l4 4 7-8")}Решайте задачу дня самостоятельно до полуночи.</li>
            <li>{_puzzle_icon("M6.5 12l4 4 7-8")}Ошибаться и повторять позицию можно сколько угодно.</li>
            <li>{_puzzle_icon("M8 8l8 8M16 8l-8 8")}Пропуск дня, подсказка или готовый ответ прерывают серию.</li>
          </ul>
          <details>
            <summary>Как работают подсказки?</summary>
{_DAILY_HELP_NOTICE}
          </details>
          <details>
            <summary>Как сыграть ещё раз?</summary>
            <p>После решения снова скажите <code>«Задача дня»</code> и согласитесь на повтор без зачёта.
              Теперь можно брать подсказки без риска для серии. Вчерашнюю задачу открыть нельзя.</p>
          </details>
        </div>
        <div>
          <h3>Что сказать Алисе</h3>
          <dl class="puzzle-commands">
            <div>
              <dt>{_puzzle_icon("M3 10a9 9 0 1 1 2 8M3 4v6h6")}<code>«Повтори задачу»</code></dt>
              <dd>Алиса снова опишет позицию.</dd>
            </div>
            <div>
              <dt>{_puzzle_icon("M9 17c0-4-4-4-4-9a7 7 0 0 1 14 0c0 5-4 5-4 9ZM10 21h4")}<code>«Подскажи»</code></dt>
              <dd>Сначала фигура, потом поле, на третий раз — весь ход.</dd>
            </div>
            <div>
              <dt>{_puzzle_icon("M3 6l5 5 4-7 4 7 5-5-2 11H5ZM6 21h12")}<code>«Покажи решение»</code></dt>
              <dd>Алиса назовёт ход, который ставит мат.</dd>
            </div>
            <div>
              <dt>{_puzzle_icon("M3 5h18v16H3ZM7 3v4m10-4v4M3 10h18M9 15l2 2 4-4")}<code>«Моя серия»</code></dt>
              <dd>«Ваша серия — 7 дней. Впереди вас 3 игрока».</dd>
            </div>
            <div>
              <dt>{_puzzle_icon("M3 20h18M6 16v-5m6 5V4m6 12V8")}<code>«Моя статистика»</code></dt>
              <dd>{_PERSONAL_STATS_DESCRIPTION}</dd>
            </div>
          </dl>
        </div>
      </div>
    </section>

    <section class="article">
      <h2>Задачи для тренировки</h2>
      <p>
        Скажите <code>«решить задачу»</code> или выберите тему.
        Команда <code>«следующая задача»</code> открывает тренировку даже после задачи дня.
        Тренировка не влияет на дневную серию.
      </p>
      <p>
        Чтобы продолжить игру, скажите <code>«вернуться к партии»</code>, затем <code>«продолжить»</code>.
      </p>
      <p class="puzzle-catalog-note">
        <strong>{format(_PUZZLE_TOTAL, ",").replace(",", " ")} разных задач</strong> в двух подборках.
        Для тренировки есть <strong>{len(catalogue())} задач</strong>, для задачи дня —
        <strong>{len(daily_catalogue())} позиций</strong>. Тренировочные задачи не повторяют задачи дня.
      </p>

      <h3>Темы задач</h3>
      <ul>
        <li><strong>Мат в один ход</strong> — <code>«задача на мат в один ход»</code></li>
        <li><strong>Мат в два хода</strong> — <code>«задача на мат в два хода»</code></li>
        <li><strong>Вилка</strong> — двойной удар одной фигурой</li>
        <li><strong>Связка</strong> — фигура не может уйти, не подставив ту, что за ней</li>
        <li><strong>Сквозной удар</strong> — нападение на две фигуры по одной линии: более ценная отходит,
            а стоящая за ней остаётся под ударом</li>
        <li><strong>Мат по последней горизонтали</strong></li>
        <li><strong>Вскрытое нападение</strong> и <strong>висячая фигура</strong></li>
      </ul>

      <h3>Зачем решать задачи на слух</h3>
      <p>
        Когда доска перед глазами, варианты можно проверять взглядом. На слух так не выйдет —
        позицию приходится строить в голове и держать её, пока считаешь. Это тот же механизм, что
        и в <a href="{BLINDFOLD_PATH}">игре вслепую</a>, но короткими подходами и с точным ответом
        в конце. Незрячим игрокам задачи доступны наравне со всем остальным — см.
        <a href="{ACCESSIBILITY_PATH}">игру без экрана</a>.
      </p>

      <h3>Что дальше</h3>
      <p>
        Разбирать собственные ошибки помогает <a href="{COACH_PATH}">режим тренера</a>,
        а полный список фраз собран в <a href="{COMMANDS_PATH}">голосовых командах</a>.
      </p>
    </section>
""",
)

_BLINDFOLD_TITLE = "Шахматы вслепую с Алисой"
_BLINDFOLD_CRUMB_SCHEMA = _breadcrumb_schema(_BLINDFOLD_TITLE, BLINDFOLD_PATH)

BLINDFOLD_PAGE_HTML = _document(
    title="Шахматы вслепую — играть и тренироваться голосом с Алисой",
    description=(
        "Как научиться играть в шахматы вслепую: партия голосом против Stockfish, позиция и история "
        "ходов на слух, задачи без доски. Тренировка памяти и счёта вариантов с Алисой."
    ),
    path=BLINDFOLD_PATH,
    structured_data=[_page_schema(_BLINDFOLD_TITLE, BLINDFOLD_PATH), _BLINDFOLD_CRUMB_SCHEMA],
    body=f"""    <header>
      <a class="piece home" href="{LANDING_PATH}" aria-label="На главную «Шахматы с Юрой»">♘</a>
      <h1>{_BLINDFOLD_TITLE}</h1>
      <p class="lead">
        Для тренировки вслепую обычно нужен тот, кто будет вести доску и называть ходы.
        Здесь эту роль берёт на себя Алиса, а подсказки появляются только по просьбе игрока.
      </p>
{_launch_cta(BLINDFOLD_PATH)}
    </header>

    <section class="article">
      <h2>Почему голосовой навык — удобный тренажёр вслепую</h2>
      <p>
        Обычный шахматный сайт с выключенной доской всё равно оставляет соблазн подсмотреть.
        На колонке без экрана смотреть просто не на что: партия существует только в звуке.
        На устройстве с экраном доска всё же показывается — если она мешает тренировке,
        отверните экран или возьмите колонку. Соперник — Stockfish с уровнями сложности от 0 до 20,
        поэтому уровень соперника можно повышать постепенно.
      </p>

      <h2>Как начать</h2>
      <ol class="steps">
        <li>
          <strong>Запустите навык</strong>
          <code>«Алиса, запусти навык Шахматы с Юрой»</code>.
        </li>
        <li>
          <strong>Выберите подходящий уровень</strong>
          <code>«Новая игра белыми уровень три»</code>. Вслепую даже слабый уровень ощущается сложнее обычного:
          силы уходят на удержание позиции, а не на счёт.
        </li>
        <li>
          <strong>Играйте, не спрашивая позицию</strong>
          Цель тренировки — дойти как можно дальше без команды <code>«какая позиция»</code>.
        </li>
      </ol>

      <h2>Страховка, когда позиция поплыла</h2>
      <p>
        Тренировка не должна заканчиваться тупиком. В любой момент доступны
        <code>«какая позиция»</code> — полное чтение доски по горизонталям,
        <code>«что на е четыре»</code> — одна клетка, <code>«где белые слоны»</code> — одна фигура,
        <code>«какой был последний ход»</code> и <code>«что делали чёрные четыре хода назад»</code> —
        история. Пользоваться ими не стыдно: полезнее восстановить картину и доиграть, чем бросить партию.
      </p>

      <h2>Готовое упражнение: десять ходов без полного чтения доски</h2>
      <p>
        Попробуйте сыграть десять своих ходов без команды <code>«какая позиция»</code>. Точечные вопросы
        о клетке, фигуре или последнем ходе разрешены.
      </p>
      <ol class="steps">
        <li>
          <strong>Цель</strong>
          Скажите <code>«новая игра белыми уровень три»</code> и сыграйте свои первые десять ходов,
          ни разу не спросив <code>«какая позиция»</code>.
        </li>
        <li>
          <strong>Что можно</strong>
          Можно спрашивать <code>«что на е четыре»</code>, <code>«где белые слоны»</code>
          и <code>«какой был последний ход»</code>.
          Если понадобилось полное чтение доски, просто начните следующую попытку сначала.
        </li>
        <li>
          <strong>Разбор результата</strong>
          После попытки спросите <code>«сколько я сделал ходов»</code>. Доиграйте партию до конца, затем попросите
          тренера <a href="{COACH_PATH}">разобрать партию</a>. Навык назовёт ключевые ошибки и перелом,
          если он был.
        </li>
      </ol>

      <h2>Как наращивать сложность</h2>
      <ul>
        <li>Считайте, сколько ходов удаётся продержаться без команды <code>«какая позиция»</code></li>
        <li>Начните с уточнений по одной клетке, а полное чтение доски оставьте на крайний случай</li>
        <li>Поднимайте уровень Stockfish командой <code>«сыграем сложнее»</code></li>
        <li>Между партиями решайте <a href="{PUZZLES_PATH}">задачи на слух</a> — они тоже помогают
            удерживать позицию в голове</li>
      </ul>

      <h2>Разбор после партии</h2>
      <p>
        Вслепую ошибки чаще всего рождаются там, где картинка в голове разошлась с доской.
        <a href="{COACH_PATH}">Разбор партии</a> показывает перелом и главную ошибку, а
        <code>«сыграть эту позицию заново»</code> позволяет вернуться к критическому моменту
        и попробовать иначе.
      </p>

      <h2>Не только тренировка</h2>
      <p>
        Для незрячих и слабовидящих игроков это не упражнение, а обычный способ играть.
        Навык изначально проектировался под них — подробности на странице
        <a href="{ACCESSIBILITY_PATH}">«Шахматы для незрячих голосом»</a>.
      </p>
    </section>
""",
)


def render_landing_page(statistics_summary: str) -> str:
    return LANDING_PAGE_HTML.replace("{{ statistics_summary }}", statistics_summary)


def render_statistics_page(dashboard: str) -> str:
    return STATISTICS_PAGE_HTML.replace("{{ dashboard }}", dashboard)


def render_analytics_preference(excluded: bool) -> str:
    status = (
        "Посещения этого браузера исключены из статистики сайта."
        if excluded
        else "Посещения этого браузера учитываются в статистике сайта."
    )
    action = "false" if excluded else "true"
    label = "Учитывать посещения" if excluded else "Исключить посещения"
    return f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Статистика сайта — Шахматы с Юрой</title>
</head>
<body>
  <main>
    <h1>Статистика сайта</h1>
    <p>{status}</p>
    <p>Сайт считает просмотры страниц и переходы к Алисе. Метка внешней площадки хранится в браузере 7 дней.</p>
    <form method="post" action="{ANALYTICS_PREFERENCE_PATH}?exclude={action}">
      <button type="submit">{label}</button>
    </form>
    <p><a href="/">На главную</a></p>
  </main>
</body>
</html>"""
