"""The web UI on the new engine: its API drives the real `straw-player`, a viewer watches."""

import contextlib
import shutil

import httpx
import pytest
from av.stream import Disposition
from strawberry_cord_testing.binary import BINARY, NEEDS_PLAYER
from strawberry_cord_testing.decode import decode_opus, decode_video
from strawberry_cord_testing.media import make_clip

from strawberry_remote.core.facade import Strawberry
from strawberry_remote.library.files import MediaFolder
from strawberry_remote.models import Settings
from strawberry_remote.player.controller import Controller
from strawberry_remote.settings.schema import Wire
from strawberry_remote.web.app import create_app
from strawberry_remote.web.auth import Authenticator

from .support.subtitled import make_subtitled
from .support.webui import LIGHT, PASSWORD, join, until

pytestmark = NEEDS_PLAYER


@pytest.fixture(scope="module")
def shelf(tmp_path_factory, clip):
    root = tmp_path_factory.mktemp("shelf")
    make_clip(root / "long.mp4", seconds=30.0)
    shutil.copy(clip, root / "short.mp4")
    make_subtitled(root / "subtitled.mkv", [("eng", "", Disposition.default)])
    return root


@contextlib.asynccontextmanager
async def remote(fake, shelf):
    controller = Controller(
        lambda: Strawberry(fake.token),
        MediaFolder(shelf),
        wire=Wire(engine="strawlink", straw_player=BINARY),
    )
    controller.settings = LIGHT.model_copy()
    app = create_app(controller, Authenticator(PASSWORD), start_controller=False)
    await controller.start()
    try:
        await controller.wait_ready(10)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
            login = await http.post("/api/login", json={"password": PASSWORD})
            assert login.status_code == 204
            await join(http, fake)
            yield http, controller
    finally:
        await controller.close()


async def post(http, path, **body):
    reply = await http.post(path, json=body or None)
    assert reply.status_code == 200, reply.text
    return reply.json()


async def test_a_file_plays_pauses_seeks_and_skips_from_the_web_ui(fake, shelf):
    async with remote(fake, shelf) as (http, controller):
        await post(http, "/api/queue", file="long.mp4")
        await until(lambda: controller.state().status == "playing", "playing")
        session = await fake.wait_for_session("stream")
        before = len(session.video_frames())
        await until(lambda: len(session.video_frames()) >= before + 30, "pictures")
        await until(lambda: len(session.audio_frames()) >= 25, "sound")

        await post(http, "/api/player/pause")
        await until(lambda: controller.state().status == "paused", "paused")
        await post(http, "/api/player/resume")
        await until(lambda: controller.state().status == "playing", "playing again")

        await post(http, "/api/player/seek", position=20.0)
        await until(lambda: controller.state().position > 20.5, "the seek to land")
        assert controller.state().position < 26
        sought = len(session.video_frames())
        await until(lambda: len(session.video_frames()) >= sought + 15, "pictures")

        await post(http, "/api/queue", file="short.mp4")
        await post(http, "/api/player/skip")

        def on_the_next_item() -> bool:
            state = controller.state()
            return (
                state.status == "playing"
                and state.current is not None
                and state.current.title.startswith("short")
            )

        await until(on_the_next_item, "the next item")
        await until(lambda: controller.state().current is None, "the queue to end")
        await post(http, "/api/voice/leave")

    assert session.undecryptable == 0 and not session.dave_failures
    assert all(f.encrypted for f in session.video_frames()), "video was not E2EE"
    pictures = decode_video("H264", session.video_frames())
    assert len(pictures) >= 0.95 * len(session.video_frames()), "viewer lost frames"
    assert decode_opus(session.audio_frames()), "no sound could be decoded"


async def test_what_the_player_cannot_do_is_not_offered(fake, shelf):
    """It encodes everything and draws no subtitles."""
    async with remote(fake, shelf) as (http, controller):
        # A codec and size that the Python engine would send untouched.
        controller.settings = Settings(resolution="auto", codec="H264")
        await post(http, "/api/queue", file="long.mp4")
        await until(lambda: controller.state().status == "playing", "playing")
        assert controller._through is None, "planned as if it were sent untouched"
        await post(http, "/api/queue", file="subtitled.mkv")
        await post(http, "/api/player/skip")

        def on_the_subtitled_item() -> bool:
            current = controller.state().current
            return current is not None and current.title.startswith("subtitled")

        await until(on_the_subtitled_item, "the subtitled item")
        await until(lambda: controller.state().position > 0.2, "it to play")
        assert controller.state().subtitles is None
