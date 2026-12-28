"""Tests for the choice between a proxy and a direct connection (web/proxy.py)."""

import httpx
import pytest

from stackchan_sim.web.proxy import http_client, proxy_for

pytestmark = pytest.mark.usefixtures("dead_proxy")


@pytest.mark.parametrize("url", [
    "ws://localhost:9000", "ws://127.0.0.1:8000/xiaozhi/v1/", "ws://[::1]:9000/",
    "ws://192.168.1.5:12800", "wss://my-pc.local/ws",
])
def test_local_servers_are_reached_directly(url) -> None:
    assert proxy_for(url) is None


@pytest.mark.parametrize("url", ["wss://example.com/ws", "ws://8.8.8.8", "ws://", "local"])
def test_others_may_need_the_proxy(url) -> None:
    assert proxy_for(url) is True


@pytest.mark.parametrize("url", ["http://127.0.0.1:1/x", "https://localhost:1", "http://[::1]:1"])
def test_requests_to_local_servers_go_there_directly(url: str) -> None:
    client = http_client(url, 5.0)
    assert client._transport_for_url(httpx.URL(url)) is client._transport
    assert client.timeout.read == 5.0


@pytest.mark.parametrize("url", ["https://example.com/x", "http://8.8.8.8/"])
def test_requests_to_others_use_the_proxy(url: str) -> None:
    client = http_client(url, 5.0)
    assert client._transport_for_url(httpx.URL(url)) is not client._transport


def test_a_broken_address_only_fails_in_the_request() -> None:
    http_client("http://[::1", 5.0)
