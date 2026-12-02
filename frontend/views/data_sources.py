"""Data Sources: upload, import options, profile, column mapping, rename and delete."""

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from frontend.api_client import ApiClient, ApiError
from frontend.components.data_table import render_result
from frontend.components.formatting import fmt_int, fmt_number, fmt_stat
from frontend.components.labels import (
    column_labels,
    columns_summary,
    import_layout_caption,
    keep_as_text_conflicts,
    layout_summary,
    suggestion_caption,
)
from frontend.components.layout import (
    STATUS_LABELS,
    empty_state,
    fmt_count,
    md_escape,
    page_header,
    show_api_error,
)
from frontend.components.notes import render_notes
from frontend.state import (
    AA_CONVERSATIONS,
    get_active_dataset_id,
    get_client,
    open_in_cleaning,
    resolve_active,
    set_active_dataset_id,
    wait_for_datasets,
)

TYPE_LABELS = {
    "integer": "Integer",
    "numeric": "Number",
    "date": "Date",
    "datetime": "Date & time",
    "boolean": "Yes/No",
    "text": "Text",
}
NUMBER_FORMATS = {
    "auto": "Auto-detect (recommended)",
    "id": "Indonesian — 1.234,5",
    "en": "English — 1,234.5",
}
DATE_ORDERS = {
    "auto": "Auto-detect (day/month when ambiguous)",
    "day_first": "Day/Month/Year — 03/04/2026 = 3 April",
    "month_first": "Month/Day/Year — 03/04/2026 = 4 March",
}
ROLE_LABELS = {
    "client_id": "Client ID",
    "client_name": "Client name",
    "transaction_date": "Transaction date",
    "department": "Department",
    "service_type": "Service type",
    "revenue": "Revenue",
    "status": "Status",
}
NOT_USED = "— Not used —"
_CONFIRM = "ds_confirm_delete"  # dataset id awaiting delete confirmation
_FLASH = "ds_flash"
_IMPORTED_DATASET = "ds_imported_for_review"


# ------------------------------------------------------------------- upload
def _upload_section(api: ApiClient) -> None:
    with st.container(border=True):
        st.subheader("Upload a file")
        uploaded = st.file_uploader(
            "Excel (.xlsx) or CSV file",
            type=["xlsx", "csv"],
            help="Each Excel sheet becomes its own dataset.",
        )
        if uploaded is None:
            return

        if st.session_state.get("inspected_file_id") != uploaded.file_id:
            try:
                st.session_state["inspection"] = api.inspect_upload(
                    uploaded.name, uploaded.getvalue()
                )
                st.session_state["inspected_file_id"] = uploaded.file_id
            except ApiError as error:
                show_api_error(error)
                return
        inspection: dict[str, Any] = st.session_state["inspection"]

        sheets = inspection["sheets"]
        is_excel = inspection["file_type"] == "xlsx"
        if is_excel:
            options = [s["name"] for s in sheets]
            rows = {s["name"]: s["row_count"] for s in sheets}
            chosen = st.multiselect(
                "Sheets to import",
                options,
                default=options[:1],
                format_func=lambda name: f"{name} ({fmt_int(rows[name])} rows)",
            )
        else:
            chosen = [None]

        header_row, skip_template_rows = None, True
        if len(chosen) == 1:
            header_row, skip_template_rows = _layout_controls(
                api, inspection, uploaded.file_id, chosen[0]
            )
            sheets = st.session_state["inspection"]["sheets"]  # may hold a re-read sheet
        if not is_excel:
            kept = 0 if skip_template_rows else sheets[0].get("template_rows", 0)
            st.caption(f"{fmt_int(sheets[0]['row_count'] + kept)} data rows detected.")

        name = None
        if len(chosen) == 1:
            name = st.text_input("Dataset name (optional)", max_chars=120) or None

        left, right = st.columns(2)
        if is_excel:
            number_format = "auto"
            left.caption(
                "Numbers stored as numbers in Excel are read exactly as stored, so no "
                "number format is needed."
            )
        else:
            number_format = left.selectbox(
                "Number format",
                list(NUMBER_FORMATS),
                format_func=NUMBER_FORMATS.__getitem__,
                help="Auto-detect warns you when a value such as 1.234 could be read both ways.",
            )
        date_order = right.selectbox(
            "Date order for dates written as text",
            list(DATE_ORDERS),
            format_func=DATE_ORDERS.__getitem__,
        )
        headers = list(
            dict.fromkeys(
                h for s in sheets if s["name"] in chosen or not is_excel for h in s["columns"] if h
            )
        )
        text_columns = st.multiselect(
            "Keep as text",
            headers,
            help="Columns that must never be converted to numbers or dates, such as IDs, "
            "codes, or phone numbers. Headers like 'ID', 'Kode', 'No', 'NIK' or 'Telepon' "
            "are already kept as text automatically.",
        )
        dates, numbers = keep_as_text_conflicts(sheets, chosen, text_columns)
        if dates:
            st.warning(
                f"{', '.join(md_escape(c) for c in dates)} "
                f"{'contains' if len(dates) == 1 else 'contain'} dates. Kept as text, "
                "period comparisons and trends will not be available. Remove "
                f'{"it" if len(dates) == 1 else "them"} from "Keep as text" unless that is '
                "what you want.",
                icon=":material/event_busy:",
            )
        if numbers:
            st.caption(
                f":material/info: {', '.join(md_escape(c) for c in numbers)} "
                f"{'looks' if len(numbers) == 1 else 'look'} like numbers. Kept as text "
                "is right for IDs and codes, but amounts such as revenue cannot be summed."
            )

        if st.button("Import", type="primary", disabled=not chosen, icon=":material/upload:"):
            _import(
                api,
                inspection["upload_id"],
                chosen,
                name,
                number_format,
                date_order,
                text_columns,
                header_row,
                skip_template_rows,
            )


def _layout_controls(
    api: ApiClient, inspection: dict[str, Any], file_id: str, sheet: str | None
) -> tuple[int | None, bool]:
    """Smart import: show where the table was found; let the user correct the header row
    and keep or skip trailing template rows. Returns (header_row override, skip flag)."""
    sheets = inspection["sheets"]
    index = next((i for i, s in enumerate(sheets) if sheet is None or s["name"] == sheet), 0)
    # The sheet as first detected, so going back to the detected row restores it exactly.
    original = st.session_state.setdefault(f"detected_sheet::{file_id}::{sheet}", sheets[index])
    detected = int(original.get("header_row", 1))
    # Filled in after the header row is read, so the summary is never one step behind.
    summary_slot = st.empty()
    with st.expander("Table layout", icon=":material/tune:", expanded=False):
        chosen = int(
            st.number_input(
                "Header row",
                min_value=1,
                max_value=1000,
                value=int(detected),
                step=1,
                key=f"header_row::{file_id}::{sheet}",
                help="The row that holds the column names. Rows above it (titles, notes) are "
                "skipped. It is detected automatically; change it if the detection is wrong.",
            )
        )
        skip = st.checkbox(
            "Skip template rows at the end",
            value=True,
            key=f"skip_template::{file_id}::{sheet}",
            help="Rows at the end that hold only row numbers or the same repeated default "
            "values (a pre-filled template) are not data. A row with a name, date, or amount "
            "is always kept.",
        )
    if chosen == detected:
        sheets[index] = original
    elif chosen != sheets[index].get("header_row", 1):
        try:
            sheets[index] = api.sheet_layout(inspection["upload_id"], sheet, chosen)
        except ApiError as error:
            show_api_error(error)
    summary = layout_summary(sheets[index], skip)
    if summary and sheets[index].get("table_like_rows_above"):
        summary_slot.warning(summary, icon=":material/warning:")
    elif summary:
        summary_slot.info(summary, icon=":material/table_view:")
    return (None if chosen == detected else chosen), skip


def _sheet_headers(sheet: str | None) -> list[str]:
    inspection = st.session_state.get("inspection") or {}
    for info in inspection.get("sheets", []):
        if sheet is None or info["name"] == sheet:
            return info.get("columns", [])
    return []


def _import(
    api: ApiClient,
    upload_id: str,
    sheets: list[str | None],
    name: str | None,
    number_format: str,
    date_order: str,
    text_columns: list[str],
    header_row: int | None = None,
    skip_template_rows: bool = True,
) -> None:
    try:
        created = []
        for sheet in sheets:
            headers = set(_sheet_headers(sheet))
            keep = [h for h in text_columns if h in headers]
            created.append(
                api.create_dataset(
                    upload_id,
                    sheet,
                    name,
                    number_format,
                    date_order,
                    keep,
                    header_row,
                    skip_template_rows,
                )
            )
        with st.spinner("Importing and profiling data…"):
            records = wait_for_datasets(api, [c["id"] for c in created])
    except ApiError as error:
        show_api_error(error)
        return
    for record in records:
        label = md_escape(record["name"])
        if record["status"] == "ready":
            st.success(
                f"Imported **{label}** ({fmt_count(record['row_count'])} rows, "
                f"{fmt_count(record['column_count'])} columns)."
            )
            layout_caption = import_layout_caption(record.get("layout"))
            if layout_caption:
                st.caption(f":material/table_view: {layout_caption}")
        elif record["status"] == "failed":
            st.error(f"**{label}** could not be imported: {md_escape(record['error'])}")
        else:
            st.warning(f"**{label}** is still processing. Refresh in a moment.")
    ready = [r for r in records if r["status"] == "ready"]
    if ready:
        dataset_id = ready[0]["id"]
        set_active_dataset_id(dataset_id)
        st.session_state[_IMPORTED_DATASET] = dataset_id
        st.session_state["ds_dataset"] = dataset_id


# ------------------------------------------------------------------ details
def _datasets_table(datasets: list[dict[str, Any]]) -> None:
    frame = pd.DataFrame(
        {
            "Name": [d["name"] for d in datasets],
            "Status": [d["status"].title() for d in datasets],
            "Rows": [d["row_count"] for d in datasets],
            "Columns": [d["column_count"] for d in datasets],
            "Source": [d["source_filename"] for d in datasets],
            "Created": [d["created_at"][:16].replace("T", " ") for d in datasets],
        }
    )
    st.dataframe(frame, hide_index=True)


_STAT_COLUMNS = ("Min", "Max", "Mean", "Median")


def _fmt_number(value: float | None) -> str:
    """Indonesian format (4.000.000 / 38.247.512,50 / 0,0045); blank when not applicable."""
    return fmt_stat(value)


def _profile_tab(profile: dict[str, Any]) -> None:
    cols = st.columns(4)
    cols[0].metric("Rows", fmt_count(profile["row_count"]))
    cols[1].metric("Columns", fmt_count(profile["column_count"]))
    cols[2].metric("Duplicate rows", fmt_count(profile["duplicate_row_count"]))
    cols[3].metric("Missing cells", f"{fmt_number(profile['missing_pct'])}%")

    table = pd.DataFrame(
        {
            "Column": list(column_labels(profile["columns"]).values()),
            "Type": [TYPE_LABELS[c["logical_type"]] for c in profile["columns"]],
            "Missing": [
                f"{fmt_int(c['null_count'])} ({fmt_number(c['null_pct'])}%)"
                for c in profile["columns"]
            ],
            "Unique": [c["unique_count"] for c in profile["columns"]],
            "Min": [_fmt_number(c["min"]) or (c["date_min"] or "") for c in profile["columns"]],
            "Max": [_fmt_number(c["max"]) or (c["date_max"] or "") for c in profile["columns"]],
            "Mean": [_fmt_number(c["mean"]) for c in profile["columns"]],
            "Median": [_fmt_number(c["median"]) for c in profile["columns"]],
            "Most frequent": [
                ", ".join(f"{v['value']} ({fmt_int(v['count'])})" for v in c["top_values"][:3])
                for c in profile["columns"]
            ],
        }
    )
    # Keep the long "Most frequent" text from squeezing the statistics columns.
    st.dataframe(
        table,
        hide_index=True,
        column_config={
            **{name: st.column_config.TextColumn(width=120) for name in _STAT_COLUMNS},
            "Most frequent": st.column_config.TextColumn(width="medium"),
        },
    )


def _mapping_tab(
    api: ApiClient, dataset_id: str, state: dict[str, Any], labels: dict[str, str]
) -> None:
    st.info(
        "**Optional.** Every column is already imported and can be used in AI Analyst. "
        "These roles tell **Client Analytics** which column identifies a client and when "
        "they bought, so it can count new, returning, and not-returned clients; they also "
        "tell the AI what you mean by *client* or *revenue*. If your data has no such "
        "column, leave the role on **— Not used —**. Without a client and a date role, Client "
        "Analytics and client-retention questions in AI Analyst are unavailable.",
        icon=":material/help:",
    )
    flash_key = f"mapping-confirmed-{dataset_id}"
    if st.session_state.pop(flash_key, False):
        st.success("Column mapping saved.", icon=":material/check_circle:")
    saved = state["mapping"]
    if saved:
        st.markdown(
            f":green[:material/verified: **Column mapping confirmed**] "
            f"on {saved['confirmed_at'][:16].replace('T', ' ')} UTC. "
            "You can change it below at any time."
        )
    else:
        st.markdown(
            ":orange[:material/pending: **Column mapping not confirmed.**] "
            "The selections below are suggestions. They are not used in any analysis "
            "until you review and confirm them."
        )
    if state.get("unique_clients") is not None:
        st.caption(
            f"{fmt_int(state['unique_clients'])} unique clients (counted by unique client "
            "identity, not by transactions)."
        )

    current = saved or state["draft"]
    suggestions = {s["role"]: s["candidates"] for s in state["suggestions"]}
    with st.form(f"mapping-{dataset_id}"):
        choices: dict[str, str | None] = {}
        for role, label in ROLE_LABELS.items():
            options = [NOT_USED, *state["compatible_columns"].get(role, [])]
            selected = current.get(role)
            index = options.index(selected) if selected in options else 0
            value = st.selectbox(
                label,
                options,
                index=index,
                key=f"role-{dataset_id}-{role}",
                format_func=lambda name: labels.get(name, name),
            )
            choices[role] = None if value == NOT_USED else value
            st.caption(suggestion_caption(suggestions.get(role) or [], choices[role], labels))
        submitted = st.form_submit_button("Confirm column mapping", type="primary")

    if submitted:
        try:
            api.confirm_mapping(dataset_id, choices)
        except ApiError as error:
            show_api_error(error)
        else:
            # Re-render so the status, client count, and warnings reflect the saved mapping.
            st.session_state[flash_key] = True
            st.rerun()
    render_notes(state["warnings"])


# --------------------------------------------------------------- management
def _forget_dataset(dataset_id: str) -> None:
    """Drop session references to a deleted dataset."""
    if get_active_dataset_id() == dataset_id:
        set_active_dataset_id(None)
    st.session_state.get(AA_CONVERSATIONS, {}).pop(dataset_id, None)


def _delete_controls(api: ApiClient, dataset: dict[str, Any]) -> None:
    st.warning(
        f"Delete **{md_escape(dataset['name'])}** with its data, column mapping, and all of its "
        "AI Analyst conversations? This cannot be undone.",
        icon=":material/delete:",
    )
    left, right, _ = st.columns([1, 1, 3])
    if left.button("Delete permanently", type="primary", key="ds_delete_confirm"):
        st.session_state.pop(_CONFIRM, None)
        try:
            api.delete_dataset(dataset["id"])
        except ApiError as error:
            show_api_error(error)
            return
        _forget_dataset(dataset["id"])
        st.session_state[_FLASH] = f"Dataset **{md_escape(dataset['name'])}** deleted."
        st.rerun()
    if right.button("Cancel", key="ds_delete_cancel"):
        st.session_state.pop(_CONFIRM, None)
        st.rerun()


def _manage(api: ApiClient, dataset: dict[str, Any]) -> None:
    """Rename or delete the selected dataset (delete asks for confirmation first)."""
    dataset_id = dataset["id"]
    # Inline, not in an expander: Streamlit resets an expander whose `expanded` argument
    # changes between reruns, which hid the delete confirmation in local testing.
    name_col, save_col, delete_col = st.columns([3, 1, 1], vertical_alignment="bottom")
    new_name = name_col.text_input(
        "Dataset name", value=dataset["name"], max_chars=120, key=f"ds_rename_{dataset_id}"
    )
    if save_col.button(
        "Rename", icon=":material/edit:", key=f"ds_rename_save_{dataset_id}", width="stretch"
    ):
        if not new_name.strip():
            st.error("The dataset name cannot be empty.", icon=":material/error:")
        else:
            try:
                api.rename_dataset(dataset_id, new_name.strip())
            except ApiError as error:
                show_api_error(error)
            else:
                st.session_state[_FLASH] = "Dataset renamed."
                st.rerun()
    processing = dataset["status"] == "processing"
    if delete_col.button(
        "Delete",
        icon=":material/delete:",
        key=f"ds_delete_{dataset_id}",
        disabled=processing,
        help="Available once the import has finished." if processing else None,
        width="stretch",
    ):
        st.session_state[_CONFIRM] = dataset_id
    if st.session_state.get(_CONFIRM) == dataset_id:
        _delete_controls(api, dataset)


def _dataset_detail(api: ApiClient, dataset: dict[str, Any]) -> None:
    st.markdown(f"#### {md_escape(dataset['name'])}  \n{STATUS_LABELS[dataset['status']]}")
    if dataset["status"] == "failed":
        st.error(md_escape(dataset["error"] or "Import failed."))
        return
    if dataset["status"] == "processing":
        st.info("This dataset is still being imported.")
        return
    if st.button("Periksa kualitas data", icon=":material/fact_check:"):
        open_in_cleaning(dataset["id"])
    if dataset.get("number_format") in NUMBER_FORMATS and dataset["number_format"] != "auto":
        st.caption(f"Number format: {NUMBER_FORMATS[dataset['number_format']]}")
    layout_caption = import_layout_caption(dataset.get("layout"))
    if layout_caption:
        st.caption(f":material/table_view: {layout_caption}")

    columns: list[dict[str, Any]] = []
    try:
        columns = api.columns(dataset["id"])
    except ApiError as error:
        show_api_error(error)
    if columns:
        # Real-data feedback: say plainly that every column came in and can be used.
        st.caption(
            f":material/view_column: {columns_summary(columns)}. All of them can be used in "
            "AI Analyst; the full list with types is in the Columns tab."
        )

    profile_tab, mapping_tab, preview_tab, columns_tab = st.tabs(
        ["Profile", "Column mapping (optional)", "Preview", f"Columns ({len(columns)})"]
    )

    with profile_tab:
        try:
            profile = api.profile(dataset["id"])
        except ApiError as error:
            show_api_error(error)
        else:
            render_notes(profile["notes"])
            for column in profile["columns"]:
                render_notes(column["notes"], prefix=column["original_name"] or column["name"])
            _profile_tab(profile)

    with mapping_tab:
        try:
            state = api.column_mapping(dataset["id"])
        except ApiError as error:
            show_api_error(error)
        else:
            _mapping_tab(api, dataset["id"], state, column_labels(columns))

    with preview_tab:
        try:
            preview = api.preview(dataset["id"], limit=50)
        except ApiError as error:
            show_api_error(error)
        else:
            render_result(preview, labels={c["name"]: c["original_name"] for c in columns})
            st.caption(f"First {preview['row_count']} rows.")

    with columns_tab:
        if columns:
            st.dataframe(
                pd.DataFrame(
                    {
                        "Column": [c["original_name"] for c in columns],
                        "SQL name": [c["name"] for c in columns],
                        "Type": [TYPE_LABELS[c["logical_type"]] for c in columns],
                        "Unconverted values": [c["failed_conversions"] for c in columns],
                        "Notes": [len(c.get("notes", [])) for c in columns],
                    }
                ),
                hide_index=True,
            )


def main() -> None:
    """Render the page."""
    page_header("Data Sources", "Upload Excel or CSV files and check how they were read.")
    api = get_client()
    _upload_section(api)

    try:
        datasets = api.list_datasets()
    except ApiError as error:
        show_api_error(error)
        return

    imported_id = st.session_state.get(_IMPORTED_DATASET)
    imported = next(
        (d for d in datasets if d["id"] == imported_id and d["status"] == "ready"), None
    )
    if imported:
        with st.container(border=True):
            st.markdown(f"**{md_escape(imported['name'])} siap diperiksa.**")
            if st.button(
                "Lanjut ke pemeriksaan data", type="primary", icon=":material/arrow_forward:"
            ):
                st.session_state.pop(_IMPORTED_DATASET, None)
                open_in_cleaning(imported["id"])

    st.subheader("Datasets")
    flash = st.session_state.pop(_FLASH, None)
    if flash:
        st.success(flash, icon=":material/check_circle:")
    if not datasets:
        empty_state("No datasets yet. Upload a file to get started.")
        return
    _datasets_table(datasets)

    active = resolve_active(datasets)
    ids = [d["id"] for d in datasets]
    names = {d["id"]: d["name"] for d in datasets}
    selected = st.selectbox(
        "Inspect dataset",
        ids,
        index=ids.index(active["id"]) if active else 0,
        format_func=names.__getitem__,
        key="ds_dataset",
    )
    chosen = next(d for d in datasets if d["id"] == selected)
    if chosen["status"] == "ready":
        set_active_dataset_id(selected)
    if st.session_state.get(_CONFIRM) not in (None, selected):
        st.session_state.pop(_CONFIRM)  # a pending confirmation never applies to another one
    with st.container(border=True):
        _manage(api, chosen)
        _dataset_detail(api, chosen)


main()
