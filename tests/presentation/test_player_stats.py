import pytest

from yura_chess.domain.results import PlayerRecord
from yura_chess.presentation.player_stats import personal_summary


@pytest.mark.parametrize(
    "n,game,move,puzzle,day",
    [
        (1, "партию", "ход", "задачу", "день"),
        (2, "партии", "хода", "задачи", "дня"),
        (11, "партий", "ходов", "задач", "дней"),
        (21, "партию", "ход", "задачу", "день"),
        (24, "партии", "хода", "задачи", "дня"),
    ],
)
def test_personal_summary_uses_spoken_russian_counts(n: int, game: str, move: str, puzzle: str, day: str) -> None:
    text = personal_summary(PlayerRecord(wins=n, moves=n), n, n).text
    assert f"до конца {n} {game}." in text
    assert f"сделали {n} {move}." in text
    assert f"решили {n} {puzzle}." in text
    assert f"серия — {n} {day}." in text


def test_summary_example_is_short_and_clear() -> None:
    record = PlayerRecord(wins=12, losses=8, draws=4, moves=836)
    assert personal_summary(record, 35, 7).text == (
        "Вы сыграли до конца 24 партии. 12 побед, 8 поражений, 4 ничьи. "
        "Всего вы сделали 836 ходов. Вы решили 35 задач. Ваша серия — 7 дней."
    )
