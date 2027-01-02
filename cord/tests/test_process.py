"""The Straw Player process: started with a fresh secret, awaited, restarted."""

import asyncio
import json
import os
from pathlib import Path

import pytest
import uvloop

from strawberry_cord.process import PlayerProcess, PlayerUnavailable, find_binary
from strawberry_cord_testing.fake_binary import fake_binary
from strawberry_cord_testing.logs import capture_logs


@pytest.fixture
def binary(tmp_path, monkeypatch) -> Path:
    return fake_binary(tmp_path, monkeypatch)


def launches(binary: Path) -> list[str]:
    record = binary.parent / "launches"
    return record.read_text().splitlines() if record.exists() else []


async def test_it_starts_with_a_fresh_password_and_waits_for_info(binary):
    with capture_logs() as logs:
        async with PlayerProcess(binary) as process:
            assert process.running
            assert process.info is not None and process.info.build == "fake-0"
            secret = process.password.get_secret_value()
            assert launches(binary) == [secret]
            assert len(secret) >= 32
            assert secret not in repr(process.password)
        assert not process.running
    assert secret not in logs.text
    assert "fake player listening" in logs.text


async def test_two_processes_have_different_passwords(binary):
    assert PlayerProcess(binary).password != PlayerProcess(binary).password


async def test_a_player_that_exits_is_restarted_with_the_same_password(
    binary, monkeypatch
):
    monkeypatch.setenv("FAKE_PLAYER_EXIT_FIRST", "0.3")
    restarted: list[bool] = []
    async with PlayerProcess(binary, backoff=(0.05,)) as process:
        process.on_restart(lambda: restarted.append(True))
        for _ in range(200):
            if restarted:
                break
            await asyncio.sleep(0.05)
        assert restarted and process.restarts == 1
        assert process.info is not None and process.info.build == "fake-1"
        first, second = launches(binary)
        assert first == second == process.password.get_secret_value()


async def test_a_player_that_dies_at_once_is_reported(binary, monkeypatch):
    monkeypatch.setenv("FAKE_PLAYER_FAIL", "1")
    with pytest.raises(PlayerUnavailable, match="exited with code 3"):
        await PlayerProcess(binary).start()


async def test_the_binary_comes_from_config_then_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("STRAW_PLAYER", str(tmp_path / "from-env"))
    assert find_binary(tmp_path / "configured") == tmp_path / "configured"
    assert find_binary() == tmp_path / "from-env"
    monkeypatch.delenv("STRAW_PLAYER")
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(PlayerUnavailable, match="STRAW_PLAYER"):
        find_binary()


async def test_a_missing_binary_cannot_start(tmp_path):
    with pytest.raises(PlayerUnavailable, match="could not start"):
        await PlayerProcess(tmp_path / "nothing-here").start()


async def test_the_player_gets_the_survey_but_never_the_discord_token(
    binary, tmp_path, monkeypatch
):
    seen = tmp_path / "environment"
    monkeypatch.setenv("FAKE_PLAYER_ENVIRONMENT", str(seen))
    monkeypatch.setenv("STRAW_SURVEY", "/srv/device.json")
    monkeypatch.setenv("STRAW_DISCORD_TOKEN", "a-token")
    async with PlayerProcess(binary):
        environment = json.loads(seen.read_text())
    assert environment["STRAW_SURVEY"] == "/srv/device.json"
    assert "a-token" not in environment.values()


def test_the_player_starts_on_the_web_ui_s_event_loop_and_ignores_our_ctrl_c(binary):
    """uvloop, which the web UI runs on, takes fewer subprocess options than asyncio."""

    async def started() -> bool:
        async with PlayerProcess(binary) as player:
            process = player._process
            assert player.info is not None and process is not None
            return os.getpgid(process.pid) != os.getpgid(0)

    assert uvloop.run(started()), "a terminal's Ctrl-C would stop the player under us"


async def test_restarting_keeps_the_port_and_password(binary):
    async with PlayerProcess(binary) as process:
        port = process.port
        info = await process.restart()
        assert info.build == "fake-1" and process.port == port and process.running
        first, second = launches(binary)
        assert first == second
