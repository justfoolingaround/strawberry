"""An HLS stream plays whatever its media files are called, as browsers play it."""

import av

from strawberry_remote.core.media.source import PlainSource

from .support.serving import serving_folder


def fmp4_playlist(clip, folder):
    """`clip` as HLS with its media in files ending in `.fmp4`, as some servers name them."""
    options = {
        "hls_time": "1",
        "hls_playlist_type": "vod",
        "hls_segment_type": "fmp4",
        "hls_segment_filename": str(folder / "part%d.fmp4"),
        "hls_fmp4_init_filename": "start.fmp4",
    }
    with (
        av.open(str(clip)) as source,
        av.open(
            str(folder / "list.m3u8"), "w", format="hls", options=options
        ) as target,
    ):
        video = source.streams.video[0]
        copy = target.add_stream_from_template(video)
        for packet in source.demux(video):
            if packet.dts is not None:
                packet.stream = copy
                target.mux(packet)


def test_an_unlisted_file_name_ending_is_no_reason_to_refuse(clip, tmp_path):
    folder = tmp_path / "hls"
    folder.mkdir()
    fmp4_playlist(clip, folder)
    assert list(folder.glob("*.fmp4")) and not list(folder.glob("*.m4s"))
    with serving_folder(folder) as address:
        source = PlainSource(f"{address}/list.m3u8")
        try:
            assert source.probe.video[0].codec == "h264"
            assert source.duration is not None and source.duration > 2
        finally:
            source.discard()
