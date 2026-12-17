from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from perpustakaan.app import create_app


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(":memory:", seed_demo=True)) as c:
        yield c


@pytest.fixture
def empty_client() -> Iterator[TestClient]:
    with TestClient(create_app(":memory:")) as c:
        yield c
