from pathlib import Path
from typing import Any

from streamlit.testing.v1 import AppTest

from tests.frontend.fakes import READY, FakeApi

PAGE = Path(__file__).resolve().parents[2] / "frontend" / "views" / "cleaning.py"


class CleaningApi(FakeApi):
    def __init__(self) -> None:
        super().__init__(datasets=[READY.copy()])

    def quality_report(self, dataset_id: str, target: str) -> dict[str, Any]:
        if dataset_id == "cleaned":
            return {"status": "ready", "rows": 2, "eligible_rows": None, "issues": []}
        if target == "retention":
            return {
                "status": "needs_review",
                "rows": 3,
                "eligible_rows": None,
                "issues": [
                    {
                        "code": "mapping_required",
                        "message": "Konfirmasi kolom di Data Sources.",
                        "column": None,
                        "rows": None,
                        "example": None,
                    }
                ],
            }
        return {
            "status": "ready_with_notes",
            "rows": 3,
            "eligible_rows": None,
            "issues": [
                {
                    "code": "duplicates",
                    "message": "Ada baris yang sama persis.",
                    "column": None,
                    "rows": 1,
                    "example": "duplicates",
                }
            ],
        }

    def preview_cleaning(self, dataset_id: str, plan: dict[str, bool]) -> dict[str, Any]:
        assert dataset_id == "d1" and plan["remove_duplicates"]
        return {
            "revision": "example-revision",
            "effect": {
                "source_dataset_id": dataset_id,
                "source_rows": 3,
                "result_rows": 2,
                "trimmed_rows": 0,
                "excluded_rows": 0,
                "removed_duplicates": 1,
            },
            "sample": {
                "columns": ["id_klien", "tanggal"],
                "rows": [["001", "2026-01-15"], ["002", "2026-02-02"]],
            },
        }

    def apply_cleaning(
        self, dataset_id: str, plan: dict[str, bool], revision: str
    ) -> dict[str, Any]:
        preview = self.preview_cleaning(dataset_id, plan)
        assert revision == preview["revision"]
        cleaned = {
            **READY,
            "id": "cleaned",
            "name": "Client services (cleaned)",
            "row_count": 2,
            "cleaning": preview["effect"],
        }
        self.datasets.append(cleaned)
        return cleaned


class MissingValueApi(CleaningApi):
    def quality_report(self, dataset_id: str, target: str) -> dict[str, Any]:
        report = super().quality_report(dataset_id, target)
        if target == "general":
            report["issues"] = [
                {
                    "code": "missing",
                    "message": "Nilai kosong.",
                    "column": "tanggal",
                    "rows": 1,
                    "example": "missing",
                }
            ]
        return report


def _page(api: CleaningApi | None = None) -> AppTest:
    page = AppTest.from_file(str(PAGE))
    page.session_state["api_client"] = api or CleaningApi()
    return page.run()


def test_cleaning_preview_creates_and_validates_a_separate_active_dataset() -> None:
    page = _page()
    assert not page.exception
    assert any("Duplikat persis" in message.value for message in page.markdown)
    assert not any(b.label == "Lihat pratinjau" for b in page.button)
    assert not any(b.label == "Simpan salinan" for b in page.button)

    page.button(key="cleaning_to_repairs").click().run()
    page.checkbox(key="cleaning_deduplicate").check().run()
    page.button(key="cleaning_preview_button").click().run()
    assert any(b.label == "Simpan salinan" and not b.disabled for b in page.button)
    page.button(key="cleaning_apply_button").click().run()

    assert not page.exception
    assert page.session_state["active_dataset_id"] == "cleaned"
    assert page.session_state["cleaning_steps"] == "3. Validasi"
    assert any("Siap dianalisis" in message.value for message in page.success)


def test_retention_blocks_the_next_step_if_roles_are_unconfirmed() -> None:
    page = _page()
    page.radio(key="cleaning_target").set_value("retention").run()
    page.button(key="cleaning_to_repairs").click().run()
    page.button(key="cleaning_to_validation").click().run()

    assert not page.exception
    assert any("Perlu diperiksa" in message.value for message in page.error)
    assert not any(b.label == "Buka Client Analytics" for b in page.button)


def test_missing_values_without_available_repairs_have_a_path_to_validation() -> None:
    page = _page(MissingValueApi())
    page.button(key="cleaning_to_repairs").click().run()

    assert any("nilai kosong" in message.value for message in page.info)
    assert not any(b.label == "Lihat pratinjau" for b in page.button)
    page.button(key="cleaning_to_validation").click().run()

    assert page.session_state["active_dataset_id"] == "d1"
    assert any("Siap dengan catatan" in message.value for message in page.warning)
    assert page.button(key="cleaning_open_analysis").disabled
    page.checkbox(key="cleaning_reviewed_d1_general").check().run()
    assert not page.button(key="cleaning_open_analysis").disabled


def test_changing_analysis_target_returns_to_data_checks() -> None:
    page = _page()
    page.button(key="cleaning_to_repairs").click().run()
    page.button(key="cleaning_to_validation").click().run()
    assert page.session_state["cleaning_steps"] == "3. Validasi"

    page.radio(key="cleaning_target").set_value("retention").run()
    assert page.session_state["cleaning_steps"] == "1. Periksa data"
    assert not any(b.label == "Buka Client Analytics" for b in page.button)
