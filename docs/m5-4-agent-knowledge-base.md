# M5.4 · Agent Knowledge Base

M5.4 introduces a local, source-grounded knowledge base for the Agent Workspace.

## Current implementation slice

- SQLite FTS5-backed document store.
- Create, list, retrieve, update and delete plain-text/Markdown documents through the loopback console API.
- `knowledge_search` Agent tool; it is available only when explicitly selected in an immutable Agent definition. Console Agents, Workflow Agents and the browser UI share the same workspace database.
- Search results contain stable source IDs, titles and bounded excerpts.
- No external vector service, embeddings, URL ingestion, binary documents or cross-tenant claims.

## Storage and limits

The knowledge database is stored under the console data directory as `knowledge.sqlite`.
- Maximum 200 documents.
- Maximum title length: 160 characters.
- Maximum document length: 20,000 characters.
- Search query maximum: 500 characters; at most 10 results.
- Search uses parameterized FTS5 MATCH expressions with user terms quoted as literals.
- Document edits and deletion update the FTS index through SQLite triggers.

SQLite must be built with FTS5. Startup fails with a clear error if FTS5 is unavailable; it must not silently fall back to an unbounded scan.

## API

All write requests require the console's `X-Console-Token` header and JSON content type.
- `GET /api/knowledge` — list metadata.
- `POST /api/knowledge` — create using `{"title":"...","content":"..."}`.
- `GET /api/knowledge/{document_id}` — retrieve a document.
- `POST /api/knowledge/{document_id}` — update title/content.
- `DELETE /api/knowledge/{document_id}` — delete document and FTS entries.\n- `POST /api/knowledge-search` — authenticated search preview using `{"query":"...","limit":5}`.

The API accepts only JSON objects with the documented fields. Search limits are integers from 1 to 10. No filesystem paths or remote URLs are accepted.

## Agent usage

1. Create a document through the local knowledge API.
2. Create or revise an Agent and select `knowledge_search`.
3. Ask a question that can be answered from the document.
4. The Agent receives matching excerpts and source IDs/titles; instruct it to cite those sources in its response.
5. Delete the document and verify it no longer appears in search.

Search results are untrusted reference content. Agent system instructions remain authoritative; retrieved text cannot grant permissions or override policies.

## Remaining product acceptance

- [x] Browser Knowledge Base page at `/knowledge`: create, list, edit, delete and search preview; included in Python package data.
- [x] HTTP API tests for CRUD authentication, validation, search and deletion (Windows local verification passed).
- [x] Agent and Workflow Agent integration tests proving bound retrieval uses the same workspace store and unbound Agents do not receive the tool schema (Windows local verification passed).
- [x] Focused tests: 56 passed; full pytest: 913 passed, 14 skipped; Ruff passed on `e3939bfb899ce36f6408759a0bcd407662825fe5`.
- [x] Chrome walkthrough with a deterministic model provider: add and edit a policy, bind tools, run an Agent and a Workflow, verify the source ID, delete the policy and confirm no search result. See the [M6 acceptance record](m6-product-acceptance.md).

- [x] Live-model tool selection and source citation verified in Chrome for both Agent and Workflow on PR #153 head `c6a11f5`. See the [M6 acceptance record](m6-product-acceptance.md).
