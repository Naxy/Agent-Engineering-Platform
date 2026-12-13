from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "agent_python" / "src" / "agent_engineering"


def test_agent_console_links_to_workflows_and_knowledge_base() -> None:
    page = (PACKAGE / "agent_console.html").read_text(encoding="utf-8")
    assert 'href="/workflows"' in page
    assert 'href="/runs"' in page
    assert 'href="/knowledge"' in page
    assert 'href="/runs"' in page


def test_workflow_console_links_to_agent_and_knowledge_base() -> None:
    page = (PACKAGE / "workflow_console.html").read_text(encoding="utf-8")
    assert 'href="/"' in page
    assert 'href="/knowledge"' in page


def test_knowledge_console_links_to_agent_and_workflow() -> None:
    page = (PACKAGE / "knowledge_console.html").read_text(encoding="utf-8")
    assert 'href="/"' in page
    assert 'href="/workflows"' in page
