"""Isolate every test from the real ecosystem logs, memory and usage ledger."""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolate_ecosystem_state(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_LOGS_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("AGENT_MEMORY_DB", str(tmp_path / "memory.db"))
    monkeypatch.setenv("AGENT_FEATURE_USAGE_LOG", str(tmp_path / "usage.jsonl"))
