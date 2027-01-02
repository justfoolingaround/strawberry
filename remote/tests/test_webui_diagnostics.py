"""The device survey from the web remote and the command line: start, watch,
cancel, the hardware setting, and `strawberry-remote diagnose`."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from click.testing import CliRunner
from strawberry_cord import Cord, Discord
from strawberry_cord_testing.binary import BINARY

from strawberry_remote.diagnostics import DEVICE_FILE_NAME, DeviceProfile, DeviceStore
from strawberry_remote.ext.api import SourcePreference
from strawberry_remote.ext.registry import Extensions
from strawberry_remote.library.files import MediaFolder
from strawberry_remote.player.controller import Controller
from strawberry_remote.web import cli as web_cli
from strawberry_remote.web.app import create_app
from strawberry_remote.web.auth import Authenticator

from .support.device import (
    JOBS,
    P720_60,
    P1080_30,
    V4L2,
    Scripted,
    Told,
    advice,
    measured,
    survey_of,
)
from .support.extensions import of
from .support.webui import LIGHT, PASSWORD, join, until

FOUND = survey_of(
    advice(P1080_30, P720_60, decoders=(("h264", V4L2),), codecs=("avc1",)),
    tuple(measured(j) for j in JOBS),
)
PREFERRED = SourcePreference(points=((1080, 30), (720, 60)), codecs=("avc1",))


class Remote:
    """The web remote, the controller behind it, its surveyor and a source."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        controller: Controller,
        surveyor: Scripted,
        source: Told,
    ) -> None:
        self.http = http
        self.controller = controller
        self.surveyor = surveyor
        self.source = source

    async def state(self) -> str:
        return (await self.http.get("/api/diagnostics")).json()["state"]


async def _remote(fake, library, store: DeviceStore):
    surveyor = Scripted(FOUND)
    source = Told()
    extensions = Extensions([of(source, "told")])
    await extensions.load("told")
    controller = Controller(
        lambda: Discord(fake.token),
        Cord(BINARY),
        MediaFolder(library),
        extensions=extensions,
        device=DeviceProfile(store, surveyor),
    )
    controller.settings = LIGHT.model_copy()
    app = create_app(controller, Authenticator(PASSWORD), start_controller=False)
    await controller.start()
    await controller.wait_ready(10)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
        reply = await http.post("/api/login", json={"password": PASSWORD})
        assert reply.status_code == 204
        yield Remote(http, controller, surveyor, source)
    surveyor.gate.set()
    await until(lambda: not controller.device.running, "the survey to end")
    await controller.close()


@pytest.fixture
async def remote(fake, library):
    """A remote on a machine never surveyed."""
    async for made in _remote(fake, library, DeviceStore(None)):
        yield made


@pytest.fixture
async def surveyed(fake, library):
    """A remote on a machine surveyed before."""
    store = DeviceStore(None)
    store.save(FOUND)
    async for made in _remote(fake, library, store):
        yield made


async def test_before_any_survey_the_status_is_idle_and_empty(remote):
    reply = await remote.http.get("/api/diagnostics")
    assert reply.status_code == 200
    assert reply.json() == {
        "state": "idle",
        "results": [],
        "survey": None,
        "error": None,
        "run": 0,
        "stopping": False,
        "can_start": True,
        "blocked": "",
    }


async def test_the_survey_needs_a_login(fake, library):
    controller = Controller(
        lambda: Discord(fake.token), Cord(BINARY), MediaFolder(library)
    )
    app = create_app(controller, Authenticator(PASSWORD), start_controller=False)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
        for method in ("GET", "POST", "DELETE"):
            reply = await http.request(method, "/api/diagnostics")
            assert reply.status_code == 401, method


async def test_a_survey_started_from_the_remote_runs_and_is_applied(remote):
    started = await remote.http.post("/api/diagnostics")
    assert started.status_code == 200 and started.json()["state"] == "running"
    await until(lambda: remote.controller.diagnostics().results, "the first probe")
    watched = (await remote.http.get("/api/diagnostics")).json()
    assert watched["state"] == "running" and watched["survey"] is None
    assert watched["results"][0]["job"]["kind"] == JOBS[0].kind
    remote.surveyor.gate.set()
    await until(lambda: remote.controller.diagnostics().state == "done", "done")
    done = (await remote.http.get("/api/diagnostics")).json()
    assert len(done["results"]) == len(JOBS) and done["error"] is None
    assert done["survey"]["recommendation"]["prefer_codecs"] == ["avc1"]
    await until(
        lambda: remote.source.told[-1] == PREFERRED, "sources to hear what it found"
    )


async def test_a_second_survey_is_refused_while_one_runs(remote):
    assert (await remote.http.post("/api/diagnostics")).status_code == 200
    again = await remote.http.post("/api/diagnostics")
    assert again.status_code == 409
    assert await remote.state() == "running"
    remote.surveyor.gate.set()
    await until(lambda: remote.controller.diagnostics().state == "done", "done")
    assert remote.surveyor.calls == 1


async def test_a_survey_is_refused_while_playing(remote, fake):
    await join(remote.http, fake)
    _ = await remote.http.post("/api/queue", json={"file": "long.mp4"})
    await until(lambda: remote.controller.state().status == "playing", "playing")
    shown = (await remote.http.get("/api/diagnostics")).json()
    assert not shown["can_start"] and "playback" in shown["blocked"]
    refused = await remote.http.post("/api/diagnostics")
    assert refused.status_code == 409 and "playback" in refused.text
    assert await remote.state() == "idle" and remote.surveyor.calls == 0


async def test_playing_something_stops_a_running_survey(remote, fake):
    """Playback comes first: the survey stops after the probe in hand."""
    await join(remote.http, fake)
    _ = await remote.http.post("/api/diagnostics")
    await until(lambda: remote.controller.diagnostics().results, "the first probe")
    _ = await remote.http.post("/api/queue", json={"file": "long.mp4"})
    remote.surveyor.gate.set()
    await until(lambda: remote.controller.diagnostics().state == "cancelled", "stop")
    await until(lambda: remote.controller.state().status == "playing", "playing")
    assert remote.controller.diagnostics().survey is None


async def test_an_idle_stream_is_closed_for_the_survey_and_comes_back(remote, fake):
    controller = remote.controller
    controller.settings = controller.settings.model_copy(update={"keep_open": True})
    await join(remote.http, fake)
    _ = await remote.http.post("/api/queue", json={"file": "first.mp4"})
    await until(lambda: controller.state().live, "going live")
    await until(lambda: controller.state().status == "idle", "the item to end")
    assert controller._stages.stage is not None, "kept open, idle"
    _ = await remote.http.post("/api/diagnostics")
    await until(lambda: controller.diagnostics().results, "the first probe")
    assert controller._stages.stage is None, "nothing else on the encoders"
    remote.surveyor.gate.set()
    await until(lambda: controller.diagnostics().state == "done", "done")
    await until(lambda: controller._stages.stage is not None, "the stream back")


async def test_a_running_survey_can_be_cancelled_and_nothing_else_can(remote):
    assert (await remote.http.delete("/api/diagnostics")).status_code == 409
    told = len(remote.source.told)
    _ = await remote.http.post("/api/diagnostics")
    await until(lambda: remote.controller.diagnostics().results, "the first probe")
    cancelling = await remote.http.delete("/api/diagnostics")
    assert cancelling.status_code == 200
    assert cancelling.json()["stopping"] and not cancelling.json()["can_start"]
    run = cancelling.json()["run"]
    remote.surveyor.gate.set()
    await until(lambda: remote.controller.diagnostics().state == "cancelled", "stop")
    stopped = (await remote.http.get("/api/diagnostics")).json()
    assert stopped["survey"] is None and len(stopped["results"]) == 1
    assert (stopped["run"], stopped["stopping"], stopped["can_start"]) == (
        run,
        False,
        True,
    )
    assert remote.source.told[-1] == SourcePreference(), "nothing new to prefer"
    assert len(remote.source.told) == told, "a stopped survey changes nothing"


async def test_a_kept_survey_is_shown_and_applied_from_the_start(surveyed):
    shown = (await surveyed.http.get("/api/diagnostics")).json()
    assert shown["state"] == "done"
    assert shown["survey"] == FOUND.model_dump(mode="json")
    assert surveyed.source.told[-1] == PREFERRED


async def test_hardware_can_be_switched_off_and_on_again(surveyed):
    state = (await surveyed.http.get("/api/state")).json()
    assert state["settings"]["hardware"] == "auto"
    off = await surveyed.http.post("/api/settings", json={"hardware": "off"})
    assert off.status_code == 200 and off.json()["settings"]["hardware"] == "off"
    assert surveyed.controller.settings.hardware == "off"
    assert surveyed.source.told[-1] == SourcePreference(), "no limits with it off"
    other = await surveyed.http.post("/api/settings", json={"autoplay": True})
    assert other.json()["settings"]["hardware"] == "off", "kept by other changes"
    on = await surveyed.http.post("/api/settings", json={"hardware": "auto"})
    assert on.json()["settings"]["hardware"] == "auto"
    assert surveyed.source.told[-1] == PREFERRED
    bad = await surveyed.http.post("/api/settings", json={"hardware": "gpu"})
    assert bad.status_code == 422


# -- strawberry-remote diagnose ----------------------------------------------


@pytest.fixture
def diagnose(tmp_path, monkeypatch):
    """Runs `diagnose` in an empty folder, with a survey that is made up."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("STRAWBERRY_CONFIG", raising=False)
    stores: list[DeviceStore] = []

    async def survey_now(store, survey, progress):
        stores.append(store)
        for result in FOUND.results:
            progress(result)
        store.save(FOUND)
        return FOUND

    monkeypatch.setattr(web_cli, "survey_now", survey_now)

    def run(*extra: str):
        state = tmp_path / "state"
        result = CliRunner().invoke(
            web_cli.main, ["--state-dir", str(state), "diagnose", *extra]
        )
        assert result.exit_code == 0, result.output
        assert [s.path for s in stores] == [state / DEVICE_FILE_NAME]
        assert DeviceStore(state / DEVICE_FILE_NAME).load() == FOUND, "kept"
        return result

    return run


def test_diagnose_prints_the_advice_and_the_probes_as_they_run(diagnose):
    result = diagnose()
    assert "decoders: h264 on h264_v4l2m2m" in result.stdout
    assert "keeps up with: 1080p30, 720p60" in result.stdout
    assert "fetches first: avc1" in result.stdout
    assert "encode libx264 1280x720@60" in result.stderr, "progress on stderr"


def test_diagnose_json_is_the_survey_and_nothing_else(diagnose):
    result = diagnose("--json")
    assert json.loads(result.stdout) == FOUND.model_dump(mode="json")


async def test_a_survey_in_voice_only_mode_never_goes_live(remote, fake):
    """The bug this catches: after a survey the idle stream was "brought back"
    even in voice-only mode, starting a Go Live nobody asked for."""
    controller = remote.controller
    controller.settings = controller.settings.model_copy(
        update={"keep_open": True, "mode": "audio"}
    )
    await join(remote.http, fake)
    _ = await remote.http.post("/api/diagnostics")
    await until(lambda: controller.diagnostics().results, "the first probe")
    remote.surveyor.gate.set()
    await until(lambda: controller.diagnostics().state == "done", "done")
    await asyncio.sleep(0.3)
    assert controller._stages.stage is None
    assert not [k for k, _ in fake.stream_events if k == "create"], "no Go Live"


async def test_the_player_reads_a_finished_survey_before_anything_plays(
    remote, fake, monkeypatch
):
    """It reads the survey as it starts: kept running, it would go on as if it
    had never been surveyed. What is queued meanwhile waits for it."""
    reloading, go_on = asyncio.Event(), asyncio.Event()
    reload = Cord.reload

    async def slow_reload(self) -> None:
        reloading.set()
        await go_on.wait()
        await reload(self)

    monkeypatch.setattr(Cord, "reload", slow_reload)
    controller = remote.controller
    await join(remote.http, fake)
    _ = await remote.http.post("/api/diagnostics")
    remote.surveyor.gate.set()
    await until(reloading.is_set, "the player started again")
    _ = await remote.http.post("/api/queue", json={"file": "long.mp4"})
    await asyncio.sleep(0.3)
    assert controller.state().status == "idle", "it waits for the player"
    go_on.set()
    await until(lambda: controller.state().status == "playing", "playing")


async def test_a_cancelled_survey_leaves_the_player_alone(remote, monkeypatch):
    reloads: list[Cord] = []

    async def reload(self) -> None:
        reloads.append(self)

    monkeypatch.setattr(Cord, "reload", reload)
    _ = await remote.http.post("/api/diagnostics")
    await until(lambda: remote.controller.diagnostics().results, "the first probe")
    _ = await remote.http.delete("/api/diagnostics")
    await until(lambda: remote.controller.diagnostics().state == "cancelled", "stop")
    assert not reloads
