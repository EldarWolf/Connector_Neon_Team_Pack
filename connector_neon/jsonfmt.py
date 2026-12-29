"""Canonical JSON serialization helpers."""
import json


def compact(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def pretty(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)
