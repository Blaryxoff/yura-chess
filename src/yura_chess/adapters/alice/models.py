"""Alice protocol schema — only the fields this skill actually reads or sends.

Unknown fields are ignored rather than rejected: the platform adds fields over
time, and a skill that fails validation on them stops answering users.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from yura_chess.application.command_router import PendingPuzzleAction, RematchColor, ReviewQuestion, TrainingQuestion
from yura_chess.presentation.help_speech import HelpTopic
from yura_chess.presentation.response_composer import CARD_DESCRIPTION_LIMIT, CARD_ITEMS_LIMIT

# Platform limits for a single response.
TEXT_LIMIT = 1024
TTS_LIMIT = 1024
STATE_LIMIT_BYTES = 1024
CARD_TITLE_LIMIT = 128

# `request_replays` stores the replay key in CHAR/VARCHAR(64) columns.
IDENTIFIER_LIMIT = 64


class _AliceModel(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Interfaces(_AliceModel):
    screen: dict[str, Any] | None = None


class Meta(_AliceModel):
    locale: str | None = None
    timezone: str | None = None
    interfaces: Interfaces = Field(default_factory=Interfaces)


class User(_AliceModel):
    user_id: str


class Application(_AliceModel):
    application_id: str


class Session(_AliceModel):
    message_id: int = Field(ge=0)
    session_id: str = Field(min_length=1, max_length=IDENTIFIER_LIMIT)
    skill_id: str = Field(min_length=1, max_length=IDENTIFIER_LIMIT)
    new: bool = False
    user: User | None = None
    application: Application | None = None


class Request(_AliceModel):
    command: str = ""
    original_utterance: str = ""
    type: str = "SimpleUtterance"


class State(_AliceModel):
    user: dict[str, Any] = Field(default_factory=dict)
    session: dict[str, Any] = Field(default_factory=dict)


class AliceRequest(_AliceModel):
    meta: Meta = Field(default_factory=Meta)
    session: Session
    request: Request = Field(default_factory=Request)
    state: State = Field(default_factory=State)
    version: str

    @property
    def has_screen(self) -> bool:
        return self.meta.interfaces.screen is not None

    @property
    def user_id(self) -> str | None:
        return self.session.user.user_id if self.session.user else None

    @property
    def application_id(self) -> str | None:
        return self.session.application.application_id if self.session.application else None


class BigImageCard(_AliceModel):
    """The single-image card; sent only to a device that has a screen."""

    type: Literal["BigImage"] = "BigImage"
    image_id: str
    title: str | None = Field(default=None, max_length=CARD_TITLE_LIMIT)


class CardHeader(_AliceModel):
    text: str = Field(max_length=CARD_TITLE_LIMIT)


class CardItem(_AliceModel):
    """One line of an `ItemsList`; `image_id` is not required for this card type."""

    title: str | None = Field(default=None, max_length=CARD_TITLE_LIMIT)
    description: str | None = Field(default=None, max_length=CARD_DESCRIPTION_LIMIT)


class ItemsListCard(_AliceModel):
    """A text card that repeats what was said; never the only place to read it."""

    type: Literal["ItemsList"] = "ItemsList"
    header: CardHeader
    items: list[CardItem] = Field(min_length=1, max_length=CARD_ITEMS_LIMIT)


class ResponseButton(_AliceModel):
    title: str = Field(max_length=64)
    url: str | None = Field(default=None, max_length=1024)
    hide: bool = True


class ResponseBody(_AliceModel):
    text: str
    tts: str | None = None
    card: BigImageCard | ItemsListCard | None = Field(default=None, discriminator="type")
    buttons: list[ResponseButton] | None = None
    end_session: bool = False


class GameStateUpdate(_AliceModel):
    """The only thing kept on the client: which game, and how far it has come."""

    game_id: str
    revision: int


class ClarificationState(_AliceModel):
    heard: str = Field(max_length=255)
    candidates: list[Annotated[str, Field(max_length=64)]] = Field(default_factory=list, max_length=16)


class RematchState(_AliceModel):
    color: RematchColor = RematchColor.SAME
    harder: bool = False


class TrainingState(_AliceModel):
    question: TrainingQuestion
    # A preview keeps the move it was asked about; the question alone cannot name it.
    move_text: str | None = Field(default=None, max_length=255)


class PendingActionState(_AliceModel):
    kind: Literal["new_game", "resign", "continue", "rematch", "review", "puzzle", "exit_confirm", "training"]
    utterance: str = Field(max_length=255)
    # A rematch and a review question keep what was asked for; re-reading the
    # utterance after the confirmation would lose it.
    rematch: RematchState | None = None
    review: ReviewQuestion | None = None
    training: TrainingState | None = None
    puzzle_action: PendingPuzzleAction | None = None
    expected_message_id: int | None = Field(default=None, ge=0)
    signature: str | None = Field(default=None, min_length=64, max_length=64)


class HelpSessionState(_AliceModel):
    """Where the open help stopped reading; absent as soon as help closes."""

    topic: HelpTopic | None = None
    page: int = Field(default=0, ge=0)


class ConversationSessionState(_AliceModel):
    """Short-lived dialog state; the canonical game remains server-side."""

    game_id: str | None = None
    revision: int | None = None
    last_heard: str | None = Field(default=None, max_length=255)
    last_reply: str | None = Field(default=None, max_length=512)
    clarification: ClarificationState | None = None
    pending_action: PendingActionState | None = None
    position_page: int = Field(default=0, ge=0, le=3)
    help: HelpSessionState | None = None
    # True while a review is being dictated, so «дальше» turns its page. Which
    # review, and how far it has come, stays server-side.
    reviewing: bool = False
    # Which review question (and which exact game) was incomplete so «продолжить разбор» returns it.
    review_question: ReviewQuestion | None = None
    review_game_id: str | None = None
    stuck_turns: int = Field(default=0, ge=0, le=2)


class AliceResponse(_AliceModel):
    response: ResponseBody
    user_state_update: GameStateUpdate | None = None
    session_state: ConversationSessionState | None = None
    version: str
