"""Shared fixtures for S5-IP-020 tests: load the 5 fictional episodes."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

from src.models import Episode  # noqa: E402


def load_episodes() -> list:
    raw = json.loads((ROOT / "data" / "episodes.json").read_text(encoding="utf-8"))
    return [Episode.from_dict(e) for e in raw["episodes"]]


@pytest.fixture(scope="session")
def episodes():
    return load_episodes()


@pytest.fixture(scope="session")
def episode_by_id(episodes):
    return {e.episode_id: e for e in episodes}
