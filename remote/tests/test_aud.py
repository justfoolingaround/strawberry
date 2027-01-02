"""Every video path must lead each access unit with exactly one AUD.

A receiver parsing raw Annex B over RTP finds frame boundaries from the
access unit delimiter: without one every access unit merges into a single
frame, so the stream arrives but never renders. The in-process encoder gets
them from `aud=1` on the encode path and nothing on the remux path, so both
are normalised and checked here rather than trusted.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from strawberry_cord_testing.media import make_clip

from strawberry_remote.core.media.codecs.specs import VIDEO_CODECS
from strawberry_remote.core.media.source.pyav_source import PyAVSource

CODECS = pytest.mark.parametrize("name", ["H264", "H265"])


@pytest.fixture(scope="module")
def clip(tmp_path_factory) -> Path:
    return make_clip(
        tmp_path_factory.mktemp("aud") / "clip.mp4",
        seconds=2.0,
        width=640,
        height=360,
        audio=False,
    )


def _aud_counts(name: str, access_units: list[list[bytes]]) -> list[int]:
    spec = VIDEO_CODECS[name].nal
    assert spec is not None
    return [
        sum(1 for nalu in au if spec.type(nalu) == spec.access_unit_delimiter)
        for au in access_units
    ]


def _assert_one_aud_each(name: str, access_units: list[list[bytes]]) -> None:
    assert access_units, "no access units to check"
    counts = _aud_counts(name, access_units)
    offenders = sorted({c for c in counts if c != 1})
    assert not offenders, (
        f"{name}: access units with {offenders} AUDs, expected exactly 1; a "
        f"stream without one per unit merges every frame together"
    )


@CODECS
def test_the_in_process_encoder_leads_each_access_unit_with_one_aud(clip, name):
    with PyAVSource(
        str(clip),
        codec=VIDEO_CODECS[name],
        width=320,
        height=180,
        framerate=30,
        bitrate=400_000,
    ) as source:
        assert source.reencoded
        units = [au for au in source.iter_packets() if isinstance(au, list) and au]
    _assert_one_aud_each(name, units)


def test_the_remux_path_leads_each_access_unit_with_one_aud(clip):
    """The clip is H.264, so only H.264 can be remuxed."""
    name = "H264"
    with PyAVSource(
        str(clip),
        codec=VIDEO_CODECS[name],
        width=640,
        height=360,
        framerate=30,
        bitrate=50_000_000,
    ) as source:
        assert not source.reencoded, "this must exercise the remux path"
        units = [au for au in source.iter_packets() if isinstance(au, list) and au]
    _assert_one_aud_each(name, units)
