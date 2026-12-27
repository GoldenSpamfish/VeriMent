"""Tests make hundreds of small projects. They stay out of Git unless a test is about Git."""
import pytest


@pytest.fixture(autouse=True)
def _no_git(monkeypatch):
    monkeypatch.setenv("VERIMENT_NO_GIT", "1")
