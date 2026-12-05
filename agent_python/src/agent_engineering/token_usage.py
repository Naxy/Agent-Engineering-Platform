"""Provider-neutral measurements for one model completion."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

_TOKEN_FIELDS = (
    "input_tokens", "output_tokens", "total_tokens", "cached_input_tokens",
    "reasoning_tokens",
)


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """Reported counts, with None identifying an unknown dimension."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    cached_input_tokens: int | None = None
    reasoning_tokens: int | None = None
    invalid_fields: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for field in _TOKEN_FIELDS:
            value = getattr(self, field)
            if value is not None and not _valid_count(value):
                raise ValueError(f"{field} must be a non-negative integer or None")
        if _inconsistent_fields({field: getattr(self, field) for field in _TOKEN_FIELDS}):
            raise ValueError("token usage counts are inconsistent")

    @property
    def usage_available(self) -> bool:
        return any(getattr(self, field) is not None for field in _TOKEN_FIELDS)

    @property
    def status(self) -> Literal["known", "partial", "missing", "invalid"]:
        if self.invalid_fields:
            return "invalid"
        if self.input_tokens is not None and self.output_tokens is not None:
            return "known"
        return "partial" if self.usage_available else "missing"


def _valid_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _inconsistent_fields(values: Mapping[str, int | None]) -> list[str]:
    invalid = []
    input_tokens = values["input_tokens"]
    output_tokens = values["output_tokens"]
    total = values["total_tokens"]
    known_sum = (input_tokens or 0) + (output_tokens or 0)
    if total is not None and (
        total < known_sum
        or (input_tokens is not None and output_tokens is not None and total != known_sum)
    ):
        invalid.append("total_tokens")
    for field, parent in (
        ("cached_input_tokens", input_tokens), ("reasoning_tokens", output_tokens)
    ):
        count = values[field]
        if count is not None and parent is not None and count > parent:
            invalid.append(field)
    return invalid


def normalize_openai_usage(raw: object, *, chat_completions: bool = False) -> TokenUsage:
    """Read either OpenAI usage shape, including compatible gateway aliases."""
    if raw is None:
        return TokenUsage()
    if not isinstance(raw, Mapping):
        return TokenUsage(invalid_fields=("usage",))

    invalid: list[str] = []

    def read(field: str, value: object) -> int | None:
        if value is None:
            return None
        if not _valid_count(value):
            invalid.append(field)
            return None
        return value

    def get(primary: str, alias: str) -> object:
        if chat_completions:
            primary, alias = alias, primary
        return raw.get(primary, raw.get(alias))

    def detail(group: object, field: str, key: str) -> int | None:
        if group is not None and not isinstance(group, Mapping):
            invalid.append(field)
            return None
        return read(field, group.get(key) if group is not None else None)

    values = {
        "input_tokens": read("input_tokens", get("input_tokens", "prompt_tokens")),
        "output_tokens": read("output_tokens", get("output_tokens", "completion_tokens")),
        "total_tokens": read("total_tokens", raw.get("total_tokens")),
        "cached_input_tokens": detail(
            get("input_tokens_details", "prompt_tokens_details"),
            "cached_input_tokens", "cached_tokens",
        ),
        "reasoning_tokens": detail(
            get("output_tokens_details", "completion_tokens_details"),
            "reasoning_tokens", "reasoning_tokens",
        ),
    }
    for field in _inconsistent_fields(values):
        invalid.append(field)
        values[field] = None
    return TokenUsage(**values, invalid_fields=tuple(invalid))
