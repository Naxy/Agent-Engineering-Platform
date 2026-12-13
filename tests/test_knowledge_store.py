from __future__ import annotations

import pytest

from agent_engineering.knowledge_store import KnowledgeStore


def test_knowledge_store_add_list_search_update_and_delete(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite")
    document = store.add(
        "Expense policy",
        "Employees may claim travel expenses within thirty days with an itemized receipt.",
    )

    assert document["title"] == "Expense policy"
    assert len(store.list()) == 1
    results = store.search("travel expenses receipt")
    assert len(results) == 1
    assert results[0]["source_id"] == document["id"]
    assert results[0]["title"] == "Expense policy"
    assert "travel" in results[0]["excerpt"].lower()

    updated = store.update(
        document["id"], "Updated policy", "Meals require manager approval before reimbursement."
    )
    assert updated["title"] == "Updated policy"
    assert store.search("travel expenses") == []
    assert store.search("manager approval")[0]["source_id"] == document["id"]

    store.delete(document["id"])
    assert store.list() == []
    assert store.search("manager approval") == []


@pytest.mark.parametrize(
    ("title", "content"),
    [("", "content"), ("title", ""), ("x" * 161, "content"), ("title", "x" * 20001)],
)
def test_knowledge_store_rejects_invalid_documents(tmp_path, title, content):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite")
    with pytest.raises(ValueError):
        store.add(title, content)


def test_knowledge_store_search_validates_query_and_limit(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite")
    store.add("Policy", "Travel requires prior manager approval.")
    with pytest.raises(ValueError):
        store.search("!!!")
    with pytest.raises(ValueError):
        store.search("travel", 0)
    with pytest.raises(ValueError):
        store.search("x" * 501)


def test_knowledge_store_update_and_delete_require_existing_document(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite")
    with pytest.raises(KeyError):
        store.update("a" * 32, "Missing", "No document")
    with pytest.raises(KeyError):
        store.delete("a" * 32)


def test_knowledge_store_fts_query_is_literal_not_fts_syntax(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite")
    store.add("Policy", "Travel policy covers mileage and hotels.")
    # FTS operators and punctuation supplied by the user are tokenized and quoted.
    assert store.search('" OR * NEAR(1) travel') == []
    assert store.search("travel policy")



def test_knowledge_store_search_tokenizes_words_and_hyphens(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite")
    store.add("Travel policy", "Employees can claim travel expenses with receipts.")
    assert store.search("travel expenses")
    assert store.search("travel-expenses") == []


@pytest.mark.parametrize("value", ["title\\x00suffix", "content\\x00suffix"])
def test_knowledge_store_rejects_actual_null_bytes(tmp_path, value):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite")
    with pytest.raises(ValueError, match="null character"):
        store.add(value, "valid content")