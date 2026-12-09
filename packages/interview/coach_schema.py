"""Schemas and category constants for Jobrunner Interview Coach."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

QuestionType = Literal["intro", "behavioral", "technical", "situational", "motivation", "other"]

CategoryId = Literal[
    "overall_performance",
    "answer_relevance",
    "pace_of_speech",
    "um_counter",
    "vocabulary",
    "power_words",
    "filler_words",
    "pause_counter",
    "eye_contact",
    "negative_tone",
    "length",
    "authenticity",
    "volume",
    "lighting",
]

CATEGORY_IDS: tuple[CategoryId, ...] = (
    "overall_performance",
    "answer_relevance",
    "pace_of_speech",
    "um_counter",
    "vocabulary",
    "power_words",
    "filler_words",
    "pause_counter",
    "eye_contact",
    "negative_tone",
    "length",
    "authenticity",
    "volume",
    "lighting",
)

CategoryStatus = Literal["pass", "warn", "flag", "not_measured"]
CategoryUnit = Literal[
    "wpm", "per_100_words", "grade_level", "count", "seconds", "percent", "label"
]
CategorySource = Literal["precomputed", "estimated", "llm_judgment", "none"]
CoachGrade = Literal["GOLD", "SILVER", "BRONZE", "NOT_PASSED"]
OverallResult = Literal["PASSED", "NOT_PASSED"]
VolumeLabel = Literal["ok", "too_quiet", "too_loud", "clipping", "inaudible"]
LightingLabel = Literal["ok", "too_dark", "backlit", "overexposed"]
NegativeHitClass = Literal["false_positive", "acceptable", "harmful"]
VocabularyBand = Literal["simple", "smart_accessible", "sophisticated"]
ProgressDirection = Literal["improved", "regressed", "same"]


class WordTiming(BaseModel):
    model_config = ConfigDict(extra="forbid")

    w: str = Field(min_length=1, max_length=120)
    start: float = Field(ge=0.0)
    end: float = Field(ge=0.0)


class PauseMetrics(BaseModel):
    model_config = ConfigDict(extra="ignore")

    count_gt_3s: int = Field(ge=0)
    longest_sec: float = Field(ge=0.0)
    count_gt_0_5s: int | None = Field(default=None, ge=0)


class CoachMetricsInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    duration_sec: float | None = Field(default=None, ge=0.0)
    word_count: int | None = Field(default=None, ge=0)
    wpm: float | None = Field(default=None, ge=0.0)
    um_per_100: float | None = Field(default=None, ge=0.0)
    filler_per_100: float | None = Field(default=None, ge=0.0)
    pauses: PauseMetrics | None = None
    fk_grade: float | None = None
    power_words: list[str] | None = None
    negative_words: list[str] | None = None
    eye_contact_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    volume: VolumeLabel | None = None
    lighting: LightingLabel | None = None


class PreviousAttemptInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    grade: CoachGrade
    metrics: dict[str, Any] = Field(default_factory=dict)


class CoachInput(BaseModel):
    """Input contract matching interview_coach_prompt.md."""

    model_config = ConfigDict(extra="ignore")

    question: str = Field(default="Tell me about yourself.", min_length=1, max_length=600)
    question_type: QuestionType = "other"
    target_role: str | None = Field(default=None, max_length=200)
    job_description: str | None = Field(default=None, max_length=12000)
    candidate_profile: str | None = Field(default=None, max_length=12000)
    transcript: str = Field(default="", max_length=20000)
    words: list[WordTiming] | None = Field(default=None, max_length=4000)
    metrics: CoachMetricsInput | None = None
    previous_attempt: PreviousAttemptInput | None = None


class OverallDimension(BaseModel):
    model_config = ConfigDict(extra="ignore")

    strengths: list[str] = Field(default_factory=list)
    improvements: list[str] = Field(default_factory=list)


class OverallEvaluation(BaseModel):
    model_config = ConfigDict(extra="ignore")

    result: OverallResult
    alignment_with_role: OverallDimension = Field(default_factory=OverallDimension)
    clarity: OverallDimension = Field(default_factory=OverallDimension)
    confidence: OverallDimension = Field(default_factory=OverallDimension)


class NegativeHit(BaseModel):
    model_config = ConfigDict(extra="ignore")

    word: str
    context: str = ""
    hit_class: NegativeHitClass = Field(default="acceptable", alias="class")
    rewrite: str = ""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class CategoryEvaluation(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: CategoryId
    status: CategoryStatus
    value: float | int | str | None = None
    unit: CategoryUnit | None = None
    source: CategorySource
    verdict: str
    evidence: list[str] = Field(default_factory=list)
    next_steps: list[str] = Field(default_factory=list)
    details: dict[str, Any] = Field(default_factory=dict)


class TranscriptIssue(BaseModel):
    model_config = ConfigDict(extra="ignore")

    heard: str
    likely: str
    confidence: Literal["high", "low"] = "low"


class ProgressItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    before: float | int | str | None = None
    after: float | int | str | None = None
    direction: ProgressDirection


class CoachReport(BaseModel):
    """Full 14-category coached output contract from interview_coach_prompt.md."""

    model_config = ConfigDict(extra="ignore")

    grade: CoachGrade
    headline: str
    overall: OverallEvaluation
    categories: list[CategoryEvaluation]
    action_plan: list[str] = Field(default_factory=list)
    optimized_answer: str = ""
    original_answer: str = ""
    transcript_issues: list[TranscriptIssue] = Field(default_factory=list)
    progress: list[ProgressItem] = Field(default_factory=list)

    @field_validator("categories")
    @classmethod
    def validate_all_fourteen_categories(
        cls, value: list[CategoryEvaluation]
    ) -> list[CategoryEvaluation]:
        by_id = {item.id: item for item in value}
        missing = [cid for cid in CATEGORY_IDS if cid not in by_id]
        if missing or len(by_id) != len(CATEGORY_IDS):
            raise ValueError(f"Expected all 14 categories; missing: {', '.join(missing)}")
        return [by_id[cid] for cid in CATEGORY_IDS]


class GuardCheckSummary(BaseModel):
    checked: int = 0
    ok: bool = True
    retried: bool = False
    redacted_tokens: list[str] = Field(default_factory=list)
