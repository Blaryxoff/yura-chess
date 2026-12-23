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
        (
            HelpMode.NO_GAME,
            "Сейчас партия не начата. Когда закончите со справкой, жду команду «новая игра белыми уровень пять».",
        ),
        (
            HelpMode.GAME,
            "Сейчас идет партия. Когда закончите со справкой, жду ваш ход, например «пешка е два е четыре».",
        ),
        (
            HelpMode.TRAINING,
            "Сейчас идет партия с тренером. Когда закончите со справкой, жду ваш ход или вопрос, например «подскажи».",
        ),
        (
            HelpMode.GAME_OVER,
            "Партия закончена. Когда закончите со справкой, жду команду «новая игра» или «разбери партию».",
        ),
        (
            HelpMode.PUZZLE,
            "Сейчас открыта задача. Когда закончите со справкой, жду ход решения или команду «покажи решение».",
        ),
    ],
)
def test_help_ends_with_the_current_state_and_the_expected_command(mode: HelpMode, tail: str) -> None:
    # The state closes the reply instead of opening it: as an opening it read as
    # a move prompt, at the end it tells the player what to say next.
    assert answer_help("помощь", mode).speech.text.endswith(tail)


def test_puzzle_help_distinguishes_daily_challenge_from_ordinary_mate_in_one() -> None:
    speech = add_pauses(answer_help("справка про задачи", HelpMode.NO_GAME).speech, PauseStyle.EXTENDED)

    assert "«задача дня»" in speech.text
    assert "для всех" in speech.text
    assert "в полночь по Москве" in speech.text
    assert "«задача на мат в один ход»" in speech.text
    assert len(speech.text) <= TEXT_LIMIT
    assert len(speech.spoken()) <= TTS_LIMIT


@pytest.mark.parametrize("mode", list(HelpMode))
def test_daily_help_explains_confirmation_and_free_repeats(mode: HelpMode) -> None:
    speech = add_pauses(answer_help("справка про задачи", mode).speech, PauseStyle.EXTENDED)
    assert "Ошиблись? Попробуйте ещё раз" in speech.text
    assert "Если подсказка или ответ прервут серию, я переспрошу" in speech.text
    assert "«Да» прервёт серию" in speech.text
    assert "«нет» сохранит" in speech.text
    assert "На тренировке отвечаю сразу" in speech.text
    assert "«следующая задача» открывает тренировку" in speech.text
    assert "«вернуться к партии», затем «продолжить»" in speech.text
    assert "повтори задачу" in speech.text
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
    assert "скажите: «дальше»" in first.speech.text.lower()

    second = navigate("дальше", first.state, HelpMode.NO_GAME)
    assert second is not None
    assert "Конь ходит буквой «Г»" in second.speech.text
    assert "Рокировка возможна" in second.speech.text
    assert "превращается в ферзя" in second.speech.text

    third = navigate("дальше", second.state, HelpMode.NO_GAME)
    assert third is not None
    assert "Взятие на проходе" in third.speech.text
    assert "Пат" in third.speech.text
    assert "Это конец раздела" in third.speech.text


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
    puzzles = answer_help("справка про задачи", mode).speech
    assert "«моя статистика»" in game.text
    assert "«моя серия»" in puzzles.text
    assert "сколько игроков вас опережают" in puzzles.text
    assert "«какая у меня серия»" not in puzzles.text
    for speech in (game, puzzles):
        assert len(speech.text) <= TEXT_LIMIT
        assert len(add_pauses(speech, PauseStyle.EXTENDED).spoken()) <= TTS_LIMIT
