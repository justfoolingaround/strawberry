"""The command lines: options and callbacks must agree, and flags beat the file.

Click passes one keyword argument per declared option. A mismatch - an option
declared as `--pyav/--no-pyav`, whose parameter click names after the *first*
flag - is a TypeError raised only at startup, on the way to a live stream, with
a traceback about a flag rather than about anything the user asked for.
"""

from __future__ import annotations

import inspect

import click
import pytest
from click.testing import CliRunner
from strawberry_cli.main import (
    build_request,
    effective_wire,
    parse_payload_types,
)
from strawberry_cli.main import (
    main as cli_main,
)
from strawberry_webui.cli import main as web_main

from strawberry.app.settings import load_configuration
from strawberry.app.settings.schema import Wire


@pytest.mark.parametrize("command", [cli_main, web_main], ids=["cli", "webui"])
def test_every_option_is_accepted_and_none_is_orphaned(command):
    declared = {param.name for param in command.params} - {"version"}
    accepted = set(inspect.signature(command.callback).parameters) - {"context"}
    assert declared - accepted == set(), "click passes what main() does not take"
    assert accepted - declared == set(), "a parameter nothing passes is a dead option"


def test_payload_type_overrides_are_numbers_by_name():
    assert parse_payload_types(("av1=96", "h265=103")) == {"av1": 96, "h265": 103}
    with pytest.raises(click.BadParameter):
        parse_payload_types(("av1=lots",))


def wire(**changes):
    return effective_wire(
        Wire(rtx=True, region="rotterdam", payload_types={"av1": 100}),
        **{
            "rtx": None,
            "video_extension": None,
            "region": None,
            "payload_types": (),
            "no_rich_extension": False,
            **changes,
        },
    )


def test_a_flag_wins_and_an_unset_one_leaves_the_file_alone():
    assert wire().rtx is True and wire().region == "rotterdam"
    assert wire(rtx=False).rtx is False
    assert wire(region="sydney").region == "sydney"
    assert wire(no_rich_extension=True).rich_extension is False
    merged = wire(payload_types=("h265=105",)).payload_types
    assert merged == {"av1": 100, "h265": 105}


def request_from(tmp_path, text, **given):
    path = tmp_path / "strawberry.yaml"
    path.write_text(text)
    configuration, _ = load_configuration(path)
    return build_request(
        configuration,
        configuration.wire,
        **{
            "source": "a.mp4",
            "mode": None,
            "use_ytdlp": False,
            "codec": None,
            "profile": None,
            "preview": True,
            "dump_rtp": False,
            "channel_id": None,
            "guild_id": None,
            **given,
        },
    )


def test_the_request_takes_the_channel_and_stream_defaults_from_the_file(tmp_path):
    text = "token: t\nvoice: {channel_id: '42'}\nstream: {codec: VP8, profile: fast}\n"
    request = request_from(tmp_path, text)
    assert (request.channel_id, request.codec, request.profile) == ("42", "VP8", "fast")
    assert request.mode == "stream"
    flagged = request_from(
        tmp_path,
        text,
        mode="audio",
        use_ytdlp=True,
        codec="h264",
        profile="high",
        preview=False,
        channel_id="7",
        guild_id="9",
    )
    assert (flagged.channel_id, flagged.guild_id, flagged.codec) == ("7", "9", "H264")
    assert flagged.mode == "audio" and flagged.resolve and not flagged.preview


def test_without_a_channel_it_says_which_setting_is_missing(tmp_path):
    with pytest.raises(click.UsageError, match=r"voice\.channel_id"):
        request_from(tmp_path, "token: t\n")


@pytest.mark.parametrize(
    ("command", "args"),
    [(cli_main, ["a.mp4"]), (web_main, ["--state-dir", "s"])],
    ids=["cli", "web server"],
)
def test_starting_without_a_token_says_how_to_give_one(
    tmp_path, monkeypatch, command, args
):
    monkeypatch.delenv("STRAWBERRY_TOKEN", raising=False)
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(command, args)
    assert result.exit_code != 0 and "STRAWBERRY_TOKEN" in result.output


def test_check_config_shows_the_settings_and_hides_the_token(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "strawberry.yaml").write_text(
        "token: do-not-print-me\nweb: {port: 9191}\n"
    )
    result = CliRunner().invoke(web_main, ["check-config"])
    assert result.exit_code == 0, result.output
    assert "9191" in result.output and "do-not-print-me" not in result.output
    assert "token: set" in result.output
