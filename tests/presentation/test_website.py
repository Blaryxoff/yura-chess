from __future__ import annotations

import json
import re

import pytest

from yura_chess.presentation import website


def test_landing_page_links_to_the_project_repository() -> None:
    assert 'href="https://github.com/0xblaryx/yura-chess"' in website.LANDING_PAGE_HTML


@pytest.mark.parametrize(
    "html",
    [
        website.LANDING_PAGE_HTML,
        website.STORY_PAGE_HTML,
        website.HOW_TO_PLAY_PAGE_HTML,
        website.COMMANDS_PAGE_HTML,
        website.COACH_PAGE_HTML,
        website.PUZZLES_PAGE_HTML,
        website.ACCESSIBILITY_PAGE_HTML,
        website.BLINDFOLD_PAGE_HTML,
        website.STATISTICS_PAGE_HTML,
        website.REVIEWS_PAGE_HTML,
    ],
)
def test_every_public_page_has_a_review_link_in_header_and_footer(html: str) -> None:
    navs = re.findall(r"<nav\b[^>]*>(.*?)</nav>", html, re.DOTALL)

    assert len(navs) == 2
    assert all('href="/reviews"' in nav and "Оставить отзыв" in nav for nav in navs)


def test_review_guide_provides_the_steps_without_redirecting_readers_to_itself() -> None:
    html = website.REVIEWS_PAGE_HTML
    hero = html.split("<header>", 1)[1].split("</header>", 1)[0]
    skill_section = html.split('<h2 id="skill-review-heading">', 1)[1].split('<h2 id="website-review-heading">', 1)[0]

    assert '<a href="/reviews" aria-current="page">Оставить отзыв</a>' in html
    assert '<a class="launch-action" href="/reviews/dialogs?source=guide">Оставить отзыв в Яндексе</a>' in hero
    assert "Яндекс ID" in skill_section
    assert "Оцените “Шахматы с Юрой”" in skill_section
    assert "звёзд" in skill_section
    assert "напишите впечатления об игре и отправьте отзыв" in skill_section
    assert "Если вы играете на Станции" not in skill_section
    assert "Эта инструкция находится по адресу" not in skill_section


def test_browser_review_guide_keeps_website_reviews_separate_from_skill_ratings() -> None:
    html = website.REVIEWS_PAGE_HTML
    browser_section = html.split('<h2 id="website-review-heading">', 1)[1].split("</section>", 1)[0]

    assert "не увеличивают число оценок навыка" in browser_section
    assert "на компьютере" in browser_section
    assert "«Нет отзывов»" in browser_section
    assert "«Нейропротект»" in browser_section
    assert "«Отправить»" in browser_section
    assert 'href="https://browser.yandex.ru/help/ru/recommendation/review"' in browser_section


def test_review_guide_is_canonical_indexable_and_has_matching_structured_data() -> None:
    html = website.REVIEWS_PAGE_HTML
    canonical = "https://yurachess.ru/reviews"

    assert f'<link rel="canonical" href="{canonical}">' in html
    assert '<meta name="robots" content="index,follow' in html
    assert f"<loc>{canonical}</loc>" in website.SITEMAP_XML
    graph = json.loads(html.split('<script type="application/ld+json">', 1)[1].split("</script>", 1)[0])["@graph"]
    page = next(node for node in graph if node["@type"] == "WebPage")
    assert page["url"] == canonical


def test_landing_review_cta_opens_yandex_dialogs() -> None:
    support = website.LANDING_PAGE_HTML.split('id="support"', 1)[1].split("</section>", 1)[0]

    assert re.search(r'class="support-action"\s+href="/reviews/dialogs\?source=landing"', support)
    assert "/reviews#review-form" not in support


def test_daily_challenge_is_discoverable_alongside_ordinary_mate_in_one() -> None:
    for html in (website.LANDING_PAGE_HTML, website.COMMANDS_PAGE_HTML, website.PUZZLES_PAGE_HTML):
        assert "<code>«задача дня»</code>" in html.lower()
    html = website.PUZZLES_PAGE_HTML
    assert "для всех" in html
    assert "в полночь по Москве" in html
    assert "<code>«задача на мат в один ход»</code>" in html


def test_daily_help_penalty_is_clear_on_both_puzzle_and_command_pages() -> None:
    for html in (website.PUZZLES_PAGE_HTML, website.COMMANDS_PAGE_HTML):
        assert "Ошибки и повтор позиции не влияют на серию" in html
        assert "Перед первой подсказкой или показом решения Алиса переспросит" in html
        assert "Следующие подсказки Алиса даёт сразу" in html
        assert "На тренировке подтверждение не нужно" in html
        assert "<code>«следующая задача»</code> открывает тренировку" in html
        assert "<code>«вернуться к партии»</code>, затем <code>«продолжить»</code>" in html
        assert "«Нет» — решаете дальше сами" in html
        assert "«Да» — серия прервётся" in html
        assert "День уже не засчитается, даже если начать заново" in html
        assert "попросите подсказку, серия прервётся" not in html


def test_puzzles_page_states_the_catalogue_size() -> None:
    html = website.PUZZLES_PAGE_HTML
    assert f"<strong>{len(website.catalogue())} задач</strong>" in html
    assert "<strong>1000 позиций</strong>" in html
    assert "Тренировочные задачи не повторяют задачи дня" in html
    assert "Тренировка не влияет на дневную серию" in html
    assert "Ошибка или пропуск дня" not in html
    assert html.rindex('<section class="article">') < html.rindex("puzzle-catalog-note")


def test_daily_rules_stay_visible_when_questions_are_closed() -> None:
    daily = website.PUZZLES_PAGE_HTML.split('id="daily"', 1)[1].split("</section>", 1)[0]
    visible, help_text, replay = daily.split("<details>")
    assert "Ошибаться и повторять позицию можно" in visible
    assert "Пропуск дня, подсказка или готовый ответ прерывают серию" in visible
    assert "<summary>Как работают подсказки?</summary>" in help_text
    assert "«Да» — серия прервётся" in help_text
    assert "<summary>Как сыграть ещё раз?</summary>" in replay
    assert "без зачёта" in replay


def test_daily_replay_is_unscored_and_expires_at_midnight() -> None:
    html = website.PUZZLES_PAGE_HTML
    assert "Вчерашнюю задачу открыть нельзя" in html
    assert "снова скажите <code>«Задача дня»</code>" in html
    assert "согласитесь на повтор без зачёта" in html
    assert "Теперь можно брать подсказки без риска для серии" in html


def test_reviews_page_offers_a_native_form_after_the_yandex_guides() -> None:
    html = website.REVIEWS_PAGE_HTML
    form = html.split('id="review-form"', 1)[1].split("</form>", 1)[0]

    assert 'method="post" action="/reviews/submit#review-form"' in form
    assert '<h2 id="review-form-heading">Оценить навык</h2>' in form
    assert "Публичный отзыв в Яндекс Диалогах помогает навыку стать заметнее" in form
    assert "Если хотите поделиться отзывом без публикации, напишите мне через форму ниже." in form
    assert "Отзыв получит команда проекта. Пожалуйста, не указывайте личные данные." not in form
    assert 'name="rating"' not in form
    assert "<select" not in form
    assert '<label for="review-message">Отзыв</label>' in form
    assert 'name="message"' in form and 'maxlength="1000"' in form
    assert html.index('id="skill-review-heading"') < html.index('id="website-review-heading"')
    assert html.index('id="website-review-heading"') < html.index('id="review-form"') < html.index("<footer>")


def test_story_page_links_family_archive_and_full_radio_recording() -> None:
    html = website.STORY_PAGE_HTML

    assert 'href="/story" aria-current="page"' in html
    assert '<link rel="canonical" href="https://yurachess.ru/story">' in html
    assert "<loc>https://yurachess.ru/story</loc>" in website.SITEMAP_XML
    assert 'href="/story"' in website.LANDING_PAGE_HTML
    assert html.count("/story/media/yura-") == 7
    assert '<audio controls preload="none"' in html
    assert '<source src="/story/media/yura-ransis-2017.mp3" type="audio/mpeg">' in html
    assert "<summary>Полная расшифровка беседы</summary>" in html
    assert html.count('href="https://www.radiopage.ransis.org/index.php?name=Files&amp;op=view_file&amp;lid=1602"') == 1
    assert "Юрий Акакьевич Ичкитидзе" in html
    assert "Прозвучавшая в данной программе позиция гостя" not in html
    assert "<strong>Радио РАНСиС:</strong>" not in html
    assert "молодёжью. Об этом следующий вопрос." in html
    assert "<h2>Шахматы с 1956 года</h2>" in html
    assert "<h2>Ставрополь, октябрь 1981 года</h2>" in html
    assert 'class="story-kicker"' not in html
    assert "Расшифровка готовится" not in html
    assert "<strong>Алексей:</strong>" in html
    assert "<strong>Юрий Акакьевич:</strong>" in html
    assert "Говорящий не установлен" not in html
    assert "Угу." not in html


def test_voice_review_and_dismissal_commands_are_discoverable() -> None:
    assert "«Где оставить отзыв?»" in website.COMMANDS_PAGE_HTML
    assert "«Не напоминай мне об отзывах»" in website.COMMANDS_PAGE_HTML


def test_puzzle_page_counts_distinct_puzzles_and_teaches_the_daily_commands() -> None:
    html = website.PUZZLES_PAGE_HTML
    total = len(website.catalogue()) + len(website.daily_catalogue())
    assert f"{total:,}".replace(",", " ") + " разных задач" in html
    assert html.index("Задача дня") < html.index("Как сохранить серию") < html.index("Задачи для тренировки")
    for phrase in ("Моя серия", "Моя статистика", "Повтори задачу", "Подскажи", "Покажи решение"):
        assert f"«{phrase}»" in html


def test_personal_stats_and_daily_streak_have_one_example_each() -> None:
    for html in (website.LANDING_PAGE_HTML, website.COMMANDS_PAGE_HTML, website.PUZZLES_PAGE_HTML):
        assert html.count("<code>«Моя серия»</code>") == 1
        assert html.count("<code>«Моя статистика»</code>") == 1
        for duplicate in ("сколько дней в моей серии", "сколько игроков впереди меня", "какая у меня серия"):
            assert duplicate not in html.lower()
        assert "тренировочную серию" not in html.lower()
    for html in (website.COMMANDS_PAGE_HTML, website.PUZZLES_PAGE_HTML):
        assert "Впереди вас 3 игрока" in html
        assert "ходы, решённые задачи и серия" in html
        assert "победы, поражения, ничьи" in html
