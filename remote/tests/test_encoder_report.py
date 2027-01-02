"""The post-open rate-control report must not raise, for any codec.

It runs on the decode thread, so an exception there ends the source: the
sender sees EOF after one frame, restarts, and gets one frame again. AV1 did
exactly that because the report only recognised constant quality by the `b`
option - which libsvtav1 does not have - and then formatted the bitrate it
had deliberately not set.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from strawberry_remote.core.media.codecs.specs import VIDEO_CODECS
from strawberry_remote.core.media.source.pyav_source import PyAVSource


def _report(codec_name: str, bit_rate: int | None) -> object:
    stub = SimpleNamespace(
        codec=VIDEO_CODECS[codec_name],
        video_encoder=SimpleNamespace(bit_rate=bit_rate),
        _encoder_options_set={"crf": "35"},
    )
    return PyAVSource._verify_encoder_options(stub)


@pytest.mark.parametrize("name", sorted(VIDEO_CODECS))
@pytest.mark.parametrize("bit_rate", [None, 8_000_000], ids=["no-target", "target"])
def test_the_report_never_raises(name: str, bit_rate: int | None):
    """A constant-quality profile leaves bit_rate unset; that is the point."""
    result = _report(name, bit_rate)
    if not VIDEO_CODECS[name].quality:
        assert result is None


def test_av1_is_recognised_as_constant_quality():
    """libsvtav1 spells constant quality `crf`, not `b`."""
    quality = VIDEO_CODECS["AV1"].quality
    assert quality, "AV1 must declare a quality profile"
    assert quality.get("b") is None, "if AV1 gains a `b` key this tests nothing"
