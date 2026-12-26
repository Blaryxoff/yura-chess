"""Alice webhook: protocol in, `GameService` out.

The adapter holds no chess logic. It pseudonymises the caller, turns the Alice
request triple into the replay key, checks that the `game_id` carried by the
client really belongs to this caller, and keeps the whole answer inside the
platform deadline. Which command an utterance means is decided by the injected
interpreter, not here.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
from dataclasses import asdict, replace
from hashlib import sha256
from time import monotonic
from typing import Literal

from fastapi import APIRouter
from fastapi import Request as HttpRequest
from pydantic import SecretStr

from yura_chess.adapters.alice.models import (
    CARD_TITLE_LIMIT,
    STATE_LIMIT_BYTES,
    TEXT_LIMIT,
    TTS_LIMIT,
    AliceRequest,
    AliceResponse,
    BigImageCard,
    CardHeader,
    CardItem,
    ClarificationState,
    ConversationSessionState,
    GameStateUpdate,
    HelpSessionState,
    ItemsListCard,
    PendingActionState,
    RematchState,
    ResponseBody,
    ResponseButton,
    TrainingState,
)
from yura_chess.adapters.yandex_images import BoardImageService
from yura_chess.application.command_router import (
    CommandKind,
    PendingClarification,
    PendingPuzzleAction,
    PuzzleQuestion,
    RematchColor,
    RematchRequest,
    ReviewQuestion,
    ReviewRequest,
    TrainingQuestion,
    TrainingRequest,
)
from yura_chess.application.conversation import (
    STUCK_TURNS_BEFORE_EXAMPLE,
    ConversationReply,
    ConversationService,
    ConversationState,
    PendingAction,
)
from yura_chess.application.game_service import RequestContext
from yura_chess.application.player_identity import UnidentifiedRequestError, owner_key, traffic_source
from yura_chess.domain.results import TurnResult, TurnStatus
from yura_chess.presentation import help_speech
from yura_chess.presentation.feedback_speech import REVIEW_BUTTON_TITLE, REVIEW_BUTTON_URL, REVIEW_PROMPT
from yura_chess.presentation.move_speech import SoundEvent
from yura_chess.presentation.response_composer import (
    CARD_DESCRIPTION_LIMIT,
    CARD_ITEMS_LIMIT,
    BoardCard,
    TextCard,
    compose_board_card,
)
from yura_chess.settings import Settings
from yura_chess.storage.game_repository import (
    PendingTurnConflictError,
    PendingTurnMismatchError,
    ReplayFingerprintConflictError,
    RevisionConflictError,
)
from yura_chess.storage.models import FINGERPRINT_LENGTH
from yura_chess.storage.puzzle_repository import PuzzleAttemptRevisionConflictError
from yura_chess.storage.review_repository import ReviewRevisionConflictError

logger = logging.getLogger(__name__)

# What the card path leaves the webhook for serialising the answer it already has.
CARD_DEADLINE_MARGIN_SECONDS = 0.2
REVIEW_PROMPT_TEXT = REVIEW_PROMPT.text
DAILY_BUTTON_TITLE = "Задача дня"

# The two speech directives the presentation layer emits; each is atomic to Alice.
_MARKUP = re.compile(r'<speaker audio="[^"]*">|sil <\[\d+\]>')


ALICE_WEBHOOK_PATH = "/webhooks/alice"
# Where the Dialogs console pointed before the move to the project's own domain.
# Kept indefinitely: a live skill must not depend on the console being edited in
# step with a deploy, and the old address is published in several places.
LEGACY_ALICE_WEBHOOK_PATH = "/alice/webhook"


def build_router() -> APIRouter:
    router = APIRouter(tags=["alice"])

    @router.post(ALICE_WEBHOOK_PATH, response_model=AliceResponse, response_model_exclude_none=True)
    @router.post(LEGACY_ALICE_WEBHOOK_PATH, response_model=AliceResponse, response_model_exclude_none=True)
    async def webhook(payload: AliceRequest, http_request: HttpRequest) -> AliceResponse:
        settings = http_request.app.state.settings
        conversation = ConversationService(
            http_request.app.state.session_factory,
            http_request.app.state.engine_pool,
            settings,
            review_precomputer=getattr(http_request.app.state, "review_precomputer", None),
        )
        images: BoardImageService | None = getattr(http_request.app.state, "board_images", None)
        started = monotonic()
        try:
            async with asyncio.timeout(settings.webhook_deadline_seconds):
                if not _skill_id_matches(settings, payload):
                    return _plain(payload, "Не удалось определить пользователя. Попробуйте открыть навык ещё раз.")
                response, reply, owner, context = await _handle(
                    payload,
                    conversation,
                    settings.identity_salt,
                    deadline=started + settings.webhook_deadline_seconds,
                )
                review_prompt_moment = reply is not None and _review_prompt_moment(payload, reply)
                # The answer is already complete; the card is added only if the
                # rest of the budget can pay for it.
                remaining = settings.webhook_deadline_seconds - (monotonic() - started)
                card = _card_for(reply, payload.has_screen)
                response = await _attach_card(response, card, images, remaining)
                if reply is not None and reply.review_requested and payload.has_screen:
                    _attach_review_button(response)
                if owner is not None and context is not None:
                    turn = reply.turn if reply is not None else None
                    try:
                        game_id = turn.game_id if turn is not None else _response_game_id(response)
                        response_payload = response.model_dump_json(exclude_none=True)
                        review_prompt_payload: str | None = None
                        if review_prompt_moment:
                            prompted_response = _attach_review_prompt(
                                response.model_copy(deep=True), payload.has_screen
                            )
                            review_prompt_payload = prompted_response.model_dump_json(exclude_none=True)
                        daily_nudge_payload: str | None = None
                        daily_nudge_placement: str | None = None
                        today_msk = None
                        today_daily_id: str | None = None
                        fallback_payload: str | None = None
                        if reply is not None and reply.variant is not None:
                            variant_reply = replace(
                                reply,
                                speech=reply.variant.speech,
                                state=replace(
                                    reply.state, last_reply=reply.variant.last_reply or reply.state.last_reply
                                ),
                            )
                            variant_response = _compose(payload, variant_reply, settings.identity_salt)
                            variant_response.response.card = response.response.card
                            if reply.review_requested and payload.has_screen:
                                _attach_review_button(variant_response)
                            if reply.variant.daily_placement is not None:
                                if payload.has_screen:
                                    _attach_daily_button(variant_response)
                                daily_nudge_payload = variant_response.model_dump_json(exclude_none=True)
                                daily_nudge_placement = reply.variant.daily_placement
                                today_msk, today_daily_id = conversation.today_daily_target()
                            else:
                                fallback_payload = variant_response.model_dump_json(exclude_none=True)
                        chosen_payload = conversation.store_response_with_prompts(
                            owner,
                            context,
                            response_payload,
                            game_id,
                            review_requested=reply is not None and reply.review_requested,
                            review_prompt_payload=review_prompt_payload,
                            daily_nudge_payload=daily_nudge_payload,
                            daily_nudge_placement=daily_nudge_placement,
                            today_msk=today_msk,
                            today_daily_id=today_daily_id,
                            fallback_payload=fallback_payload,
                        )
                        if chosen_payload != response_payload:
                            response = AliceResponse.model_validate_json(chosen_payload)
                    except Exception:  # noqa: BLE001 - the answer and chess mutation already succeeded
                        logger.warning("alice replay response cache write failed", exc_info=True)
                return response
        except TimeoutError:
            # Whatever was committed stays committed; the next request resumes it.
            logger.warning("alice request exceeded the webhook deadline", extra={"session": payload.session.session_id})
            return _plain(payload, "Мне нужно чуть больше времени. Скажите «продолжаем».")
        except Exception:  # noqa: BLE001 - Alice renders a 500 as a broken skill instead of speech
            logger.exception("alice request failed", extra={"session": payload.session.session_id})
            return _plain(payload, "Что-то пошло не так. Повторите, пожалуйста.")

    return router


def _review_prompt_moment(payload: AliceRequest, reply: ConversationReply) -> bool:
    if reply.end_session:
        return False
    turn = reply.turn
    if turn is not None and not turn.replayed and turn.status is TurnStatus.GAME_OVER:
        return turn.outcome is not None
    return reply.sound is SoundEvent.SUCCESS


def _attach_review_button(response: AliceResponse) -> None:
    response.response.buttons = [
        ResponseButton(title=REVIEW_BUTTON_TITLE, url=REVIEW_BUTTON_URL, hide=True),
        *(response.response.buttons or []),
    ]


def _attach_daily_button(response: AliceResponse) -> None:
    response.response.buttons = [
        ResponseButton(title=DAILY_BUTTON_TITLE, hide=True),
        *(response.response.buttons or []),
    ]


def _attach_review_prompt(response: AliceResponse, has_screen: bool = True) -> AliceResponse:
    text = response.response.text
    spoken = response.response.tts or text
    response.response.text = _append_review_prompt(text, TEXT_LIMIT)
    prompted_spoken = _append_review_prompt(spoken, TTS_LIMIT, tts=True)
    response.response.tts = prompted_spoken if prompted_spoken != response.response.text else None
    if has_screen:
        _attach_review_button(response)
    return response


def _append_review_prompt(text: str, limit: int, *, tts: bool = False) -> str:
    prompt = REVIEW_PROMPT.spoken() if tts else REVIEW_PROMPT.text
    prefix_limit = limit - len(prompt) - 1
    prefix = _clip_tts(text, prefix_limit) if tts else _clip(text, prefix_limit)
    return f"{prefix} {prompt}"


async def _handle(
    payload: AliceRequest,
    conversation: ConversationService,
    salt: SecretStr,
    *,
    deadline: float | None = None,
) -> tuple[AliceResponse, ConversationReply | None, str | None, RequestContext | None]:
    if payload.request.command.strip().casefold() == "ping":
        return _plain(payload, "pong"), None, None, None
    try:
        owner = owner_key(salt, payload.user_id, payload.application_id)
    except UnidentifiedRequestError:
        # Without an identifier there is no owner, and without an owner no game
        # may be read or written.
        return (
            _plain(payload, "Не удалось определить пользователя. Попробуйте открыть навык ещё раз."),
            None,
            None,
            None,
        )

    context = RequestContext(
        skill_id=payload.session.skill_id,
        session_id=payload.session.session_id,
        message_id=str(payload.session.message_id),
        fingerprint=_fingerprint(payload),
        is_new_session=payload.session.new,
        timezone=payload.meta.timezone,
        traffic_source=traffic_source(payload.user_id, payload.session.session_id, payload.request.command),
    )
    try:
        cached = conversation.cached_response(owner, context)
        if cached is not None:
            return AliceResponse.model_validate_json(cached), None, owner, context
        reply = await conversation.handle(
            owner,
            payload.request.command,
            context,
            _conversation_state(payload, salt),
            deadline=deadline,
        )
    except ReplayFingerprintConflictError:
        # Same replay key, different request: answer without touching the game.
        return _plain(payload, "Не расслышал. Повторите, пожалуйста."), None, None, None
    except (
        RevisionConflictError,
        PendingTurnConflictError,
        PendingTurnMismatchError,
        ReviewRevisionConflictError,
        PuzzleAttemptRevisionConflictError,
    ):
        logger.info("concurrent alice request lost an optimistic-lock race")
        return _plain(payload, "Позиция уже изменилась. Повторите команду, пожалуйста."), None, None, None
    except LookupError:
        # A foreign or stale game_id must not reveal whether that game exists.
        reply = await conversation.handle(owner, "", context, ConversationState())

    return _compose(payload, reply, salt), reply, owner, context


def _response_game_id(response: AliceResponse) -> str | None:
    if response.user_state_update is not None:
        return response.user_state_update.game_id
    if response.session_state is not None:
        return response.session_state.game_id
    return None


def _card_for(reply: ConversationReply | None, has_screen: bool) -> BoardCard | TextCard | None:
    """The picture or listing this answer may show; a voice-only device gets none."""
    if reply is None or not has_screen:
        return None
    if reply.card is not None:
        return reply.card
    if reply.turn is None:
        return None
    orientation = reply.preferences.orientation_for(reply.turn.player_color) if reply.preferences else None
    return compose_board_card(reply.turn, has_screen, orientation)


def _text_card(card: TextCard) -> ItemsListCard:
    return ItemsListCard(
        header=CardHeader(text=_clip(card.header, CARD_TITLE_LIMIT)),
        items=[CardItem(description=_clip(item, CARD_DESCRIPTION_LIMIT)) for item in card.items[:CARD_ITEMS_LIMIT]],
    )


async def _attach_card(
    response: AliceResponse,
    card: BoardCard | TextCard | None,
    images: BoardImageService | None,
    remaining_seconds: float,
) -> AliceResponse:
    """Add the board picture when there is a screen, an image service and time left."""
    if card is None:
        return response
    if isinstance(card, TextCard):
        if card.items:
            response.response.card = _text_card(card)
        return response
    if images is None:
        return response
    try:
        # A slow upload must expire before the webhook does, or a card that never
        # arrives would cost the player the move reply that is already composed.
        async with asyncio.timeout(remaining_seconds - CARD_DEADLINE_MARGIN_SECONDS):
            image_id = await images.image_id_for(card.position_hash, card.render, remaining_seconds)
    except Exception as error:  # noqa: BLE001 - the card is never worth failing the answer for
        logger.warning("board card skipped", extra={"error": type(error).__name__})
        return response
    if image_id is None:
        return response
    response.response.card = BigImageCard(image_id=image_id, title=_clip(card.title, CARD_TITLE_LIMIT))
    return response


def _claimed_game_id(payload: AliceRequest) -> str | None:
    """The game the client claims to own; ownership itself is checked in the service."""
    game_id = payload.state.user.get("game_id") or payload.state.session.get("game_id")
    return game_id if isinstance(game_id, str) and game_id else None


def _fingerprint(payload: AliceRequest) -> str:
    """Digest of the fields that decide what the request does.

    A retry of the same delivery reproduces them exactly; a different utterance
    or a different claimed game under the same replay key does not.
    """
    significant = json.dumps(
        {
            "command": payload.request.command,
            "original_utterance": payload.request.original_utterance,
            "type": payload.request.type,
            "new": payload.session.new,
            "game_id": _claimed_game_id(payload),
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return sha256(significant.encode("utf-8")).hexdigest()[:FINGERPRINT_LENGTH]


def _compose(payload: AliceRequest, reply: ConversationReply, salt: SecretStr) -> AliceResponse:
    text, pronunciation = reply.speech.text, reply.speech.tts
    return AliceResponse(
        response=ResponseBody(
            text=_clip(text, TEXT_LIMIT),
            # A separate `tts` is sent only when it differs from the display text.
            tts=_clip_tts(pronunciation) if pronunciation is not None and pronunciation != text else None,
            end_session=reply.end_session,
        ),
        user_state_update=_state_update(reply.turn),
        session_state=None if reply.end_session else _session_state_update(reply.state, payload, salt),
        version=payload.version,
    )


def _skill_id_matches(settings: Settings, payload: AliceRequest) -> bool:
    return settings.yandex_skill_id is None or payload.session.skill_id == settings.yandex_skill_id


def _plain(payload: AliceRequest, text: str) -> AliceResponse:
    """An answer that carries no game state, used when none may be disclosed."""
    return AliceResponse(
        response=ResponseBody(text=_clip(text, TEXT_LIMIT), end_session=False),
        version=payload.version,
    )


def _state_update(result: TurnResult | None) -> GameStateUpdate | None:
    if result is None:
        return None
    update = GameStateUpdate(game_id=result.game_id, revision=result.revision)
    if len(update.model_dump_json().encode("utf-8")) > STATE_LIMIT_BYTES:
        return None
    return update


_PENDING_KINDS: dict[
    CommandKind,
    Literal["new_game", "resign", "continue", "rematch", "review", "puzzle", "exit_confirm", "training"],
] = {
    CommandKind.NEW_GAME: "new_game",
    CommandKind.RESIGN: "resign",
    CommandKind.CONTINUE: "continue",
    CommandKind.REMATCH: "rematch",
    CommandKind.REVIEW: "review",
    CommandKind.PUZZLE: "puzzle",
    CommandKind.EXIT_CONFIRM: "exit_confirm",
    CommandKind.TRAINING: "training",
}


def _pending_action(
    raw: object,
    payload: AliceRequest | None = None,
    salt: SecretStr | None = None,
) -> PendingAction | None:
    """Restore a confirmation the client is answering; anything unknown is dropped.

    A confirmation must come back as the very action that was asked about:
    reading an unrecognised kind as a plain «продолжить» would silently answer
    «да» to a different question than the one the player heard.
    """
    if not isinstance(raw, dict):
        return None
    kind = raw.get("kind")
    utterance = raw.get("utterance")
    if not isinstance(kind, str) or not isinstance(utterance, str):
        return None
    try:
        command = CommandKind(kind)
    except ValueError:
        return None
    if command not in _PENDING_KINDS:
        return None
    rematch_raw = raw.get("rematch")
    rematch = None
    if isinstance(rematch_raw, dict):
        color_raw = rematch_raw.get("color")
        try:
            color = RematchColor(color_raw) if isinstance(color_raw, str) else RematchColor.SAME
        except ValueError:
            color = RematchColor.SAME
        rematch = RematchRequest(color=color, harder=rematch_raw.get("harder") is True)
    review_raw = raw.get("review")
    review = None
    if isinstance(review_raw, str):
        try:
            review = ReviewRequest(ReviewQuestion(review_raw))
        except ValueError:
            review = None
    training_raw = raw.get("training")
    training = None
    if isinstance(training_raw, dict):
        question_raw = training_raw.get("question")
        move_text = training_raw.get("move_text")
        try:
            training = TrainingRequest(
                TrainingQuestion(question_raw) if isinstance(question_raw, str) else TrainingQuestion.HINT,
                move_text=move_text[:255] if isinstance(move_text, str) else None,
            )
        except ValueError:
            training = None
    puzzle_action = None
    action_raw = raw.get("puzzle_action")
    if action_raw is not None:
        if command is not CommandKind.PUZZLE or not isinstance(action_raw, dict):
            return None
        question = action_raw.get("question")
        puzzle_id = action_raw.get("puzzle_id")
        revision = action_raw.get("revision")
        if (
            question not in (PuzzleQuestion.HINT, PuzzleQuestion.SOLUTION, PuzzleQuestion.DAILY)
            or not isinstance(puzzle_id, str)
            or len(puzzle_id) > 16
            or type(revision) is not int
            or revision < 1
        ):
            return None
        puzzle_action = PendingPuzzleAction(PuzzleQuestion(question), puzzle_id, revision)
    pending = PendingAction(
        command, utterance[:255], rematch=rematch, review=review, training=training, puzzle_action=puzzle_action
    )
    if payload is not None and salt is not None:
        expected_message_id = raw.get("expected_message_id")
        signature = raw.get("signature")
        if expected_message_id != payload.session.message_id or not isinstance(signature, str):
            return None
        expected = _pending_signature(pending, payload.session.session_id, expected_message_id, salt)
        if not hmac.compare_digest(signature, expected):
            return None
    return pending


def _conversation_state(payload: AliceRequest, salt: SecretStr | None = None) -> ConversationState:
    raw = payload.state.session
    clarification_raw = raw.get("clarification")
    clarification = None
    if isinstance(clarification_raw, dict):
        heard = clarification_raw.get("heard")
        candidates = clarification_raw.get("candidates", [])
        if isinstance(heard, str) and isinstance(candidates, list):
            # Every candidate is a move phrase this skill produced; anything
            # else in the client state is foreign input and is not carried on.
            clarification = PendingClarification(
                heard[:255],
                tuple(item[:64] for item in candidates[:16] if isinstance(item, str)),
            )
    pending_action = (
        _pending_action(raw.get("pending_action"), payload, salt)
        if salt is not None
        else _pending_action(raw.get("pending_action"))
    )
    last_heard_raw = raw.get("last_heard")
    last_reply_raw = raw.get("last_reply")
    page = raw.get("position_page", 0)
    stuck = raw.get("stuck_turns", 0)
    action_raw = raw.get("help")
    help_state = None
    if isinstance(action_raw, dict):
        topic = action_raw.get("topic")
        help_page = action_raw.get("page", 0)
        help_state = help_speech.restore(
            topic if isinstance(topic, str) else None,
            help_page if isinstance(help_page, int) else 0,
        )
    review_question_raw = raw.get("review_question")
    review_question: ReviewQuestion | None = None
    if isinstance(review_question_raw, str):
        try:
            candidate_question = ReviewQuestion(review_question_raw)
        except ValueError:
            candidate_question = None
        if candidate_question in {
            ReviewQuestion.SUMMARY,
            ReviewQuestion.MISTAKE_COUNT,
            ReviewQuestion.TURNING_POINT,
            ReviewQuestion.MAIN_MISTAKE,
        }:
            review_question = candidate_question
    review_game_id_raw = raw.get("review_game_id")
    session_game_id_raw = raw.get("game_id")
    if review_question is None:
        review_game_id = None
    elif isinstance(review_game_id_raw, str) and review_game_id_raw:
        review_game_id = review_game_id_raw
    elif isinstance(session_game_id_raw, str) and session_game_id_raw:
        # Never inherit payload.state.user.game_id: bind the question to the session's reviewed game.
        review_game_id = session_game_id_raw
    else:
        review_game_id = None
        review_question = None
    return ConversationState(
        game_id=_claimed_game_id(payload),
        revision=raw.get("revision") if isinstance(raw.get("revision"), int) else None,
        last_heard=last_heard_raw[:255] if isinstance(last_heard_raw, str) else None,
        last_reply=last_reply_raw[:512] if isinstance(last_reply_raw, str) else None,
        clarification=clarification,
        pending_action=pending_action,
        position_page=page if isinstance(page, int) and 0 <= page <= 3 else 0,
        help=help_state,
        reviewing=raw.get("reviewing") is True,
        review_question=review_question,
        review_game_id=review_game_id,
        stuck_turns=stuck if type(stuck) is int and 0 <= stuck <= STUCK_TURNS_BEFORE_EXAMPLE else 0,
    )


def _session_state_update(
    state: ConversationState,
    payload: AliceRequest | None = None,
    salt: SecretStr | None = None,
) -> ConversationSessionState:
    clarification = (
        ClarificationState(
            heard=state.clarification.heard[:255],
            candidates=[candidate[:64] for candidate in state.clarification.candidates[:16]],
        )
        if state.clarification is not None
        else None
    )
    pending_action = None
    if state.pending_action is not None:
        pending = state.pending_action
        kind = _PENDING_KINDS.get(pending.kind)
        if kind is not None:
            expected_message_id = payload.session.message_id + 1 if payload is not None and salt is not None else None
            pending_action = PendingActionState(
                kind=kind,
                utterance=pending.utterance[:255],
                rematch=(
                    RematchState(color=pending.rematch.color, harder=pending.rematch.harder)
                    if pending.rematch is not None
                    else None
                ),
                review=pending.review.question if pending.review is not None else None,
                training=(
                    TrainingState(question=pending.training.question, move_text=_clipped_move_text(pending.training))
                    if pending.training is not None
                    else None
                ),
                puzzle_action=pending.puzzle_action,
                expected_message_id=expected_message_id,
                signature=(
                    _pending_signature(pending, payload.session.session_id, expected_message_id, salt)
                    if payload is not None and salt is not None and expected_message_id is not None
                    else None
                ),
            )
    session_state = ConversationSessionState(
        game_id=state.game_id,
        revision=state.revision,
        last_heard=state.last_heard[:255] if state.last_heard else None,
        last_reply=state.last_reply[:512] if state.last_reply else None,
        clarification=clarification,
        pending_action=pending_action,
        position_page=max(0, min(state.position_page, 3)),
        help=HelpSessionState(topic=state.help.topic, page=state.help.page) if state.help is not None else None,
        reviewing=state.reviewing,
        review_question=state.review_question,
        review_game_id=state.review_game_id if state.review_question is not None else None,
        stuck_turns=max(0, min(state.stuck_turns, STUCK_TURNS_BEFORE_EXAMPLE)),
    )
    return _within_state_limit(session_state)


def _within_state_limit(state: ConversationSessionState) -> ConversationSessionState:
    """Drop the repeatable parts first; navigation must survive the size limit.

    Losing `last_reply` costs a repeat, losing the candidates costs a
    clarification — losing the game id would lose the game.
    """
    for stripped in (state, state.model_copy(update={"last_reply": None})):
        if len(stripped.model_dump_json(exclude_none=True).encode("utf-8")) <= STATE_LIMIT_BYTES:
            return stripped
    fallback = state.model_copy(update={"last_reply": None, "clarification": None, "pending_action": None})
    if len(fallback.model_dump_json(exclude_none=True).encode("utf-8")) <= STATE_LIMIT_BYTES:
        return fallback
    if fallback.last_heard:
        low, high, best = 0, len(fallback.last_heard), ""
        while low <= high:
            middle = (low + high) // 2
            candidate = fallback.model_copy(update={"last_heard": fallback.last_heard[:middle] or None})
            if len(candidate.model_dump_json(exclude_none=True).encode("utf-8")) <= STATE_LIMIT_BYTES:
                best = fallback.last_heard[:middle]
                low = middle + 1
            else:
                high = middle - 1
        fitted = fallback.model_copy(update={"last_heard": best or None})
        if len(fitted.model_dump_json(exclude_none=True).encode("utf-8")) <= STATE_LIMIT_BYTES:
            return fitted
    navigation = fallback.model_copy(
        update={
            "last_heard": None,
            "help": None,
            "position_page": 0,
            "reviewing": False,
            "review_question": None,
            "review_game_id": None,
        }
    )
    if len(navigation.model_dump_json(exclude_none=True).encode("utf-8")) <= STATE_LIMIT_BYTES:
        return navigation
    return ConversationSessionState(game_id=state.game_id, revision=state.revision)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _clip_tts(pronunciation: str, limit: int = TTS_LIMIT) -> str:
    """Clip the pronunciation without leaving half a markup directive behind.

    Alice reads a broken `<speaker audio="dialogs-uplo` or `sil <[40` aloud, so a
    cut landing inside one is moved back to where that directive starts.
    """
    if len(pronunciation) <= limit:
        return pronunciation
    cut = limit - 1
    for directive in _MARKUP.finditer(pronunciation):
        if directive.start() < cut < directive.end():
            cut = directive.start()
            break
    return pronunciation[:cut] + "…"


def _clipped_move_text(training: TrainingRequest) -> str | None:
    return training.move_text[:255] if training.move_text is not None else None


def _pending_signature(
    pending: PendingAction,
    session_id: str,
    expected_message_id: int,
    salt: SecretStr,
) -> str:
    # An absent field is omitted rather than signed as null, so a confirmation issued before it existed still verifies.
    signed: dict[str, object] = {
        "kind": pending.kind.value,
        "utterance": pending.utterance[:255],
        "rematch": (
            {"color": pending.rematch.color.value, "harder": pending.rematch.harder}
            if pending.rematch is not None
            else None
        ),
        "review": pending.review.question.value if pending.review is not None else None,
        "session_id": session_id,
        "expected_message_id": expected_message_id,
    }
    if pending.puzzle_action is not None:
        signed["puzzle_action"] = asdict(pending.puzzle_action)
    if pending.training is not None:
        signed["training"] = {
            "question": pending.training.question.value,
            "move_text": _clipped_move_text(pending.training),
        }
    body = json.dumps(signed, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hmac.new(salt.get_secret_value().encode("utf-8"), body.encode("utf-8"), sha256).hexdigest()
