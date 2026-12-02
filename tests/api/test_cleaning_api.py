from fastapi.testclient import TestClient

CSV = (
    "Client ID,Date,Status\n"
    "001,2026-10-01,\u200bactive\u200b\n"
    "001,2026-10-01,\u200bactive\u200b\n"
    ",2026-10-03,review\n"
    "002,,review\n"
    ",,review\n"
    "003,2026-11-01,\n"
).encode()


def _import(client: TestClient) -> str:
    upload = client.post("/datasets/inspect", files={"file": ("services.csv", CSV)})
    assert upload.status_code == 200
    created = client.post(
        "/datasets",
        json={
            "upload_id": upload.json()["upload_id"],
            "skip_template_rows": False,
        },
    )
    assert created.status_code == 201
    return created.json()["id"]


def _confirm_roles(client: TestClient, dataset_id: str) -> None:
    response = client.put(
        f"/datasets/{dataset_id}/column-mapping",
        json={"client_id": "client_id", "transaction_date": "date"},
    )
    assert response.status_code == 200


def test_quality_distinguishes_missing_fields_from_excluded_retention_rows(
    client: TestClient,
) -> None:
    dataset_id = _import(client)
    url = f"/datasets/{dataset_id}/quality"

    response = client.get(url)
    assert response.status_code == 200
    general = response.json()
    assert general["status"] == "ready_with_notes"
    assert general["rows"] == 6
    assert general["eligible_rows"] is None
    missing = {
        issue["column"]: issue["rows"] for issue in general["issues"] if issue["code"] == "missing"
    }
    assert missing == {"client_id": 2, "date": 2, "status": 1}
    duplicates = next(issue for issue in general["issues"] if issue["code"] == "duplicates")
    assert duplicates["rows"] == 1
    examples = client.get(
        f"{url}/examples", params={"code": "missing", "column": "client_id"}
    ).json()
    assert examples["rows"] == [[None, "2026-10-03", "review"], [None, None, "review"]]

    assert client.get(url, params={"target": "retention"}).json()["status"] == "needs_review"
    _confirm_roles(client, dataset_id)
    retention = client.get(url, params={"target": "retention"}).json()
    assert retention["status"] == "ready_with_notes"
    assert retention["eligible_rows"] == 3


def test_preview_and_apply_leave_the_source_unchanged_and_retry_reuses_the_copy(
    client: TestClient,
) -> None:
    dataset_id = _import(client)
    _confirm_roles(client, dataset_id)
    url = f"/datasets/{dataset_id}"
    before = client.get(f"{url}/preview").json()["rows"]
    plan = {"trim_text": True, "remove_duplicates": True, "exclude_invalid_retention": True}

    preview = client.post(f"{url}/cleaning/preview", json=plan)
    assert preview.status_code == 200
    summary = preview.json()
    assert summary["effect"]["source_rows"] == 6
    assert summary["effect"]["result_rows"] == 2
    assert summary["effect"]["excluded_rows"] == 3
    assert summary["effect"]["removed_duplicates"] == 1
    assert summary["effect"]["trimmed_rows"] == 2
    assert sorted(summary["sample"]["rows"]) == [
        ["001", "2026-10-01", "active"],
        ["003", "2026-11-01", None],
    ]
    assert len(client.get("/datasets").json()) == 1

    body = {"plan": plan, "revision": summary["revision"]}
    applied = client.post(f"{url}/cleaning/apply", json=body)
    assert applied.status_code == 200
    derived = applied.json()
    cleaned = f"/datasets/{derived['id']}"
    assert derived["id"] != dataset_id
    assert derived["cleaning"]["source_dataset_id"] == dataset_id
    assert derived["cleaning"]["removed_duplicates"] == 1
    assert client.get(f"{url}/preview").json()["rows"] == before
    assert client.get(f"{cleaned}/column-mapping").json()["mapping"]["client_id"] == "client_id"
    assert sorted(client.get(f"{cleaned}/preview").json()["rows"]) == sorted(
        summary["sample"]["rows"]
    )
    report = client.get(f"{cleaned}/quality", params={"target": "retention"}).json()
    assert report["eligible_rows"] == 2
    assert report["status"] == "ready_with_notes"
    assert client.post(f"{url}/cleaning/apply", json=body).json()["id"] == derived["id"]
    assert len(client.get("/datasets").json()) == 2


def test_apply_rejects_changes_made_after_preview(client: TestClient) -> None:
    dataset_id = _import(client)
    url = f"/datasets/{dataset_id}/cleaning"
    plan = {"remove_duplicates": True}
    preview = client.post(f"{url}/preview", json=plan)
    assert preview.status_code == 200

    response = client.post(
        f"{url}/apply",
        json={"plan": {**plan, "trim_text": True}, "revision": preview.json()["revision"]},
    )
    assert response.status_code == 422
    assert len(client.get("/datasets").json()) == 1


def test_cannot_exclude_retention_rows_without_a_confirmed_mapping(client: TestClient) -> None:
    dataset_id = _import(client)
    response = client.post(
        f"/datasets/{dataset_id}/cleaning/preview", json={"exclude_invalid_retention": True}
    )

    assert response.status_code == 422
    assert len(client.get("/datasets").json()) == 1
