"""Canonical digests for the policy JSON subset and normalized requests."""

import hashlib
import json


def _policy_json(value):
    # Policy payloads use ASCII property names, strings, and safe integers.
    if isinstance(value, dict):
        if not all(key.isascii() for key in value):
            raise ValueError("Policy property names must be ASCII")
        for item in value.values():
            _policy_json(item)
    elif isinstance(value, list):
        for item in value:
            _policy_json(item)
    elif type(value) is int and abs(value) > 2**53 - 1:
        raise ValueError("Policy integers must be exactly representable")
    elif isinstance(value, float):
        raise ValueError("Policy numbers must be integers")


def digest(value, *, policy=False):
    if policy:
        _policy_json(value)
    content = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(content).hexdigest()
