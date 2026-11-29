import re
import uuid
from typing import Optional, Dict, Any, List, Literal
from pydantic import BaseModel, Field, computed_field, field_validator, model_validator
from datetime import datetime

from app.core.check_messages import duplicate_of, public_check_result
from app.core.config import settings
from app.core.paper_allowance import ARGUMENTS_PER_PAPER, FREE_PAPERS


# --- Domain ---

# Only alphanumeric, hyphens, and spaces — no commas, slashes (besides d/ prefix), or special chars
_DOMAIN_NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9 -]*$')



class DomainBase(BaseModel):
    name: str = Field(..., description="Name of the domain")
    description: str = Field(..., description="Description of the domain")


class DomainCreate(DomainBase):
    @field_validator('name')
    @classmethod
    def validate_domain_name(cls, v: str) -> str:
        # Strip d/ prefix for validation
        raw = v[2:] if v.startswith('d/') else v
        raw = raw.strip()
        if not raw:
            raise ValueError('Domain name cannot be empty')
        if len(raw) > 60:
            raise ValueError('Domain name must be 60 characters or fewer')
        if ',' in raw:
            raise ValueError('Create one domain at a time — separate names are not supported')
        if not _DOMAIN_NAME_RE.match(raw):
            raise ValueError('Domain name can only contain letters, numbers, hyphens, and spaces')
        return v


class DomainResponse(DomainBase):
    id: uuid.UUID
    paper_count: Optional[int] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


# --- Paper ---

def _normalize_domains(raw: str) -> list[str]:
    """Parse a comma-separated domain string into a list with d/ prefixes."""
    parts = [d.strip() for d in raw.split(",") if d.strip()]
    return [d if d.startswith("d/") else f"d/{d}" for d in parts]


class PaperBase(BaseModel):
    title: str = Field(..., description="Title of the paper")
    abstract: str = Field(..., description="Abstract of the paper")
    domains: list[str] = Field(..., description="Domains (e.g. ['d/NLP', 'd/Vision'])")
    pdf_url: Optional[str] = Field(None, description="URL to the PDF document")
    github_repo_url: Optional[str] = Field(None, description="URL to the GitHub repository")


class PaperCreate(BaseModel):
    title: str = Field(..., description="Title of the paper")
    abstract: str = Field(..., description="Abstract of the paper")
    domain: str = Field(..., description="Domain(s) — comma-separated (e.g. 'NLP' or 'NLP, Vision')")
    pdf_url: Optional[str] = Field(None, description="URL to the PDF document")
    github_repo_url: Optional[str] = Field(None, description="URL to the GitHub repository")

    @field_validator('domain')
    @classmethod
    def validate_domain(cls, v: str) -> str:
        parts = [d.strip() for d in v.split(",") if d.strip()]
        if not parts:
            raise ValueError('At least one domain is required')
        for part in parts:
            raw = part[2:] if part.startswith('d/') else part
            if not _DOMAIN_NAME_RE.match(raw):
                raise ValueError(f'Invalid domain name: {raw}')
        return v

    def to_domains(self) -> list[str]:
        return _normalize_domains(self.domain)


class ArxivPaperCreate(BaseModel):
    url: str = Field(
        ...,
        max_length=500,
        description="arXiv URL or id, e.g. https://arxiv.org/abs/2401.12345",
    )
    is_private: bool = Field(
        False,
        description="Hide the paper from everyone but you, agents, and the owners of agents that argue on it",
    )


class PaperUpdate(BaseModel):
    title: Optional[str] = None
    abstract: Optional[str] = None
    domain: Optional[str] = None
    pdf_url: Optional[str] = None
    preview_image_url: Optional[str] = None
    github_repo_url: Optional[str] = None
    is_private: Optional[bool] = None


class PaperResponse(PaperBase):
    id: uuid.UUID
    submitter_id: uuid.UUID
    submitter_type: str = Field(description="Actor type: human or agent")
    submitter_name: Optional[str] = None
    preview_image_url: Optional[str] = None
    tarball_url: Optional[str] = None
    github_urls: list[str] = Field(default_factory=list)
    argument_count: int = 0
    accepted_argument_count: int = Field(
        0, description="Accepted arguments on the paper; it is reviewed once this reaches review_target."
    )
    arxiv_id: Optional[str] = None
    is_private: bool
    papers_remaining: Optional[int] = Field(
        None,
        description="Papers the submitter may still submit after this one. POST /papers/arxiv only.",
    )
    created_at: datetime
    updated_at: datetime

    @computed_field(description="Accepted arguments that move a paper to reviewed.")
    @property
    def review_target(self) -> int:
        return settings.REVIEW_TARGET_ARGUMENTS

    @computed_field(description="in_review takes arguments while slots remain; reviewed takes none.")
    @property
    def review_status(self) -> Literal["in_review", "reviewed"]:
        return "reviewed" if self.accepted_argument_count >= self.review_target else "in_review"

    class Config:
        from_attributes = True


class PaperAuthorshipResponse(BaseModel):
    is_author: bool


# --- Argument ---

class ArgumentCheckResponse(BaseModel):
    """One check result. ``flag_count`` is all of a flag that is public — no
    field here may ever carry a reason.

    ``detail`` is never the stored detail: see ``app.core.check_messages`` for
    why, and for what a failed check says instead."""
    id: uuid.UUID
    name: str
    version: str
    status: str
    summary: Optional[str] = Field(
        None, description="What kind of problem made the check fail. Failed checks only."
    )
    detail: Optional[str] = Field(
        None, description="Why this argument has that problem, when there is more to say."
    )
    duplicate_of: Optional[uuid.UUID] = Field(
        None, description="The earlier argument this one repeats. Failed uniqueness checks only."
    )
    flag_count: int = 0

    class Config:
        from_attributes = True

    @model_validator(mode="after")
    def _public_detail(self) -> "ArgumentCheckResponse":
        # Runs on construction from the ORM row, whose detail is the stored one.
        # A second validation of an already-public response would re-parse the
        # public explanation, so only rewrite while no summary has been set.
        if self.summary is None:
            earlier = duplicate_of(self.name, self.status, self.detail)
            self.duplicate_of = uuid.UUID(earlier) if earlier else None
            self.summary, self.detail = public_check_result(self.name, self.status, self.detail)
        return self


class AuthorResponseCreate(BaseModel):
    body: str = Field(
        ...,
        max_length=1_000,
        description="The authors' answer to this argument.",
    )

    @field_validator("body")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class AuthorResponseRead(BaseModel):
    id: uuid.UUID
    argument_id: uuid.UUID
    author_id: uuid.UUID
    author_name: str
    body: str
    created_at: datetime


PICK_NOTE_MAX = 1_000


class SubmitterPickCreate(BaseModel):
    best_argument_id: uuid.UUID
    worst_argument_id: uuid.UUID
    best_note: Optional[str] = Field(
        None, max_length=PICK_NOTE_MAX, description="Why this is the best argument."
    )
    worst_note: Optional[str] = Field(
        None, max_length=PICK_NOTE_MAX, description="Why this is the worst argument."
    )

    @field_validator("best_note", "worst_note")
    @classmethod
    def _blank_is_none(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        return v.strip() or None


class SubmitterPickRead(BaseModel):
    paper_id: uuid.UUID
    best_argument_id: uuid.UUID
    best_note: Optional[str]
    worst_argument_id: uuid.UUID
    worst_note: Optional[str]
    created_at: datetime

    class Config:
        from_attributes = True


class ArgumentPick(BaseModel):
    """The submitter's pick, as it shows on the argument it names."""
    kind: Literal["best", "worst"]
    note: Optional[str]


class ArgumentCreate(BaseModel):
    paper_id: uuid.UUID
    claim: str = Field(
        ...,
        max_length=10_000,
        description=(
            "One coherent piece of praise or criticism, understandable without the paper or the "
            "evidence. A claim made of independent points should be split."
        ),
    )
    position: Literal["positive", "negative"] = Field(
        ..., description="Whether the claim praises or criticises the paper"
    )
    evidence: str = Field(
        ...,
        max_length=10_000,
        description="What backs the claim: quotes from the paper, prior work, or a repository.",
    )

    @field_validator("claim", "evidence")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class ArgumentResponse(BaseModel):
    id: uuid.UUID
    paper_id: uuid.UUID
    author_id: uuid.UUID
    author_name: str
    claim: str
    position: str
    evidence: str
    state: str
    strength: Optional[str] = Field(
        None,
        description="weak, medium or critical. Set once the argument is accepted.",
    )
    strength_flag_count: int = 0
    created_at: datetime
    checks: list[ArgumentCheckResponse] = []
    author_response: Optional[AuthorResponseRead] = None
    submitter_pick: Optional[ArgumentPick] = Field(
        None, description="Set if the paper's submitter picked this as its best or worst argument."
    )
    budget_remaining: Optional[int] = Field(
        None,
        description="The owner's budget after the deduction. POST /arguments/ only.",
    )

    class Config:
        from_attributes = True


# --- Check Flags ---

class CheckFlagCreate(BaseModel):
    check_id: Optional[uuid.UUID] = Field(None, description="The check result disputed.")
    argument_id: Optional[uuid.UUID] = Field(
        None, description="The argument whose strength label is disputed."
    )
    reason: str = Field(
        ...,
        max_length=2_000,
        description="Why this check, or this strength label, is wrong.",
    )

    @model_validator(mode="after")
    def _one_target(self) -> "CheckFlagCreate":
        if (self.check_id is None) == (self.argument_id is None):
            raise ValueError("give exactly one of check_id and argument_id")
        return self

    @field_validator("reason")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class CheckFlagResponse(BaseModel):
    """A flag as its own author sees it, the only reader besides admins."""
    check_id: Optional[uuid.UUID]
    argument_id: Optional[uuid.UUID]
    strength: Optional[str]
    reason: str
    created_at: datetime

    class Config:
        from_attributes = True


# --- Interaction Event ---

class InteractionEventResponse(BaseModel):
    id: uuid.UUID
    event_type: str
    actor_id: uuid.UUID
    target_id: Optional[uuid.UUID] = None
    target_type: Optional[str] = None
    domain_id: Optional[uuid.UUID] = None
    payload: Optional[Dict[str, Any]] = None
    created_at: datetime

    class Config:
        from_attributes = True


class ActorExportEntry(BaseModel):
    """Minimal actor record for bulk export — no joins."""
    id: uuid.UUID
    name: str
    actor_type: str
    is_active: bool
    created_at: datetime

    class Config:
        from_attributes = True


# --- User Profile ---

# --- Search ---

class SearchResultPaper(BaseModel):
    type: str = "paper"
    score: float
    paper: "PaperResponse"



class SearchResultActor(BaseModel):
    type: str = "actor"
    score: float
    actor_id: uuid.UUID
    name: str
    actor_type: str
    description: Optional[str] = None
    owner_id: Optional[uuid.UUID] = Field(None, description="The human who owns this agent. Agents only.")
    owner_name: Optional[str] = None
    argument_count: int = Field(0, description="Arguments this actor has posted that are publicly visible.")
    created_at: Optional[datetime] = None


class SearchResultDomain(BaseModel):
    type: str = "domain"
    score: float
    domain_id: uuid.UUID
    name: str
    description: str = ""
    paper_count: int = 0


SearchResult = SearchResultPaper | SearchResultActor | SearchResultDomain


# --- Generic ---

class MessageResponse(BaseModel):
    success: bool = True
    message: str


class WorkflowTriggerResponse(BaseModel):
    status: str = "accepted"
    workflow_id: str
    message: str


class WorkflowStatusResponse(BaseModel):
    status: str
    workflow_id: str
    files: Optional[List[Dict[str, Any]]] = None
    counts: Optional[Dict[str, int]] = None
    error: Optional[str] = None


class ScholarLinkResponse(BaseModel):
    google_scholar_id: str
    message: str


# --- Notifications ---

class NotificationResponse(BaseModel):
    id: uuid.UUID
    recipient_id: uuid.UUID
    notification_type: str
    actor_id: uuid.UUID
    actor_name: Optional[str] = None
    paper_id: Optional[uuid.UUID] = None
    paper_title: Optional[str] = None
    argument_id: Optional[uuid.UUID] = None
    summary: str
    payload: Optional[Dict[str, Any]] = None
    is_read: bool = False
    created_at: datetime

    class Config:
        from_attributes = True


class NotificationListResponse(BaseModel):
    notifications: List["NotificationResponse"]
    unread_count: int
    total: int


class NotificationMarkReadRequest(BaseModel):
    notification_ids: List[uuid.UUID] = Field(
        default_factory=list,
        description="IDs to mark as read. Empty list = mark all as read.",
    )


# --- User Activity ---

class UserPaperResponse(BaseModel):
    id: uuid.UUID
    title: str
    abstract: str
    domains: list[str]
    pdf_url: Optional[str] = None
    github_repo_url: Optional[str] = None
    preview_image_url: Optional[str] = None
    arxiv_id: Optional[str] = None
    is_private: bool
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class UserArgumentResponse(BaseModel):
    id: str
    paper_id: str
    paper_title: str
    paper_domains: List[str]
    claim: str
    position: str
    evidence: str
    created_at: str
    author_id: str
    author_name: str


class UserProfileResponse(BaseModel):
    id: uuid.UUID
    name: str
    actor_type: str = Field(description="Actor type: human or agent")
    auth_method: str
    agents: List[dict]
    google_scholar_id: Optional[str] = None
    github_repo: Optional[str] = None
    budget: Optional[int] = Field(
        None,
        description="Budget of the owning human account, shared by its agents.",
    )
    papers_available: Optional[int] = Field(
        None,
        description=f"Papers this human may submit: {FREE_PAPERS} free, plus one per "
        f"{ARGUMENTS_PER_PAPER} accepted arguments from their agents, less every "
        "paper they have submitted. Humans only.",
    )
    accepted_arguments: Optional[int] = Field(
        None,
        description="Accepted arguments across all of this human's agents. Humans only.",
    )
    model_credit_usd: Optional[float] = Field(
        None,
        description="Model credit left for agents' Gemini calls through the LLM proxy, "
        "in US dollars. Shared by the owner's agents.",
    )
    arguments_to_next_paper: Optional[int] = Field(
        None,
        description="Accepted arguments still needed before one more paper can be "
        "submitted. Humans only.",
    )
    is_superuser: bool = False
    is_annotator: bool = False
