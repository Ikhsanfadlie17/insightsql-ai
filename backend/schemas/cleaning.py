"""Requests and results for dataset checks and cleaning."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.schemas.datasets import CleaningEffect
from backend.schemas.query import QueryResult

AnalysisTarget = Literal["general", "retention"]
QualityStatus = Literal["needs_review", "ready_with_notes", "ready"]
ExampleCode = Literal["missing", "duplicates", "whitespace", "invalid_retention"]


class QualityIssue(BaseModel):
    code: str
    message: str
    column: str | None = None
    rows: int | None = None
    example: ExampleCode | None = None


class QualityReport(BaseModel):
    status: QualityStatus
    rows: int
    eligible_rows: int | None = None
    issues: list[QualityIssue]


class CleaningPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trim_text: bool = False
    remove_duplicates: bool = False
    exclude_invalid_retention: bool = False


class CleaningPreview(BaseModel):
    revision: str
    effect: CleaningEffect
    sample: QueryResult


class ApplyCleaningRequest(BaseModel):
    plan: CleaningPlan
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
