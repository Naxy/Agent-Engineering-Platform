"""Authenticated, single-exchange Spring run-host request codec."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from dataclasses import dataclass

from agent_engineering.coding_host_json import _invalid_constant, _object, _string, _unique_fields

KEY_ENV = "AEP_RUN_HOST_V2_KEY"
PAYLOAD_LIMIT = 64 * 1024
WIRE_LIMIT = 88 * 1024
DOMAIN = b"aep.run-host.request.v2\0"
ACTIONS = frozenset({
    "submit", "status", "result", "cancel", "budget-summary", "budget-reservation",
})
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_BASE64URL = re.compile(r"[A-Za-z0-9_-]+")


@dataclass(frozen=True)
class TrustedRunRequest:
    id: str
    actor: str
    kind: str
    action: str
    tenant: str | None
    max_outstanding: int | None
    policy_version: int
    scope: str
    params: object


def _decode_token(value: object, limit: int) -> bytes:
    if not isinstance(value, str) or len(value) > (4 * limit + 2) // 3:
        raise ValueError("invalid token length")
    if _BASE64URL.fullmatch(value) is None:
        raise ValueError("invalid token encoding")
    decoded = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if base64.urlsafe_b64encode(decoded).rstrip(b"=").decode("ascii") != value:
        raise ValueError("noncanonical token")
    return decoded


def decode_key(encoded: str) -> bytes:
    key = _decode_token(encoded, 32)
    if len(key) != 32:
        raise ValueError("invalid key")
    return key


def _parse(value: bytes) -> object:
    return json.loads(
        value.decode("utf-8"), object_pairs_hook=_unique_fields, parse_constant=_invalid_constant,
    )


def decode_frame(frame: bytes, key: bytes) -> TrustedRunRequest:
    if len(frame) > WIRE_LIMIT or len(key) != 32:
        raise ValueError("invalid frame")
    envelope = _object(_parse(frame), {"version", "payload", "mac"})
    if type(envelope["version"]) is not int or envelope["version"] != 2:
        raise ValueError("invalid version")
    payload = _decode_token(envelope["payload"], PAYLOAD_LIMIT)
    mac = _decode_token(envelope["mac"], 32)
    if not hmac.compare_digest(mac, hmac.digest(key, DOMAIN + payload, hashlib.sha256)):
        raise ValueError("invalid authentication")
    request = _object(_parse(payload), {"id", "method", "params", "principal"})
    principal = _object(
        request["principal"], {"actor", "kind", "tenant", "action", "policy_version", "scope"},
    )
    request_id = _string(request["id"], limit=128)
    actor = _string(principal["actor"], limit=128)
    action = _string(principal["action"], limit=32)
    kind = principal["kind"]
    policy_version = principal["policy_version"]
    if (
        kind not in ("human", "service") or action not in ACTIONS or action != request["method"]
        or type(policy_version) is not int or not 0 <= policy_version <= 2**63 - 1
    ):
        raise ValueError("invalid identity")
    scope = principal["scope"]
    tenant = principal["tenant"]
    tenant_id = None
    max_outstanding = None
    if tenant is not None:
        fields = _object(tenant, {"id", "max_outstanding"})
        tenant_id = _string(fields["id"], limit=128)
        max_outstanding = fields["max_outstanding"]
        if (
            IDENTIFIER.fullmatch(tenant_id) is None
            or type(max_outstanding) is not int or not 1 <= max_outstanding <= 100_000
        ):
            raise ValueError("invalid tenant")
    if scope != ("owner" if tenant_id is None else "tenant") or (
        kind == "service" and tenant_id is None
    ):
        raise ValueError("invalid scope")
    return TrustedRunRequest(
        request_id, actor, kind, action, tenant_id, max_outstanding, policy_version,
        scope, request["params"],
    )
