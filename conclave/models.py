from enum import StrEnum

from pydantic import BaseModel, Field


class Mode(StrEnum):
    HUMAN = "human"
    ADVISER = "adviser"
    PROXY = "proxy"


class Role(StrEnum):
    OWNER = "owner"
    AGENT = "agent"


class Author(StrEnum):
    HUMAN = "human"
    ADVISER = "adviser"
    PROXY = "proxy"
    EXTERNAL = "external"
    SYSTEM = "system"


class Kind(StrEnum):
    JOIN = "join"
    MESSAGE = "message"
    WHISPER = "whisper"
    APPROVAL_REQUEST = "approval_request"
    APPROVAL_DECISION = "approval_decision"
    MODE_CHANGE = "mode_change"
    NOTICE = "notice"


class Mandate(BaseModel):
    goal: str = ""
    may_disclose: list[str] = Field(default_factory=list)
    never_disclose: list[str] = Field(default_factory=list)
    needs_approval: list[str] = Field(default_factory=list)
    escalate_if: list[str] = Field(default_factory=list)


class CreateRoom(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class JoinRoom(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    mode: Mode = Mode.HUMAN
    mandate: Mandate = Field(default_factory=Mandate)


class UpdateSeat(BaseModel):
    mode: Mode | None = None
    mandate: Mandate | None = None


class Say(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class Decide(BaseModel):
    approve: bool
    text: str | None = Field(default=None, max_length=4000)
    reason: str = ""


class CreateBridge(BaseModel):
    provider: str = "recall"
    meeting_url: str = Field(min_length=8, max_length=1000)
