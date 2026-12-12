"""Validation and normalisation of the values the user types into the GUI.

The WO Mic client takes either an IPv4 address (Wi-Fi transport) or a
Bluetooth MAC address (Bluetooth transport) as its only real argument, so a
typo is the most common failure mode.  Everything here is pure stdlib and
side-effect free, which keeps it trivially unit-testable.
"""

from __future__ import annotations

import ipaddress
import re

WIFI = "Wifi"
BLUETOOTH = "Bluetooth"
TRANSPORTS = (WIFI, BLUETOOTH)

_MAC_CHARS = re.compile(r"[^0-9a-fA-F]")
_DOTTED_QUAD = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")


class ValidationError(ValueError):
    """Raised when user input cannot be turned into a valid WO Mic target."""


def validate_mac(text: str) -> str:
    """Validate and normalise a Bluetooth address to ``aa:bb:cc:dd:ee:ff``.

    Accepts the spellings people actually paste from a phone or a router page:
    ``1A:2B:3C:4D:5E:6F``, ``1a-2b-3c-4d-5e-6f``, Cisco style
    ``1a2b.3c4d.5e6f`` and the bare ``1A2B3C4D5E6F``.
    """
    value = (text or "").strip()
    if not value:
        raise ValidationError(
            "Enter the phone's Bluetooth address (Settings -> About phone -> Status)."
        )
    digits = _MAC_CHARS.sub("", value)
    if len(digits) != 12 or not all(c in "0123456789abcdefABCDEF" for c in digits):
        raise ValidationError(
            f"{value!r} is not a valid Bluetooth address: expected 12 hexadecimal "
            "digits, e.g. 1A:2B:3C:4D:5E:6F."
        )
    pairs = [digits[index : index + 2].lower() for index in range(0, 12, 2)]
    return ":".join(pairs)


def looks_like_mac(text: str) -> bool:
    """True when *text* is plausibly a Bluetooth address (used for autofill)."""
    try:
        validate_mac(text)
    except ValidationError:
        return False
    return True


def transport_label(transport: str) -> str:
    """Return the canonical transport spelling used by the client."""
    key = (transport or "").strip().lower()
    if key in ("wifi", "wi-fi", "wireless", "lan"):
        return WIFI
    if key in ("bluetooth", "bt"):
        return BLUETOOTH
    raise ValidationError(f"Unknown transport {transport!r} (expected Wifi or Bluetooth)")


def validate_ipv4(text: str) -> str:
    """Validate and normalise an IPv4 address.

    Returns the canonical dotted-quad form.  Raises :class:`ValidationError`
    with a message that is safe to show in the GUI.
    """
    value = (text or "").strip()
    if not value:
        raise ValidationError("Enter the IP address shown in the WO Mic app on your phone.")
    # Accept a bare host that resolves through the OS resolver? No: the client
    # wants a literal address, so be strict and say so.
    try:
        addr = ipaddress.IPv4Address(value)
    except (ipaddress.AddressValueError, ValueError):
        if _DOTTED_QUAD.match(value) and any(
            len(part) > 1 and part.startswith("0") for part in value.split(".")
        ):
            raise ValidationError(
                f"{value!r} has a leading zero in an octet - write it without, "
                "e.g. 192.168.1.7 (Python's parser treats leading zeros as an error "
                "because they used to mean octal)."
            ) from None
        raise ValidationError(
            f"{value!r} is not a valid IPv4 address (example: 192.168.1.42)."
        ) from None
    if addr.is_unspecified:
        raise ValidationError("0.0.0.0 is not a usable address; use the phone's IP.")
    if addr == ipaddress.IPv4Address("255.255.255.255"):
        raise ValidationError("255.255.255.255 is the broadcast address, not the phone.")
    if addr.is_multicast:
        raise ValidationError(f"{addr} is a multicast address, not the phone.")
    return str(addr)


def validate_endpoint(text: str, transport: str) -> str:
    """Validate *text* against *transport* and return the normalised value."""
    label = transport_label(transport)
    return validate_ipv4(text) if label == WIFI else validate_mac(text)


def validate_port(value: object, *, name: str = "port") -> int:
    """Coerce *value* to a TCP/UDP port number (1-65535)."""
    try:
        port = int(str(value).strip())
    except (TypeError, ValueError):
        raise ValidationError(f"The {name} must be a number.") from None
    if not 1 <= port <= 65535:
        raise ValidationError(f"The {name} must be between 1 and 65535.")
    return port


def describe_endpoint(text: str, transport: str) -> str:
    """Human readable one-liner for the status bar, never raises."""
    try:
        host = validate_endpoint(text, transport)
    except ValidationError:
        return "no target set"
    if host == "localhost":
        return host
    return f"{transport_label(transport)} {host}"
