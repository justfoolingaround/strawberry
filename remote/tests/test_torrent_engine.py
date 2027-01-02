"""The engine's supervision of the bridge: startup, long lines, silence and errors."""

import asyncio
import shutil
from pathlib import Path

import pytest

from strawberry_remote.ext.webtorrent.engines import EngineError
from strawberry_remote.ext.webtorrent.engines import webtorrent as module
from strawberry_remote.ext.webtorrent.engines.webtorrent import WebTorrentEngine

STUB = Path(__file__).parent / "fixtures" / "webtorrent" / "stub.mjs"
MAGNET = "magnet:?xt=urn:btih:" + "a" * 40

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")


@pytest.fixture
async def engine(tmp_path):
    made = WebTorrentEngine(shutil.which("node") or "node", STUB, tmp_path / "store")
    yield made
    await made.close()


async def test_a_slow_cold_start_is_not_held_to_the_answer_grace(engine, monkeypatch):
    monkeypatch.setenv("STUB_START_DELAY_MS", "800")
    monkeypatch.setattr(module, "ANSWER_GRACE_SECONDS", 0.1)
    assert (await engine.inspect(MAGNET, timeout=5)).name == "Stub"


async def test_a_start_that_takes_too_long_says_so(engine, monkeypatch, logs):
    monkeypatch.setenv("STUB_START_DELAY_MS", "5000")
    monkeypatch.setattr(module, "START_SECONDS", 0.3)
    with pytest.raises(EngineError, match=r"could not start.*did not start within"):
        await engine.inspect(MAGNET, timeout=5)
    assert engine._process is None
    assert [e.message for e in logs.at("ERROR")] == [
        "torrent bridge failed to start: it did not start within 0 seconds"
    ]


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        ("throw new Error('broken install')", r"did not load \(Error\)"),
        ("export default class {}", "has no streaming server"),
    ],
)
async def test_a_library_that_does_not_load_is_named_as_the_reason(
    tmp_path, source, reason
):
    library = tmp_path / "library.mjs"
    library.write_text(source)
    engine = WebTorrentEngine("node", library)
    with pytest.raises(
        EngineError, match=f"could not start the torrent engine: .*{reason}"
    ):
        await engine.inspect(MAGNET, timeout=5)
    assert engine._process is None and engine._directory is None


async def test_node_that_cannot_run_is_named_as_the_reason(tmp_path):
    engine = WebTorrentEngine(str(tmp_path / "no-node"), STUB)
    with pytest.raises(EngineError, match="Node could not be run"):
        await engine.inspect(MAGNET, timeout=5)


async def test_lines_longer_than_the_reader_limit_are_skipped_not_fatal(
    engine, monkeypatch, logs
):
    monkeypatch.setattr(module, "PROTOCOL_LINE_BYTES", 64 * 1024)
    assert (await engine.inspect("noisy", timeout=5)).name == "Stub"
    process = engine._process
    assert (await engine.inspect(MAGNET, timeout=5)).name == "Stub"
    assert engine._process is process and all(not t.done() for t in engine._tasks)
    assert "skipped an over-long line of bridge output" in logs.text


async def test_an_answer_longer_than_asyncios_default_line_is_delivered(
    engine, monkeypatch
):
    monkeypatch.setattr(module, "ANSWER_GRACE_SECONDS", 0.5)
    info = await engine.inspect("huge", timeout=2)
    assert len(info.files) == 1000, "about 100 KB on one line, over the 64 KiB default"


async def test_an_answer_too_large_fails_that_request_only(engine, monkeypatch):
    monkeypatch.setattr(module, "PROTOCOL_LINE_BYTES", 4096)
    with pytest.raises(EngineError, match="the answer is too large"):
        await engine.inspect("huge", timeout=5)
    process = engine._process
    assert (await engine.inspect(MAGNET, timeout=5)).name == "Stub"
    assert engine._process is process


async def test_a_bridge_that_stops_answering_is_replaced_on_the_next_request(
    engine, monkeypatch, logs
):
    monkeypatch.setattr(module, "ANSWER_GRACE_SECONDS", 0.3)
    assert (await engine.inspect(MAGNET, timeout=5)).name == "Stub"
    wedged = engine._process
    with pytest.raises(EngineError, match="stopped responding"):
        await engine.inspect("wedge", timeout=0.2)
    assert (await engine.inspect(MAGNET, timeout=2)).name == "Stub"
    assert engine._process is not wedged and wedged.returncode is not None
    assert any("stopped answering" in e.message for e in logs.at("WARNING"))


async def test_a_torrent_without_metadata_does_not_restart_a_healthy_bridge(engine):
    assert (await engine.inspect(MAGNET, timeout=5)).name == "Stub"
    process = engine._process
    with pytest.raises(EngineError, match="no torrent information arrived"):
        await engine.inspect("silent", timeout=0.2)
    assert (await engine.inspect(MAGNET, timeout=5)).name == "Stub"
    assert engine._process is process


async def test_a_dead_diagnostics_reader_is_noticed_and_the_bridge_replaced(engine):
    assert (await engine.inspect(MAGNET, timeout=5)).name == "Stub"
    process = engine._process
    drain = engine._tasks[1]
    _ = drain.cancel()
    await asyncio.gather(drain, return_exceptions=True)
    assert (await engine.inspect(MAGNET, timeout=5)).name == "Stub"
    assert engine._process is not process


async def test_error_text_from_the_library_carries_no_link_or_tracker(engine, logs):
    with pytest.raises(EngineError) as failure:
        await engine.inspect("magnet:?xt=urn:btih:broken&tr=x", timeout=5)
    text = str(failure.value)
    assert text.startswith("bad torrent")
    for secret in ("magnet:", "btih", "tracker.example", "SECRET", "udp://", "tr=x"):
        assert secret not in text and secret not in logs.text


async def test_releasing_before_anything_started_starts_nothing(engine):
    await engine.release(MAGNET)
    assert engine._process is None


async def test_a_released_torrent_is_told_to_the_bridge(engine):
    stream = await engine.stream(MAGNET, 0, subtitles=(1,), timeout=5)
    assert [index for index, _ in stream.subtitles] == [1]
    await engine.release(MAGNET)
    assert (await engine.inspect(MAGNET, timeout=5)).name == "Stub"


async def test_a_bridge_whose_output_nobody_reads_is_still_reaped(engine, monkeypatch):
    monkeypatch.setattr(module, "PROTOCOL_LINE_BYTES", 64 * 1024)
    assert (await engine.inspect(MAGNET, timeout=5)).name == "Stub"
    process = engine._process
    reader = engine._tasks[0]
    _ = reader.cancel()
    await asyncio.gather(reader, return_exceptions=True)
    process.stdin.write(b'{"id": 99, "op": "inspect", "link": "noisy"}\n')
    await asyncio.sleep(0.3)
    async with asyncio.timeout(10):
        assert (await engine.inspect(MAGNET, timeout=5)).name == "Stub"
    assert process.returncode is not None and engine._process is not process
