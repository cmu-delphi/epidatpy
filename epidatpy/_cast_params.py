"""Serializers and validators for cast-API (V5) query parameters."""

from __future__ import annotations

import warnings
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from ._model import InvalidArgumentException


def _format_key_filter_value(value: Any) -> str:
    """Format a single filter value for the cast-API `filtered_keys` term.

    Dates serialize as `YYYY-MM-DD` (the raw DB column format), not the
    `YYYYMMDD` used elsewhere for classic-API date params.
    """
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    return str(value)


def _serialize_key_filters(key_filters: Mapping[str, Any], max_vals: int = 10) -> str | None:
    """Serialize named key filters into the cast-API `key:value` term string.

    The backend takes multiple filters per key as repeated `key:value` terms in a
    single query param, so ``{"pcr_target": ["a", "b"], "geo_value": "ca"}``
    becomes ``"pcr_target:a,pcr_target:b,geo_value:ca"``. Returns `None` for no
    filters.
    """
    if not key_filters:
        return None
    terms: list[str] = []
    over: list[str] = []
    for key, vals in key_filters.items():
        values = vals if isinstance(vals, Sequence) and not isinstance(vals, str) else [vals]
        if len(values) > max_vals:
            over.append(key)
        terms.extend(f"{key}:{_format_key_filter_value(v)}" for v in values)
    if over:
        has = "has" if len(over) == 1 else "have"
        names = ", ".join(f"`{k}`" for k in over)
        warnings.warn(
            f"{names} {has} more than {max_vals} values; the request URL may be too long.",
            UserWarning,
        )
    return ",".join(terms)


def _validate_limit(limit: int | None) -> int | None:
    """Normalize the cast-API `limit`: None or -1 means no limit; otherwise a positive int."""
    if limit is None or limit == -1:
        return None
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise InvalidArgumentException("`limit` must be -1 (no limit) or a positive integer")
    return limit
