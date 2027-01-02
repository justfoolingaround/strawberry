"""The Node bridge on its own: which torrents it keeps, what it selects, what it serves."""

import http.client
import json
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from strawberry_remote.ext.webtorrent.constants import BRIDGE

STUB = Path(__file__).parent / "fixtures" / "webtorrent" / "stub.mjs"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")


class Bridge:
    """The bridge as a child process, asked one request at a time."""

    def __init__(self, folder: Path, max_line: int | None = None) -> None:
        extra = [] if max_line is None else [str(max_line)]
        self.process = subprocess.Popen(
            ["node", str(BRIDGE), str(STUB), str(folder), *extra],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.ids = 0
        assert json.loads(self.readline()) == {"ready": True}

    def readline(self) -> str:
        assert self.process.stdout is not None
        return self.process.stdout.readline()

    def ask(self, op: str, **fields: object) -> dict[str, object]:
        assert self.process.stdin is not None
        self.ids += 1
        request = dict(id=self.ids, op=op, timeoutMs=2000, **fields)
        self.process.stdin.write(json.dumps(request) + "\n")
        self.process.stdin.flush()
        return json.loads(self.readline())

    def events(self) -> list[str]:
        """Everything the stub did, once the bridge has shut down."""
        assert self.process.stdin is not None and self.process.stderr is not None
        self.process.stdin.close()
        assert self.process.wait(timeout=5) == 0
        return self.process.stderr.read().splitlines()


@pytest.fixture
def bridge(tmp_path):
    made = Bridge(tmp_path)
    yield made
    if made.process.poll() is None:
        made.process.kill()
        made.process.wait()
    for pipe in (made.process.stdin, made.process.stdout, made.process.stderr):
        if pipe is not None:
            pipe.close()


def lifetime(events: list[str]) -> list[str]:
    """The torrents added and dropped before shutdown began."""
    return [
        e
        for e in events[: events.index("client destroying")]
        if e.startswith("torrent ")
    ]


def test_browsing_other_torrents_never_drops_the_one_held_for_playback(bridge):
    assert bridge.ask("stream", link="A", index=0)["ok"]
    for link in ("B", "C", "D"):
        assert bridge.ask("inspect", link=link)["ok"]
    assert bridge.ask("release", link="A")["ok"]
    events = bridge.events()
    assert lifetime(events) == [
        "torrent added A",
        "torrent added B",
        "torrent added C",
        "torrent added D",
        "torrent destroyed B",
        "torrent destroyed C",
    ], "only inspected torrents beyond two go; A, released last, is the newest idle"
    assert events[-3:] == [
        "torrent destroyed A",
        "torrent destroyed D",
        "client destroyed",
    ]


def test_a_stream_that_fails_selecting_leaves_nothing_held(bridge):
    """The bug this catches: the torrent was marked held before its file was
    selected, so a failed selection kept it from being let go for good."""
    assert not bridge.ask("stream", link="picky", index=3)["ok"]
    for link in ("B", "C", "D"):
        assert bridge.ask("inspect", link=link)["ok"]
    assert "torrent destroyed picky" in lifetime(bridge.events())


def test_releasing_a_torrent_nobody_holds_is_harmless(bridge):
    assert bridge.ask("release", link="never-opened")["ok"]
    assert bridge.ask("inspect", link="B")["ok"]


def byte_at(index: int, offset: int) -> int:
    return (offset * 7 + index) % 251


def test_a_torrent_still_being_read_is_kept_after_release_until_reading_stops(bridge):
    url = bridge.ask("stream", link="slowA", index=3)["url"]
    assert isinstance(url, str)
    parts = urlsplit(url)
    reader = http.client.HTTPConnection(parts.hostname or "", parts.port, timeout=5)
    reader.request("GET", parts.path, headers={"Range": "bytes=100-"})
    response = reader.getresponse()
    assert response.status == 206
    assert response.getheader("Content-Range") == "bytes 100-3999/4000"
    assert response.read(10) == bytes(byte_at(3, 100 + k) for k in range(10)), (
        "the media bytes of file 3 cross the bridge's server"
    )
    assert bridge.ask("release", link="slowA")["ok"]
    for link in ("B", "C", "D"):
        assert bridge.ask("inspect", link=link)["ok"]
    reader.close()
    time.sleep(0.3)
    assert bridge.ask("inspect", link="C")["ok"], "the bridge still answers"
    assert lifetime(bridge.events()) == [
        "torrent added slowA",
        "torrent added B",
        "torrent added C",
        "torrent added D",
        "torrent destroyed B",
        "torrent destroyed C",
        "torrent added C",
        "torrent destroyed D",
    ], "slowA outlived three inspections while read, then became the newest idle"


def test_every_file_asked_for_stays_selected_until_the_torrent_is_let_go(bridge):
    """The bug this catches: opening the next episode of a pack ahead deselected
    the one still playing, which then stopped downloading."""
    first = bridge.ask("stream", link="A", index=0, subtitles=[1, 9])
    assert first["ok"] and [s["index"] for s in first["subtitles"]] == [1], (
        "a missing subtitle is left out and the video is still served"
    )
    assert bridge.ask("stream", link="A", index=3, subtitles=[1])["ok"]
    assert bridge.ask("stream", link="A", index=3)["ok"]
    assert bridge.ask("release", link="A")["ok"]
    events = [e for e in bridge.events() if e.startswith(("file", "subtitle"))]
    assert events == [
        "file 0 selected",
        "subtitle file missing",
        "file 3 selected",
        "file 0 deselected",
        "file 3 deselected",
    ], "subtitles are never selected; they are read on demand"


def test_an_answer_too_large_for_the_pipe_is_refused_and_the_bridge_goes_on(tmp_path):
    bridge = Bridge(tmp_path, max_line=4096)
    try:
        answer = bridge.ask("inspect", link="huge")
        assert answer == {"id": 1, "ok": False, "error": "the answer is too large"}
        assert bridge.ask("inspect", link="B")["ok"]
    finally:
        bridge.events()


def test_a_request_is_answered_within_its_own_budget_while_another_waits_longer(
    bridge,
):
    assert bridge.process.stdin is not None
    slow = dict(id=100, op="inspect", link="silent", timeoutMs=3000)
    quick = dict(id=101, op="stream", link="silent", index=0, timeoutMs=200)
    bridge.process.stdin.write(f"{json.dumps(slow)}\n{json.dumps(quick)}\n")
    bridge.process.stdin.flush()
    started = time.monotonic()
    answer = json.loads(bridge.readline())
    assert answer["id"] == 101 and not answer["ok"]
    assert "within 0.2 seconds" in answer["error"]
    assert time.monotonic() - started < 2, "not held to the earlier, longer wait"
