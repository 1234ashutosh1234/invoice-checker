"""Shared pytest fixtures ensuring process-level extractor state never leaks across tests."""

import pytest

from app.extractor import close_gemini_client, reset_circuit_breaker


@pytest.fixture(autouse=True)
def _reset_extractor_global_state():
    reset_circuit_breaker()
    close_gemini_client()
    yield
    reset_circuit_breaker()
    close_gemini_client()
