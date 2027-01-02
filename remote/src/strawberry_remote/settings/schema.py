"""The one configuration file, as a schema.

Every key is optional but the Discord token. Unknown keys are refused, so a typo
is an error with a path in it and not a setting that silently does nothing.
"""

from pathlib import Path
from typing import Annotated, ClassVar, Literal, cast, override

from pydantic import ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from strawberry_remote.common.logs import get_logger
from strawberry_remote.common.models import Frozen
from strawberry_remote.models import Settings
from strawberry_remote.settings.constants import (
    BASE_PATH_PATTERN,
    DEFAULT_HOST,
    DEFAULT_LOCKOUT_SECONDS,
    DEFAULT_MAX_FAILURES,
    DEFAULT_PORT,
    DEFAULT_PREFETCH_SECONDS,
    DEFAULT_SESSION_DAYS,
    DEFAULT_STALL_AFTER_SECONDS,
    DEFAULT_UPNEXT_SECONDS,
    ENV_NESTING,
    ENV_PREFIX,
    MAX_PORT,
    MAX_PREFETCH_SECONDS,
    OLD_KEYS,
    OLD_WIRE_KEYS,
)

logger = get_logger("settings")


def without_old(value: object, keys: frozenset[str], where: str = "") -> object:
    """`value` without the settings that once did something: a file from then still
    loads, and says what in it no longer counts."""
    if not isinstance(value, dict):
        return value
    table = cast("dict[str, object]", value)
    for key in sorted(keys & table.keys()):
        logger.warning("the setting {}{} no longer does anything", where, key)
    return {key: item for key, item in table.items() if key not in keys}


class Section(Frozen):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True, extra="forbid")


class Stream(Settings):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid")

    @field_validator("fps", mode="before")
    @classmethod
    def _fps_from_text(cls, value: object) -> object:
        """`STRAWBERRY_STREAM__FPS=30` arrives as text."""
        return int(value) if isinstance(value, str) and value.isdigit() else value


class Web(Section):
    host: Annotated[str, Field(description="bind address; 0.0.0.0 in a container")] = (
        DEFAULT_HOST
    )
    port: Annotated[int, Field(ge=1, le=MAX_PORT)] = DEFAULT_PORT
    password: Annotated[
        SecretStr | None,
        Field(description="the login password; prefer password_hash or password_file"),
    ] = None
    password_hash: Annotated[
        str | None,
        Field(description="a hash made by `strawberry-remote hash-password`"),
    ] = None
    password_file: Annotated[
        Path | None, Field(description="a file holding the password (a Docker secret)")
    ] = None
    secure_cookies: Annotated[
        bool, Field(description="mark the session cookie Secure: set behind HTTPS")
    ] = False
    session_days: Annotated[int, Field(ge=1)] = DEFAULT_SESSION_DAYS
    max_failures: Annotated[
        int, Field(ge=1, description="wrong passwords before a client is locked out")
    ] = DEFAULT_MAX_FAILURES
    lockout_seconds: Annotated[float, Field(gt=0)] = DEFAULT_LOCKOUT_SECONDS
    trust_proxy: Annotated[
        bool,
        Field(description="tell clients apart by X-Forwarded-For (behind a proxy)"),
    ] = False
    base_path: Annotated[
        str,
        Field(
            description="the URL prefix a reverse proxy serves this under, "
            + "such as /strawberry; empty at the root"
        ),
    ] = ""

    @field_validator("base_path")
    @classmethod
    def _normalized_base_path(cls, value: str) -> str:
        trimmed = value.strip().strip("/")
        if not trimmed:
            return ""
        if not BASE_PATH_PATTERN.fullmatch(trimmed):
            raise ValueError(
                "use letters, digits, '-', '_', '.', '~' and '/' only, "
                + "for example /strawberry"
            )
        return f"/{trimmed}"


class Paths(Section):
    media: Annotated[
        Path | None, Field(description="a folder the library tab may browse")
    ] = None
    state: Annotated[
        Path | None,
        Field(description="where the queue, history, password and keys are kept"),
    ] = None


class Tuning(Section):
    stall_after: Annotated[
        float,
        Field(gt=0, description="seconds starved before the buffering screen"),
    ] = DEFAULT_STALL_AFTER_SECONDS
    prefetch: Annotated[
        float,
        Field(
            ge=0,
            le=MAX_PREFETCH_SECONDS,
            description="start opening the next item this many seconds before the end",
        ),
    ] = DEFAULT_PREFETCH_SECONDS
    up_next: Annotated[
        float, Field(ge=0, description="announce the next item this early")
    ] = DEFAULT_UPNEXT_SECONDS


class Wire(Section):
    @model_validator(mode="before")
    @classmethod
    def _without_old(cls, value: object) -> object:
        return without_old(value, OLD_WIRE_KEYS, "wire.")

    rtx: Annotated[
        bool, Field(description="resend video packets a viewer reports lost")
    ] = False
    video_extension: Annotated[
        bool, Field(description="send the RTP header extension on video")
    ] = True
    region: Annotated[
        str | None, Field(description="a voice region; unset is Discord's optimal")
    ] = None
    straw_player: Annotated[
        Path | None,
        Field(description="the straw-player binary; unset: $STRAW_PLAYER, then PATH"),
    ] = None


class Logging(Section):
    level: Literal["error", "warning", "info", "debug", "trace"] = "info"
    file: Annotated[Path | None, Field(description="also log here, rotated")] = None
    json_file: Annotated[bool, Field(description="write that file as JSON")] = False
    addresses: Annotated[
        bool, Field(description="keep IP addresses instead of tagging them")
    ] = False


class Configuration(BaseSettings):
    """The settings, read from a file and `STRAWBERRY_*` variables (`__` nests:
    `STRAWBERRY_WEB__PORT` is `web.port`); the variables win."""

    model_config: ClassVar[SettingsConfigDict] = SettingsConfigDict(
        frozen=True,
        extra="forbid",
        env_prefix=ENV_PREFIX,
        env_nested_delimiter=ENV_NESTING,
        env_ignore_empty=True,
    )

    @classmethod
    @override
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """The environment first, then what the file gave (as init values)."""
        return (env_settings, init_settings)

    @model_validator(mode="before")
    @classmethod
    def _without_old(cls, value: object) -> object:
        return without_old(value, OLD_KEYS)

    token: Annotated[
        SecretStr | None,
        Field(description="the Discord user token; or set STRAWBERRY_TOKEN"),
    ] = None
    token_file: Annotated[
        Path | None, Field(description="a file holding the token (a Docker secret)")
    ] = None
    web: Web = Web()
    paths: Paths = Paths()
    stream: Annotated[Stream, Field(description="what a new session streams with")] = (
        Stream()
    )
    tuning: Tuning = Tuning()
    wire: Wire = Wire()
    logging: Logging = Logging()
    developer_tools: Annotated[
        bool, Field(description="show the Developer tools toggle and statistics")
    ] = True
