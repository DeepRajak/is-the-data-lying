"""Shared helpers. Ordinary tests never use the network and never really wait."""

import socket

import httpx
import pytest

from data_monitor.config import contracts_by_feed
from data_monitor.http import make_client


@pytest.fixture(autouse=True)
def no_network(request, monkeypatch):
    """Make any ordinary test that tries to leave this machine fail."""
    if request.node.get_closest_marker("live"):
        return
    real_connect = socket.socket.connect

    def connect(self, address):
        if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1", "localhost"):
            raise ConnectionRefusedError("Ordinary tests must not use the network")
        return real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)


@pytest.fixture(autouse=True)
def waits(request, monkeypatch) -> list[float]:
    """Skip the pauses between requests, and remember how long they would have been."""
    waited: list[float] = []
    if not request.node.get_closest_marker("live"):
        monkeypatch.setattr("data_monitor.http.sleep", waited.append)
        monkeypatch.setattr("data_monitor.feeds.wikimedia.sleep", waited.append)
    return waited


@pytest.fixture
def client_for():
    """Build a client whose requests are answered by a function instead of a server."""
    clients = []

    def build(answer) -> httpx.Client:
        def serve(request: httpx.Request) -> httpx.Response:
            response = answer(request)
            if not response.is_closed:
                return response  # the test provides the body piece by piece itself
            # Deliver a ready-made body in small pieces, as a real connection would.
            body = response.content
            pieces = (body[start : start + 1000] for start in range(0, len(body), 1000))
            return httpx.Response(response.status_code, headers=response.headers, content=pieces)

        clients.append(make_client(transport=httpx.MockTransport(serve)))
        return clients[-1]

    yield build
    for client in clients:
        client.close()


@pytest.fixture
def contracts() -> dict[str, dict]:
    return contracts_by_feed()
