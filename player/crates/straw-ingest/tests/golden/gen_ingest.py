"""Run with .venv/bin/python -B from the worktree root.

The Python it imports left the repository when Straw Player took over: run it in a
checkout of commit 9754ebf. The JSON beside it is what the Rust tests read."""
import io
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import av
from strawberry.ext.streamproxy.follow import next_segments
from strawberry.ext.streamproxy.timeline import Timeline
from strawberry.ext.twitch.ads import TwitchAds

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here.parents[4]))
from tests.support.media import fragment, make_clip


def snapshot(seq, names, ahead="", duration=2, extra=""):
    return (f"#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:{seq}\n#EXT-X-TARGETDURATION:2\n"
            "#EXT-X-PROGRAM-DATE-TIME:2020-01-01T00:00:00\n" + extra
            + "".join(f"#EXTINF:{duration},{'Amazon' if n == 'X' else ''}\n{n}\n" for n in names)
            + "".join(f"#EXT-X-TWITCH-PREFETCH: {n} \n" for n in ahead))


def run(edge, cut, *texts):
    newest = None
    rows = []
    for text in texts:
        result = next_segments(text, "https://fixture.invalid/", newest, segments=TwitchAds(cut=cut), edge=edge)
        newest = result.newest
        rows.append(dict(text=text, newest=newest, held=result.held, reload=result.reload,
                         fresh=[[p.number, p.address.split("/")[-1], p.captured, p.seconds] for p in result.fresh]))
    return dict(edge=edge, cut=cut, rows=rows)


cases = [
    run(2, True, snapshot(10, "ABCD"), snapshot(11, "BCDE")),
    run(2, True, snapshot(0, "AB", "PQ"), snapshot(0, "ABCD")),
    run(2, True, snapshot(0, "AXX", "P"), snapshot(1, ""), snapshot(2, "XX")),
    run(2, True, *[snapshot(0, "A", duration=1.5)] * 2),
    run(2, True, *["#EXTM3U\n#EXTINF:4,\nA\n"] * 2, "#EXTM3U\n"),
    run(1, True, snapshot(0, "ABCDE")),
    run(4, True, snapshot(0, "ABCDE")),
    run(4, False, snapshot(0, "AX", "PQ")),
    run(4, True, snapshot(0, "ABCXE", extra='#EXT-X-DATERANGE:ID="other",CLASS="twitch-stitched-ad",'
                                            'START-DATE="2020-01-01T00:00:00Z",DURATION=4\n')),
]
timeline = Timeline()
timeline.add(2, 100)
timeline.add(3, 102)
timeline.take_back(3)
timeline.add(2, 110)
(here / "cases.json").write_text(json.dumps(dict(cases=cases, times=[timeline.captured_at(t) for t in (2, 3.5)]), indent=2) + "\n")

with TemporaryDirectory(dir=here) as tmp:
    clip = make_clip(Path(tmp) / "clip.mp4", seconds=4, width=64, height=64, fps=5, sample_rate=8000)
    init, pieces = fragment(clip, Path(tmp) / "frag.mp4")
    with av.open(io.BytesIO(init + b"".join(pieces))) as container:
        assert {type(f) for f in container.decode() if f.time and f.time > 3.5} == {av.VideoFrame, av.AudioFrame}
    (here / "media.hex").write_text("\n".join(p.hex() for p in [init, *pieces]) + "\n")
