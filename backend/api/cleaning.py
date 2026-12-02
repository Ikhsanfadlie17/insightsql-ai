"""Data quality, cleaning previews, and copy creation for imported datasets."""

from fastapi import APIRouter, Request

from backend.schemas.cleaning import (
    AnalysisTarget,
    ApplyCleaningRequest,
    CleaningPlan,
    CleaningPreview,
    ExampleCode,
    QualityReport,
)
from backend.schemas.datasets import DatasetRecord
from backend.schemas.query import QueryResult
from backend.services.cleaning_service import CleaningService

router = APIRouter(prefix="/datasets/{dataset_id}", tags=["cleaning"])


def _service(request: Request) -> CleaningService:
    return request.app.state.cleaning


@router.get("/quality")
def report(dataset_id: str, request: Request, target: AnalysisTarget = "general") -> QualityReport:
    return _service(request).report(dataset_id, target)


@router.get("/quality/examples")
def examples(
    dataset_id: str, request: Request, code: ExampleCode, column: str | None = None
) -> QueryResult:
    return _service(request).examples(dataset_id, code, column)


@router.post("/cleaning/preview")
def preview(dataset_id: str, body: CleaningPlan, request: Request) -> CleaningPreview:
    return _service(request).preview(dataset_id, body)


@router.post("/cleaning/apply")
def apply(dataset_id: str, body: ApplyCleaningRequest, request: Request) -> DatasetRecord:
    return _service(request).apply(dataset_id, body)
