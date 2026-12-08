"""Tests are offline: nothing may reach tastytrade. A test that forgot to fake a call must fail,
not act on the real account (urlopen refuses, and the attempt fails the test even if the code
under test swallowed the error)."""
import urllib.request

import pytest


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    tried = []

    def refuse(req, *a, **k):
        tried.append(getattr(req, "full_url", req))
        raise OSError("tests are offline")
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    yield
    assert not tried, f"a test reached the network: {tried}"
