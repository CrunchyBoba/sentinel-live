"""Helpers for the JSON files the website reads: rounding, dates, and always-valid JSON."""

from __future__ import annotations

import json
import math
import os

import pandas as pd


def num(x, d: int = 4):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return round(x, d) if math.isfinite(x) else None


def nums(seq, d: int = 4) -> list:
    return [num(v, d) for v in seq]


def days(idx) -> list[str]:
    return [pd.Timestamp(d).strftime("%Y-%m-%d") for d in idx]


def clean(x):
    """Replace any non-finite number with null so the file is always valid JSON for browsers."""
    if isinstance(x, float) and not math.isfinite(x):
        return None
    if isinstance(x, dict):
        return {k: clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v) for v in x]
    return x


def read_json(path: str, default=None):
    if not os.path.exists(path):
        return default if default is not None else {}
    with open(path) as f:
        return json.load(f)


def write_json(path: str, data) -> int:
    """Write compact, strictly valid JSON atomically; returns the size in bytes."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(clean(data), f, separators=(",", ":"), default=str, allow_nan=False)
    os.replace(tmp, path)
    return os.path.getsize(path)
