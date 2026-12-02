"""Measure data quality and apply explicit cleaning rules to a separate dataset."""

from __future__ import annotations

import hashlib
import threading
import uuid
from pathlib import Path

import duckdb

from backend.core.errors import MappingRequiredError, NotFoundError, ValidationError
from backend.repositories.dataset_repo import DatasetRepository
from backend.schemas.cleaning import (
    AnalysisTarget,
    ApplyCleaningRequest,
    CleaningPlan,
    CleaningPreview,
    ExampleCode,
    QualityIssue,
    QualityReport,
    QualityStatus,
)
from backend.schemas.datasets import CleaningEffect, DatasetColumn, DatasetRecord
from backend.schemas.mapping import ColumnMapping
from backend.schemas.query import QueryResult
from backend.services.analytics_service import AnalyticsSource
from backend.services.dataset_service import TABLE_NAME, DatasetService
from backend.services.query_results import rows_to_jsonable
from backend.services.sql_utils import quote_identifier as q

_PREVIEW_LIMIT = 10
_WHITESPACE = r"[\s\p{Z}\p{Cf}]"


def _trim(column: str) -> str:
    return f"NULLIF(regexp_replace({q(column)}, '^{_WHITESPACE}+|{_WHITESPACE}+$', '', 'g'), '')"


def _changed_text(columns: list[DatasetColumn]) -> str:
    return (
        " OR ".join(
            f"{_trim(c.name)} IS DISTINCT FROM {q(c.name)}"
            for c in columns
            if c.logical_type == "text"
        )
        or "FALSE"
    )


def _invalid_retention(source: AnalyticsSource) -> str:
    return f"({source.key_sql} IS NULL OR {source.day_sql} IS NULL)"


def _sample(conn: duckdb.DuckDBPyConnection, select_sql: str) -> QueryResult:
    cursor = conn.execute(f"{select_sql} ORDER BY ALL LIMIT ?", [_PREVIEW_LIMIT])
    columns = [item[0] for item in cursor.description]
    rows = rows_to_jsonable(cursor.fetchall())
    return QueryResult(columns=columns, rows=rows, row_count=len(rows), elapsed_ms=0)


class CleaningService:
    def __init__(self, datasets: DatasetService, repo: DatasetRepository) -> None:
        self._datasets = datasets
        self._repo = repo
        self._apply_lock = threading.Lock()

    def _mapping(self, dataset_id: str) -> ColumnMapping | None:
        return self._repo.get_document(dataset_id, "mapping", ColumnMapping)

    def _retention_source(
        self, path: Path, columns: list[DatasetColumn], mapping: ColumnMapping | None
    ) -> AnalyticsSource | None:
        if mapping is None:
            return None
        try:
            return AnalyticsSource(
                duckdb_path=path,
                columns={c.name: c.logical_type for c in columns},
                mapping=mapping,
            )
        except MappingRequiredError:
            return None

    def report(self, dataset_id: str, target: AnalysisTarget) -> QualityReport:
        profile = self._datasets.profile(dataset_id)
        columns = self._datasets.columns(dataset_id)
        path = self._datasets.duckdb_path(dataset_id)
        issues: list[QualityIssue] = []
        eligible_rows: int | None = None
        blocked = profile.row_count == 0
        if blocked:
            issues.append(QualityIssue(code="empty", message="Dataset ini tidak berisi baris."))

        if target == "retention":
            source = self._retention_source(path, columns, self._mapping(dataset_id))
            if source is None:
                blocked = True
                issues.append(
                    QualityIssue(
                        code="mapping_required",
                        message=(
                            "Konfirmasi ID atau nama klien dan tanggal transaksi di Data Sources."
                        ),
                    )
                )
            else:
                with duckdb.connect(str(path), read_only=True) as conn:
                    excluded = conn.execute(
                        f"SELECT COUNT(*) FROM {TABLE_NAME} WHERE {_invalid_retention(source)}"
                    ).fetchone()[0]
                eligible_rows = profile.row_count - excluded
                blocked = eligible_rows == 0
                date_profile = next(c for c in profile.columns if c.name == source.date_column)
                if any(
                    note.code in {"ambiguous_date_order", "mixed_date_order"}
                    for note in date_profile.notes
                ):
                    blocked = True
                    issues.append(
                        QualityIssue(
                            code="retention_date_order",
                            column=source.date_column,
                            message="Periksa format tanggal pada file sumber, lalu impor ulang "
                            "dengan urutan tanggal yang sesuai sebelum membandingkan periode.",
                        )
                    )
                if excluded:
                    issues.append(
                        QualityIssue(
                            code="invalid_retention",
                            message="Baris tanpa identitas klien atau tanggal tidak ikut retensi.",
                            rows=excluded,
                            example="invalid_retention",
                        )
                    )
                if source.identity_kind == "client_name":
                    issues.append(
                        QualityIssue(
                            code="name_identity",
                            message="Klien dihitung berdasarkan nama. Perbedaan ejaan bisa "
                            "membuat satu klien terhitung lebih dari sekali.",
                        )
                    )

        for column in profile.columns:
            if column.null_count:
                issues.append(
                    QualityIssue(
                        code="missing",
                        column=column.name,
                        message="Nilai kosong. Periksa apakah kolom ini diperlukan untuk analisis.",
                        rows=column.null_count,
                        example="missing",
                    )
                )
            issues.extend(
                QualityIssue(code=note.code, column=column.name, message=note.message)
                for note in column.notes
                if note.level == "warning"
            )
        if profile.duplicate_row_count:
            issues.append(
                QualityIssue(
                    code="duplicates",
                    message="Ada baris yang sama persis. Pastikan apakah baris itu duplikat.",
                    rows=profile.duplicate_row_count,
                    example="duplicates",
                )
            )
        with duckdb.connect(str(path), read_only=True) as conn:
            whitespace = conn.execute(
                f"SELECT COUNT(*) FROM {TABLE_NAME} WHERE {_changed_text(columns)}"
            ).fetchone()[0]
        if whitespace:
            issues.append(
                QualityIssue(
                    code="whitespace",
                    message="Ada spasi ekstra di tepi teks atau teks yang hanya berisi spasi.",
                    rows=whitespace,
                    example="whitespace",
                )
            )
        status: QualityStatus = (
            "needs_review" if blocked else "ready_with_notes" if issues else "ready"
        )
        return QualityReport(
            status=status, rows=profile.row_count, eligible_rows=eligible_rows, issues=issues
        )

    def examples(self, dataset_id: str, code: ExampleCode, column: str | None) -> QueryResult:
        self._datasets.require_ready(dataset_id)
        columns = self._datasets.columns(dataset_id)
        path = self._datasets.duckdb_path(dataset_id)
        sql = f"SELECT * FROM {TABLE_NAME}"
        match code:
            case "missing":
                if column is None or column not in {c.name for c in columns}:
                    raise ValidationError("Pilih kolom yang ada di dataset.")
                sql += f" WHERE {q(column)} IS NULL"
            case "duplicates":
                sql += " GROUP BY ALL HAVING COUNT(*) > 1"
            case "whitespace":
                sql += f" WHERE {_changed_text(columns)}"
            case "invalid_retention":
                source = self._retention_source(path, columns, self._mapping(dataset_id))
                if source is None:
                    raise ValidationError("Konfirmasi kolom identitas klien dan tanggal dahulu.")
                sql += f" WHERE {_invalid_retention(source)}"
        with duckdb.connect(str(path), read_only=True) as conn:
            return _sample(conn, sql)

    def preview(self, dataset_id: str, plan: CleaningPlan) -> CleaningPreview:
        preview, _ = self._prepare(dataset_id, plan, self._mapping(dataset_id))
        return preview

    def apply(self, dataset_id: str, request: ApplyCleaningRequest) -> DatasetRecord:
        with self._apply_lock:
            mapping = self._mapping(dataset_id)
            preview, sql = self._prepare(dataset_id, request.plan, mapping)
            if preview.revision != request.revision:
                raise ValidationError("Pilihan atau pemetaan berubah. Buat pratinjau lagi.")
            effect = preview.effect
            if not (effect.trimmed_rows or effect.excluded_rows or effect.removed_duplicates):
                raise ValidationError("Pilihan ini tidak mengubah data.")
            if effect.result_rows == 0:
                raise ValidationError("Pilihan ini menghapus semua baris. Ubah pilihan cleaning.")
            copy_id = uuid.uuid5(uuid.NAMESPACE_URL, f"insightsql:cleaning:{preview.revision}").hex
            try:
                existing = self._datasets.get(copy_id)
            except NotFoundError:
                pass
            else:
                if existing.status == "ready":
                    return existing
                if existing.status == "processing":
                    raise ValidationError("Salinan sedang dibuat. Coba lagi sebentar.")
                self._datasets.delete(copy_id)
            return self._datasets.save_cleaned_copy(copy_id, effect, sql, mapping)

    def _prepare(
        self, dataset_id: str, plan: CleaningPlan, mapping: ColumnMapping | None
    ) -> tuple[CleaningPreview, str]:
        self._datasets.require_ready(dataset_id)
        if not any(plan.model_dump().values()):
            raise ValidationError("Pilih setidaknya satu tindakan cleaning.")
        columns = self._datasets.columns(dataset_id)
        path = self._datasets.duckdb_path(dataset_id)
        fields = ", ".join(
            f"{_trim(c.name)} AS {q(c.name)}"
            if plan.trim_text and c.logical_type == "text"
            else q(c.name)
            for c in columns
        )
        condition = ""
        if plan.exclude_invalid_retention:
            source = self._retention_source(path, columns, mapping)
            if source is None:
                raise ValidationError("Konfirmasi kolom identitas klien dan tanggal dahulu.")
            condition = f" WHERE NOT {_invalid_retention(source)}"
        distinct = "DISTINCT " if plan.remove_duplicates else ""
        ctes = (
            f"WITH normalized AS (SELECT {fields} FROM {TABLE_NAME}), "
            f"eligible AS (SELECT * FROM normalized{condition}), "
            f"cleaned AS (SELECT {distinct}* FROM eligible) "
        )
        cleaned_sql = ctes + "SELECT * FROM cleaned"
        changed = _changed_text(columns) if plan.trim_text else "FALSE"
        with duckdb.connect(str(path), read_only=True) as conn:
            source_rows, eligible_rows, result_rows, trimmed_rows = conn.execute(
                ctes
                + f"""
                SELECT (SELECT COUNT(*) FROM normalized),
                       (SELECT COUNT(*) FROM eligible),
                       (SELECT COUNT(*) FROM cleaned),
                       (SELECT COUNT(*) FROM {TABLE_NAME} WHERE {changed})
                """
            ).fetchone()
            sample = _sample(conn, cleaned_sql)
        mapping_json = mapping.model_dump_json() if mapping else ""
        revision = hashlib.sha256(
            f"cleaning-v1:{dataset_id}:{plan.model_dump_json()}:{mapping_json}".encode()
        ).hexdigest()
        effect = CleaningEffect(
            source_dataset_id=dataset_id,
            source_rows=source_rows,
            result_rows=result_rows,
            trimmed_rows=trimmed_rows,
            excluded_rows=source_rows - eligible_rows,
            removed_duplicates=eligible_rows - result_rows,
        )
        return CleaningPreview(revision=revision, effect=effect, sample=sample), cleaned_sql
