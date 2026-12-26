"""Daily puzzle requests must stay distinct from practice and coaching."""

import chess
import pytest

from yura_chess.application.command_router import CommandKind, PuzzleQuestion, confirmation_answer, route


@pytest.mark.parametrize(
    "phrase",
    [
        "задача дня",
        "задачу дня",
        "давай задачу дня",
        "хочу задачу дня",
        "хочу решить задачу дня",
        "открой задачу дня",
        "решить задачу дня",
        "давай решим задачу дня",
        "дай мне задачу дня, пожалуйста",
        "Алиса, дай задачу дня",
        "задача дня, пожалуйста",
        "какая сегодня задача дня",
        "дай сегодняшнюю задачу",
        "дай задачу дня на сегодня",
        "хочу решить сегодняшнюю задачу",
        "покажи задачу на сегодня",
        "дай ежедневную задачу",
        "ещё одну задачу дня",
        "давай ещё раз задачу дня",
        "покажи задачу дня ещё раз",
        "сыграть задачу дня ещё раз",
        "решить задачу дня ещё раз",
        "хочу ещё раз задачу дня",
        "другая задача дня",
        "дай задачу дня на мат в один ход",
        "задача дня на маты в 1 ход",
        "задача дня на мата в один ход",
        "Алиса, дай задачу дня на маты в один ход",
        "Алиса, дай мат в 1 ход задачу дня",
        "мат в 1 ход задача дня",
        "мат в один ход задача дня",
        "на мат в 1 ход задача дня",
    ],
)
def test_daily_requests_never_start_practice(phrase: str) -> None:
    for board in (None, chess.Board()):
        command = route(phrase, board)
        assert command.kind is CommandKind.PUZZLE
        assert command.puzzle and command.puzzle.question is PuzzleQuestion.DAILY


@pytest.mark.parametrize(
    "phrase",
    [
        "дай задачу дня на завтра",
        "покажи завтрашнюю задачу",
        "задача на завтра",
        "хочу задачу дня на мат в два хода",
        "задача дня на мат в три хода",
        "открой задачу дня на вилку",
        "дай сегодняшнюю задачу с вилкой",
        "дай задачу дня завтра",
        "задача дня на маты в один ход конь эф три",
        "дай задачу дня на мата в один ход пешка е два е четыре",
        "задача дня на маты в 1 ход на завтра",
    ],
)
def test_unsupported_daily_requests_do_not_open_practice(phrase: str) -> None:
    command = route(phrase, chess.Board())
    assert command.kind is CommandKind.PUZZLE
    assert command.move is None
    assert command.puzzle and command.puzzle.question is PuzzleQuestion.DAILY_UNAVAILABLE


@pytest.mark.parametrize(
    "phrase",
    [
        "конь эф три задача дня на маты в один ход",
        "пешка е два е четыре дай задачу дня на маты в один ход",
        "не знаю задача дня на маты в один ход конь эф три",
    ],
)
def test_move_prefixed_daily_phrase_never_executes_a_move(phrase: str) -> None:
    command = route(phrase, chess.Board())
    assert command.kind is CommandKind.CLARIFY
    assert command.move is None
    assert command.clarification is not None
    assert command.clarification.candidates == ()


@pytest.mark.parametrize(
    ("fen", "first_phrase", "second_phrase"),
    [
        (chess.STARTING_FEN, "пешка е два", "е четыре дай задачу дня на маты в один ход"),
        (chess.STARTING_FEN, "конь жэ один", "эф три задача дня на маты в один ход"),
        ("k7/4P3/8/8/8/8/8/4K3 w - - 0 1", "пешка е восемь", "ферзь задача дня"),
    ],
)
def test_pending_clarification_with_daily_mention_never_executes_a_move(
    fen: str, first_phrase: str, second_phrase: str
) -> None:
    board = chess.Board(fen)
    pending = route(first_phrase, board).clarification
    assert pending is not None
    command = route(second_phrase, board, pending=pending)
    assert command.kind is CommandKind.CLARIFY
    assert command.move is None
    assert command.clarification is not None
    assert command.clarification.candidates == ()


@pytest.mark.parametrize(
    "phrase",
    [
        "сколько у меня дней подряд",
        "сколько дней подряд у меня",
        "сколько игроков впереди",
        "сколько человек впереди меня",
        "сколько игроков обгоняют меня",
        "у скольких людей серия длиннее моей",
    ],
)
def test_daily_questions_about_players_and_days(phrase: str) -> None:
    request = route(phrase).puzzle
    assert request and request.question is PuzzleQuestion.DAILY_STREAK


@pytest.mark.parametrize(
    "phrase",
    [
        "не подсказывай",
        "нет, не подсказывай",
        "не хочу подсказку",
        "не надо подсказывать",
        "нет, не нужна подсказка",
        "не надо мне подсказывать",
        "не давай подсказок",
        "не давай мне подсказку",
        "не хочу решение задачи",
        "не показывай решение задачи дня",
        "не надо решение",
        "не надо показывать решение",
    ],
)
def test_decline_only_answers_the_pending_puzzle_help_question(phrase: str) -> None:
    command = route(phrase, chess.Board())
    assert command.puzzle is None
    assert command.training is None
    assert confirmation_answer(phrase, CommandKind.PUZZLE, puzzle_help=True) is False
    assert confirmation_answer(phrase, CommandKind.PUZZLE) is None
    assert confirmation_answer(phrase, CommandKind.RESIGN) is None


@pytest.mark.parametrize(
    "phrase", ["не хочу задачу дня", "не открывай задачу дня", "не хочу следующую задачу", "не реши задачу"]
)
def test_negated_requests_do_not_open_puzzles(phrase: str) -> None:
    assert route(phrase, chess.Board()).puzzle is None


@pytest.mark.parametrize(
    ("phrase", "question"),
    [
        ("реши задачу", PuzzleQuestion.START),
        ("алиса реши задачу", PuzzleQuestion.START),
        ("реши пожалуйста задачу", PuzzleQuestion.START),
        ("реши задачу дня", PuzzleQuestion.DAILY),
        ("алиса реши задачу дня", PuzzleQuestion.DAILY),
        ("реши мат в 1 ход задачу дня", PuzzleQuestion.DAILY),
        ("реши сегодняшнюю задачу", PuzzleQuestion.DAILY),
    ],
)
def test_imperative_solve_phrases_route_as_ambiguous_in_puzzle(phrase: str, question: PuzzleQuestion) -> None:
    for board in (None, chess.Board()):
        command = route(phrase, board)
        assert command.kind is CommandKind.PUZZLE
        assert command.puzzle is not None
        assert command.puzzle.question is question
        assert command.puzzle.ambiguous_in_puzzle is True


@pytest.mark.parametrize(
    ("phrase", "kind"),
    [
        ("следующая задача", PuzzleQuestion.NEXT),
        ("дай задачу на мат в два хода", PuzzleQuestion.START),
        ("повтори задачу дня", PuzzleQuestion.DAILY),
        ("повтори сегодняшнюю задачу", PuzzleQuestion.DAILY),
        ("не хочу подсказку, покажи решение", PuzzleQuestion.SOLUTION),
        ("не надо решение, следующую задачу", PuzzleQuestion.NEXT),
    ],
)
def test_daily_words_do_not_override_specific_commands(phrase: str, kind: PuzzleQuestion) -> None:
    request = route(phrase).puzzle
    assert request and request.question is kind


@pytest.mark.parametrize(
    "phrase",
    [
        "Моя статистика",
        "Какой у меня результат?",
        "Как мои успехи?",
        "Покажи мои достижения",
    ],
)
def test_personal_summary_is_not_a_daily_streak(phrase: str) -> None:
    for board in (None, chess.Board()):
        assert route(phrase, board).kind is CommandKind.RESULTS


@pytest.mark.parametrize(
    "phrase",
    [
        "Моя серия",
        "Какая моя серия?",
        "Какая у меня серия?",
        "Какая у меня сейчас серия?",
        "Назови мою серию",
        "Сколько дней подряд?",
        "Сколько дней я уже играю подряд?",
        "Сколько дней подряд я играю?",
        "Сколько дней я решаю задачи подряд?",
        "Сколько дней подряд я решаю задачи?",
        "Сколько задач я решил подряд?",
        "Сколько я решил задач подряд?",
        "Кто меня опережает?",
        "Кто впереди меня?",
        "Сколько человек меня обогнали?",
        "Сколько игроков обогнали меня?",
    ],
)
def test_voice_variants_for_daily_progress_and_ranking(phrase: str) -> None:
    for board in (None, chess.Board()):
        request = route(phrase, board).puzzle
        assert request and request.question in {PuzzleQuestion.STREAK, PuzzleQuestion.DAILY_STREAK}


@pytest.mark.parametrize(
    "phrase",
    [
        "Какое у меня место?",
        "Какое у меня сейчас место?",
        "Какое место я занимаю?",
        "На каком я месте?",
        "На каком месте я?",
    ],
)
def test_explicit_standing_asks_for_rank(phrase: str) -> None:
    for board in (None, chess.Board()):
        request = route(phrase, board).puzzle
        assert request and request.question is PuzzleQuestion.RANK


@pytest.mark.parametrize(
    "phrase",
    [
        "Сколько задач я решил?",
        "Сколько задач я уже решил?",
        "Сколько я уже решил задач?",
        "Сколько у меня всего решённых задач?",
        "Сколько я решила задач?",
        "Сколько всего задач я решил?",
        "Сколько у меня решённых задач?",
        "Сколько задач решено?",
        "Сколько головоломок я решила?",
    ],
)
def test_solved_count_is_distinct_from_solution_history(phrase: str) -> None:
    for board in (None, chess.Board()):
        request = route(phrase, board).puzzle
        assert request and request.question is PuzzleQuestion.SOLVED_COUNT


@pytest.mark.parametrize(
    "phrase",
    [
        "Сколько ходов я сделал?",
        "Сколько дней я играю в шахматы?",
        "Сколько задач осталось?",
        "Сколько задач я решил вчера?",
        "Кто впереди по материалу?",
        "Какое у меня место в турнире?",
        "Какая у меня серия ходов?",
    ],
)
def test_unrelated_counts_do_not_trigger_personal_or_daily_stats(phrase: str) -> None:
    routed = route(phrase, chess.Board())
    assert routed.kind is not CommandKind.RESULTS
    assert routed.puzzle is None
