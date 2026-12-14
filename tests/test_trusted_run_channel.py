import base64
import hmac
import json
import os
import secrets
import subprocess
import sys

import pytest

from agent_engineering.authorization import SQLiteAuthorizationStore
from agent_engineering.queue import SQLiteRunQueue
from agent_engineering.trusted_run_channel import DOMAIN, KEY_ENV, WIRE_LIMIT, decode_frame


def _token(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _frame(payload, key):
    if not isinstance(payload, bytes):
        payload = json.dumps(payload).encode()
    return json.dumps({
        "version": 2,
        "payload": _token(payload),
        "mac": _token(hmac.digest(key, DOMAIN + payload, "sha256")),
    }).encode()


def _payload():
    return {
        "id": "request",
        "method": "submit",
        "params": {"run_id": "sample", "input": "hello"},
        "principal": {
            "actor": "alice",
            "kind": "human",
            "tenant": {"id": "team", "max_outstanding": 5},
            "action": "submit",
            "scope": "tenant",
            "policy_version": 0,
        },
    }


@pytest.mark.parametrize("field, value", [
    ("action", "status"), ("kind", "unknown"), ("policy_version", True),
    ("scope", "owner"), ("tenant", {"id": "team", "max_outstanding": 0}),
    ("unexpected", True),
])
def test_authenticated_payload_rejects_invalid_identity(field, value):
    key = secrets.token_bytes(32)
    payload = _payload()
    payload["principal"][field] = value
    with pytest.raises(ValueError):
        decode_frame(_frame(payload, key), key)


def test_codec_rejects_duplicate_fields_wrong_version_and_noncanonical_tokens():
    key = secrets.token_bytes(32)
    payload = json.dumps(_payload()).encode()
    frame = _frame(payload, key)
    for invalid in (
        _frame(payload.replace(b'"actor":', b'"actor":"duplicate","actor":'), key),
        frame.replace(b'"version": 2', b'"version": 1'),
        frame.replace(b'"version": 2', b'"version": 2,"version": 2'),
        frame.replace(b'"mac": "', b'"mac": "='),
        frame.replace(b'"version": 2', b'"version": 2,"unexpected": true'),
        b"x" * (WIRE_LIMIT + 1),
    ):
        with pytest.raises(ValueError):
            decode_frame(invalid, key)


def test_trusted_host_rejects_invalid_frames_before_opening_database(tmp_path):
    key = secrets.token_bytes(32)
    db = tmp_path / "missing" / "runtime.db"
    command = [
        sys.executable, "-m", "agent_engineering.run_host_json",
        "--mode", "trusted-v2", "--db", str(db),
    ]
    frame = _frame(_payload(), key)
    tampered = json.loads(frame)
    tampered["payload"] = _token(json.dumps(_payload() | {"id": "altered"}).encode())
    tampered_frame = json.dumps(tampered).encode()
    legacy = json.dumps({"principal": {}, "request": {"version": 1}}).encode()
    for stdin, encoded_key in (
        (frame + b"\n", ""),
        (frame + b"\n", _token(secrets.token_bytes(32))),
        (tampered_frame + b"\n", _token(key)),
        (legacy + b"\n", _token(key)),
        (frame + b"\n" + frame + b"\n", _token(key)),
        (frame, _token(key)),
    ):
        process = subprocess.run(
            command, input=stdin, capture_output=True, timeout=10, check=True,
            env=os.environ | {KEY_ENV: encoded_key},
        )
        assert json.loads(process.stdout)["error"] == "invalid_request"
        assert not process.stderr
        assert not db.parent.exists()
    db.parent.mkdir()
    SQLiteRunQueue(db)
    store = SQLiteAuthorizationStore(db)
    store.add_tenant("team")
    store.set_principal("alice", "human")
    store.set_membership("team", "alice")
    process = subprocess.run(
        command, input=frame + b"\n", capture_output=True, timeout=10, check=True,
        env=os.environ | {KEY_ENV: _token(key)},
    )
    assert json.loads(process.stdout)["result"]["status"] == "pending"


def test_key_is_removed_before_dispatch_can_launch_a_child(tmp_path):
    key = secrets.token_bytes(32)
    script = """
import subprocess
import sys
from agent_engineering import run_host_json

class Probe:
    def __init__(self, database):
        pass

    def dispatch(self, *args, **kwargs):
        child = subprocess.run(
            [sys.executable, "-c", "import os; assert 'AEP_RUN_HOST_V2_KEY' not in os.environ"],
            check=True,
        )
        return b'{"ok":true}'

run_host_json.RunHostJsonAdapter = Probe
run_host_json.main()
"""
    process = subprocess.run(
        [sys.executable, "-c", script, "--mode", "trusted-v2", "--db", str(tmp_path / "db")],
        input=_frame(_payload(), key) + b"\n", capture_output=True, timeout=10, check=True,
        env=os.environ | {KEY_ENV: _token(key)},
    )
    assert json.loads(process.stdout) == {"ok": True}
    assert not process.stderr


def test_service_signed_scope_kind_and_current_policy(tmp_path):
    database = tmp_path / "runtime.db"
    SQLiteRunQueue(database)
    store = SQLiteAuthorizationStore(database)
    store.add_tenant("team")
    store.add_tenant("other")
    for actor, kind in (("alice", "human"), ("bot", "service")):
        store.set_principal(actor, kind)
        store.set_membership("team", actor)
    grant = store.create_grant(
        "team", grantor_id="alice", grantee_id="bot", action="submit", scope_kind="tenant",
    )
    payload = _payload()
    principal = payload["principal"]
    principal.update(actor="bot", kind="service")

    def exchange():
        key = secrets.token_bytes(32)
        process = subprocess.run(
            [sys.executable, "-m", "agent_engineering.run_host_json",
             "--mode", "trusted-v2", "--db", str(database)],
            input=_frame(payload, key) + b"\n", capture_output=True, timeout=10, check=True,
            env=os.environ | {KEY_ENV: _token(key)},
        )
        assert not process.stderr
        return json.loads(process.stdout)

    principal["kind"] = "human"
    assert exchange()["error"] == "not_found"
    principal.update(kind="service", tenant={"id": "other", "max_outstanding": 5})
    assert exchange()["error"] == "not_found"
    principal.update(scope="owner", tenant=None)
    assert exchange()["error"] == "invalid_request"
    principal.update(scope="tenant", tenant={"id": "team", "max_outstanding": 5})
    assert exchange()["result"]["status"] == "pending"
    store.revoke_grant("team", grant, actor_id="alice")
    for version in (0, 2**63 - 1):
        principal["policy_version"] = version
        payload["params"]["run_id"] = "revoked"
        assert exchange()["error"] == "not_found"


def test_protocol_mode_is_explicit_and_legacy_preserves_local_calls(tmp_path):
    command = [
        sys.executable, "-m", "agent_engineering.run_host_json",
        "--db", str(tmp_path / "runtime.db"),
    ]
    frame = json.dumps({
        "principal": {"actor": "alice", "permissions": ["status"]},
        "request": {
            "version": 1, "id": "test", "method": "status", "params": {"run_id": "missing"},
        },
    }).encode() + b"\n"
    env = {name: value for name, value in os.environ.items() if name != KEY_ENV}
    missing = subprocess.run(command, input=frame, capture_output=True, timeout=10, env=env)
    assert missing.returncode != 0
    assert not (tmp_path / "runtime.db").exists()
    legacy_command = command + ["--mode", "legacy-local"]
    key = _token(secrets.token_bytes(32))
    mismatch = subprocess.run(
        legacy_command, input=frame, capture_output=True, timeout=10, env=env | {KEY_ENV: key},
    )
    assert mismatch.returncode != 0
    assert key.encode() not in mismatch.stderr
    assert not (tmp_path / "runtime.db").exists()
    local = subprocess.run(
        legacy_command, input=frame, capture_output=True, timeout=10, check=True, env=env,
    )
    assert json.loads(local.stdout)["error"] == "not_found"


@pytest.mark.parametrize(
    "method, params",
    [
        ("budget-summary", {"limit": 50}),
        ("budget-reservation", {"reservation_id": "reservation-1", "limit": 50}),
    ],
)
def test_authenticated_budget_inspection_actions_are_supported(method, params):
    key = secrets.token_bytes(32)
    payload = _payload()
    payload["method"] = method
    payload["params"] = params
    payload["principal"]["action"] = method
    request = decode_frame(_frame(payload, key), key)
    assert request.action == method
    assert request.tenant == "team"
