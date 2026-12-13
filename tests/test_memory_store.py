from __future__ import annotations

from pathlib import Path

import pytest

from agent_engineering.memory_store import SQLiteMemoryStore

AGENT_A = "a" * 32
AGENT_B = "b" * 32


def test_memory_survives_store_restart(tmp_path: Path) -> None:
    database = tmp_path / "memory.sqlite"
    first = SQLiteMemoryStore(database)
    saved = first.add(AGENT_A, "Project uses a product-first roadmap", "project note")

    restarted = SQLiteMemoryStore(database)

    assert restarted.list(AGENT_A) == [saved]


def test_memory_is_isolated_by_agent(tmp_path: Path) -> None:
    store = SQLiteMemoryStore(tmp_path / "memory.sqlite")
    saved = store.add(AGENT_A, "private fact for agent A")

    assert store.search(AGENT_B, "private fact") == []
    assert store.delete(AGENT_B, saved.id) is False
    assert store.list(AGENT_A) == [saved]


def test_search_is_case_insensitive_and_prefers_content_match(tmp_path: Path) -> None:
    store = SQLiteMemoryStore(tmp_path / "memory.sqlite")
    source_match = store.add(AGENT_A, "A note about priorities", "planning")
    content_match = store.add(AGENT_A, "Planning is product first", "meeting")

    results = store.search(AGENT_A, "planning")

    assert [entry.id for entry in results] == [content_match.id, source_match.id]


def test_delete_removes_entry_from_list_and_search(tmp_path: Path) -> None:
    store = SQLiteMemoryStore(tmp_path / "memory.sqlite")
    saved = store.add(AGENT_A, "Remember this temporary preference")

    assert store.delete(AGENT_A, saved.id) is True
    assert store.list(AGENT_A) == []
    assert store.search(AGENT_A, "temporary") == []
    assert store.delete(AGENT_A, saved.id) is False


@pytest.mark.parametrize("bad_agent", ["", "not-an-id", "a" * 31, "A" * 32])
def test_invalid_agent_ids_are_rejected(tmp_path: Path, bad_agent: str) -> None:
    store = SQLiteMemoryStore(tmp_path / "memory.sqlite")
    with pytest.raises(ValueError, match="agent_id"):
        store.list(bad_agent)


def test_memory_content_and_source_limits_are_enforced(tmp_path: Path) -> None:
    store = SQLiteMemoryStore(tmp_path / "memory.sqlite")
    with pytest.raises(ValueError, match="content"):
        store.add(AGENT_A, "x" * 8_001)
    with pytest.raises(ValueError, match="source"):
        store.add(AGENT_A, "valid content", "s" * 201)


def test_query_and_result_limits_are_enforced(tmp_path: Path) -> None:
    store = SQLiteMemoryStore(tmp_path / "memory.sqlite")
    with pytest.raises(ValueError, match="query"):
        store.search(AGENT_A, "q" * 201)
    with pytest.raises(ValueError, match="limit"):
        store.list(AGENT_A, 21)
    with pytest.raises(ValueError, match="limit"):
        store.search(AGENT_A, "query", 0)


def test_like_wildcards_are_treated_as_literal_text(tmp_path: Path) -> None:
    store = SQLiteMemoryStore(tmp_path / "memory.sqlite")
    store.add(AGENT_A, "100% of tasks are local")
    store.add(AGENT_A, "1000 tasks are local")

    assert [entry.content for entry in store.search(AGENT_A, "100%")] == [
        "100% of tasks are local"
    ]
