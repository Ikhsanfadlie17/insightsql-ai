"""Guide users from data quality checks to analysis."""

from __future__ import annotations

from typing import Any

import streamlit as st

from frontend.api_client import ApiClient, ApiError
from frontend.components.data_table import render_result
from frontend.components.labels import column_labels
from frontend.components.layout import fmt_count, md_escape, page_header, show_api_error
from frontend.state import (
    AI_ANALYST_PAGE,
    CLEANING_NEXT_DATASET,
    CLIENT_ANALYTICS_PAGE,
    DATA_SOURCES_PAGE,
    get_client,
    resolve_active,
    set_active_dataset_id,
)

_PREVIEW = "cleaning_preview"
_CHECKS = "1. Periksa data"
_REPAIRS = "2. Perbaiki"
_VALIDATE = "3. Validasi"
_STEP = "cleaning_steps"
_CONTEXT = "cleaning_step_context"
_NEXT_STEP = "cleaning_next_step"
_TARGETS = {"general": "Eksplorasi umum", "retention": "Retensi klien"}
_ISSUES = {
    "missing": "Nilai kosong",
    "duplicates": "Duplikat persis",
    "whitespace": "Spasi pada teks",
    "invalid_retention": "Baris yang tidak ikut retensi",
}


def _quality_status(report: dict[str, Any]) -> None:
    status = report["status"]
    if status == "needs_review":
        st.error("Perlu diperiksa. Selesaikan catatan wajib sebelum lanjut ke analisis.")
    elif status == "ready_with_notes":
        st.warning("Siap dengan catatan. Baca dampak temuan sebelum lanjut.")
    else:
        st.success("Siap dianalisis")
    rows = f"{fmt_count(report['rows'])} baris"
    if report["eligible_rows"] is not None:
        rows += f" · {fmt_count(report['eligible_rows'])} punya identitas dan tanggal"
    st.caption(rows)


def _step_button(label: str, *, key: str, step: str, primary: bool = False) -> None:
    st.button(
        label,
        key=key,
        type="primary" if primary else "secondary",
        icon=":material/arrow_forward:",
        on_click=st.session_state.__setitem__,
        args=(_STEP, step),
    )


def _show_findings(api: ApiClient, dataset_id: str, report: dict, labels: dict[str, str]) -> None:
    issues = report["issues"]
    if not issues:
        return
    lines = []
    for issue in issues:
        title = labels.get(issue["column"], issue["column"])
        title = title or _ISSUES.get(issue["code"], "Seluruh dataset")
        count = f" ({fmt_count(issue['rows'])} baris)" if issue["rows"] is not None else ""
        lines.append(f"- **{md_escape(title)}{count}.** {md_escape(issue['message'])}")
    st.markdown("\n".join(lines[:6]))
    if len(lines) > 6:
        with st.expander(f"Lihat {len(lines) - 6} temuan lainnya"):
            st.markdown("\n".join(lines[6:]))
    examples = [issue for issue in issues if issue["example"]]
    if not examples:
        return
    chosen = st.selectbox(
        "Lihat contoh baris",
        range(len(examples)),
        index=None,
        placeholder="Pilih temuan",
        format_func=lambda i: (
            f"{_ISSUES[examples[i]['example']]}"
            + (f" · {labels[examples[i]['column']]}" if examples[i]["column"] in labels else "")
        ),
    )
    if chosen is not None:
        issue = examples[chosen]
        sample = api.quality_examples(dataset_id, issue["example"], issue["column"])
        render_result(sample, labels=labels)
        st.caption("Maksimal 10 contoh dari temuan ini.")


def _clean(
    api: ApiClient, dataset_id: str, target: str, report: dict, labels: dict[str, str]
) -> None:
    effects = {issue["code"] for issue in report["issues"]}
    can_trim = "whitespace" in effects
    can_deduplicate = "duplicates" in effects
    eligible = report["eligible_rows"]
    can_exclude = eligible is not None and 0 < eligible < report["rows"]
    st.subheader("Perbaiki data")
    if not (can_trim or can_deduplicate or can_exclude):
        if "missing" in effects:
            st.info(
                "Untuk memperbaiki nilai kosong, edit salinan file sumber dan impor ulang. "
                "Kamu juga bisa memvalidasi dataset ini dengan catatan yang ada."
            )
        elif effects:
            st.info("Tinjau catatan pemeriksaan, lalu lanjut ke validasi.")
        else:
            st.info("Pemeriksaan selesai. Kamu bisa langsung memvalidasi dataset.")
        _step_button(
            "Lanjut ke validasi", key="cleaning_to_validation", step=_VALIDATE, primary=True
        )
        return
    st.caption("Pilih tindakan dan lihat hasilnya sebelum menyimpan salinan.")
    plan = {
        "trim_text": can_trim and st.checkbox("Rapikan spasi di tepi teks", key="cleaning_trim"),
        "remove_duplicates": (can_deduplicate or can_trim)
        and st.checkbox("Hapus baris yang sama persis", key="cleaning_deduplicate"),
        "exclude_invalid_retention": can_exclude
        and st.checkbox(
            "Simpan hanya baris yang punya identitas klien dan tanggal",
            key="cleaning_exclude",
            help="Pengecualian hanya berlaku pada salinan untuk retensi ini.",
        ),
    }
    if st.button("Lihat pratinjau", key="cleaning_preview_button", disabled=not any(plan.values())):
        st.session_state.pop(_PREVIEW, None)
        with st.spinner("Menghitung perubahan…"):
            result = api.preview_cleaning(dataset_id, plan)
        st.session_state[_PREVIEW] = (dataset_id, target, plan, result)
    previous = st.session_state.get(_PREVIEW)
    if previous is not None and previous[:3] == (dataset_id, target, plan):
        preview = previous[3]
        effect = preview["effect"]
        _effect_line(effect)
        render_result(preview["sample"], labels=labels)
        changed = sum(effect[k] for k in ("trimmed_rows", "excluded_rows", "removed_duplicates"))
        if not changed:
            st.info("Tindakan ini tidak mengubah data.")
        elif not effect["result_rows"]:
            st.warning("Tidak ada baris yang tersisa. Ubah pilihan cleaning.")
        elif st.button("Simpan salinan", type="primary", key="cleaning_apply_button"):
            with st.spinner("Menyimpan salinan dan mengecek ulang…"):
                result = api.apply_cleaning(dataset_id, plan, preview["revision"])
            st.session_state.pop(_PREVIEW, None)
            st.session_state[CLEANING_NEXT_DATASET] = result["id"]
            st.session_state[_NEXT_STEP] = _VALIDATE
            set_active_dataset_id(result["id"])
            st.rerun()
    _step_button("Validasi dataset ini", key="cleaning_to_validation", step=_VALIDATE)


def _effect_line(effect: dict[str, Any]) -> None:
    st.markdown(
        f"**{fmt_count(effect['source_rows'])} → {fmt_count(effect['result_rows'])} baris**"
    )
    st.caption(
        f"{fmt_count(effect['trimmed_rows'])} dirapikan di sumber · "
        f"{fmt_count(effect['removed_duplicates'])} duplikat dihapus · "
        f"{fmt_count(effect['excluded_rows'])} baris dikecualikan"
    )


def _next_step(dataset_id: str, target: str, report: dict) -> None:
    if report["status"] == "needs_review":
        for issue in report["issues"]:
            if issue["code"] in {"mapping_required", "retention_date_order", "empty"}:
                st.write(issue["message"])
        if st.button("Buka Data Sources"):
            st.switch_page(DATA_SOURCES_PAGE)
        return
    reviewed = report["status"] == "ready" or st.checkbox(
        "Saya sudah membaca catatan kualitas",
        key=f"cleaning_reviewed_{dataset_id}_{target}",
    )
    page, label, widget = (
        (CLIENT_ANALYTICS_PAGE, "Buka Client Analytics", "ca_dataset")
        if target == "retention"
        else (AI_ANALYST_PAGE, "Buka AI Analyst", "aa_dataset")
    )
    if st.button(
        label,
        key="cleaning_open_analysis",
        type="primary",
        disabled=not reviewed,
        icon=":material/arrow_forward:",
    ):
        st.session_state[widget] = dataset_id
        st.switch_page(page)


def main() -> None:
    page_header("Cleaning & Validasi", "Periksa, perbaiki, dan validasi sebelum mulai analisis.")
    api = get_client()
    try:
        datasets = [d for d in api.list_datasets() if d["status"] == "ready"]
        active = resolve_active(datasets)
        if active is None:
            st.info("Impor file Excel atau CSV dari Data Sources untuk mulai.")
            if st.button("Buka Data Sources"):
                st.switch_page(DATA_SOURCES_PAGE)
            return
        by_id = {d["id"]: d for d in datasets}
        pending = st.session_state.pop(CLEANING_NEXT_DATASET, None)
        if pending in by_id:
            st.session_state["cleaning_dataset"] = pending
        dataset_id = st.selectbox(
            "Dataset",
            list(by_id),
            index=list(by_id).index(active["id"]),
            format_func=lambda id_: by_id[id_]["name"],
            key="cleaning_dataset",
        )
        set_active_dataset_id(dataset_id)
        target = st.radio(
            "Tujuan analisis",
            list(_TARGETS),
            format_func=_TARGETS.__getitem__,
            horizontal=True,
            key="cleaning_target",
        )
        labels = column_labels(api.columns(dataset_id))
        report = api.quality_report(dataset_id, target)
        context = (dataset_id, target)
        next_step = st.session_state.pop(_NEXT_STEP, None)
        if next_step is not None or pending in by_id or st.session_state.get(_CONTEXT) != context:
            st.session_state[_STEP] = next_step or _CHECKS
            st.session_state[_CONTEXT] = context
            st.session_state.pop(_PREVIEW, None)

        checks, repairs, validation = st.tabs(
            [_CHECKS, _REPAIRS, _VALIDATE], key=_STEP, on_change="rerun"
        )
        if checks.open:
            with checks:
                st.subheader("Pemeriksaan data")
                st.caption(f"{fmt_count(report['rows'])} baris diperiksa")
                if report["issues"]:
                    _show_findings(api, dataset_id, report, labels)
                else:
                    st.success("Tidak ada temuan pada pemeriksaan yang dijalankan.")
                _step_button(
                    "Lanjut ke perbaikan", key="cleaning_to_repairs", step=_REPAIRS, primary=True
                )
        elif repairs.open:
            with repairs:
                _clean(api, dataset_id, target, report, labels)
        else:
            with validation:
                st.subheader("Kesiapan untuk analisis")
                _quality_status(report)
                if effect := by_id[dataset_id].get("cleaning"):
                    st.caption("Salinan hasil cleaning")
                    _effect_line(effect)
                _next_step(dataset_id, target, report)
    except ApiError as error:
        show_api_error(error)


main()
