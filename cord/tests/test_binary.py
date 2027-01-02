"""Cord against the real Straw Player binary: the two protocol halves agree.

Skipped unless the binary is built (``cargo build -p straw-player``) or ``STRAW_PLAYER`` names it.
"""

import asyncio
import itertools
import os
import signal
import socket
import subprocess
import sys
import time
import wave
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import cast

import aiohttp
import pytest
from pydantic import SecretStr

from strawberry_cord.client import PlayerClient, PlayerError
from strawberry_cord.facade import Cord
from strawberry_cord.models import (
    PlanPatch,
    ResourceReleasedEvent,
    SessionMessage,
    SessionPatch,
    StreamServerInfo,
    TrackEndEvent,
    TrackRequest,
    VoiceServerInfo,
)
from strawberry_cord_testing.binary import BINARY, NEEDS_PLAYER
from strawberry_cord_testing.media import make_clip

TOKEN = "binary-test-token"
SESSION = "a-session-for-tests"

pytestmark = NEEDS_PLAYER


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        address = cast(tuple[str, int], probe.getsockname())
        return address[1]


@pytest.fixture
def served() -> Iterator[str]:
    port = free_port()
    env = {**os.environ, "STRAW_TOKEN": TOKEN, "RUST_LOG": "warn"}
    process = subprocess.Popen(
        [str(BINARY), "serve", "--bind", f"127.0.0.1:{port}", "--media-root", "/"],
        env=env,
        stderr=subprocess.PIPE,
    )
    try:
        for _ in range(100):
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    break
            if process.poll() is not None:
                pytest.fail("straw-player serve exited at start")
            time.sleep(0.05)
        yield f"http://127.0.0.1:{port}"
    finally:
        process.terminate()
        _ = process.wait(timeout=10)


@pytest.fixture
async def link(served: str) -> AsyncIterator[PlayerClient]:
    async with aiohttp.ClientSession() as http:
        client = PlayerClient(http, served, SecretStr(TOKEN), backoff=(0.05,))
        _ = await client.connect()
        try:
            yield client
        finally:
            await client.close()


def tone(folder: Path, seconds: float) -> Path:
    path = folder / "tone.wav"
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(48000)
        out.writeframes(b"\0\0" * int(48000 * seconds))
    return path


async def next_of[T](queue: asyncio.Queue[SessionMessage], kind: type[T]) -> T:
    while True:
        message = await asyncio.wait_for(queue.get(), timeout=20)
        if isinstance(message, kind):
            return message


async def test_every_call_gets_its_own_reply_whatever_was_cancelled(link: PlayerClient):
    """An HTTP library that loses track of a reused connection hands one call another's
    reply, or cancels the caller: a stream then fails to start, or a leave never ends."""
    until = time.monotonic() + 2.0

    async def busy(session: str) -> None:
        for turn in itertools.count():
            if time.monotonic() > until:
                return
            made = await link.create(session, SessionPatch(paused=False))
            assert made.id == session
            call = link.end if turn % 2 else link.preview
            abandoned = asyncio.ensure_future(call(session))
            await asyncio.sleep(turn % 41 / 10_000)  # up to 4 ms: before, during, after
            _ = abandoned.cancel()
            _ = await asyncio.gather(abandoned, return_exceptions=True)
            await link.end(session)

    _ = await asyncio.gather(*(busy(f"a-busy-session-{n}") for n in range(8)))


async def test_a_track_plays_and_its_events_parse_on_the_python_side(
    link: PlayerClient, tmp_path: Path
):
    messages: asyncio.Queue[SessionMessage] = asyncio.Queue()
    _ = link.subscribe(SESSION, messages.put_nowait)
    track = TrackRequest(
        kind="media",
        id="t1",
        title="Tone",
        url=str(tone(tmp_path, 1.0)),
        resource_id="r1",
    )
    player = await link.create(SESSION, SessionPatch(track=track))
    assert player.id == SESSION
    assert player.track is not None
    assert (player.track.id, player.track.title) == ("t1", "Tone")
    # Without a voice connection the media would go nowhere: the track waits for one.
    await asyncio.sleep(1.5)
    waiting = await link.session(SESSION)
    assert waiting is not None
    assert waiting.track is not None
    assert (waiting.track.id, waiting.state.started) == ("t1", False)
    _ = await link.update(SESSION, SessionPatch(track=None))
    ended = await next_of(messages, TrackEndEvent)
    assert (ended.track.id, ended.reason) == ("t1", "stopped")
    released = await next_of(messages, ResourceReleasedEvent)
    assert released.resource_id == "r1"
    info = await link.node()
    assert info.version == "2"
    assert "H264" in info.codecs.encode
    await link.end(SESSION)


async def test_a_full_go_live_patch_is_accepted_as_python_sends_it(link: PlayerClient):
    # Nothing listens at the endpoints: the player accepts the update, then loses the connections.
    voice = VoiceServerInfo(
        user_id="42",
        server_id="1001",
        token="t",
        endpoint="127.0.0.1:9",
        session_id="s",
        channel_id="2",
    )
    stream = StreamServerInfo(
        stream_key="guild:1001:2:42",
        rtc_server_id="5",
        token="t",
        endpoint="127.0.0.1:9",
    )
    plan = PlanPatch(width=1280, height=720, fps=30, bitrate=4_000_000)
    player = await link.create(
        SESSION, SessionPatch(voice=voice, stream=stream, plan=plan)
    )
    assert player.plan == plan
    assert player.stream is not None
    assert player.state.codec == "H264"
    await link.end(SESSION)


async def test_a_stream_without_voice_is_refused(link: PlayerClient):
    stream = StreamServerInfo(
        stream_key="k", rtc_server_id="5", token="t", endpoint="127.0.0.1:9"
    )
    with pytest.raises(PlayerError) as refused:
        _ = await link.create(SESSION, SessionPatch(stream=stream))
    assert refused.value.status == 400
    assert await link.sessions() == ()


async def test_the_app_s_launcher_starts_and_stops_the_binary():
    link = Cord(BINARY)
    await link.connect()
    try:
        info = await link.client.node()
        assert info.version == "2"
        assert link.process is not None
        assert link.process.info is not None
    finally:
        await link.close()


async def test_a_file_is_described_and_pictured_before_anyone_logs_in(tmp_path: Path):
    clip = make_clip(tmp_path / "clip.mp4")
    async with Cord(BINARY) as cord:
        await cord.start()
        found = await cord.probe(str(clip))
        assert found.video is not None and found.video.codec == "h264"
        assert found.duration is not None and found.duration > 0
        picture = await cord.still(str(clip), 0.5, width=160)
        assert picture is not None and picture.startswith(b"\xff\xd8")
        with pytest.raises(PlayerError) as refused:
            _ = await cord.probe(str(tmp_path / "secret-name.mkv"))
        assert refused.value.status == 422
        assert "secret-name" not in str(refused.value)


async def test_a_drained_player_takes_no_more_and_says_why(link: PlayerClient):
    _ = link.subscribe(SESSION, lambda _message: None)
    _ = await link.create(SESSION, SessionPatch())
    async with aiohttp.ClientSession(headers={"Authorization": f"Bearer {TOKEN}"}) as h:
        async with h.post(f"{link.base_url}/v2/drain") as reply:
            assert reply.status == 202
    assert (await link.node()).draining
    with pytest.raises(PlayerError) as refused:
        _ = await link.create("another-session-here", SessionPatch())
    assert (refused.value.status, refused.value.code) == (503, "draining")
    assert await link.session(SESSION) is not None  # what plays goes on
    await link.end(SESSION)  # the last one: now it can go


async def test_a_player_behind_tls_is_used_with_its_certificate(tmp_path: Path):
    certificate, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    _ = subprocess.run(
        [
            *("openssl", "req", "-x509", "-newkey", "ec", "-nodes", "-days", "1"),
            *("-pkeyopt", "ec_paramgen_curve:prime256v1", "-subj", "/CN=player.test"),
            *("-addext", "subjectAltName=IP:127.0.0.1"),
            *("-keyout", str(key), "-out", str(certificate)),
        ],
        check=True,
        capture_output=True,
    )
    port = free_port()
    process = subprocess.Popen(
        [
            *(str(BINARY), "serve", "--bind", f"127.0.0.1:{port}"),
            *("--tls-cert", str(certificate), "--tls-key", str(key)),
        ],
        env={**os.environ, "STRAW_TOKEN": TOKEN, "RUST_LOG": "warn"},
    )
    url, token = f"https://127.0.0.1:{port}", SecretStr(TOKEN)
    try:
        for _ in range(100):
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    break
            await asyncio.sleep(0.05)
        async with Cord(base_url=url, token=token, certificate=certificate) as cord:
            await cord.connect()
            assert cord.client.connected and (await cord.node()).version == "2"
        stranger = Cord(base_url=url, token=token)
        with pytest.raises(PlayerError, match="failed"):
            await stranger.connect()
        await stranger.close()
    finally:
        process.terminate()
        _ = process.wait(timeout=10)


async def test_the_player_ends_when_its_owner_dies_without_stopping_it():
    """A killed owner runs no clean-up: the player must notice by itself."""
    script = (
        "import asyncio, sys\n"
        "from pathlib import Path\n"
        "from strawberry_cord.process import PlayerProcess\n"
        "async def main():\n"
        "    process = PlayerProcess(Path(sys.argv[1]))\n"
        "    await process.start()\n"
        "    print(process._process.pid, flush=True)\n"
        "    await asyncio.sleep(60)\n"
        "asyncio.run(main())\n"
    )
    owner = await asyncio.create_subprocess_exec(
        sys.executable, "-c", script, str(BINARY), stdout=asyncio.subprocess.PIPE
    )
    assert owner.stdout is not None
    player = int(await asyncio.wait_for(owner.stdout.readline(), 20))
    assert Path(f"/proc/{player}").exists()
    owner.kill()
    _ = await owner.wait()
    for _ in range(100):
        if not Path(f"/proc/{player}").exists():
            return
        await asyncio.sleep(0.05)
    os.kill(player, signal.SIGKILL)
    raise AssertionError("the player outlived the process that started it")
