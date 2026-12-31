"""Most tests are about other parts of the loop, where one more executor run to try out the result would only get in the way."""

import pytest

from harness.loop import Harness


@pytest.fixture(autouse=True)
def no_tryout(request, monkeypatch):
    if request.module.__name__ != "test_tryout":
        async def nothing(*args):
            return ""
        monkeypatch.setattr(Harness, "_try_out", nothing)
