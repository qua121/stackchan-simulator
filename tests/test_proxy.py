"""Tests for the choice between a proxy and a direct connection (web/proxy.py)."""

import pytest

from stackchan_sim.web.proxy import proxy_for


@pytest.mark.parametrize("url", [
    "ws://localhost:9000", "ws://127.0.0.1:8000/xiaozhi/v1/", "ws://[::1]:9000/",
    "ws://192.168.1.5:12800", "wss://my-pc.local/ws",
])
def test_local_servers_are_reached_directly(url) -> None:
    assert proxy_for(url) is None


@pytest.mark.parametrize("url", ["wss://example.com/ws", "ws://8.8.8.8", "ws://", "local"])
def test_others_may_need_the_proxy(url) -> None:
    assert proxy_for(url) is True
