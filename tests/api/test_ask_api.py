"""Task 18: ask and conversation endpoints."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.core.config import Settings
from backend.main import create_app
from tests.api.test_mapping_api import _dataset
from tests.llm_fakes import FakeLLMClient
from tests.services.test_orchestrator import insight_echo, plan

CAFE_CSV = b"Item,Quantity,Transaction Date\nCoffee,2,2026-11-05\nTea,,2026-11-06\n"


def _client(settings: Settings, *responses) -> tuple[TestClient, FakeLLMClient]:
    fake = FakeLLMClient(responses=list(responses))
    app = create_app(settings.model_copy(update={"openai_model": "fake-model"}), llm_client=fake)
    return TestClient(app), fake


def test_llm_not_configured(client: TestClient) -> None:
    dataset_id = _dataset(client)

    response = client.post("/analyses/ask", json={"dataset_id": dataset_id, "question": "x?"})

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "llm_not_configured"
    assert client.get("/conversations", params={"dataset_id": dataset_id}).json() == []


@pytest.mark.parametrize(
    ("question", "language", "count_text"),
    [
        ("apa saja kolom nya?", "id", "3 kolom"),
        ("berapa kolom data nya ini?", "id", "3 kolom"),
        ("Tolong sebutkan nama kolom pada file ini", "id", "3 kolom"),
        ("How many columns does this dataset have?", "en", "3 columns"),
        ("What are the column names in this dataset?", "en", "3 columns"),
    ],
)
def test_column_questions_use_dataset_metadata(
    settings: Settings, question: str, language: str, count_text: str
) -> None:
    client, fake = _client(settings, plan(sql="SELECT * FROM dataset LIMIT 0"))
    with client:
        dataset_id = _dataset(client, CAFE_CSV, "cafe.csv")
        response = client.post(
            "/analyses/ask", json={"dataset_id": dataset_id, "question": question}
        )
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "answered"
        assert count_text in body["answer"]
        assert body["language"] == language
        assert body["table"]["row_count"] == 3
        assert [row[0] for row in body["table"]["rows"]] == [
            "Item",
            "Quantity",
            "Transaction Date",
        ]
        assert body["sql"] is None
        assert body["usage"]["requests"] == 0
        saved = client.get(f"/conversations/{body['conversation_id']}").json()
        assert saved["analyses"][0]["answer"] == body["answer"]
    assert fake.calls == []


def test_question_about_missing_values_in_a_column_still_uses_sql(settings: Settings) -> None:
    client, fake = _client(
        settings,
        plan(sql="SELECT COUNT(*) AS missing FROM dataset WHERE quantity IS NULL"),
        insight_echo,
    )
    with client:
        dataset_id = _dataset(client, CAFE_CSV, "cafe.csv")
        response = client.post(
            "/analyses/ask",
            json={"dataset_id": dataset_id, "question": "Berapa baris yang kolom Quantity kosong?"},
        )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "answered"
    assert body["table"]["rows"] == [[1]]
    assert len(fake.calls) == 2


def test_ask_and_read_the_conversation(settings: Settings) -> None:
    client, _ = _client(settings, plan(), insight_echo)
    with client:
        dataset_id = _dataset(client)
        client.put(f"/datasets/{dataset_id}/column-mapping",
                   json={"client_id": "id_klien", "transaction_date": "tanggal_layanan",
                         "department": "departemen"})  # fmt: skip

        answer = client.post(
            "/analyses/ask", json={"dataset_id": dataset_id, "question": "Klien per departemen?"}
        )
        body = answer.json()
        listed = client.get("/conversations", params={"dataset_id": dataset_id}).json()
        conversation = client.get(f"/conversations/{body['conversation_id']}").json()
        deleted = client.delete(f"/conversations/{body['conversation_id']}")
        missing = client.get(f"/conversations/{body['conversation_id']}")

    assert answer.status_code == 200 and body["status"] == "answered"
    assert body["table"]["rows"] and body["chart"]["type"] == "bar"
    assert body["usage"]["requests"] == 2
    assert [c["id"] for c in listed] == [body["conversation_id"]]
    assert listed[0]["analysis_count"] == 1
    assert conversation["analyses"][0]["analysis_id"] == body["analysis_id"]
    assert deleted.status_code == 204 and missing.status_code == 404


def test_ask_rejects_bad_requests(settings: Settings) -> None:
    client, fake = _client(settings)
    with client:
        dataset_id = _dataset(client)
        empty = client.post("/analyses/ask", json={"dataset_id": dataset_id, "question": "  "})
        extra = client.post(
            "/analyses/ask", json={"dataset_id": dataset_id, "question": "x", "sql": "DROP"}
        )
        unknown = client.post("/analyses/ask", json={"dataset_id": "nope", "question": "x"})
        bad_conversation = client.post(
            "/analyses/ask",
            json={"dataset_id": dataset_id, "conversation_id": "nope", "question": "x"},
        )

    assert empty.status_code == 422 and extra.status_code == 422
    assert unknown.status_code == 404 and bad_conversation.status_code == 404
    assert fake.calls == []


def test_deleting_a_dataset_deletes_its_conversations(settings: Settings) -> None:
    client, _ = _client(settings, plan(), insight_echo)
    with client:
        dataset_id = _dataset(client)
        body = client.post(
            "/analyses/ask", json={"dataset_id": dataset_id, "question": "Klien per departemen?"}
        ).json()
        client.delete(f"/datasets/{dataset_id}")

        assert client.get(f"/conversations/{body['conversation_id']}").status_code == 404
