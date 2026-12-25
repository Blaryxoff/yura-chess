"""«Помощь» and «что ты умеешь» must always be an instruction.

Yandex moderation asks both phrases in an arbitrary state — including in the
middle of a game — and rejects a reply that opens with the state («Идет
партия») instead of saying what the skill is and how to use it. The state is
still told, but last, together with the command that is expected next.
"""

from __future__ import annotations

import pytest

from yura_chess.adapters.alice.models import TEXT_LIMIT, TTS_LIMIT
from yura_chess.domain.preferences import PauseStyle
from yura_chess.presentation.help_speech import SKILL_INTRO, HelpMode, answer_help, navigate
from yura_chess.presentation.move_speech import add_pauses


@pytest.mark.parametrize(
    "utterance",
    [
        "помощь",
        "что ты умеешь",
        "что ты умеешь делать",
        "справка",
        "пожалуйста помоги",
        "помогите",
        "помоги мне пожалуйста",
        "алиса помоги",
        "помощь пожалуйста",
    ],
)
@pytest.mark.parametrize("mode", list(HelpMode))
def test_help_opens_with_the_instruction_in_every_mode(utterance: str, mode: HelpMode) -> None:
    answer = answer_help(utterance, mode)

    assert answer.speech.text.startswith(SKILL_INTRO)
    assert "«новая игра белыми уровень пять»" in answer.speech.text
    assert "«пешка е два е четыре»" in answer.speech.text
    assert "«задача дня»" in answer.speech.spoken()
    assert "Разделы справки" in answer.speech.text


@pytest.mark.parametrize(
    ("mode", "tail"),
    [
        (HelpMode.NO_GAME, "Партии пока нет. После справки скажите «новая игра»."),
        (HelpMode.GAME, "Идёт партия. После справки назовите ход."),
        (HelpMode.TRAINING, "Играем с тренером. Назовите ход или скажите «подскажи»."),
        (HelpMode.GAME_OVER, "Партия окончена. Скажите «новая игра» или «разбери партию»."),
        (HelpMode.PUZZLE, "Решаем задачу. Назовите ход или скажите «повтори задачу»."),
    ],
)
def test_help_ends_with_the_current_state_and_the_expected_command(mode: HelpMode, tail: str) -> None:
    # The state closes the reply instead of opening it: as an opening it read as
    # a move prompt, at the end it tells the player what to say next.
    assert answer_help("помощь", mode).speech.text.endswith(tail)


def test_puzzle_help_distinguishes_daily_challenge_from_ordinary_mate_in_one() -> None:
    first = answer_help("справка про задачи", HelpMode.NO_GAME)
    speech = add_pauses(first.speech, PauseStyle.EXTENDED)

    assert "«задача дня»" in speech.text.casefold()
    assert "для всех" in speech.text
    assert "в полночь по Москве" in speech.text
    assert "«задача на мат в один ход»" in speech.text
    assert len(speech.text) <= TEXT_LIMIT
    assert len(speech.spoken()) <= TTS_LIMIT


@pytest.mark.parametrize("mode", list(HelpMode))
def test_daily_help_explains_confirmation_and_free_repeats(mode: HelpMode) -> None:
    first = answer_help("справка про задачи", mode)
    assert first.state is not None
    second = navigate("дальше", first.state, mode)
    assert second is not None
    pages = (add_pauses(first.speech, PauseStyle.EXTENDED), add_pauses(second.speech, PauseStyle.EXTENDED))
    combined = " ".join(page.text for page in pages)

    assert "Ошиблись? Попробуйте ещё раз" in combined
    assert "Если подсказка или ответ прервут серию, я переспрошу" in combined
    assert "«Да» прервёт серию" in combined
    assert "«нет» сохранит" in combined
    assert "На тренировке отвечаю сразу" in combined
    assert "«следующая задача» открывает тренировку" in combined
    assert "«вернуться к партии», затем «продолжить»" in combined
    assert "повтори задачу" in combined
    for speech in pages:
        assert len(speech.text) <= TEXT_LIMIT
        assert len(speech.spoken()) <= TTS_LIMIT


def test_settings_help_names_the_sound_switch() -> None:
    first = answer_help("справка про настройки", HelpMode.NO_GAME)
    assert first.state is not None
    second = navigate("дальше", first.state, HelpMode.NO_GAME)
    assert second is not None
    speech = second.speech.text

    assert "«включи звуки»" in speech
    assert "«выключи звуки»" in speech


@pytest.mark.parametrize("mode", list(HelpMode))
def test_help_menu_fits_the_alice_limits(mode: HelpMode) -> None:
    # The longest form: extended pauses add markup to every sentence end.
    speech = add_pauses(answer_help("помощь", mode).speech, PauseStyle.EXTENDED)

    assert len(speech.text) <= TEXT_LIMIT
    assert len(speech.spoken()) <= TTS_LIMIT


def test_general_rules_request_opens_a_short_paged_rules_section() -> None:
    first = answer_help("расскажи правила шахмат", HelpMode.NO_GAME)

    assert first.state is not None
    assert first.state.topic is not None
    assert first.state.topic.value == "rules"
    assert "Цель игры — поставить мат королю соперника" in first.speech.text
    assert "скажите «дальше»" in first.speech.text.lower()

    second = navigate("дальше", first.state, HelpMode.NO_GAME)
    assert second is not None
    assert "Конь ходит буквой «Г»" in second.speech.text
    assert "Рокировка возможна" in second.speech.text
    assert "превращается в ферзя" in second.speech.text

    third = navigate("дальше", second.state, HelpMode.NO_GAME)
    assert third is not None
    assert "Взятие на проходе" in third.speech.text
    assert "Пат" in third.speech.text
    assert "Конец раздела." in third.speech.text


@pytest.mark.parametrize("mode", list(HelpMode))
def test_every_rules_page_fits_the_alice_limits(mode: HelpMode) -> None:
    answer = answer_help("правила шахмат", mode)
    while answer.state is not None:
        speech = add_pauses(answer.speech, PauseStyle.EXTENDED)
        assert len(speech.text) <= TEXT_LIMIT
        assert len(speech.spoken()) <= TTS_LIMIT
        next_answer = navigate("дальше", answer.state, mode)
        if next_answer is None or next_answer.state == answer.state:
            break
        answer = next_answer


@pytest.mark.parametrize("mode", list(HelpMode))
def test_personal_stats_and_streak_have_separate_spoken_examples(mode: HelpMode) -> None:
    game = answer_help("справка про партию", mode).speech
    puzzles_p1 = answer_help("справка про задачи", mode)
    assert puzzles_p1.state is not None
    puzzles_p2 = navigate("дальше", puzzles_p1.state, mode)
    assert puzzles_p2 is not None
    puzzles_combined = f"{puzzles_p1.speech.text} {puzzles_p2.speech.text}"
    assert "«моя статистика»" in game.text
    assert "«моя серия»" in puzzles_combined
    assert "сколько игроков вас опережают" in puzzles_combined
    assert "«какая у меня серия»" not in puzzles_combined
    for speech in (game, puzzles_p1.speech, puzzles_p2.speech):
        assert len(speech.text) <= TEXT_LIMIT
        assert len(add_pauses(speech, PauseStyle.EXTENDED).spoken()) <= TTS_LIMIT


@pytest.mark.parametrize("mode", list(HelpMode))
def test_help_menu_and_puzzle_pages_keep_last_reply_inside_alice_state_limit(mode: HelpMode) -> None:
    from pydantic import SecretStr

    from yura_chess.adapters.alice.models import STATE_LIMIT_BYTES, AliceRequest
    from yura_chess.adapters.alice.webhook import _session_state_update
    from yura_chess.application.conversation import ConversationState

    salt = SecretStr("test-salt")
    payload = AliceRequest.model_validate(
        {
            "meta": {"locale": "ru-RU", "timezone": "Europe/Moscow", "client_id": "test"},
            "request": {"command": "что ты умеешь", "original_utterance": "что ты умеешь", "type": "SimpleUtterance"},
            "session": {
                "message_id": 1,
                "session_id": "s1",
                "skill_id": "skill",
                "user": {"user_id": "u1"},
                "new": False,
            },
            "version": "1.0",
        }
    )
    game_id = None if mode is HelpMode.NO_GAME else "01234567-89ab-cdef-0123-456789abcdef"
    menu = answer_help("что ты умеешь", mode)
    p1 = answer_help("справка про задачи", mode)
    assert p1.state is not None
    p2 = navigate("дальше", p1.state, mode)
    assert p2 is not None and p2.state is not None
    assert p2.state.page == 1
    assert "Конец раздела." in p2.speech.text

    for heard, answer in (("что ты умеешь", menu), ("справка про задачи", p1), ("дальше", p2)):
        state = ConversationState(
            game_id=game_id,
            revision=None if game_id is None else 1,
            last_heard=heard,
            last_reply=answer.speech.spoken()[:512],
            help=answer.state,
        )
        serialized = _session_state_update(state, payload, salt)
        assert serialized is not None
        assert serialized.last_reply == answer.speech.spoken()
        assert len(serialized.model_dump_json(exclude_none=True).encode("utf-8")) <= STATE_LIMIT_BYTES
