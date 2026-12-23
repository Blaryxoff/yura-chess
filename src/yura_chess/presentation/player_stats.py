"""Short personal statistics for voice-only Alice sessions."""

from yura_chess.domain.results import PlayerRecord
from yura_chess.presentation.move_speech import Speech
from yura_chess.presentation.russian import plural_form


def _count(value: int, forms: tuple[str, str, str]) -> str:
    return f"{value} {plural_form(value, forms)}"


def streak_text(days: int) -> str:
    return f"Ваша серия — {_count(days, ('день', 'дня', 'дней'))}." if days else "Серии пока нет."


def solved_text(count: int) -> str:
    if not count:
        return "Вы пока не решили ни одной задачи."
    return f"Вы решили {_count(count, ('задачу', 'задачи', 'задач'))}."


def personal_summary(record: PlayerRecord, solved: int, days: int) -> Speech:
    if not (record.total or record.moves or solved):
        return Speech.of("Вы пока не закончили ни одной партии и не решили ни одной задачи.")
    parts = []
    if record.total:
        games = _count(record.total, ("партию", "партии", "партий"))
        wins = _count(record.wins, ("победа", "победы", "побед"))
        losses = _count(record.losses, ("поражение", "поражения", "поражений"))
        draws = _count(record.draws, ("ничья", "ничьи", "ничьих"))
        parts.append(f"Вы сыграли до конца {games}. {wins}, {losses}, {draws}.")
        if record.strongest_win is not None:
            parts.append(f"Рекорд — победа на уровне {record.strongest_win}.")
    elif record.moves:
        parts.append("Завершённых партий пока нет.")
    if record.moves:
        moves = _count(record.moves, ("ход", "хода", "ходов"))
        parts.append(f"Всего вы сделали {moves}.")
    if solved:
        parts.extend((solved_text(solved), streak_text(days)))
    else:
        parts.append("Решённых задач пока нет.")
    return Speech.of(" ".join(parts))
