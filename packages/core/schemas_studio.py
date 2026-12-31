"""Request and response shapes for the Resume Studio and the evidence it reads.

`packages/tailor/studio.py` is what these describe. Internships and
certifications are the owner's statements, so every field is bounded and
nothing here has a default that would read as a claim.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from packages.core.enums import ResumeLayout
from packages.core.schemas import ResumeContactEdit, ResumeOut
from packages.tailor.code_evidence import CodeReview
from packages.tailor.plan_contract import DocumentPlan, LineAsk

RoleTrackName = Literal["swe", "fullstack", "data_ml", "ai_agentic", "cloud_devops", "fde_harness"]

Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
Bullet = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400)]
#: The sections the owner can keep a model away from.
LockableSection = Literal["experience", "projects"]
Line = Annotated[str, StringConstraints(max_length=600)]
Optional40 = Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)] | None


class InternshipIn(BaseModel):
    company: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    role: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    location: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None = None
    #: As the owner writes it ("Jun 2025"). Printed, never computed with.
    started: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
    ended: Optional40 = None
    stack: list[Short] = Field(default_factory=list, max_length=30)
    bullets: list[Bullet] = Field(default_factory=list, max_length=12)
    #: The owner confirmed it. Only a confirmed record reaches a résumé.
    verified: bool = False


class InternshipOut(InternshipIn):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID


class CertificationIn(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    issuer: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    issued: Optional40 = None
    expires: Optional40 = None
    credential_id: (
        Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None
    ) = None
    skills: list[Short] = Field(default_factory=list, max_length=30)
    verified: bool = False


class CertificationOut(CertificationIn):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID


class EvidenceSave(BaseModel):
    """The whole list of each. What is not sent is removed."""

    internships: list[InternshipIn] = Field(default_factory=list, max_length=20)
    certifications: list[CertificationIn] = Field(default_factory=list, max_length=30)


class EvidenceOut(BaseModel):
    candidate_id: uuid.UUID
    internships: list[InternshipOut]
    certifications: list[CertificationOut]


class StudioRequest(BaseModel):
    candidate_id: uuid.UUID
    profile_id: uuid.UUID | None = None
    #: Defaults to the profile's base résumé, then the newest version.
    base_resume_id: uuid.UUID | None = None
    job_description: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=25_000)
    ]
    #: The posting's own title, when the caller has it. The plan reads the kind
    #: of role from it, and from a pasted posting's first line without it.
    job_title: str | None = Field(default=None, max_length=500)
    role_track: RoleTrackName = "swe"
    #: The owner's pick, in order. None ranks the eligible ones.
    selected_project_ids: list[uuid.UUID] | None = Field(default=None, max_length=8)
    #: None means every confirmed certification; an empty list means none.
    selected_certification_ids: list[uuid.UUID] | None = Field(default=None, max_length=30)
    include_internships: bool = True
    project_limit: int = Field(default=4, ge=1, le=8)
    #: Ask the tailoring model to revise the bullets that can gain a term and
    #: the chosen projects' descriptions. Off by default: it sends those
    #: bullets, the descriptions of chosen public projects that are not forks,
    #: and the posting to the provider set for tailoring (CLAUDE.md §2.8).
    use_model: bool = False
    live_projects: bool = False
    live_code: bool = False
    model_provider: Literal["configured", "kaggle"] = "configured"
    replace_source_projects: bool = False
    #: Also reword up to eight bullets for clarity and impact, missing keyword or
    #: not. They go to the same provider, one at a time, without the posting.
    editorial: bool = False
    #: The owner's own prose, for `editorial` to match in style. It proves
    #: nothing, and is never stored, logged or shown in a repr.
    writing_sample: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2_000)] = (
        Field(default="", repr=False)
    )
    #: No line of these is sent to a model.
    locked_sections: list[LockableSection] = Field(default_factory=list, max_length=2)


class StudioTarget(BaseModel):
    term: str
    evidence: str
    #: `bullet`, `practice` or `repository`.
    kind: str


class StudioBullet(BaseModel):
    ref: str
    original: str
    tailored: str
    status: str
    reason: str | None = None
    targets: list[StudioTarget] = Field(default_factory=list)


class StudioLine(BaseModel):
    text: str
    #: `resume`, `internship`, `certification` or `rewrite`.
    origin: str
    label: str = ""
    #: The line it replaced, for a rewrite.
    original: str | None = None
    #: What `StudioLineRequest.ask` calls this line. None for one that may not be changed.
    line_id: str | None = None


class StudioTerm(BaseModel):
    term: str
    status: str
    sources: list[str] = Field(default_factory=list)


class StudioProject(BaseModel):
    id: uuid.UUID
    name: str
    is_private: bool
    score: float
    matched_terms: list[str]
    chosen: bool
    held_back: str = ""
    original_description: str = ""
    tailored_description: str = ""
    rewrite_status: str = "not asked"
    rewrite_reason: str | None = None


class StudioAts(BaseModel):
    parse: float
    keywords: float
    overall: float
    supported: list[str]
    missing: list[str]
    findings: list[str]
    #: The terms above that are skills the posting asks for by name. Both empty
    #: when it names none. The studio leads with their share (`ats.py`).
    skills_supported: list[str] = Field(default_factory=list)
    skills_missing: list[str] = Field(default_factory=list)


EvidenceState = Literal["saved", "checked", "partial", "unchecked"]


class StudioPreview(BaseModel):
    role_track: RoleTrackName
    role_label: str
    base_resume_id: uuid.UUID
    base_version: int
    contact: ResumeContactEdit
    sections: dict[str, list[str]]
    lines: dict[str, list[StudioLine]]
    html: str
    bullets: list[StudioBullet]
    terms: list[StudioTerm]
    projects: list[StudioProject]
    ats_before: StudioAts
    ats_after: StudioAts
    added: list[str]
    skipped: list[str]
    tailored_by: str | None = None
    calls: int = 0
    code_review: CodeReview | None = None
    project_evidence: str = "Imported GitHub metadata; live checking was not requested."
    #: What the live check of this draft reached. `saved`: none was asked for.
    #: `unchecked`: one was, and it read no repository. None for live code,
    #: where `code_review` states its own findings and limits.
    evidence_state: EvidenceState | None = None
    #: When the oldest saved project this draft chose was last synced. None
    #: for a live draft, or when no project was chosen.
    evidence_saved_at: datetime | None = None
    #: What to put first for this posting, read before any word was changed.
    plan: DocumentPlan | None = None


class StudioRewrite(BaseModel):
    original: Line
    tailored: Line


class StudioLineEdit(StudioRewrite):
    """A one-line change the owner accepted. Judged again before it is saved."""

    line_id: Annotated[str, StringConstraints(min_length=1, max_length=80)]


class StudioLineRequest(BaseModel):
    """One line of a previewed draft to change, and what the draft was built from."""

    candidate_id: uuid.UUID
    profile_id: uuid.UUID | None = None
    base_resume_id: uuid.UUID
    job_description: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=25_000)
    ]
    selected_certification_ids: list[uuid.UUID] | None = Field(default=None, max_length=30)
    include_internships: bool = True
    model_provider: Literal["configured", "kaggle"] = "configured"
    #: The draft was made from live code, where no linked repository backs a line.
    live_code: bool = False
    ask: LineAsk
    #: The rewrite the draft shows in place of this line, if it shows one.
    rewrite: StudioRewrite | None = None


class StudioProjectRewrite(StudioRewrite):
    project_id: uuid.UUID


class StudioCodeApproval(BaseModel):
    finding_id: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
    entry: Line | None = None
    wording: Bullet
    contribution_confirmed: Literal[True]


class StudioSave(BaseModel):
    """A previewed draft, possibly edited, to keep as a new résumé version."""

    candidate_id: uuid.UUID
    profile_id: uuid.UUID | None = None
    base_resume_id: uuid.UUID
    #: The stored job it was written for: it names the file. None for pasted text.
    posting_id: uuid.UUID | None = None
    role_track: RoleTrackName = "swe"
    selected_project_ids: list[uuid.UUID] = Field(default_factory=list, max_length=8)
    code_approvals: list[StudioCodeApproval] = Field(default_factory=list, max_length=12)
    job_description: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=25_000)]
        | None
    ) = None
    project_rewrites: list[StudioProjectRewrite] = Field(default_factory=list, max_length=8)
    live_projects: bool = False
    live_code: bool = False
    selected_certification_ids: list[uuid.UUID] | None = Field(default=None, max_length=30)
    include_internships: bool = True
    contact: ResumeContactEdit
    sections: dict[str, list[Line]]
    #: The rewrites the preview returned. Each is judged again before saving.
    rewrites: list[StudioRewrite] = Field(default_factory=list, max_length=100)
    #: One-line changes the owner accepted. They need the `job_description`.
    line_edits: list[StudioLineEdit] = Field(default_factory=list, max_length=100)
    #: Lines the owner typed on the studio screen. Theirs, so not judged.
    owner_edits: list[Line] = Field(default_factory=list, max_length=200)
    tailored_by: Annotated[str, StringConstraints(max_length=120)] | None = None
    #: The layout of this version's file. None follows `RESUME_LAYOUT`.
    layout: ResumeLayout | None = None
    #: Make it the profile's base résumé.
    adopt: bool = False


class StudioSaved(BaseModel):
    resume: ResumeOut
    adopted: bool
    #: The layout its PDF is in.
    layout: ResumeLayout
