"""The Wi-Fi around the simulated product, and the station that joins it.

Written for this project from the behaviour of ``m5stack/StackChan`` (0ba4c6b,
``firmware/main/hal/utils/wifi_connect``), whose error texts it uses: phone apps show
them. Nothing is really connected; the networks exist only here.
"""

from __future__ import annotations

from typing import NamedTuple

_RETRIES = 1
_TIMEOUT_S = 30.0
_MAX_SSID = 32  # bytes
_MAX_PASSWORD = 64
# How long the radio takes for one attempt. Not known for the real one.
_ATTEMPT_S = 1.0

# What is wrong with a network, besides the reasons that a router gives by number.
FAULT_5GHZ = "5ghz"  # the robot can't see it
FAULT_NO_DHCP = "no_dhcp"  # lets the robot in, but assigns no address
FAULT_SILENT = "silent"  # never answers
FAULTS = (FAULT_5GHZ, FAULT_NO_DHCP, FAULT_SILENT)
REASONS = range(1, 256)

# Reasons of the driver (ESP-IDF's wifi_err_reason_t).
_HANDSHAKE_TIMEOUT = 15
_NOT_FOUND = 201
_NO_COMPATIBLE_SECURITY = 210


class WifiNetwork(NamedTuple):
    """A network near the robot; an empty password means an open one.

    ``fault`` is one of ``FAULTS`` or the number of the reason (``REASONS``) with which
    the driver reports that it could not connect.
    """

    ssid: str
    password: str = ""
    fault: str | int | None = None


class Failure(NamedTuple):
    code: str
    message: str
    reason: int = 0
    sdk_error: int = 0


def _not_2g4(reason: int = 0) -> Failure:
    return Failure(
        "not_2g4",
        "StackChan only supports 2.4 GHz Wi-Fi. This network is a 5 GHz network or is "
        "out of 2.4 GHz range. Enable the router's 2.4 GHz band (or use its 2.4 GHz "
        "SSID) and try again.",
        reason,
    )


_AUTHENTICATION = (
    "authentication_failed",
    "Wi-Fi authentication failed. Check the password and router security settings.",
)
_HANDSHAKE = (
    "handshake_failed",
    "Wi-Fi password verification/handshake failed. Check the password and signal "
    "strength.",
)
_SECURITY = (
    "unsupported_security",
    "The router security mode is incompatible. Try WPA2-Personal on a 2.4 GHz network.",
)
_WEAK = (
    "weak_signal",
    "Wi-Fi signal is too weak or the router stopped responding. Move the device closer.",
)
_ASSOCIATION = (
    "association_failed",
    "The router rejected or timed out the connection. Check access restrictions and "
    "signal strength.",
)
_NO_COMPLETION = (
    "connection_timeout",
    "The router did not complete the connection. Check the password, signal and access "
    "restrictions.",
)
_BY_REASON = {
    _NOT_FOUND: (
        "ap_not_found",
        "Wi-Fi network not found. Check the SSID, 2.4 GHz network and router range.",
    ),
    5: ("ap_full", "The router has reached its connected-device limit."),
    **dict.fromkeys((23, 202), _AUTHENTICATION),
    **dict.fromkeys((14, _HANDSHAKE_TIMEOUT, 204), _HANDSHAKE),
    **dict.fromkeys((18, 19, 20, 24, _NO_COMPATIBLE_SECURITY, 211), _SECURITY),
    **dict.fromkeys((200, 212), _WEAK),
    **dict.fromkeys((4, 203), _ASSOCIATION),
    **dict.fromkeys((2, 39, 205), _NO_COMPLETION),
}


def _refusal(reason: int, reported_5ghz: bool) -> Failure:
    if reason == _NOT_FOUND and reported_5ghz:
        return _not_2g4(reason)
    unknown = (
        "connection_failed",
        f"Wi-Fi connection failed (driver reason {reason}).",
    )
    return Failure(*_BY_REASON.get(reason, unknown), reason)


class WifiStation:
    """The robot's side; ``networks`` are those around it."""

    def __init__(self, networks: list[WifiNetwork]):
        for network in networks:
            if network.fault not in (None, *FAULTS, *REASONS):
                raise ValueError(
                    f"Wi-Fi の不具合は {'、'.join(FAULTS)} か 1〜255 の番号です: "
                    f"{network.fault!r}"
                )
        self._networks = {network.ssid: network for network in networks}
        self.ssid = ""
        self.connected = False
        self._password = ""
        self._reported_5ghz = False
        self._started_at: float | None = None  # None while not connecting
        self._answer_at: float | None = None  # None while nothing comes
        self._retries = 0
        self._joined = False  # but may still wait for an address
        self._result: Failure | None = None

    def connect(
        self, ssid: str, password: str, *, reported_5ghz: bool, now: float
    ) -> None:
        """Start to connect; :meth:`poll` tells the result."""
        self.ssid, self._password = ssid, password
        self._reported_5ghz = reported_5ghz
        self.connected = self._joined = False
        self._retries = 0
        self._started_at, self._answer_at = now, now + _ATTEMPT_S
        if not 1 <= len(ssid.encode()) <= _MAX_SSID or "\0" in ssid:
            self._fail(
                Failure(
                    "invalid_ssid",
                    "Wi-Fi SSID must contain 1-32 bytes and no NUL characters.",
                )
            )
        elif len(password.encode()) > _MAX_PASSWORD or "\0" in password:
            self._fail(
                Failure(
                    "invalid_password",
                    "Wi-Fi password must contain at most 64 bytes and no NUL characters.",
                )
            )

    def poll(self, now: float) -> bool | Failure | None:
        """True once when connected, the failure once if not, None in between."""
        if self._started_at is not None:
            if now - self._started_at >= _TIMEOUT_S:
                self._fail(self._timeout())
            elif self._answer_at is not None and now >= self._answer_at:
                self._hear(now)
                if self.connected:
                    self._started_at = None
                    self._password = ""
                    return True
        result, self._result = self._result, None
        return result

    def _hear(self, now: float) -> None:
        """The network answers, or the search for it ends."""
        self._answer_at = None
        network = self._networks.get(self.ssid)
        if network is None or network.fault == FAULT_5GHZ:
            reason = _NOT_FOUND
        elif network.fault == FAULT_SILENT:
            return
        elif isinstance(network.fault, int):
            reason = network.fault
        elif network.password and self._password != network.password:
            # What the real driver says to a wrong password can vary.
            reason = _HANDSHAKE_TIMEOUT if self._password else _NO_COMPATIBLE_SECURITY
        else:
            self._joined = True
            self.connected = network.fault != FAULT_NO_DHCP
            return
        if self._retries < _RETRIES:
            self._retries += 1
            self._answer_at = now + _ATTEMPT_S
        else:
            self._fail(_refusal(reason, self._reported_5ghz))

    def _timeout(self) -> Failure:
        if self._joined:
            return Failure(
                "dhcp_timeout",
                "Connected to the router, but no IP address was assigned. Check the "
                "router DHCP settings.",
            )
        if self._reported_5ghz:
            return _not_2g4()
        return Failure(
            "connection_timeout",
            "Wi-Fi connection timed out. Check the SSID, password and router range.",
        )

    def _fail(self, failure: Failure) -> None:
        self._started_at = self._answer_at = None
        self._password = ""
        self._result = failure
