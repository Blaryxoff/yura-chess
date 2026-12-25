"""Read the command catalogue aloud, one topic and one page at a time.

The old help was a single long sentence: unusable by ear. Here the commands are
split into named topics, each topic is read in short pages, and the whole
catalogue is available as its own paged view. What the caller keeps between
turns is only the current topic and page — the help never touches the game.

Navigation words («дальше», «назад», «сначала») are matched anchored, so they
only mean navigation when help is open and the whole utterance is that word.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

from yura_chess.presentation.move_speech import Speech
from yura_chess.voice.normalizer import normalize

# Three short lines is about as much as stays in the ear from one reply.
LINES_PER_PAGE = 3


class HelpTopic(StrEnum):
    RULES = "rules"
    MOVES = "moves"
    POSITION = "position"
    FACTS = "facts"
    GAME = "game"
    SETTINGS = "settings"
    TRAINING = "training"
    REVIEW = "review"
    PUZZLES = "puzzles"
    SPEECH = "speech"
    # Not a section of its own: the whole catalogue, read page by page.
    ALL = "all"


class HelpMode(StrEnum):
    """What the player is in the middle of: the closing line and a section's warnings."""

    NO_GAME = "no_game"
    GAME = "game"
    TRAINING = "training"
    GAME_OVER = "game_over"
    PUZZLE = "puzzle"


@dataclass(frozen=True, slots=True)
class HelpSection:
    topic: HelpTopic
    title: str
    lines: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class HelpState:
    """Where the reading stopped; `topic` is `None` while the menu is shown."""

    topic: HelpTopic | None = None
    page: int = 0


@dataclass(frozen=True, slots=True)
class HelpAnswer:
    speech: Speech
    # `None` closes the help; any other value keeps it open at that place.
    state: HelpState | None


SECTIONS: tuple[HelpSection, ...] = (
    HelpSection(
        HelpTopic.RULES,
        "правила",
        (
            "Цель игры — поставить мат королю соперника. Мат — это шах, от которого нельзя защититься.",
            "Белые ходят первыми, затем игроки ходят по очереди. Нельзя оставлять своего короля под шахом.",
            ("Король ходит на одну клетку. Ферзь — по прямой и диагонали, ладья — по прямой, слон — по диагонали."),
            (
                "Конь ходит буквой «Г» и может перепрыгивать фигуры. Пешка идет вперед, "
                "а берет по диагонали. Из начальной позиции она может пройти две клетки, если путь свободен."
            ),
            (
                "Рокировка возможна, если король и выбранная ладья не ходили, между ними нет фигур, "
                "а король не находится под шахом и не проходит через поле, которое атакует соперник."
            ),
            "Пешка на последней горизонтали превращается в ферзя, ладью, слона или коня.",
            "Взятие на проходе возможно только сразу после двойного хода соседней пешки.",
            "Пат — отсутствие легального хода без шаха — означает ничью.",
        ),
    ),
    HelpSection(
        HelpTopic.MOVES,
        "ходы",
        (
            "Ход можно назвать так. Например: «пешка е два е четыре», «конь эф три» или просто «е два е четыре».",
            "Если я переспрошу ход — ответьте «да» или «нет». Либо назовите ход точнее.",
            "Если оговорились, поправьтесь сразу: «слон эф один цэ четыре, ой нет пешка е два е четыре».",
            "Чтобы вернуть ходы, скажите: «отмена», «отмени ход» или «отмени три полных хода».",
        ),
    ),
    HelpSection(
        HelpTopic.POSITION,
        "позиция",
        (
            "Команда «какая позиция» читает доску — по две горизонтали. Команда «дальше» продолжает чтение.",
            "О текущей позиции можно спросить: «что на е четыре», «где белые слоны», «чей ход» или «есть ли шах».",
            "Чтобы услышать одну горизонталь, спросите: «кто стоит на седьмой горизонтали».",
            "Если картинку плохо видно, скажите: «плохо вижу доску» — я прочитаю позицию вслух.",
            "Чтобы узнать историю, спросите: «какой был последний ход» или «что делали черные четыре хода назад».",
            "Чтобы вспомнить ход по его номеру, спросите: «какой был второй ход черных».",
        ),
    ),
    HelpSection(
        HelpTopic.FACTS,
        "факты",
        (
            "О партии можно спросить: «за кого я играю», «какой сейчас ход» или «сколько ходов мы сыграли».",
            "О фигурах и правах спросите: «какие фигуры съедены», «могу ли я сделать рокировку» или «кто дает шах».",
            "Команды «какой дебют» и «какая стадия партии» называют дебют и стадию.",
            "Команда «что изменил последний ход» рассказывает об изменениях на доске.",
        ),
    ),
    HelpSection(
        HelpTopic.GAME,
        "партия",
        (
            "Чтобы начать партию, скажите: «новая игра черными, уровень десять». Уровень — от нуля до двадцати.",
            "Чтобы вернуться к незаконченной партии, скажите: «продолжить последнюю партию».",
            "Команда «предлагаю ничью» проверяет право на ничью. Команда «сдаюсь» требует подтверждения. "
            "Скажите «моя статистика». Я назову результаты партий, число ходов и решённых задач, длину вашей серии.",
            "Чтобы узнать текущий уровень, спросите: «какой уровень».",
            "Чтобы изменить уровень прямо в партии, скажите: «уровень пять». Позиция сохранится.",
            "Чтобы сменить цвет, скажите: «давай белыми» или «я играю черными».",
            "Для следующей партии скажите: «реванш другим цветом» или «сыграем сложнее».",
        ),
    ),
    HelpSection(
        HelpTopic.SETTINGS,
        "настройки",
        (
            "Подробность меняют команды: «говори кратко», «говори обычно» и «говори подробно».",
            (
                "Команда «говори медленнее» добавляет паузы. Команда «говори быстрее» убирает их. "
                "Скорость голоса Алисы я не меняю."
            ),
            "Команда «короткая нотация» называет только клетку назначения. «Полная нотация» — обе клетки.",
            "Ориентацию задают команды: «доска всегда за белых», «доска всегда за черных» или «доска по моему цвету».",
            "Игровые сигналы переключают команды: «включи звуки» и «выключи звуки».",
            (
                "Команда «где оставить отзыв» объясняет, куда перейти. "
                "«Не напоминай мне об отзывах» выключает напоминания навсегда."
            ),
        ),
    ),
    HelpSection(
        HelpTopic.TRAINING,
        "тренер",
        (
            "Тренировку переключают команды: «включи режим тренера» и «выключи тренера».",
            (
                "Для оценки спросите: «оцени позицию» или «назови оценку числом». "
                "Также можно спросить: «чем ты угрожаешь» или «какие ходы хорошие»."
            ),
            "Вопрос «почему ты так сходил» называет цель моего последнего хода.",
            "Вопрос «что будет, если я сыграю коня эф три» разбирает ход, но не играет его.",
            "Команда «подскажи» дает подсказку по ступеням. Вопрос «где я ошибся» находит последнюю ошибку.",
            "После предупреждения подтвердите решение командой: «оставить мой ход».",
        ),
    ),
    HelpSection(
        HelpTopic.REVIEW,
        "разбор",
        (
            "Команда «разбери партию» подводит итоги. «Продолжить разбор» возвращает к прерванному месту.",
            (
                "О ключевых моментах спросите: «где перелом», «главная ошибка», «сколько раз я ошибся», "
                "«сколько ошибок я сделал» или «сколько у меня ошибок»."
            ),
            "Команда «продиктуй ходы» читает партию постранично. «Покажи pgn» дает запись партии.",
            (
                "Команда «сыграть эту позицию заново» начинает тренировку от перелома. "
                "«Выйти из разбора» заканчивает разбор."
            ),
        ),
    ),
    HelpSection(
        HelpTopic.PUZZLES,
        "задачи",
        (
            (
                "Скажите «задача дня» и найдите мат в один ход. Позиция одна для всех и меняется в полночь по Москве. "
                "Ошиблись? Попробуйте ещё раз. Забыли позицию? Скажите «повтори задачу»."
            ),
            (
                "Если подсказка или ответ прервут серию, я переспрошу. «Да» прервёт серию, «нет» сохранит её. "
                "На тренировке отвечаю сразу. По команде «моя серия» я скажу, "
                "сколько дней она длится и сколько игроков вас опережают."
            ),
            (
                "Команда «следующая задача» открывает тренировку. "
                "Ещё можно сказать «решить задачу» или «покажи решение». "
                "Темы: «задача на мат в один ход», мат в два хода, вилка, связка и сквозной удар. "
                "Есть и мат по последней горизонтали, вскрытое нападение и висячая фигура. "
                "Для игры скажите «вернуться к партии», затем «продолжить»."
            ),
        ),
    ),
    HelpSection(
        HelpTopic.SPEECH,
        "речь",
        (
            "Вопрос «что ты услышал» повторяет распознанную фразу.",
            (
                "Чтобы снова услышать мой прошлый ответ, скажите: «повтори ответ», "
                "«повтори последнюю фразу» или «повтори медленно»."
            ),
            "Чтобы услышать поле по буквам, скажите: «повтори координаты по буквам».",
        ),
    ),
)

_SECTIONS_BY_TOPIC = {section.topic: section for section in SECTIONS}

# Help opens with the instruction in every mode: a menu that starts from the
# current state («Идет партия») reads as a move prompt rather than as an
# instruction, and Yandex moderation rejects it as such.
SKILL_INTRO = "Это навык «Шахматы с Юрой». Здесь вы играете в шахматы голосом против компьютера."
_PUZZLE_INVITE = "Для тренировки скажите «решить задачу», а для мата в один ход — «задача дня»."
_HOW_TO_USE = (
    "Чтобы начать партию, скажите: «новая игра белыми уровень пять». "
    "Ход называйте так: «пешка е два е четыре». Уровень — от нуля до двадцати."
)

# The last thing help says: where the player is now, and what is expected next.
# The expectation is deferred to after the help, so it does not compete with the
# «назовите раздел» prompt the menu has just given.
_AFTER_HELP = "Когда закончите со справкой,"
_MODE_TAILS: dict[HelpMode, tuple[str, str]] = {
    HelpMode.NO_GAME: ("Сейчас партия не начата.", "жду команду «новая игра белыми уровень пять»."),
    HelpMode.GAME: ("Сейчас идет партия.", "жду ваш ход, например «пешка е два е четыре»."),
    HelpMode.TRAINING: ("Сейчас идет партия с тренером.", "жду ваш ход или вопрос, например «подскажи»."),
    HelpMode.GAME_OVER: ("Партия закончена.", "жду команду «новая игра» или «разбери партию»."),
    HelpMode.PUZZLE: ("Сейчас открыта задача.", "жду ход решения или команду «покажи решение»."),
}

_TOPIC_ALIASES: tuple[tuple[HelpTopic, re.Pattern[str]], ...] = (
    (HelpTopic.ALL, re.compile(r"^(все|весь|всё|полн|список|команд)")),
    (HelpTopic.RULES, re.compile(r"^(правил|основ)")),
    # «hot» is ASR's Latin mishearing of «ход» (application/command_router.py).
    (HelpTopic.MOVES, re.compile(r"^(ход|фигур|hot)")),
    (HelpTopic.POSITION, re.compile(r"^(позиц|доск)")),
    (HelpTopic.FACTS, re.compile(r"^(факт|дебют|стади|рокиров|цвет)")),
    (HelpTopic.SETTINGS, re.compile(r"^(настройк|настрой|предпочт|нотац|громкост)")),
    (HelpTopic.TRAINING, re.compile(r"^(трен|подсказ|совет|обучен)")),
    (HelpTopic.REVIEW, re.compile(r"^(разбор|разбер|разбир|pgn|пгн|итог)")),
    (HelpTopic.PUZZLES, re.compile(r"^(задач|головоломк|тактик|пореш)")),
    (HelpTopic.GAME, re.compile(r"^(парти|игр|уров|сложност|реванш)")),
    (HelpTopic.SPEECH, re.compile(r"^(реч|повтор|распозна|произнош)")),
)

# What a section needs before it can be used, when the player is not there yet.
# The note replaces no line: it is added to the first page, so paging stays the
# same in every mode.
_UNAVAILABLE_NOTES: dict[HelpTopic, dict[HelpMode, str]] = {
    HelpTopic.MOVES: {
        HelpMode.NO_GAME: " Ходить пока некуда: скажите «новая игра».",
        HelpMode.GAME_OVER: " Партия закончена: ходы снова заработают после «новая игра».",
        HelpMode.PUZZLE: " Сейчас ход идет в зачет задачи, а не в партию.",
    },
    HelpTopic.POSITION: {
        HelpMode.NO_GAME: " Доски пока нет: скажите «новая игра».",
        HelpMode.PUZZLE: " Сейчас эти вопросы читают позицию задачи.",
    },
    HelpTopic.FACTS: {
        HelpMode.NO_GAME: " Партии еще нет: спрашивать о ней можно после «новая игра».",
        HelpMode.PUZZLE: " Про партию я отвечу после «вернуться к партии».",
    },
    HelpTopic.GAME: {
        HelpMode.PUZZLE: " Сейчас идет задача: скажите «вернуться к партии».",
    },
    HelpTopic.TRAINING: {
        HelpMode.NO_GAME: " Тренер включается в партии: сначала скажите «новая игра».",
        HelpMode.GAME: " Сейчас идет обычная партия: скажите «включи режим тренера».",
        HelpMode.GAME_OVER: " Партия закончена: тренер включится в новой партии.",
        HelpMode.PUZZLE: " В задаче работает только «подскажи».",
    },
    HelpTopic.REVIEW: {
        HelpMode.NO_GAME: " Разбирать пока нечего: сыграйте партию до конца.",
        HelpMode.GAME: " Разбор станет доступен, когда партия закончится.",
        HelpMode.TRAINING: " Разбор станет доступен, когда партия закончится.",
        HelpMode.PUZZLE: " Разбор партии откроется после «вернуться к партии».",
    },
}

# Words that only ask for help; what is left after them names the topic.
_TRIGGER_WORDS = frozenset(
    {
        "справка",
        "справку",
        "справке",
        "справки",
        "помощь",
        "помоги",
        "помогите",
        "пожалуйста",
        "алиса",
        "юра",
        "подскажи",
        "расскажи",
        "скажи",
        "что",
        "чем",
        "ты",
        "умеешь",
        "можешь",
        "делать",
        "делаешь",
        "как",
        "играть",
        "по",
        "о",
        "об",
        "про",
        "мне",
        "какие",
        "какая",
        "есть",
        "можно",
        "сказать",
        "раздел",
        "разделы",
        "разделе",
        "твои",
        "твоя",
        "еще",
        "возможности",
        "возможностях",
        "а",
        "и",
    }
)

_NEXT = re.compile(r"^(дальше|далее|еще|ещё|следующ\w*|дальнейшее)$")
_PREVIOUS = re.compile(r"^(назад|обратно|предыдущ\w*)$")
_RESTART = re.compile(r"^(сначала|с начала|заново|в начало|начало)$")

_CONTINUATION = " Чтобы продолжить, скажите: «дальше»."
_ENDING = " Это конец раздела. Назовите другой раздел. Или скажите: «выйти из справки»."
_CHESS_WORD = re.compile(r"\bшахмат\w*\b")
_RULES_WORD = re.compile(r"\b(?:правил|основ)\w*\b")
_HOW_TO_PLAY = re.compile(r"\bкак\b(?: \w+){0,3} \bигра\w*\b")
_LEARN_TO_PLAY = re.compile(r"(?:\bнауч\w*\b|\bне умею\b).*\bигра\w*\b")


def is_rules_request(text: str) -> bool:
    """Return whether a normalized utterance explicitly asks how chess is played."""
    if _CHESS_WORD.search(text) is None:
        return False
    return bool(
        _RULES_WORD.search(text)
        or _HOW_TO_PLAY.search(text)
        or _LEARN_TO_PLAY.search(text)
        or re.search(r"\bобъясни\b.*\bкак\b.*\bигра\w*\b", text)
    )


def answer_help(utterance: str, mode: HelpMode, state: HelpState | None = None) -> HelpAnswer:
    """Answer a help request; `state` is where the previous help reply stopped."""
    normalized = normalize(utterance)
    if is_rules_request(normalized.text):
        return _render(HelpTopic.RULES, 0, mode)
    words = [word for word in normalized.words if word not in _TRIGGER_WORDS]
    topic = _match_topic(words)
    if topic is not None:
        return _render(topic, 0, mode)
    if words:
        return _unknown_topic()
    if state is not None and state.topic is not None:
        return _render(state.topic, state.page, mode)
    return _menu(mode)


def navigate(utterance: str, state: HelpState, mode: HelpMode) -> HelpAnswer | None:
    """Move within the open help, or return `None` when this is not navigation."""
    text = normalize(utterance).text
    if state.topic is None:
        # The menu is a single page: any navigation starts the whole catalogue.
        if _NEXT.match(text) or _RESTART.match(text):
            return _render(HelpTopic.ALL, 0, mode)
        if _PREVIOUS.match(text):
            return _menu(mode)
        return None
    if _NEXT.match(text):
        return _render(state.topic, state.page + 1, mode)
    if _PREVIOUS.match(text):
        return _render(state.topic, state.page - 1, mode)
    if _RESTART.match(text):
        return _render(state.topic, 0, mode)
    return None


def bare_topic(utterance: str, mode: HelpMode) -> HelpAnswer | None:
    """Open a section named on its own, e.g. «ходы» after the menu offered it.

    Only a single word counts, so «какая позиция» stays a question about the
    board even while the help is open.
    """
    words = normalize(utterance).words
    if len(words) != 1:
        return None
    topic = _match_topic(list(words))
    return None if topic is None else _render(topic, 0, mode)


def restore(topic: str | None, page: int) -> HelpState | None:
    """Rebuild the reading position a client sent back.

    A missing topic means the menu is open; a topic this build no longer has
    closes the help instead of forcing the player into it.
    """
    if topic is None:
        return HelpState(topic=None, page=0)
    try:
        section = HelpTopic(topic)
    except ValueError:
        return None
    return HelpState(topic=section, page=max(0, min(page, page_count(section) - 1)))


def page_count(topic: HelpTopic) -> int:
    return max(1, -(-len(_lines(topic)) // LINES_PER_PAGE))


def close() -> HelpAnswer:
    return HelpAnswer(Speech.of("Закрываю справку. Назовите ход или команду."), None)


def _menu(mode: HelpMode) -> HelpAnswer:
    first_titles = ", ".join(section.title for section in SECTIONS[:4]).capitalize()
    other_titles = ", ".join(section.title for section in SECTIONS[4:]).capitalize()
    state, expected = _MODE_TAILS[mode]
    text = (
        f"{SKILL_INTRO} {_HOW_TO_USE} {_PUZZLE_INVITE} "
        f"Разделы справки. {first_titles}. {other_titles}. "
        f"Назовите раздел. Или скажите: «все команды». Тогда я прочитаю весь список. "
        f"{state} {_AFTER_HELP} {expected}"
    )
    return HelpAnswer(Speech.of(text), HelpState(topic=None, page=0))


def _unknown_topic() -> HelpAnswer:
    first_titles = ", ".join(section.title for section in SECTIONS[:4])
    other_titles = ", ".join(section.title for section in SECTIONS[4:]).capitalize()
    text = (
        f"Такого раздела в справке нет. Есть разделы: {first_titles}. {other_titles}. "
        "Чтобы услышать весь список, скажите: «все команды»."
    )
    return HelpAnswer(Speech.of(text), HelpState(topic=None, page=0))


def _render(topic: HelpTopic, page: int, mode: HelpMode) -> HelpAnswer:
    lines = _lines(topic)
    pages = page_count(topic)
    page = max(0, min(page, pages - 1))
    chunk = lines[page * LINES_PER_PAGE : (page + 1) * LINES_PER_PAGE]
    has_next = page + 1 < pages
    heading = "Все команды." if topic is HelpTopic.ALL else f"Раздел «{_SECTIONS_BY_TOPIC[topic].title}»."
    opening = f"{heading} " if page == 0 else ""
    note = _UNAVAILABLE_NOTES.get(topic, {}).get(mode, "") if page == 0 else ""
    text = opening + " ".join(chunk) + note + (_CONTINUATION if has_next else _ENDING)
    return HelpAnswer(Speech.of(text), HelpState(topic=topic, page=page))


def _lines(topic: HelpTopic) -> tuple[str, ...]:
    if topic is not HelpTopic.ALL:
        return _SECTIONS_BY_TOPIC[topic].lines
    catalogue: list[str] = []
    for section in SECTIONS:
        catalogue.append(f"Раздел «{section.title}».")
        catalogue.extend(section.lines)
    return tuple(catalogue)


def _match_topic(words: list[str]) -> HelpTopic | None:
    for word in words:
        for topic, pattern in _TOPIC_ALIASES:
            if pattern.match(word):
                return topic
    return None
