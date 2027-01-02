"""The extensions as the web UI sees them: listed, and their settings read and set."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from strawberry_cord import Cord, Discord
from strawberry_cord_testing.binary import BINARY
from strawberry_cord_testing.fake_discord import FakeDiscord

from strawberry_remote.ext.api import SourceExtension
from strawberry_remote.ext.registry import Extensions
from strawberry_remote.library.files import MediaFolder
from strawberry_remote.player.controller import Controller
from strawberry_remote.resume.ledger import Ledger
from strawberry_remote.web.app import create_app
from strawberry_remote.web.auth import Authenticator

from .support.extensions import TOY_SETTINGS, found
from .support.webui import LIGHT, PASSWORD


@contextlib.asynccontextmanager
async def serving(
    fake: FakeDiscord, library: Path, ledger: Ledger
) -> AsyncIterator[httpx.AsyncClient]:
    extensions = Extensions(
        [
            found(
                "toy", SourceExtension, hosts=("toy.example",), settings=TOY_SETTINGS
            ),
            found("plain", SourceExtension, hosts=("plain.example",)),
        ]
    )
    controller = Controller(
        lambda: Discord(fake.token),
        Cord(BINARY),
        MediaFolder(library),
        ledger=ledger,
        extensions=extensions,
    )
    controller.settings = LIGHT.model_copy()
    app = create_app(controller, Authenticator(PASSWORD), start_controller=False)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
        assert (
            await http.post("/api/login", json={"password": PASSWORD})
        ).status_code == 204
        yield http
    await controller.close()


async def test_the_list_says_which_extensions_have_settings(fake, library, tmp_path):
    async with serving(fake, library, Ledger(tmp_path / "l.sqlite")) as http:
        listed = (await http.get("/api/extensions")).json()
    assert {e["id"]: e["settings"] for e in listed} == {"toy": True, "plain": False}


async def test_settings_are_read_set_and_kept_for_the_next_start(
    fake, library, tmp_path
):
    path = tmp_path / "l.sqlite"
    async with serving(fake, library, Ledger(path)) as http:
        form = (await http.get("/api/extensions/toy/settings")).json()
        assert form["values"] == {"delay": 2, "mood": "calm"}
        assert form["secrets"] == {"key": False}
        assert form["schema"]["properties"]["mood"]["enum"] == ["calm", "loud"]
        reply = await http.put(
            "/api/extensions/toy/settings",
            json={"values": {"delay": 3, "key": "s3cret"}},
        )
        assert reply.status_code == 200
        assert reply.json()["secrets"] == {"key": True}
        assert "s3cret" not in reply.text
    async with serving(fake, library, Ledger(path)) as http:
        again = (await http.get("/api/extensions/toy/settings")).json()
    assert again["values"]["delay"] == 3 and again["secrets"] == {"key": True}


async def test_values_that_do_not_fit_are_refused_with_what_is_wrong_by_field(
    fake, library, tmp_path
):
    async with serving(fake, library, Ledger(tmp_path / "l.sqlite")) as http:
        reply = await http.put(
            "/api/extensions/toy/settings", json={"values": {"delay": 9}}
        )
        kept = (await http.get("/api/extensions/toy/settings")).json()
    assert reply.status_code == 422
    assert set(reply.json()["detail"]["problems"]) == {"delay"}
    assert kept["values"]["delay"] == 2


@pytest.mark.parametrize("name", ["plain", "missing"])
async def test_an_extension_without_settings_has_none_to_read_or_set(
    fake, library, tmp_path, name
):
    async with serving(fake, library, Ledger(tmp_path / "l.sqlite")) as http:
        read = await http.get(f"/api/extensions/{name}/settings")
        put = await http.put(f"/api/extensions/{name}/settings", json={"values": {}})
    assert (read.status_code, put.status_code) == (404, 404)
