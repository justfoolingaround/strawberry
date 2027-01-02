"""The device survey: read from the player line by line, and stopped when unwanted."""

import asyncio
import json
import stat
import sys
import time
from pathlib import Path

import pytest

from strawberry_cord import Bitrate, Cord, PlayerUnavailable, SurveyFailed
from strawberry_cord.survey import survey
from strawberry_cord_testing.binary import BINARY, NEEDS_PLAYER

JOB = {"kind": "encode", "width": 1280, "height": 720, "fps": 30}
RESULT = {"job": JOB, "status": "ok", "fps": 90.0}
POINT = {"width": 1280, "height": 720, "fps": 30}
SURVEY = {
    "version": 1,
    "machine": "test",
    "cpus": 4,
    "pyav": "straw-player 0",
    "libavcodec": "61",
    "results": [RESULT],
    "recommendation": {
        "encoder": "h264_x",
        "decoders": [["h264", "h264_y"]],
        "qualified": [
            {
                "point": POINT,
                "encoder": "h264_x",
                "decoder": "h264_y",
                "realtime": 2.0,
                "cores": 0.5,
            }
        ],
        "codecs": [{"codec": "AV1"}],
    },
}


def surveyor(tmp_path: Path, body: str) -> Path:
    """A stand-in for the player whose survey is `body`, a Python program."""
    path = tmp_path / "straw-player"
    path.write_text(
        f"#!{sys.executable}\nimport json, sys, time\nfrom pathlib import Path\n"
        + f"HERE = Path({str(tmp_path)!r})\n"
        + "def say(**line): print(json.dumps(line), flush=True)\n"
        + body
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


async def test_each_probe_is_told_and_the_survey_is_the_answer(tmp_path):
    binary = surveyor(
        tmp_path,
        "(HERE / 'args').write_text(json.dumps(sys.argv[1:]))\n"
        + f"say(type='started', stage='encoders', done=0, total=1, job={JOB})\n"
        + f"say(type='progress', stage='encoders', done=1, total=1, result={RESULT})\n"
        + f"say(type='survey', survey={SURVEY})\n",
    )
    told = []
    rates = [Bitrate(width=1280, height=720, fps=30, bitrate=3_500_000)]
    made = await survey(binary, told.append, bitrates=rates)
    assert [r.job.label for r in told] == ["encode software 1280x720@30"]
    advice = made.recommendation
    assert advice.encoder == "h264_x"
    assert (advice.decoder_for("h264"), advice.decoder_for("vp9")) == (
        "h264_y",
        "software",
    )
    best = advice.best(60)
    assert best is not None and best.label == "720p30"
    args = json.loads((tmp_path / "args").read_text())
    assert args[:2] == ["diag", "survey"]
    assert json.loads(args[args.index("--bitrates") + 1]) == [
        {"width": 1280, "height": 720, "fps": 30, "bitrate": 3_500_000}
    ]


async def test_a_survey_that_ends_early_is_an_error(tmp_path):
    with pytest.raises(SurveyFailed, match="code 3"):
        await survey(surveyor(tmp_path, "sys.exit(3)"))
    with pytest.raises(PlayerUnavailable):
        await survey(tmp_path / "nothing-here")


async def test_cancelled_it_lets_the_probe_in_hand_finish(tmp_path):
    binary = surveyor(
        tmp_path,
        f"say(type='started', stage='encoders', done=0, total=1, job={JOB})\n"
        + "sys.stdin.read()\ntime.sleep(0.3)\n(HERE / 'tidied').write_text('')\n",
    )
    running = asyncio.create_task(survey(binary))
    await asyncio.sleep(0.5)
    assert not (tmp_path / "tidied").exists()
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert (tmp_path / "tidied").exists(), "it was not waited for"


async def test_a_player_elsewhere_cannot_be_surveyed_from_here():
    with pytest.raises(PlayerUnavailable, match="elsewhere"):
        await Cord(base_url="http://127.0.0.1:1").survey()


@NEEDS_PLAYER
async def test_the_real_player_starts_probing_and_stops_when_asked():
    told = []
    first = asyncio.Event()

    def progress(result) -> None:
        told.append(result)
        first.set()

    running = asyncio.create_task(Cord(BINARY).survey(progress))
    await asyncio.wait_for(first.wait(), 60)
    asked = time.monotonic()
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert time.monotonic() - asked < 60
    assert told[0].job.width > 0
