import json
import socket
from pathlib import Path

import pytest

from steam_topup import db
from steam_topup.config import Steam


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Tests never reach the network: real requests belong in scripts/ and manual checks."""

    def blocked(*args, **kwargs):
        raise RuntimeError("network access in tests")

    real_connect = socket.socket.connect

    def connect(sock, address):
        # asyncio on Windows wakes its loop through a socket pair on 127.0.0.1
        if isinstance(address, tuple) and address[0] in ("127.0.0.1", "::1"):
            return real_connect(sock, address)
        blocked()

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


FIXTURES = Path(__file__).parent / "fixtures"


def read_fixture(name: str) -> bytes:
    """A saved real answer from tests/fixtures/."""
    return (FIXTURES / name).read_bytes()


def json_fixture(name: str):
    return json.loads(read_fixture(name))


@pytest.fixture
def fast_steam() -> Steam:
    """Steam settings with tiny intervals, so tests that go through the gates take milliseconds."""
    return Steam(
        min_interval={"orderbook": 0.0, "price_history": 0.0, "priceoverview": 0.0, "inventory": 0.0},
        cache_ttl={"orderbook": 600, "price_history": 86400, "priceoverview": 14400},
    )


@pytest.fixture
def conn():
    connection = db.connect(":memory:")
    yield connection
    connection.close()
