"""Whole Alice dialogues over real JSON: screens, restarts, retries and isolation.

The adapter suite checks one request at a time. This module checks what a device
actually does: it carries `user_state_update` and `session_state` forward across
many turns, it re-delivers requests, it comes back in a new session, and it does
all of that next to another player on the same deployment.
"""

from __future__ import annotations

import asyncio

import chess
import pytest
from harness import USER_A, USER_B, AliceSession, FakeEngine, build_client
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from yura_chess.adapters.alice.models import STATE_LIMIT_BYTES, TEXT_LIMIT, TTS_LIMIT

pytestmark = pytest.mark.anyio

# Every request that may change stored state; each is re-delivered in the replay test.
MUTATIONS = (
    "пешка е два е четыре",
    "включи тренера",
    "дай подсказку",
    "конь ж один эф три",
    "говори кратко",
    "уровень двенадцать",
    "дай задачу",
    "выйти из задач",
)


def games_count(database_engine: Engine) -> int:
    with database_engine.begin() as connection:
        return int(connection.execute(text("SELECT COUNT(*) FROM games")).scalar_one())


def stored_moves(database_engine: Engine, game_id: str) -> list[str]:
    with database_engine.begin() as connection:
        rows = connection.execute(
            text("SELECT uci FROM game_moves WHERE game_id = :game ORDER BY ply"),
            {"game": game_id},
        ).all()
    return [row[0] for row in rows]


async def test_a_full_dialogue_holds_together_with_a_screen(
    session_factory: sessionmaker[Session],
) -> None:
    async with build_client(session_factory) as client:
        dialogue = AliceSession(client, "e2e-screen", screen=True)
        opened = await dialogue.say(new=True)
        answers = [opened]
        for command in ("что ты умеешь", "дальше", "выйти из справки", *MUTATIONS):
            answers.append(await dialogue.say(command))

    for body in answers:
        assert body["version"] == "1.0"
        assert body["response"]["text"]
        assert len(body["response"]["text"]) <= TEXT_LIMIT
        tts = body["response"].get("tts")
        assert tts is None or len(tts) <= TTS_LIMIT
        assert len(str(body.get("session_state", {})).encode("utf-8")) <= STATE_LIMIT_BYTES


async def test_the_same_dialogue_says_everything_without_a_screen(
    session_factory: sessionmaker[Session],
) -> None:
    """A voice-only device must lose the picture and nothing else."""
    commands = ("что ты умеешь", "пешка е два е четыре", "какая позиция")
    async with build_client(session_factory) as client:
        with_screen = AliceSession(client, "e2e-with-screen", screen=True)
        without = AliceSession(client, "e2e-without-screen", user_id=USER_B, screen=False)
        await with_screen.say(new=True)
        await without.say(new=True)
        seen = [await with_screen.say(command) for command in commands]
        heard = [await without.say(command) for command in commands]

    assert [body["response"]["text"] for body in seen] == [body["response"]["text"] for body in heard]
    assert all(body["response"].get("card") is None for body in heard)


@pytest.mark.parametrize("utterance", ["повтори еще раз", "еще раз повтори"])
async def test_repeat_again_reads_the_last_reply_without_a_screen_and_is_safe_to_redeliver(
    utterance: str,
    session_factory: sessionmaker[Session],
    database_engine: Engine,
) -> None:
    async with build_client(session_factory) as client:
        dialogue = AliceSession(client, "e2e-repeat-reply", screen=False)
        await dialogue.say(new=True)
        moved = await dialogue.say("пешка е два е четыре")
        game_id = moved["user_state_update"]["game_id"]
        moves = stored_moves(database_engine, game_id)
        assert moves[0] == "e2e4"

        repeated = await dialogue.say(utterance)
        replayed = await dialogue.resend(dialogue.message_id, utterance)

    assert repeated["response"]["text"] == moved["session_state"]["last_reply"]
    assert repeated["response"].get("card") is None
    assert repeated["response"]["end_session"] is False
    assert repeated["session_state"] == moved["session_state"]
    assert dialogue.user_state == moved["user_state_update"]
    assert replayed == repeated
    assert stored_moves(database_engine, game_id) == moves


@pytest.mark.parametrize("screen", [False, True])
@pytest.mark.parametrize(
    ("utterance", "expected"),
    [
        ("включи навык шахматы с юрой", "Навык «Шахматы с Юрой» уже открыт. Ваш ход."),
        ("назад", "Что вернуть: отменить последний ход или продолжить партию?"),
        ("алиса назад", "Что вернуть: отменить последний ход или продолжить партию?"),
    ],
)
async def test_relaunch_and_back_preserve_the_game_on_voice_and_screen(
    screen: bool,
    utterance: str,
    expected: str,
    session_factory: sessionmaker[Session],
    database_engine: Engine,
) -> None:
    async with build_client(session_factory) as client:
        dialogue = AliceSession(client, "e2e-conversation-navigation", screen=screen)
        await dialogue.say(new=True)
        moved = await dialogue.say("пешка е два е четыре")
        game_id = moved["user_state_update"]["game_id"]
        before = stored_moves(database_engine, game_id)
        count_before = games_count(database_engine)

        reply = await dialogue.say(utterance)
        replayed = await dialogue.resend(dialogue.message_id, utterance)

    assert expected in reply["response"]["text"]
    assert reply["response"]["end_session"] is False
    assert dialogue.user_state == moved["user_state_update"]
    assert replayed == reply
    assert stored_moves(database_engine, game_id) == before
    assert games_count(database_engine) == count_before
    if not screen:
        assert reply["response"].get("card") is None


@pytest.mark.parametrize("screen", [False, True])
@pytest.mark.parametrize("utterance", ["ход назад", "Алиса, ход назад"])
async def test_hod_nazad_undoes_consistently_with_or_without_vocative_and_is_idempotent(
    screen: bool,
    utterance: str,
    session_factory: sessionmaker[Session],
    database_engine: Engine,
) -> None:
    async with build_client(session_factory) as client:
        dialogue = AliceSession(client, "e2e-addressed-undo", screen=screen)
        await dialogue.say(new=True)
        first = await dialogue.say("пешка е два е четыре")
        game_id = first["user_state_update"]["game_id"]
        after_first = stored_moves(database_engine, game_id)
        await dialogue.say("конь жэ один эф три")

        undone = await dialogue.say(utterance)
        replayed = await dialogue.resend(dialogue.message_id, utterance)

    assert undone["response"]["text"] == "Один полный ход отменен. Ваш ход."
    assert undone["response"]["end_session"] is False
    assert replayed == undone
    assert stored_moves(database_engine, game_id) == after_first
    if not screen:
        assert undone["response"].get("card") is None


async def test_a_restarted_session_resumes_the_same_game(
    session_factory: sessionmaker[Session],
    database_engine: Engine,
) -> None:
    async with build_client(session_factory) as client:
        first = AliceSession(client, "e2e-restart-1")
        await first.say(new=True)
        moved = await first.say("пешка е два е четыре")
        game_id = moved["user_state_update"]["game_id"]

        # A new session starts with empty state, exactly as a device would.
        second = AliceSession(client, "e2e-restart-2")
        prompted = await second.say(new=True)
        resumed = await second.say("да")

    assert "назовите ход" in prompted["response"]["text"]
    assert resumed["user_state_update"]["game_id"] == game_id
    assert games_count(database_engine) == 1


async def test_voice_difficulty_is_remembered_across_sessions_for_the_same_player(
    session_factory: sessionmaker[Session],
) -> None:
    async with build_client(session_factory) as client:
        first = AliceSession(client, "e2e-level-first", user_id=USER_A)
        initial = await first.say("новая игра уровень семь", new=True)
        await first.say("сдаюсь")
        await first.say("да")
        changed = await first.say("уровень ноль")
        await first.say("говори кратко")
        same_session = await first.say("какой уровень")

        returning = AliceSession(client, "e2e-level-returning", user_id=USER_A)
        reported = await returning.say("какой уровень", new=True)
        next_game = await returning.say("новая игра черными")

        other = AliceSession(client, "e2e-level-other", user_id=USER_B)
        other_game = await other.say("новая игра", new=True)

    assert changed["response"]["text"] == "Уровень 0 сохранен для следующих партий."
    assert same_session["response"]["text"].startswith("Уровень сложности по умолчанию — 0 из 20.")
    assert reported["response"]["text"].startswith("Уровень сложности по умолчанию — 0 из 20.")
    assert "Вы играете черными, уровень 0." in next_game["response"]["text"]
    assert next_game["user_state_update"]["game_id"] != initial["user_state_update"]["game_id"]
    assert "уровень 0." not in other_game["response"]["text"]


async def test_every_mutation_request_is_safe_to_redeliver(
    session_factory: sessionmaker[Session],
    database_engine: Engine,
) -> None:
    """Alice retries a delivery; a retry must answer identically and change nothing."""
    async with build_client(session_factory) as client:
        dialogue = AliceSession(client, "e2e-replay")
        await dialogue.say(new=True)
        first_answers = []
        message_ids = []
        for command in MUTATIONS:
            first_answers.append(await dialogue.say(command))
            message_ids.append(dialogue.message_id)
        game_id = dialogue.user_state["game_id"]
        after_first = stored_moves(database_engine, game_id)

        retries = [
            await dialogue.resend(message_id, command)
            for message_id, command in zip(message_ids, MUTATIONS, strict=True)
        ]

    for first, retry in zip(first_answers, retries, strict=True):
        assert retry["response"]["text"] == first["response"]["text"]
    assert stored_moves(database_engine, game_id) == after_first
    assert games_count(database_engine) == 1


async def test_the_trainer_is_turned_on_and_answers_in_one_confirmed_step(
    session_factory: sessionmaker[Session],
) -> None:
    """A coaching question in an honest game costs one «да», not a second question."""
    async with build_client(session_factory) as client:
        dialogue = AliceSession(client, "e2e-trainer")
        await dialogue.say(new=True)
        offered = await dialogue.say("хорошие ходы")
        message_id = dialogue.message_id
        accepted = await dialogue.say("да")
        retried = await dialogue.resend(dialogue.message_id, "да")

    assert "Включить режим тренера" in offered["response"]["text"]
    assert offered["session_state"]["pending_action"]["kind"] == "training"
    assert "режим тренера" in accepted["response"]["text"]
    assert "pending_action" not in accepted["session_state"]
    assert retried == accepted
    assert message_id != dialogue.message_id


async def test_a_reused_replay_key_with_another_command_changes_nothing(
    session_factory: sessionmaker[Session],
    database_engine: Engine,
) -> None:
    async with build_client(session_factory) as client:
        dialogue = AliceSession(client, "e2e-fingerprint")
        await dialogue.say(new=True)
        moved = await dialogue.say("пешка е два е четыре")
        game_id = moved["user_state_update"]["game_id"]
        before = stored_moves(database_engine, game_id)

        conflicting = await dialogue.resend(dialogue.message_id, "конь ж один эф три")

    assert "Не расслышал" in conflicting["response"]["text"]
    assert conflicting.get("user_state_update") is None
    assert stored_moves(database_engine, game_id) == before


async def test_two_players_never_see_each_other_on_one_deployment(
    session_factory: sessionmaker[Session],
    database_engine: Engine,
) -> None:
    async with build_client(session_factory) as client:
        one = AliceSession(client, "e2e-isolation-a", user_id=USER_A)
        other = AliceSession(client, "e2e-isolation-b", user_id=USER_B)
        await one.say(new=True)
        await other.say(new=True)
        await one.say("пешка е два е четыре")
        await other.say("пешка д два д четыре")
        one_game = one.user_state["game_id"]
        other_game = other.user_state["game_id"]

        # The second player claims the first player's game id.
        other.user_state = dict(other.user_state, game_id=one_game)
        intruded = await other.say("какая позиция")

    assert one_game != other_game
    assert games_count(database_engine) == 2
    assert "e2e4" not in str(intruded)
    assert stored_moves(database_engine, one_game)[0] == "e2e4"
    assert "e2e4" not in stored_moves(database_engine, other_game)


async def test_a_pending_engine_turn_is_finished_by_the_next_request(
    session_factory: sessionmaker[Session],
    database_engine: Engine,
) -> None:
    """The player's move is stored even when the engine cannot answer for it."""
    async with build_client(session_factory, FakeEngine(move_failures=1)) as client:
        dialogue = AliceSession(client, "e2e-pending")
        await dialogue.say(new=True)
        stalled = await dialogue.say("пешка е два е четыре")
        game_id = dialogue.user_state["game_id"]
        stalled_moves = stored_moves(database_engine, game_id)

        recovered = await dialogue.say("продолжить")

    assert stalled["response"]["text"]
    assert stalled_moves == ["e2e4"]
    assert recovered["response"]["text"]
    assert len(stored_moves(database_engine, game_id)) == 2


async def test_a_slow_engine_answers_inside_the_platform_deadline(
    session_factory: sessionmaker[Session],
) -> None:
    engine = FakeEngine(move_delay=0.5)
    async with build_client(session_factory, engine, deadline=0.2) as client:
        dialogue = AliceSession(client, "e2e-deadline")
        await dialogue.say(new=True)
        timed_out = await dialogue.say("пешка е два е четыре")

        # The move survived the timeout; the retry finishes the engine's reply.
        finished = await dialogue.say("продолжаем")

    assert "чуть больше времени" in timed_out["response"]["text"]
    assert finished["response"]["text"]


async def test_parallel_dialogues_stay_consistent_under_a_busy_engine(
    session_factory: sessionmaker[Session],
    database_engine: Engine,
) -> None:
    """More callers than the pool can serve must not lose a single player move."""
    engine = FakeEngine(move_delay=0.05)
    async with build_client(session_factory, engine) as client:
        dialogues = [AliceSession(client, f"e2e-parallel-{index}", user_id=f"e2e-user-{index}") for index in range(6)]
        await asyncio.gather(*(dialogue.say(new=True) for dialogue in dialogues))
        await asyncio.gather(*(dialogue.say("пешка е два е четыре") for dialogue in dialogues))

    assert games_count(database_engine) == len(dialogues)
    for dialogue in dialogues:
        moves = stored_moves(database_engine, dialogue.user_state["game_id"])
        assert moves[0] == "e2e4"
        board = chess.Board()
        for move in moves:
            board.push(chess.Move.from_uci(move))
