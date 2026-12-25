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
            "Ходите по очереди, белые начинают. Нельзя оставлять короля под шахом.",
            "Король ходит на одно поле. Ладья — по прямой, слон — по диагонали. Ферзь — и по прямой, и по диагонали.",
            (
                "Конь ходит буквой «Г» и может перепрыгивать фигуры. Пешка идёт вперёд на одно поле, "
                "бьёт по диагонали. С начальной позиции может пройти два свободных поля."
            ),
            (
                "Рокировка возможна, если король и ладья ещё не ходили и между ними пусто. "
                "Нельзя рокироваться под шахом, проходить королём через атакованное поле или вставать под удар."
            ),
            "Пешка на последней горизонтали превращается в ферзя, ладью, слона или коня.",
            "Взятие на проходе возможно только сразу после двойного хода соседней пешки.",
            "Пат — это ничья. Игрок не под шахом, но не может сделать ни одного хода.",
        ),
    ),
    HelpSection(
        HelpTopic.MOVES,
        "ходы",
        (
            "Скажите «пешка е два е четыре», «конь эф три» или просто «е два е четыре».",
            (
                "Если попрошу подтвердить ход, ответьте «да» или «нет». "
                "Если назову несколько, повторите нужный ход целиком."
            ),
            "Оговорку можно исправить сразу. «Слон эф один цэ четыре, ой нет пешка е два е четыре».",
            (
                "Чтобы вернуть ходы, скажите «отмени ход» или «отмени три полных хода». "
                "Если передумали во время уточнения, скажите «отмена»."
            ),
        ),
    ),
    HelpSection(
        HelpTopic.POSITION,
        "позиция",
        (
            "Скажите «какая позиция», и я буду читать по две горизонтали. Для продолжения скажите «дальше».",
            "Спросите «что на е четыре», «где белые слоны», «чей ход» или «есть ли шах».",
            "Об одной горизонтали спросите «кто стоит на седьмой горизонтали».",
            "Скажите «плохо вижу доску», и я прочту позицию вслух.",
            "О прошлых ходах спросите «какой был последний ход» или «что делали чёрные четыре хода назад».",
            "Помните номер хода? Спросите «какой был второй ход чёрных».",
        ),
    ),
    HelpSection(
        HelpTopic.FACTS,
        "факты",
        (
            "Спросите «за кого я играю», «какой сейчас ход» или «сколько ходов мы сыграли».",
            "О позиции — «какие фигуры съедены», «могу ли я сделать рокировку», «кто даёт шах».",
            "О партии — «какой дебют» или «какая стадия партии».",
            "Ещё я отвечу на вопрос «что изменил последний ход».",
        ),
    ),
    HelpSection(
        HelpTopic.GAME,
        "партия",
        (
            "Скажите «новая игра чёрными, уровень десять». Уровни — от нуля до двадцати.",
            "Чтобы доиграть, скажите «продолжить последнюю партию».",
            (
                "По команде «предлагаю ничью» проверю право на ничью. После «сдаюсь» попрошу подтверждения. "
                "По команде «моя статистика» назову результаты партий, число ходов и решённых задач, длину серии."
            ),
            "Спросите «какой уровень», чтобы узнать текущую сложность.",
            "Скажите «уровень пять». Сложность изменится, позиция сохранится.",
            (
                "Сменить цвет можно словами «давай белыми» или «я играю чёрными». "
                "Если вы уже ходили, я предложу начать новую партию."
            ),
            "Для новой партии скажите «реванш другим цветом» или «сыграем сложнее».",
        ),
    ),
    HelpSection(
        HelpTopic.SETTINGS,
        "настройки",
        (
            "Выберите, как мне отвечать. «Говори кратко», «говори обычно» или «говори подробно».",
            "«Говори медленнее» добавит паузы, «говори быстрее» уберёт их. Скорость речи Алисы не меняется.",
            "«Короткая нотация» — называю, куда пошла фигура. «Полная нотация» — откуда и куда.",
            "Выберите вид доски. «Доска всегда за белых», «доска всегда за чёрных» или «доска по моему цвету».",
            "Скажите «включи звуки» или «выключи звуки».",
            "Спросите «где оставить отзыв». Команда «не напоминай мне об отзывах» навсегда отключит напоминания.",
        ),
    ),
    HelpSection(
        HelpTopic.TRAINING,
        "тренер",
        (
            "Скажите «включи режим тренера» или «выключи тренера».",
            "«Оцени позицию» или «назови оценку числом». Можно спросить «чем ты угрожаешь» или «какие ходы хорошие».",
            "Спросите «почему ты так сходил», и я объясню свой ход.",
            "Спросите «что будет, если я сыграю коня эф три». Я разберу ход, а позиция останется прежней.",
            "Подсказки даю по шагам. Скажите «подскажи». Чтобы найти последнюю ошибку, спросите «где я ошибся».",
            "После предупреждения скажите «оставить мой ход» или «вернуть ход».",
        ),
    ),
    HelpSection(
        HelpTopic.REVIEW,
        "разбор",
        (
            "«Разбери партию» — подведу итоги. «Продолжить разбор» — вернусь туда, где мы остановились.",
            "Спросите «где перелом», «главная ошибка» или «сколько у меня ошибок».",
            "Скажите «продиктуй ходы», и я прочту их по частям. Для записи партии скажите «покажи PGN».",
            (
                "Для тренировки с момента перелома скажите «сыграть эту позицию заново». "
                "Для выхода скажите «выйти из разбора»."
            ),
        ),
    ),
    HelpSection(
        HelpTopic.PUZZLES,
        "задачи",
        (
            (
                "Для тренировки скажите «решить задачу». "
                "Команда «следующая задача» открывает тренировку и после задачи дня."
            ),
            (
                "Темы: «задача на мат в один ход», мат в два хода, вилка, связка и сквозной удар. "
                "Есть мат по последней горизонтали, вскрытое нападение и висячая фигура."
            ),
            (
                "«Задача дня» — мат в один ход. Позиция одна для всех, меняется в полночь по Москве. "
                "Подсказка или показ решения прервут серию."
            ),
            "Ошиблись? Попробуйте ещё раз. Забыли позицию? Скажите «повтори задачу».",
            (
                "Если подсказка или ответ прервут серию, я переспрошу. «Да» прервёт серию, «нет» сохранит её. "
                "На тренировке отвечаю сразу. Для ответа скажите «покажи решение»."
            ),
            (
                "По команде «моя серия» скажу, сколько дней она длится и сколько игроков вас опережают. "
                "Для игры скажите «вернуться к партии», затем «продолжить»."
            ),
        ),
    ),
    HelpSection(
        HelpTopic.SPEECH,
        "речь",
        (
            "Скажите «что ты услышал», и я повторю вашу фразу.",
            "Для повтора с паузами скажите «повтори ответ» или «повтори медленно».",
            "Чтобы уточнить поле, скажите «повтори координаты по буквам».",
        ),
    ),
)

_SECTIONS_BY_TOPIC = {section.topic: section for section in SECTIONS}

# Help opens with the instruction in every mode: a menu that starts from the
# current state («Идет партия») reads as a move prompt rather than as an
# instruction, and Yandex moderation rejects it as such.
SKILL_INTRO = "Это навык «Шахматы с Юрой». Здесь вы играете в шахматы голосом против компьютера."
_PUZZLE_INVITE = "Для тренировки скажите «решить задачу», а для мата в один ход — «задача дня»."
_HOW_TO_USE = "Начните с команды «новая игра белыми уровень пять». Пример хода — «пешка е два е четыре»."

# The last thing help says: where the player is now, and what is expected next.
# Sized so the full menu keeps `last_reply` inside Alice's 1024-byte session state for typical requests.
_MODE_TAILS: dict[HelpMode, str] = {
    HelpMode.NO_GAME: "Партии пока нет. После справки скажите «новая игра».",
    HelpMode.GAME: "Идёт партия. После справки назовите ход.",
    HelpMode.TRAINING: "Играем с тренером. Назовите ход или скажите «подскажи».",
    HelpMode.GAME_OVER: "Партия окончена. Скажите «новая игра» или «разбери партию».",
    HelpMode.PUZZLE: "Решаем задачу. Назовите ход или скажите «повтори задачу».",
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
        HelpMode.PUZZLE: " Сейчас вы выбираете ход для задачи.",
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
        HelpMode.GAME_OVER: " Тренера можно включить в новой партии.",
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

_CONTINUATION = " Скажите «дальше»."
_ENDING = " Конец раздела. Назовите другой или скажите «выйти из справки»."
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
    text = (
        f"{SKILL_INTRO} {_HOW_TO_USE} {_PUZZLE_INVITE} "
        f"Разделы справки. {first_titles}. {other_titles}. "
        f"Назовите раздел или скажите «все команды». "
        f"{_MODE_TAILS[mode]}"
    )
    return HelpAnswer(Speech.of(text), HelpState(topic=None, page=0))


def _unknown_topic() -> HelpAnswer:
    first_titles = ", ".join(section.title for section in SECTIONS[:4]).capitalize()
    other_titles = ", ".join(section.title for section in SECTIONS[4:]).capitalize()
    text = f"Такого раздела в справке нет. {first_titles}. {other_titles}. Назовите раздел или скажите «все команды»."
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
