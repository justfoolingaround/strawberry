"""Turning a driver's complaint into a reason a person can act on."""

from strawberry_remote.core.media.probe.constants import (
    NVENC_API,
    NVENC_DRIVER,
    PRIVATE_TEXT,
    REASON_RULES,
    SCRUBBED_LENGTH,
)
from strawberry_remote.core.media.probe.models import Reason


def scrub(text: str) -> str:
    """One line of a message, without paths or addresses in it."""
    line = next((part for part in text.splitlines() if part.strip()), "")
    return PRIVATE_TEXT.sub("…", line.strip())[:SCRUBBED_LENGTH]


def _nvenc(text: str) -> Reason:
    api = NVENC_API.search(text)
    driver = NVENC_DRIVER.search(text)
    need = f" {driver.group(1).rstrip('.')}" if driver else ""
    found = (
        f" (the driver has NVENC API {api.group(2)}, {api.group(1)} needed)"
        if api
        else ""
    )
    return Reason(
        code="driver_too_old",
        explanation=f"this build's NVENC needs NVIDIA driver{need} or newer{found}",
        remedy=f"update the NVIDIA driver to{need or ' a newer one'}",
    )


def classify(text: str) -> Reason:
    """The reason behind an error message, or the message itself, scrubbed."""
    if "nvenc API version" in text or "Nvidia driver for nvenc" in text:
        return _nvenc(text)
    for needles, reason in REASON_RULES:
        if any(needle in text for needle in needles):
            return reason
    return Reason(
        code="error", explanation=scrub(text) or "it failed without saying why"
    )
