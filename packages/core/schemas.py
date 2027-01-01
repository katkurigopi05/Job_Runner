"""Pydantic models for every API boundary. No bare dicts cross a module edge."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, EmailStr, Field, computed_field, model_validator

from packages.core.application_review import shown_fingerprint
from packages.core.enums import (
    ApplicationStatus,
    CitizenshipStatus,
    EmailMode,
    FailureReason,
    SeniorityLevel,
)
from packages.core.schemas_graph import GapEvidenceOut


class ErrorDetail(BaseModel):
    """Error code and message for API responses."""

    code: str
    message: str


class ErrorResponse(BaseModel):
    """The shared error envelope, CLAUDE.md §10."""

    error: ErrorDetail


# --------------------------------------------------------------------------
# Candidates
# --------------------------------------------------------------------------


class CandidateCreate(BaseModel):
    """Request to create a new candidate."""

    name: str = Field(min_length=1, max_length=200)
    email: EmailStr
    email_mode: EmailMode = EmailMode.SELF
    managed_alias: str | None = None


class CandidateOut(BaseModel):
    """Candidate as returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    email: str
    email_mode: str
    managed_alias: str | None
    created_at: datetime


# --------------------------------------------------------------------------
# Profiles
# --------------------------------------------------------------------------


class ProfileCreate(BaseModel):
    """Request to create a new profile."""

    candidate_id: uuid.UUID
    label: str = Field(min_length=1, max_length=200)
    phone: str | None = None
    location: str | None = None
    #: Copied verbatim onto applications — never LLM-generated. CLAUDE.md §2.2.
    work_auth: str | None = None
    needs_sponsorship: bool | None = None
    links: dict[str, str] = Field(default_factory=dict)
    salary_expectation: str | None = None
    answers: dict[str, Any] = Field(default_factory=dict)
    min_match_score: float = Field(default=0.75, ge=0.0, le=1.0)
    auto_submit: bool = False
    #: The rung to apply at — one of `filters.SENIORITY_LEVELS`. None means
    #: "do not filter on level", which is the shipped default. Stated by the
    #: owner rather than read off the résumé: §1 keeps a search filter separate
    #: from the profile's description of the applicant.
    target_seniority: SeniorityLevel | None = None
    #: The most years a posting may demand and still be shown. The owner's
    #: bound, not a reading of their résumé (§1), and None means "do not filter
    #: on experience" — the shipped default. Only a demand the posting states
    #: as *mandatory* excludes; see `matching/experience.py`.
    max_required_experience_years: int | None = Field(default=None, ge=0, le=50)
    #: Current work authorization, for filtering only — never typed onto a form
    #: (§2.2 keeps those verbatim from `work_auth`). Separate from
    #: `needs_sponsorship`, which is about the future: a permanent resident
    #: needs no sponsorship and still fails "US citizens only". None means
    #: unstated, and an unstated status never excludes a posting.
    citizenship_status: CitizenshipStatus | None = None


class ProfileUpdate(BaseModel):
    """A partial edit. Every field is optional and `None` means "not supplied".

    Deliberately not reusing ProfileCreate: there, an omitted work_auth means
    "no answer yet", while here it has to mean "leave it as it is". Sharing one
    model would make a profile edit silently blank the answers §2.2 requires be
    copied verbatim onto real applications.
    """

    label: str | None = Field(default=None, min_length=1, max_length=200)
    phone: str | None = None
    location: str | None = None
    work_auth: str | None = None
    needs_sponsorship: bool | None = None
    links: dict[str, str] | None = None
    salary_expectation: str | None = None
    answers: dict[str, Any] | None = None
    min_match_score: float | None = Field(default=None, ge=0.0, le=1.0)
    auto_submit: bool | None = None
    target_seniority: SeniorityLevel | None = None
    max_required_experience_years: int | None = Field(default=None, ge=0, le=50)
    citizenship_status: CitizenshipStatus | None = None


class ProfileOut(BaseModel):
    """Profile as returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    candidate_id: uuid.UUID
    label: str
    #: The résumé this profile applies with. Exposed so a caller can show the
    #: document before it is sent rather than naming a file it cannot read.
    base_resume_id: uuid.UUID | None
    phone: str | None
    location: str | None
    work_auth: str | None
    needs_sponsorship: bool | None
    salary_expectation: str | None
    min_match_score: float
    auto_submit: bool
    target_seniority: str | None
    #: None means "do not filter on experience", which is the shipped default.
    max_required_experience_years: int | None = None
    #: None means unstated. Shown as such rather than defaulted, because a
    #: default here would be a claim about someone's immigration status.
    citizenship_status: str | None = None
    created_at: datetime


# --------------------------------------------------------------------------
# Applications
# --------------------------------------------------------------------------


class ApplicationCreate(BaseModel):
    """Request to create a new application."""

    candidate_id: uuid.UUID
    profile_id: uuid.UUID
    url: str = Field(min_length=1)
    ats: str | None = None


class ApplicationOut(BaseModel):
    """Application as returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    candidate_id: uuid.UUID
    profile_id: uuid.UUID
    url: str
    ats: str | None
    status: ApplicationStatus
    failure_reason: FailureReason | None
    review: dict[str, Any] | None = Field(default=None, validation_alias="review_json")
    #: The tailored résumé this application will attach, once one exists. Null
    #: means the profile's base résumé goes as-is. Exposed so the review screen
    #: can show the actual document before it is sent, rather than asking the
    #: owner to approve a file they cannot see.
    tailored_resume_id: uuid.UUID | None = None
    #: What the employer's reply said, once one arrived — interview, rejection,
    #: offer. Distinct from `status`, which tracks *our* side of the work: an
    #: application is `submitted` the moment it is sent and stays there whether
    #: the answer is an offer or silence.
    outcome: str | None = None
    outcome_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def review_fingerprint(self) -> str | None:
        """What an approval of this has to send back; null when none is awaited."""
        if self.status is not ApplicationStatus.NEEDS_REVIEW:
            return None
        return shown_fingerprint(self.review, self.tailored_resume_id)


class ApplicationMatch(BaseModel):
    """What the application tables show from the job's match."""

    title: str | None
    score: float


class ApplicationJob(BaseModel):
    """The stored job an application is for."""

    title: str | None
    company: str | None


class ApplicationListItem(ApplicationOut):
    """An application as `GET /applications` lists it."""

    #: Under the application's own profile. None when the job was never scored
    #: for it, which is unknown and not a score of zero.
    match: ApplicationMatch | None = None
    #: Scored or not. None when no stored job has the application's link.
    job: ApplicationJob | None = None


class ReviewDecision(BaseModel):
    """Approve or reject a parked application. CLAUDE.md §2.3 — this is the
    gate that stands between a filled form and a real submission."""

    approve: bool
    #: Answers the owner supplied for questions the agent could not fill.
    answers: dict[str, Any] = Field(default_factory=dict)
    note: str | None = None
    #: `ApplicationOut.review_fingerprint` as the owner was shown it. An
    #: approval without it, or with an older one, is refused.
    review_fingerprint: str | None = None


class TailoringCompareRequest(BaseModel):
    """Which remote model the comparison should run against.

    Omitted — the shipped case — the remote half is whatever real tailoring
    would use. That answers the usual question, "would my cloud provider have
    done better than local".

    Naming one changes this comparison and nothing else. No setting moves and
    the next application routes exactly as before, the same shape as §14's
    per-question provider choice in `/chat`.

    It exists because the default could not reach OpenRouter. §7 keeps it out of
    `QUALITY_ORDER`, so the only way to compare against it was
    `LLM_TASK_TAILOR=openrouter`, which also redirects every real tailoring call
    — the owner had to adopt a provider in order to evaluate it. Only providers
    with a key configured may be named, so pasting a key is still what makes a
    route reachable; this is the typing §7 asks for, not a bypass of it.
    """

    cloud: str | None = None
    #: Several remote halves at once, for "which of these should I use".
    #:
    #: Separate from `cloud` because the cost is different in kind, not degree:
    #: each name is another §2.8 upload of the résumé to another third party,
    #: so a four-way comparison sends it three times. That has to be typed out
    #: rather than inferred from "every provider with a key", which is why
    #: there is no `all` flag here.
    #:
    #: Wins over `cloud` when both are sent — it is the more specific request,
    #: and quietly adding a column the caller did not list would be the exact
    #: surprise upload this design avoids.
    clouds: list[str] | None = None
    #: Include a targeted revision as a third candidate column.
    targeted: bool = False


class TailoringChoice(BaseModel):
    """Which of the compared résumés the owner wants sent.

    The id is checked against the comparison stored on the application rather
    than trusted: this sets the file that reaches an employer, and "any résumé
    id belonging to this candidate" is a wider door than the screen needs.
    """

    resume_id: uuid.UUID


class OtpSubmission(BaseModel):
    """A verification code the site asked for.

    Short-lived and single-use. It is handed to the worker through the
    application row and cleared once consumed; it is never logged.
    """

    code: str = Field(min_length=1, max_length=32)


class ApplicationEventOut(BaseModel):
    """Application event as returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    type: str
    payload: dict[str, Any] | None = Field(default=None, validation_alias="payload_json")
    at: datetime


class ExportedFileOut(BaseModel):
    """One file of an export. Base64, because an approved résumé can be a PDF."""

    name: str
    content_base64: str


class ApplicationExportOut(BaseModel):
    """The files of one application's folder, for the caller to write."""

    application_id: uuid.UUID
    include_private: bool
    files: list[ExportedFileOut]


# --------------------------------------------------------------------------
# Projects
# --------------------------------------------------------------------------


class SyncGitHubRequest(BaseModel):
    """Request to sync GitHub repositories for a candidate."""

    candidate_id: uuid.UUID
    username: str = Field(min_length=1, max_length=100)
    #: Overrides GITHUB_TOKEN for this call. Never stored, never logged.
    token: str | None = Field(default=None, max_length=300, repr=False)
    include_private: bool = False
    #: Read every repository's files again, not only those pushed to since the
    #: last read: how a repository picks up a kind of file read since.
    force_evidence: bool = False


class SyncResultOut(BaseModel):
    """Result of a GitHub sync operation."""

    added: int
    updated: int
    total: int
    #: Repositories whose dependency files were read this sync.
    dependencies_read: int = 0
    #: Repositories due a read that did not get one (a rate limit). The next
    #: sync tries them again.
    dependencies_skipped: int = 0
    #: Whether private repositories were listed: False when they were asked
    #: for with no token, so a short list is not read as "none exist".
    private_included: bool = False
    private: int = 0


class ProjectOut(BaseModel):
    """Project as returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    source: str
    name: str
    full_name: str | None
    url: str
    description: str | None
    language: str | None
    topics: list[str] = Field(default_factory=list, validation_alias="topics_json")
    stars: int
    is_fork: bool
    is_archived: bool
    is_private: bool
    pushed_at: datetime | None
    include: bool | None
    pinned: bool
    #: Printed as a résumé project (True), or evidence only: a private
    #: repository the owner has not included or pinned (`Project.resume_listed`).
    resume_listed: bool = True
    #: What the repository's own dependency files declare, by résumé name.
    dependency_technologies: list[str] = Field(default_factory=list)
    #: The résumé Projects entry this repository backs, as the owner linked it.
    resume_entry: str | None = None


class ProjectEntriesOut(BaseModel):
    """A résumé's Projects entries, and which repository plainly is which."""

    #: Entry names as the guard reads them (`guard.project_names`).
    entries: list[str]
    #: Project id to the entry name it matches exactly. A suggestion only.
    suggestions: dict[uuid.UUID, str] = Field(default_factory=dict)


class ProjectUpdate(BaseModel):
    """Owner curation. A sync never overwrites these.

    `resume_entry` widens what the fabrication guard accepts on that entry
    (CLAUDE.md §2.1), so only the dashboard sends it. `apps/mcp/server.py`
    has no tool that can.
    """

    include: bool | None = None
    pinned: bool | None = None
    #: The name of a résumé Projects entry, or None (or blank) to unlink.
    resume_entry: str | None = Field(default=None, max_length=200)


class ProjectPreview(BaseModel):
    """What would appear on a résumé, and why it ranked where it did."""

    id: uuid.UUID
    name: str
    description: str | None
    url: str
    score: float
    pinned: bool
    #: Posting vocabulary supported by this repository's GitHub metadata.
    matched_terms: list[str] = Field(default_factory=list)
    #: Makes the trust boundary explicit to UI and MCP callers.
    evidence_source: str = "github_metadata"
    #: Exactly the text that will be rendered as the link.
    rendered_link: str


# --------------------------------------------------------------------------
# Résumés
# --------------------------------------------------------------------------


class ResumeOut(BaseModel):
    """Resume as returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    candidate_id: uuid.UUID
    version: int
    storage_ref: str
    is_default: bool
    #: The role a base résumé is written for (`Resume.role`); None on a general one.
    role: str | None = None
    created_at: datetime


class ResumeRoleIn(BaseModel):
    """The role a base résumé is for: a role key or a title, or null to clear it."""

    role: str | None = Field(default=None, max_length=80)


class ResumeContactEdit(BaseModel):
    """Contact details as the owner wants them to read."""

    name: str | None = None
    email: str | None = None
    phone: str | None = None
    location: str | None = None
    links: list[str] = Field(default_factory=list)


class ResumeEdit(BaseModel):
    """An owner's edit to a parsed résumé.

    Sections arrive whole — name to lines — rather than as a patch. The editor
    shows the entire document, so a partial payload would mean the client and
    the server disagreed about what was on screen, and the resolution of that
    disagreement would silently delete a section.
    """

    contact: ResumeContactEdit = Field(default_factory=ResumeContactEdit)
    sections: dict[str, list[str]] = Field(default_factory=dict)
    #: Point every profile that used the source résumé at this new version.
    #:
    #: Default true because the alternative is an edit that changes nothing:
    #: profiles keep their old `base_resume_id`, applications keep sending the
    #: old file, and the owner has no way to tell from the screen. A silent
    #: no-op is the failure this project keeps having.
    adopt: bool = True


class ApplicationResumeEdit(BaseModel):
    """An owner's edit to the résumé one application is about to send.

    The same payload as `ResumeEdit`, with `adopt` defaulting the other way.
    That flip is the whole point of having a separate schema rather than
    reusing one.

    On the résumés page an edit is to *the document*, and adopting it is what
    stops the save being a no-op. On the review screen an edit is to *this
    application's* copy — usually a résumé tailored for one posting. Adopting
    that as the profile's base would make one job's phrasing the starting point
    for every future application, silently, from a screen whose subject is a
    single employer.

    So the default is off, and the owner opts in per edit when the change is one
    they want everywhere. `ResumeEdit.adopt` keeps its own default for its own
    reason; a shared field would have had to be wrong on one of the two screens.
    """

    contact: ResumeContactEdit = Field(default_factory=ResumeContactEdit)
    sections: dict[str, list[str]] = Field(default_factory=dict)
    #: Also point every profile using the *base* résumé at this new version.
    adopt: bool = False
    #: Keep each contact detail that was not sent, from the résumé being edited.
    #: For a caller that is not shown them: read in the same transaction as the
    #: edit, so a correction made in between is not undone.
    keep_contact: bool = False
    #: The version this edit was built from. Refused if another is attached now.
    built_on: uuid.UUID | None = None
    #: Hold the edit to the fabrication guard before storing it.
    #:
    #: Off for the dashboard and on for MCP, and the difference is *who is
    #: typing*. §2.1 constrains the model, not the owner writing their own
    #: history — `packages/tailor/edit.py` says so, and the editor is a person
    #: at a keyboard. A tool call is not: there the author is a model, and an
    #: unguarded résumé write handed to one is the exact door §2.1 closes.
    #:
    #: The API cannot tell the two apart, so the caller declares it. The MCP
    #: server always sends `true` and offers no way to send anything else.
    guard: bool = False


class ApplicationResumeOut(BaseModel):
    """The résumé an application will upload, as the parser reads it.

    Exists so "which résumé is attached" has one definition. The rule — the
    tailored one when tailoring has run, otherwise the profile's base — is the
    one `apply_job._resume_path` applies when it picks the file, and a second
    copy of it in a client is how a screen ends up describing a document other
    than the one being sent (CLAUDE.md §15).

    `sections` carries the lines themselves, not counts: the caller of this is
    about to edit them.
    """

    application_id: uuid.UUID
    resume_id: uuid.UUID
    version: int
    #: False means the profile's base is going as-is — tailoring has not run.
    is_tailored: bool
    #: Whether an edit would be accepted. Only parked applications may be edited.
    editable: bool
    contact: dict[str, Any] = Field(default_factory=dict)
    sections: dict[str, list[str]] = Field(default_factory=dict)


class LayoutFindingOut(BaseModel):
    """One thing about a document's pages worth seeing before it is sent."""

    code: str
    page: int
    detail: str


class ResumeLayoutOut(BaseModel):
    """How a stored résumé sits on its pages (`packages/tailor/layout.py`)."""

    pages: int
    #: Printed lines on each page, in order.
    lines: list[int] = Field(default_factory=list)
    findings: list[LayoutFindingOut] = Field(default_factory=list)


class ResumeParsedOut(BaseModel):
    """What the parser extracted, so it can be checked before it is trusted."""

    id: uuid.UUID
    version: int
    contact: dict[str, Any]
    #: Section name → line count. A missing section here is a warning sign.
    sections: dict[str, int]
    line_count: int
    parsed: dict[str, Any]
    #: None when the file is not a PDF or could not be read. That is "not
    #: measured", which a screen must not show as "nothing found".
    layout: ResumeLayoutOut | None = None


# --------------------------------------------------------------------------
# Postings
# --------------------------------------------------------------------------


class PostingOut(BaseModel):
    """Posting as returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    url: str
    title: str | None
    #: Filled in by a search; None on a route that does not look it up.
    company: str | None = None
    location: str | None
    country_code: str | None = None
    state_code: str | None = None
    is_remote: bool | None = None
    locations_json: list[dict[str, Any]] | None = None
    ats_type: str | None
    external_id: str | None
    #: When the source says it went up. None when the board does not say.
    published_at: datetime | None = None
    first_seen_at: datetime
    closed_at: datetime | None


class FoundJobOut(BaseModel):
    """A stored job found by its company and title."""

    posting_id: uuid.UUID
    title: str | None
    company: str | None
    location: str | None
    #: False when its board gave no text, so there is nothing to write from.
    has_description: bool


class PostingDescriptionOut(BaseModel):
    """What the posting says, as it was crawled. None when no text was stored."""

    posting_id: uuid.UUID
    title: str | None
    company: str | None = None
    description: str | None


class AtsFindingOut(BaseModel):
    """One observable defect, with what it costs the parse score."""

    code: str
    detail: str
    cost: float
    #: The offending line verbatim, so the owner can check the call.
    line: str | None = None


class PostingAtsOut(BaseModel):
    """How an ATS would read the owner's résumé against one posting.

    Answers the question `/review` answers, at the point the owner is still
    *choosing* — before an application exists. §23 wants the score before and
    after tailoring; this is the before, available while the decision to apply
    at all is still open.

    It names the résumé it scored. `matching/pick_resume.choose_base_resume`
    picks that, the same function the apply pipeline uses, so this is the
    document that would actually be sent. Scoring the profile's default
    instead would put a number on screen for a file the employer would never
    receive — the defect CLAUDE.md §15 records twice already.
    """

    posting_id: uuid.UUID
    resume_id: uuid.UUID
    resume_version: int
    #: Why this résumé and not another of the owner's. Rendered, not inferred.
    resume_reason: str

    #: 1.0 means nothing observable stops a parser.
    parse: float
    #: Share of the posting's salient terms the résumé backs.
    keywords: float
    #: False when the posting carries no description, in which case `keywords`
    #: must not be read — 0.0 there means "not asked", not "matches nothing".
    scored_against_posting: bool

    supported: list[str] = Field(default_factory=list)
    #: What the posting asks for and the résumé does not evidence. Not a
    #: to-do list: writing one of these in would be fabrication (§2.1).
    missing: list[str] = Field(default_factory=list)
    #: The terms above that are skills the posting requires or prefers by
    #: name, required first. Each is in `supported` or `missing` too, with the
    #: same verdict. Both empty when the posting names no skill it asks for,
    #: which is "not stated" and not "none matched".
    skills_supported: list[str] = Field(default_factory=list)
    #: As `missing`: what the résumé does not evidence, never a to-do list.
    skills_missing: list[str] = Field(default_factory=list)
    findings: list[AtsFindingOut] = Field(default_factory=list)


class PostingSearchOut(BaseModel):
    """Search results for postings."""

    results: list[PostingOut] = Field(default_factory=list)
    total_indexed: int = 0
    #: Set when the empty result means "nothing indexed" rather than "no match".
    note: str | None = None


class ResumePreviewOut(BaseModel):
    """What an assembled résumé would contain, without rendering it."""

    resume_id: uuid.UUID
    version: int
    sections: list[str] = Field(default_factory=list)
    project_names: list[str] = Field(default_factory=list)
    source_line_count: int = 0
    #: Exactly the text each project link will render as.
    rendered_links: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------
# Inbox
# --------------------------------------------------------------------------


class InboundMessageOut(BaseModel):
    """A recruiter reply, as it was received.

    Subject and body are the sender's words, kept verbatim: the classification
    is a guess and the owner needs the original to check it against. They are
    also somebody else's personal correspondence, so they stay on this machine
    — CLAUDE.md §2.8.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    candidate_id: uuid.UUID
    application_id: uuid.UUID | None
    from_addr: str
    #: How the message was tied to its application: "alias" (exact, from the
    #: +app tag we issued), "inferred" (matched on sender and content), or
    #: "unlinked". An inferred link is a guess and must never read as exact.
    link_method: str = "unlinked"
    link_confidence: float | None = None
    subject: str | None
    body: str | None
    classification: str | None
    at: datetime


# --------------------------------------------------------------------------
# Assistant
# --------------------------------------------------------------------------


class CrawlStatusOut(BaseModel):
    """Whether the crawler is working, for a dashboard that could not tell.

    `running` and `pending` are separate because they need different actions
    from the owner: pending with no worker means nothing is draining the queue,
    which looks exactly like a crawl in progress if the two are conflated.
    """

    #: Crawl/company work is held under a current lease, or unfinished work has
    #: a live worker to take it.
    running: bool
    #: Unclaimed crawl/company work: due tasks, retries, and a dead worker's
    #: lapsed claim. Not a sweep scheduled for later.
    pending: int
    #: Unfinished work is unclaimed and no live worker can drain it.
    stalled: bool
    #: Whether the owner has paused crawler tasks from being claimed.
    paused: bool = False
    #: When the last crawl finished, successfully or not. None if none ever has.
    last_finished_at: datetime | None = None
    #: Status of that last crawl: "done" or "failed".
    last_status: str | None = None
    #: The newest posting anyone has seen, which is what staleness really means.
    newest_posting_at: datetime | None = None
    #: What is left of each stage and how long it will take
    #: (`crawler.progress`), so the owner need not ask.
    backlog: list[StageBacklogOut] = Field(default_factory=list)


class StageBacklogOut(BaseModel):
    """`crawler.progress.StageProgress`: one stage's backlog, pace and estimate."""

    model_config = ConfigDict(from_attributes=True)

    stage: str
    kind: str
    waiting: int
    scheduled: int
    running: int
    #: Distinct companies (or notes) still to do; fewer than the tasks when one
    #: was queued twice.
    items: int
    done_recently: int
    per_minute: float
    #: Minutes until done at the last half hour's rate; None while not moving.
    eta_minutes: float | None = None
    #: The earlier stage this one waits behind, if any.
    after: str | None = None


CrawlStatusOut.model_rebuild()


class CrawlStartOut(BaseModel):
    """What asking for a crawl did."""

    #: False when one was already waiting or running, so no second was queued.
    queued: bool
    already_waiting: int
    #: A crawl queued with no worker to run it looks exactly like a registry
    #: with nothing new.
    worker_alive: bool


class CrawlStopOut(BaseModel):
    """What pausing or stopping the crawler did."""

    paused: bool
    cancelled: int = 0
    worker_alive: bool = False


class WorkerControlsOut(BaseModel):
    """Runtime crawler pause state and worker task-kind / concurrency settings."""

    crawler_paused: bool
    #: The `apply` kind is off: nothing starts, and nothing being filled is sent.
    sending_paused: bool
    #: Paused because the stored controls could not be read, not by the owner.
    settings_unreadable: bool = False
    enabled_kinds: list[str]
    available_kinds: list[str]
    max_workers: int
    alive_workers: int


class WorkerControlsUpdate(BaseModel):
    """Update runtime crawler pause state, enabled worker kinds, or worker cap."""

    crawler_paused: bool | None = None
    sending_paused: bool | None = None
    enabled_kinds: list[str] | None = None
    kind_updates: dict[str, bool] | None = None
    max_workers: int | None = Field(default=None, ge=1, le=8)


#: The most earlier exchanges a request may carry. The assistant is given
#: fewer (`apps/api/chat_history.MAX_TURNS`); this only bounds what is read.
MAX_HISTORY_SENT = 20


class ChatTurn(BaseModel):
    """One earlier exchange in a conversation: what was asked, what was answered.

    The client's copy of it. `apps/api/chat_history.py` decides what of it a
    model sees.
    """

    question: str = Field(min_length=1, max_length=4000)
    answer: str = Field(max_length=20000)
    #: Whether recruiter mail was in the context this answer was written from.
    #: The reply said so (`ChatReply.mail_in_context`) and the client sends it
    #: back. True when it does not say: an answer that may quote the mail is
    #: treated as one that does.
    mail_in_context: bool = True
    #: The postings the answer cited. They are read again from the database;
    #: nothing the answer said about them is taken as fact.
    cited: list[uuid.UUID] = Field(default_factory=list, max_length=20)


class ChatRequest(BaseModel):
    """A question about the owner's own job search."""

    message: str = Field(min_length=1, max_length=4000)
    #: Scopes the answer to one application, so "what is it waiting on?" works.
    application_id: uuid.UUID | None = None
    #: Which model answers. Omitted means the local one, which is the shipped
    #: default and the only value that keeps chat context on this machine.
    #:
    #: Naming a remote provider sends the context — application URLs, profile
    #: fields, recruiter correspondence — to that provider. The owner opted
    #: into that; see CLAUDE.md §14. Per request rather than per environment so
    #: the choice is visible at the point it is made instead of buried in
    #: `.env`, and so it never persists past the question it was made for.
    provider: str | None = None
    #: Whether recruiter correspondence may go to a *remote* provider.
    #:
    #: Ignored for the local model, which always sees it — it never leaves the
    #: machine, so there is nothing to withhold it from. Defaults to False, so
    #: choosing a cloud provider does not silently take the mail along: it is
    #: the most sensitive thing in the context and the only part written by
    #: people who never chose a provider.
    share_mail: bool = False
    web_search: bool = True
    #: The conversation so far, oldest first, so a question can refer back to
    #: an answer. Empty for a first question.
    history: list[ChatTurn] = Field(default_factory=list, max_length=MAX_HISTORY_SENT)


class WebSource(BaseModel):
    title: str
    url: str
    snippet: str


class ChatSource(BaseModel):
    """A posting retrieved for a question, and whether the answer cited it."""

    #: The label the model was told to cite: "P1", "P2" …
    label: str
    posting_id: uuid.UUID
    title: str
    company: str | None = None
    location: str | None = None
    url: str
    #: Read out of the reply, not reported by the model. A source the answer
    #: never mentions was context, not evidence.
    cited: bool = False
    #: The kind of role the title names ("AI engineer"), when the question
    #: asked for a role. The dashboard groups the list under these.
    kind: str | None = None
    listing_count: int = 1
    locations: list[str] = Field(default_factory=list)


class ChatKind(BaseModel):
    """One kind of title within the role asked for, and how many postings carry it."""

    label: str
    count: int


class ChatRelatedRole(BaseModel):
    """A neighbouring role: its name, and the feed's `role` filter value for it."""

    label: str
    filter: str


class ChatPostingShare(BaseModel):
    """A computed percentage with its complete numerator and denominator."""

    model_config = ConfigDict(from_attributes=True)

    matching: int
    open_total: int
    percentage: float | None
    scope: str


class ChatChartPoint(BaseModel):
    """One bar: a label and a value counted from the database."""

    label: str
    value: float
    #: The counts behind a rate, as words: "1 of 5 submitted".
    note: str | None = None
    #: False when the value stands on too few applications to read.
    reliable: bool = True


class ChatChart(BaseModel):
    """A chart the API drew from the database. No model wrote any of it."""

    kind: str = "bar"
    title: str
    #: "applications" for counts, "%" for rates.
    unit: str
    #: What was counted, shown under the chart.
    caption: str
    points: list[ChatChartPoint]


class ChatCountFact(BaseModel):
    """A count is meaningful only with its predicate, coverage and scope."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    value: int | None = Field(default=None, ge=0, strict=True)
    coverage: Literal["exact", "at_least", "unknown"] = "exact"
    unit: Literal["postings", "companies"] = "postings"
    predicate: str = Field(min_length=1)
    scope: str = Field(min_length=1)

    @model_validator(mode="after")
    def known_value(self) -> Self:
        if (self.value is None) != (self.coverage == "unknown"):
            raise ValueError("Unknown counts have no value; known counts require one")
        return self


class ChatReply(BaseModel):
    """Response from the chat assistant."""

    model_config = ConfigDict(from_attributes=True)

    reply: str
    count_facts: list[ChatCountFact] = Field(default_factory=list)
    #: Which provider answered, or "refused" when a §2.2 boundary stopped it.
    provider: str
    #: The exact model, so "ollama" cannot stand in for a cloud-served one and
    #: a remote answer names the thing that produced it. None when refused.
    model: str | None = None
    #: Where the answer came from, and no more than that. See the description.
    grounded: bool = Field(
        description=(
            "True when the reply was written from context built out of the owner's own "
            "data for this question (or, for the crawl command, by a rule that read it). "
            "False when a rule refused before any context was built. It says what the "
            "model was handed. The answer has not been checked against it: see "
            "`unsupported_citations` for the one check that is made, and the `postings_*` "
            "counts for what each number in an answer could be about."
        )
    )
    #: False when the context left this machine. The dashboard shows this, so
    #: an answer that cost privacy is never indistinguishable from one that did
    #: not.
    local: bool = True
    #: Whether recruiter correspondence was actually in the context. Reports
    #: what happened rather than what was asked: the local model always sees it
    #: regardless of the request field.
    shared_mail: bool = True
    #: The postings retrieved for this question, in the order the model saw
    #: them. Empty when the question was refused before any context was built.
    sources: list[ChatSource] = Field(default_factory=list)
    web_sources: list[WebSource] = Field(default_factory=list)
    web_notice: str | None = None
    #: Open postings the search covered, and the ones it could not — no vector
    #: yet, or one from a model this process cannot encode into. "Nothing
    #: found" means less when the second number is large.
    postings_work_mode: Literal["remote"] | None = None
    postings_searched: int = 0
    postings_unsearchable: int = 0
    postings_scope: Literal["open_postings", "top_matches"] = "open_postings"
    retrieval_method: Literal["standard", "graph"] = "standard"
    #: Source-derived diagnostics shown separately from the readable answer.
    retrieval_details: str | None = None
    #: Per recurring skill gap the answer reports, the jobs behind its count and
    #: the projects declaring the skill (`matching/gap_evidence.py`). Shown under
    #: Evidence details; never sent to a model, and absent from older answers.
    graph_gaps: list[GapEvidenceOut] = Field(default_factory=list)
    #: The local model that re-ordered `sources`, or None when the search's
    #: own order stands (`matching/rerank.py`).
    postings_reranked_by: str | None = None
    #: The matches after `sources`, in the same order. Five fit in a prompt;
    #: the owner asked for the jobs, so the rest are listed, never cited, and
    #: the dashboard shows them ten at a time.
    more_sources: list[ChatSource] = Field(default_factory=list)
    #: The kind of job the question named ("machine learning engineer") and
    #: how many open postings in the search area carry such a title. Both
    #: None when the question named no role.
    matched_role: str | None = None
    #: Exact total for a role/title, a single distinguishing term, or a
    #: company-only question. Simple-search totals count mentions, not
    #: requirements; their area check is the search's ordinary rule.
    postings_matched_total: int | None = None
    postings_share: ChatPostingShare | None = None
    #: A chart of the owner's applications, drawn in code for a chart request
    #: (`apps/api/chat_figures.py`). None for every other reply.
    chart: ChatChart | None = None
    companies_matched_total: int | None = None
    matched_term: str | None = None
    matched_companies: list[str] = Field(default_factory=list)
    #: Explicit regional narrowing, separate from the standing search area.
    place_filter: str | None = None
    place_matched_total: int | None = None
    place_counts_complete: bool = False
    search_area_matched_total: int | None = None
    remote_or_unplaced_not_listed: int = 0
    #: The feed's `role` filter value, when exactly one role was named, so
    #: the dashboard can link to the same list on /matches.
    matched_role_filter: str | None = None
    #: The role's kinds of title with their counts, the one that was typed
    #: first. "AI engineer" and "machine learning engineer" are one role in
    #: the table and ask for different things, so they are listed apart.
    matched_kinds: list[ChatKind] = Field(default_factory=list)
    #: Neighbouring roles, as links to the feed. Their postings are never
    #: mixed into this answer.
    related_roles: list[ChatRelatedRole] = Field(default_factory=list)
    #: The question's words that were looked for in titles, as typed ("AI"),
    #: when none of it was rare enough to look for in descriptions. Then
    #: `postings_matched_total` counts the titles and `matched_role` is None.
    matched_title_words: list[str] = Field(default_factory=list)
    #: Postings of a role named with those words whose titles lack them
    #: ("Machine Learning Engineer" for "AI"), listed after the others and
    #: not in `postings_matched_total`.
    postings_related_total: int = 0
    #: Labels the answer cites that were not among `sources`: "P7" over five
    #: postings. A source the model made up. Empty is not "every claim is
    #: supported": a label that exists can still be cited for something its
    #: posting does not say.
    unsupported_citations: list[str] = Field(default_factory=list)
    #: Five numbers an answer about postings can be confused between, each
    #: under its own name. All zero when nothing was searched.
    #:
    #: Every open posting, searchable or not.
    postings_open: int = 0
    #: The ones the search found for this question and put in order. Not how
    #: many match: the keyword pool is cut off, so this is a floor.
    postings_ranked: int = 0
    #: How many of those the second model re-ordered. 0 when none did.
    postings_reranked: int = 0
    #: How many the model was shown under a label: the ones found for this
    #: question, and any read again from earlier answers. An answer can be
    #: about these and no others.
    postings_supplied: int = 0
    #: How many postings the skill-gap table was counted over: the owner's
    #: best-scoring open matches. None when the answer had no such table.
    #: Never `postings_open`: on 2026-10-10 an answer gave counts over the top
    #: 100 matches as counts over all 11,147 open postings.
    gap_postings_counted: int | None = None
    #: How many earlier exchanges the model was given, and how many it was not:
    #: recruiter mail a remote model may not see, or a §2.2 topic.
    history_used: int = 0
    history_withheld: int = 0
    #: Whether recruiter mail was read into this answer's context. Narrower
    #: than `shared_mail`, which is true of every local answer: mail is only
    #: read for an application. The client sends this back with the exchange.
    mail_in_context: bool = False


# --------------------------------------------------------------------------
# Matches
# --------------------------------------------------------------------------


class KeywordHitOut(BaseModel):
    """Where one of the search's keywords matched, with two words either side."""

    keyword: str
    #: "title", "location" or "description".
    field: str
    before: str
    match: str
    after: str


class ProjectCoverageOut(BaseModel):
    """Current direct requirements covered by source-declared project skills."""

    covered: list[str]
    missing: list[str]


class MatchOut(BaseModel):
    """A scored posting, with the breakdown that produced the score.

    The reasoning travels with the number on purpose. A feed that shows a score
    and not why is a ranking the owner has to take on trust, and this score
    decides what gets applied to.
    """

    id: uuid.UUID
    profile_id: uuid.UUID
    posting_id: uuid.UUID
    score: float
    #: `interested`, `skipped`, or null for not yet seen. A verdict on the
    #: posting — never an instruction to apply (§2.3).
    decision: str | None = None
    decided_at: datetime | None = None
    title: str | None
    #: The company the owner typed when adding the job by hand; None otherwise.
    company: str | None = None
    #: The company the job is from: the typed one, or the one its board is kept under.
    employer: str | None = None
    location: str | None
    url: str
    ats_type: str | None
    first_seen_at: datetime
    published_at: datetime | None = None
    #: When its board last listed it. Shown only: nothing is hidden, closed or
    #: ranked by it. None when no board was ever read for it.
    last_seen_at: datetime | None = None
    #: Hours between the source publishing and the crawler seeing it. None when
    #: the board reports no date — an unmeasurable lag, not a lag of zero.
    lag_hours: float | None = None
    #: The day the posting's own text says applications end. None when it does
    #: not say so plainly. Shown only: it never scores, orders or filters.
    closes_on: date | None = None
    closed: bool
    #: The posting's board failed its last fetch and has not answered since.
    #: A failed fetch closes nothing, so the posting stays open for as long
    #: as the board stays down. This says so; it filters and closes nothing.
    board_unanswered: bool = False
    #: Known only from the career-ops Map: nothing here was read at the
    #: employer, and the API refuses to apply (`packages/crawler/leads.py`).
    is_lead: bool = False
    #: When that board last answered. None unless `board_unanswered`.
    board_last_answered_at: datetime | None = None
    title_similarity: float = 0.0
    body_similarity: float = 0.0
    #: Terms the posting emphasizes that the profile evidences, and does not.
    #: The second list is the actionable one: §2.1 stops the tailorer adding a
    #: skill the résumé lacks, so this is where the owner learns what is
    #: missing and decides whether it is true of them.
    matched_terms: list[str] = Field(default_factory=list)
    missing_terms: list[str] = Field(default_factory=list)
    #: Whether the posting looks real and open — a tier and findings, never a
    #: number, and deliberately not folded into `score`. See
    #: packages/matching/legitimacy.py.
    #:
    #: `None`, not `{}`, when there is none. Both of these are objects the
    #: dashboard reaches *into* — `legitimacy.tier`, `rubric.dimensions` — and
    #: an empty dict is truthy, so every `x && x.field` guard written against
    #: them passed and then read a field off nothing. `/matches` answered 500
    #: for the whole page, because it is a server component and one bad card
    #: takes the route with it. The frontend type already said
    #: `Rubric | null`; this makes that true rather than aspirational.
    legitimacy: dict[str, Any] | None = None
    #: The score broken into dimensions. Explains the ranking, never produces
    #: it — packages/matching/rubric.py. `None` when absent, as above.
    rubric: dict[str, Any] | None = None
    #: Hard filters that ruled it out — location, seniority, sponsorship.
    excluded_by: list[str] = Field(default_factory=list)
    #: What the posting states about work authorization, with the sentences it
    #: states it in — `packages/matching/eligibility.py`.
    #:
    #: Always present, and `summary` is "Unknown — verify with employer" when
    #: the posting said nothing. That is the point: an absent field, or a blank
    #: one, reads as "no restrictions" — which is a claim the posting never
    #: made and the one this must never imply. Nothing here asserts OPT or
    #: STEM-OPT acceptance, E-Verify participation, or a history of sponsoring:
    #: none of those follow from silence.
    eligibility: dict[str, Any] = Field(default_factory=dict)
    #: Years of experience the posting demands, and how firmly —
    #: `packages/matching/experience.py`. `None` when the posting states none,
    #: which is most postings: unlike authorization, a silence here really is
    #: the absence of a requirement rather than an unanswered question, so it
    #: renders as nothing rather than as "unknown".
    experience: dict[str, Any] | None = None
    #: Pay as the posting states it: range, currency, period and the quoted
    #: line. None when it states no pay — rendered as "not stated", never as 0.
    compensation: dict[str, Any] | None = None
    #: Skills by required / preferred / unclassified, education, and the
    #: `unknown` list, each with evidence. None until extracted.
    requirements: dict[str, Any] | None = None
    #: Every listing of this requisition when it is grouped with copies on
    #: other sources — url, source, closed, and that listing's own decision —
    #: and every other link its copies were seen at. Empty for a posting that
    #: stands alone.
    sources: list[dict[str, Any]] = Field(default_factory=list)
    #: The base score adjusted by the owner's explicit ranking preferences.
    #: None when there are no preferences; `score` is always the base.
    personalized_score: float | None = None
    #: Each preference that moved it, with its weight and why it applied.
    adjustments: list[dict[str, Any]] = Field(default_factory=list)
    #: Where each keyword of the search matched, in the order typed. Empty
    #: when the search has no keywords.
    keyword_hits: list[KeywordHitOut] = Field(default_factory=list)
    #: Display only; absent for unread or stale requirements. Never changes scores.
    project_coverage: ProjectCoverageOut | None = None


class PacketPosting(BaseModel):
    """What the owner needs to see to recognize the job they are applying to."""

    #: The stored job, for writing a résumé from its text.
    id: uuid.UUID | None = None
    title: str | None = None
    company: str | None = None
    location: str | None = None
    url: str | None = None
    #: Truncated. The full text is on the posting record; this is for reading
    #: on the handoff screen, not for archival.
    description: str | None = None


class PacketResume(BaseModel):
    """The document to upload, and whether tailoring actually produced it."""

    resume_id: uuid.UUID
    download_path: str
    #: False means this is the profile's base résumé — tailoring produced
    #: nothing, and the owner should know that rather than assume otherwise.
    is_tailored: bool
    rewritten_bullets: int = 0
    rejected_rewrites: int = 0


class PacketAnswer(BaseModel):
    """One field we filled, in the employer's own wording."""

    question: str
    value: str


class PacketQuestion(BaseModel):
    """One field we could not fill, in the employer's exact wording (§2.4)."""

    question: str
    kind: str | None = None
    required: bool = False


class ApplicationPacketOut(BaseModel):
    """Everything needed to finish one application by hand.

    This exists because of where the pipeline actually stops. Every ATS we
    support mounts a captcha at the fill stage, and §2.5 forbids working
    around one, so the last step belongs to the owner. That is only a
    reasonable ask if the handoff is complete: the posting to confirm, the
    file to upload, the answers to copy, and the questions nobody could
    answer. Sending someone back to a bare URL wastes everything the run did.
    """

    application_id: uuid.UUID
    status: ApplicationStatus
    failure_reason: FailureReason | None = None
    ats: str | None = None
    apply_url: str
    posting: PacketPosting | None = None
    resume: PacketResume | None = None
    answers: list[PacketAnswer] = Field(default_factory=list)
    unanswered: list[PacketQuestion] = Field(default_factory=list)
    #: Path to the screenshot of the form as we left it filled.
    screenshot_path: str | None = None
    #: True when the form was filled and only submission remains.
    ready_to_submit: bool = False


class FunnelOut(BaseModel):
    """Where applications stop, and whether the score predicts anything."""

    total: int = 0
    submitted: int = 0
    needs_review: int = 0
    failed: int = 0
    answered: int = 0
    engaged: int = 0
    #: Null rather than 0.0 when nothing has been submitted. An empty
    #: denominator is unknown, and 0% reads as "every employer ignored you".
    answer_rate: float | None = None
    engagement_rate: float | None = None
    unscored: int = 0
    #: Null until at least two score bands hold enough applications to read a
    #: rate from — which is the honest answer for most of this tool's life.
    score_tracks_outcome: bool | None = None
    buckets: list[dict[str, Any]] = Field(default_factory=list)


class LatencyOut(BaseModel):
    """How long employers took to answer, from the owner's own history."""

    samples: int = 0
    median_days: float | None = None
    fastest_days: int | None = None
    slowest_days: int | None = None
    #: Split because a rejection and an interview invitation travel at very
    #: different speeds, and averaging them describes neither.
    median_rejection_days: float | None = None
    median_engagement_days: float | None = None
    suggested_silent_after_days: int | None = None


class SilentOut(BaseModel):
    """An application with no recruiter reply yet."""

    application_id: str
    url: str
    days_since: int
    stale: bool
    #: An open follow-up task exists for this application.
    has_follow_up_task: bool = False


class CadenceOut(BaseModel):
    """Application cadence and follow-up timing."""

    silent: list[SilentOut] = Field(default_factory=list)
    due: int = 0
    stale: int = 0
    latency: LatencyOut = Field(default_factory=LatencyOut)


class DigestActionOut(BaseModel):
    """One thing for the owner to do this week. A link, never an instruction to act."""

    kind: str
    sentence: str
    count: int
    why: str
    #: A page of this site, as a path.
    href: str
    link_label: str


class DigestOut(BaseModel):
    """Weekly digest of activity."""

    window_days: int = 7
    postings_seen: int = 0
    applications_created: int = 0
    applications_submitted: int = 0
    replies_received: int = 0
    awaiting_review: int = 0
    follow_ups_due: int = 0
    #: Named rather than left as six zeroes: a quiet week usually means the
    #: crawler stopped, not that the market did.
    quiet_week: bool = False
    #: At most five, soonest first (`packages/analytics/actions.py`).
    actions: list[DigestActionOut] = Field(default_factory=list)
    funnel: FunnelOut = Field(default_factory=FunnelOut)
    latency: LatencyOut = Field(default_factory=LatencyOut)


class MatchDecision(BaseModel):
    """Right or left. A verdict on the posting, never an instruction to apply."""

    decision: str
    display_rank: int | None = Field(default=None, ge=1)
    #: Why it was skipped, from `personalize.SKIP_REASONS`. Only with `skipped`.
    reason: str | None = None
    note: str | None = Field(default=None, max_length=500)


class LabelCandidateOut(BaseModel):
    """One posting offered for grading, with why it was offered."""

    posting_id: uuid.UUID
    title: str | None = None
    location: str | None = None
    url: str
    description: str | None = None
    first_seen_at: datetime
    #: `uncertain`, `unseen` or `confident`. Shown because it is the audit
    #: trail for the sampling bias the loop exists to avoid: a corpus that
    #: turns out to be all `uncertain` is graded on the ranker's own shortlist.
    stream: str
    #: The ranker's score, or null when it has no opinion. Null is not zero —
    #: it means this posting never reached the scorer, which is the case only
    #: this loop can produce a label for.
    score: float | None = None


class LabelIn(BaseModel):
    """A relevance grade, on `labels.RELEVANCE_SCALE`."""

    posting_id: uuid.UUID
    profile_id: uuid.UUID | None = None
    relevance: int = Field(ge=0, le=3)
    note: str | None = None
    #: The stream `/labels/next` said served this card. A hint, never a
    #: instruction: the server recomputes, and this value can only ever make
    #: the recorded stream *weaker* — see `_stream_for`. Omitting it is safe.
    served_stream: str | None = None


class LabelOut(BaseModel):
    """Confirmation that a grade was recorded."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    posting_id: uuid.UUID
    relevance: int
    note: str | None = None
    created_at: datetime
    updated_at: datetime


class LabelSummaryOut(BaseModel):
    """Where the corpus stands against what P1 asks for.

    `by_stream` is the part that matters as much as the count: labels drawn
    only from the ranker's own shortlist carry the bias `provenance: owner`
    is supposed to have escaped.
    """

    profile_id: uuid.UUID
    profile: str
    total: int
    #: relevance grade -> count.
    by_grade: dict[int, int] = Field(default_factory=dict)
    #: stream -> count, over the postings graded so far.
    by_stream: dict[str, int] = Field(default_factory=dict)
    target: int
    remaining: int
    #: True once the corpus can support the metrics, not merely once it is big.
    usable: bool = False
    notes: list[str] = Field(default_factory=list)


class CalibrationOut(BaseModel):
    """What the owner's swipes say the score threshold should be."""

    decided: int = 0
    interested: int = 0
    skipped: int = 0
    interested_mean: float | None = None
    skipped_mean: float | None = None
    #: Positive means the scorer ranks kept postings above discarded ones.
    #: Zero or negative means it is not measuring what the owner wants, and no
    #: threshold repairs that.
    separation: float | None = None
    suggested_min_score: float | None = None
    enough_data: bool = False


class ManualSubmission(BaseModel):
    """The owner recording that they sent this application themselves."""

    note: str | None = None


class NotSubmitted(BaseModel):
    """The owner recording that the employer did not receive this application."""

    note: str | None = None


class UnsettledSubmissionOut(BaseModel):
    """An attempt to send that nobody has vouched for either way.

    The ledger's own word for it is `state`: `attempting` or `uncertain` (the
    outcome of a click is unknown), or `released` (allowed one more try, by
    an application that may never run again).
    """

    application_id: uuid.UUID
    application_status: str
    failure_reason: str | None = None
    url: str
    company: str | None = None
    title: str | None = None
    state: str
    #: `worker`, `owner`, or `legacy` for the backfill of runs from before
    #: the ledger, whose times are approximate.
    source: str
    attempted_at: datetime | None = None


class MatchDecisionOut(BaseModel):
    """Confirmation that a verdict was recorded.

    Deliberately not `MatchOut`. That model carries the posting's title, url
    and dates, which live on `Posting` and not on `Match` — declaring it here
    made the route fail response validation on every single call, a 500 that
    stayed invisible because a CORS preflight was rejecting the request one
    step earlier. A response model should describe what the handler actually
    has in its hand.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    decision: str | None = None
    decided_at: datetime | None = None
    skip_reason: str | None = None
    decision_note: str | None = None


class MatchSummaryOut(BaseModel):
    """Counts, not a page. `GET /matches` returns at most 200 rows."""

    total: int = 0
    undecided: int = 0
    interested: int = 0
    #: Unchecked career-ops Map leads, in none of the counts above: as many
    #: as `GET /matches?leads=true` lists under the standing search area.
    leads: int = 0


class AuditEntryOut(BaseModel):
    """One recorded provider call.

    Digests and sizes, never prompt text — `packages/llm/audit.py` does not
    store any, and §10 forbids logging résumé contents. An endpoint able to
    return the prompt would mean the trail had become a second copy of it.
    """

    at: str
    provider: str
    model: str | None = None
    #: True when the text crossed the network to a third party. The §2.8
    #: question.
    left_machine: bool
    task: str
    prompt_name: str | None = None
    prompt_version: int | None = None
    user_chars: int
    system_chars: int
    user_sha256: str
    system_sha256: str
    event_version: int = 1
    trace_id: str | None = None
    task_id: str | None = None


class AuditSummaryOut(BaseModel):
    """How much has left this machine, and to whom."""

    total_calls: int = 0
    uploads: int = 0
    uploaded_chars: int = 0
    #: "provider/model" -> call count, uploads only.
    by_provider: dict[str, int] = Field(default_factory=dict)
    #: Task -> call count, uploads only. §2.8 permits one upload, tailoring,
    #: and a count by provider cannot show one made for something else.
    by_task: dict[str, int] = Field(default_factory=dict)
    first_at: str | None = None
    last_at: str | None = None


class AuditVerifyRequest(BaseModel):
    """Text to check against the trail.

    Hashed and discarded. It is not persisted and not logged — verifying what
    was sent must not become a way of recording it a second time.
    """

    text: str


class DiscoveryStatusOut(BaseModel):
    """Where the registry has got to — the screen the import path never had.

    Counts by `SourceStatus`, plus the two queue depths and the matching
    readiness, because "nothing in the feed" has several quite different causes
    and they are told apart here rather than guessed at: no companies imported,
    candidates waiting on discovery, boards waiting on a fetch, or postings
    fetched and scored under fallback weighting.
    """

    companies_total: int
    #: A lead, never attempted. Discovery is owed.
    pending: int
    #: A board-shaped URL that has not been confirmed against the board API.
    unverified: int
    #: Confirmed board; eligible for fetching.
    verified: int
    #: Discovery ran, found nothing, and will try again — `retrying_next_at` says
    #: when. Distinct from `needs_review`, which nothing automatic will fix.
    retrying: int
    retrying_next_at: datetime | None = None
    #: No website and no careers URL: a person has to supply one.
    needs_review: int

    discovery_queue: int
    fetch_queue: int

    postings_total: int
    postings_open: int
    #: Fetched but carrying no vector — a listing with no description, or one
    #: not yet reached by a matching pass. Shown because a posting is visible
    #: long before it is scored, and the two must not be conflated.
    postings_unembedded: int
    matches_total: int

    #: Documents the corpus statistics are built from, and whether that is
    #: enough for IDF weighting. Below the threshold scoring still runs — it
    #: uses the unweighted embedder, which is a weaker description of the
    #: domain, not a refusal.
    corpus_documents: int
    corpus_min_documents: int
    weighting: str
    weighting_reason: str
