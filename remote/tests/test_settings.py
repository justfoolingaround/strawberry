"""The configuration file: what it accepts, refuses, and lets the environment win."""

from __future__ import annotations

import os

import pytest
from pydantic import ValidationError

from strawberry_remote.settings import ConfigError, load_configuration
from strawberry_remote.settings.loader import _problems, require_token


@pytest.fixture(autouse=True)
def _no_host_settings(monkeypatch):
    """A developer's own STRAWBERRY_* variables must not leak into these."""
    for name in list(os.environ):
        if name.startswith("STRAWBERRY_"):
            monkeypatch.delenv(name)


def environment(monkeypatch, variables):
    for name, value in variables.items():
        monkeypatch.setenv(name, value)


def write(tmp_path, text, name="strawberry.yaml"):
    path = tmp_path / name
    path.write_text(text)
    return path


def test_nothing_but_a_token_is_enough(tmp_path):
    config, source = load_configuration(
        write(tmp_path, "token: MTIzNDU2Nzg5MDEyMzQ1Njc4.abc.def\n")
    )
    assert source is not None
    assert require_token(config) == "MTIzNDU2Nzg5MDEyMzQ1Njc4.abc.def"
    assert config.web.port == 8080 and config.stream.resolution == "auto"
    empty, _ = load_configuration(write(tmp_path, "", name="empty.yaml"))
    assert empty.web.host == "127.0.0.1" and empty.logging.level == "info"


def test_the_environment_wins_over_the_file_and_is_typed(tmp_path, monkeypatch):
    path = write(
        tmp_path,
        "token: MTIzNDU2Nzg5MDEyMzQ1Njc4.file.tok\nweb:\n  port: 8000\n  host: 127.0.0.1\n",
    )
    environment(
        monkeypatch,
        {
            "STRAWBERRY_TOKEN": "MTIzNDU2Nzg5MDEyMzQ1Njc4.env.tok",
            "STRAWBERRY_WEB__PORT": "9100",
            "STRAWBERRY_WEB__HOST": "0.0.0.0",
            "STRAWBERRY_STREAM__KEEP_OPEN": "false",
            "STRAWBERRY_STREAM__FPS": "30",
        },
    )
    config, _ = load_configuration(path)
    assert require_token(config) == "MTIzNDU2Nzg5MDEyMzQ1Njc4.env.tok"
    assert config.web.port == 9100 and config.web.host == "0.0.0.0"
    assert config.stream.keep_open is False and config.stream.fps == 30


def test_the_environment_alone_can_configure_it(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    environment(
        monkeypatch, {"STRAWBERRY_TOKEN": "t", "STRAWBERRY_TUNING__PREFETCH": "45"}
    )
    config, source = load_configuration()
    assert source is None and config.tuning.prefetch == 45.0


def test_references_to_the_environment_are_expanded(tmp_path, monkeypatch):
    path = write(tmp_path, "token: ${MY_TOKEN}\npaths:\n  media: ${MEDIA:-/media}\n")
    environment(monkeypatch, {"MY_TOKEN": "MTIzNDU2Nzg5MDEyMzQ1Njc4.xyz.tok"})
    monkeypatch.delenv("MEDIA", raising=False)
    config, _ = load_configuration(path)
    assert (
        require_token(config) == "MTIzNDU2Nzg5MDEyMzQ1Njc4.xyz.tok"
        and str(config.paths.media) == "/media"
    )


def test_a_reference_to_nothing_is_an_error_that_names_it(tmp_path):
    path = write(tmp_path, "token: ${NOT_SET_ANYWHERE}\n")
    with pytest.raises(ConfigError, match="NOT_SET_ANYWHERE"):
        load_configuration(path)


def test_a_variable_that_is_not_a_setting_is_ignored(tmp_path, monkeypatch):
    environment(
        monkeypatch, {"STRAWBERRY_NOT_A_SETTING": "1", "STRAWBERRY_CONFIG": "x"}
    )
    config, source = load_configuration(write(tmp_path, "token: t\n"))
    assert source is not None and config.web.port == 8080


@pytest.mark.parametrize(
    ("text", "named"),
    [
        (
            "token: t\nweb:\n  prot: 80\nstream:\n  codecs: H264\n",
            ["web.prot", "stream.codecs"],
        ),
        (
            "token: t\nstream:\n  resolution: 4k\nweb:\n  port: 0\n",
            ["stream.resolution", "web.port"],
        ),
    ],
    ids=["a typo", "a wrong value"],
)
def test_a_mistake_is_refused_with_where_it_is(tmp_path, text, named):
    with pytest.raises(ConfigError) as caught:
        load_configuration(write(tmp_path, text))
    assert all(where in str(caught.value) for where in named)


def test_a_missing_or_unreadable_file_is_a_config_error(tmp_path):
    with pytest.raises(ConfigError, match="no config file"):
        load_configuration(tmp_path / "nope.yaml")
    with pytest.raises(ConfigError, match="mapping"):
        load_configuration(write(tmp_path, "- a\n- b\n"))


def test_the_token_can_come_from_a_file(tmp_path):
    secret = tmp_path / "token.txt"
    secret.write_text("  MTIzNDU2Nzg5MDEyMzQ1Njc4.secret.tok \n")
    config, _ = load_configuration(write(tmp_path, f"token_file: {secret}\n"))
    assert require_token(config) == "MTIzNDU2Nzg5MDEyMzQ1Njc4.secret.tok"


def test_no_token_is_said_plainly(tmp_path):
    config, _ = load_configuration(write(tmp_path, "web:\n  port: 9000\n"))
    with pytest.raises(ConfigError, match="STRAWBERRY_TOKEN"):
        require_token(config)


def test_secrets_do_not_appear_when_the_configuration_is_printed(tmp_path):
    config, _ = load_configuration(
        write(tmp_path, "token: very-secret-token\nweb:\n  password: hunter2\n")
    )
    shown = repr(config) + str(config.model_dump()) + config.model_dump_json()
    assert "very-secret-token" not in shown and "hunter2" not in shown


@pytest.mark.parametrize("token", ["dummy.token.value", "nodots", "YWJj.x.y", "."])
def test_a_token_that_is_not_one_is_refused_before_anything_connects(tmp_path, token):
    config, _ = load_configuration(write(tmp_path, f"token: '{token}'\n"))
    with pytest.raises(ConfigError, match="not a Discord user token"):
        require_token(config)


@pytest.mark.parametrize(
    ("given", "wanted"),
    [
        ("strawberry", "/strawberry"),
        ("/strawberry/", "/strawberry"),
        ("/a/b", "/a/b"),
        ("", ""),
        ("/", ""),
        ("/a b?", None),
    ],
)
def test_the_base_path_is_tidied_and_bad_ones_are_refused(tmp_path, given, wanted):
    path = write(tmp_path, f"web:\n  base_path: '{given}'\n")
    if wanted is None:
        with pytest.raises(ConfigError):
            load_configuration(path)
    else:
        config, _ = load_configuration(path)
        assert config.web.base_path == wanted


def test_the_config_variable_names_the_file_and_the_current_folder_is_the_fallback(
    tmp_path, monkeypatch, logs
):
    named = write(tmp_path, "web:\n  port: 8111\n", name="elsewhere.yaml")
    monkeypatch.chdir(tmp_path)
    environment(monkeypatch, {"STRAWBERRY_CONFIG": str(named)})
    config, source = load_configuration()
    assert (source, config.web.port) == (named, 8111)
    assert f"configuration from {named}" in logs.text

    monkeypatch.delenv("STRAWBERRY_CONFIG")
    write(tmp_path, "web:\n  port: 8222\n")
    config, source = load_configuration()
    assert source is not None and source.name == "strawberry.yaml"
    assert config.web.port == 8222

    (tmp_path / "strawberry.yaml").unlink()
    config, source = load_configuration()
    assert source is None and config.web.port == 8080
    assert "configuration from the environment alone" in logs.text


def test_what_is_wrong_is_said_with_the_file_or_the_environment_and_each_problem(
    tmp_path, monkeypatch
):
    path = write(tmp_path, "web:\n  prot: 80\n")
    with pytest.raises(ConfigError) as caught:
        load_configuration(path)
    first, *problems = str(caught.value).split("\n")
    assert first == f"{path} is not a valid configuration:"
    assert len(problems) == 1 and problems[0].startswith("  web.prot: ")

    monkeypatch.chdir(tmp_path)
    (tmp_path / "strawberry.yaml").unlink()
    environment(monkeypatch, {"STRAWBERRY_WEB__PORT": "high"})
    with pytest.raises(ConfigError) as caught:
        load_configuration()
    assert str(caught.value).startswith(
        "the environment is not a valid configuration:\n"
    )


def test_a_problem_with_no_location_is_put_at_the_top_level():
    error = ValidationError.from_exception_data(
        "Configuration",
        [
            {
                "type": "value_error",
                "loc": (),
                "input": 1,
                "ctx": {"error": ValueError("bad")},
            },
            {"type": "missing", "loc": ("web", "port"), "input": {}},
        ],
    )
    assert _problems(error).split("\n") == [
        "  (top level): Value error, bad",
        "  web.port: Field required",
    ]


def test_an_unusable_token_file_or_yaml_says_which_file_and_why(tmp_path):
    missing = tmp_path / "gone.txt"
    with pytest.raises(ConfigError, match=rf"^cannot read the token file {missing}: "):
        load_configuration(write(tmp_path, f"token_file: {missing}\n"))

    blank = tmp_path / "blank.txt"
    blank.write_text(" \n")
    with pytest.raises(ConfigError, match=rf"^the token file {blank} is empty$"):
        load_configuration(write(tmp_path, f"token_file: {blank}\n"))

    broken = write(tmp_path, "web: [unclosed\n", name="broken.yaml")
    with pytest.raises(ConfigError, match=rf"^cannot read {broken}: "):
        load_configuration(broken)


def test_the_missing_token_message_says_where_to_put_it(tmp_path):
    config, _ = load_configuration(write(tmp_path, "web:\n  port: 9000\n"))
    with pytest.raises(ConfigError) as caught:
        require_token(config)
    assert str(caught.value) == (
        "no Discord token: set STRAWBERRY_TOKEN, or `token` or `token_file` "
        "in the configuration file"
    )


def test_references_are_expanded_inside_nested_tables(tmp_path, monkeypatch):
    environment(monkeypatch, {"REGION_FROM_ENV": "rotterdam"})
    config, _ = load_configuration(
        write(tmp_path, "wire:\n  region: ${REGION_FROM_ENV}\n")
    )
    assert config.wire.region == "rotterdam"


def test_a_file_from_before_still_loads_and_says_what_no_longer_counts(tmp_path, logs):
    config, _ = load_configuration(
        write(
            tmp_path,
            "web:\n  port: 9000\n"
            "voice:\n  channel_id: '1'\n"
            "wire:\n  rtx: true\n  engine: python\n  rich_extension: true\n"
            "  payload_types: {av1: 96}\n",
        )
    )
    assert config.web.port == 9000 and config.wire.rtx
    said = " ".join(e.message for e in logs.records)
    for key in ("voice", "wire.engine", "wire.rich_extension", "wire.payload_types"):
        assert f"the setting {key} no longer does anything" in said
