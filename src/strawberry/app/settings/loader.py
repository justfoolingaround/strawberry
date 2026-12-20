"""Read the configuration: the file, then the environment, then secrets.

The reading itself is pydantic-settings'; what is ours is where the file is,
`${NAME}` references in it, and saying what is wrong in a way a person can act on.
"""

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Never, cast

import yaml
from pydantic import SecretStr, ValidationError

from strawberry.app.settings.constants import CONFIG_ENV, DEFAULT_CONFIG_FILES
from strawberry.app.settings.schema import Configuration
from strawberry.common.logs import get_logger
from strawberry.core.signaling.gateway import InvalidToken, user_id_of

logger = get_logger("settings")

_REFERENCE = re.compile(r"\$\{(?P<name>[A-Za-z_]\w*)(?::-(?P<fallback>[^}]*))?\}")


class ConfigError(Exception):
    """The configuration cannot be used; the message says what to change."""


def _expand(text: str, env: Mapping[str, str]) -> str:
    def value(match: re.Match[str]) -> str:
        name, fallback = match["name"], match["fallback"]
        found = env.get(name)
        if found is not None:
            return found
        if fallback is not None:
            return fallback
        raise ConfigError(f"${{{name}}} is used in the config but is not set")

    return _REFERENCE.sub(value, text)


def _expanded(node: object, env: Mapping[str, str]) -> object:
    """`node` with `${NAME}` and `${NAME:-fallback}` replaced in every string."""
    if isinstance(node, str):
        return _expand(node, env)
    if isinstance(node, dict):
        table = cast("dict[object, object]", node)
        return {key: _expanded(item, env) for key, item in table.items()}
    return node


def _read(path: Path) -> dict[str, Never]:
    """The file's settings, with references to the environment filled in.

    Typed `Never` so they can be handed on as values to validate: what is in
    them is for `Configuration` to check, not for the type checker."""
    try:
        raw = cast("object", yaml.safe_load(path.read_text()))
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from None
    table = _expanded({} if raw is None else raw, os.environ)
    if not isinstance(table, dict):
        raise ConfigError(f"{path} must be a mapping of settings at the top level")
    return {
        str(key): cast("Never", item)
        for key, item in cast("dict[object, object]", table).items()
    }


def _locate(explicit: Path | None) -> Path | None:
    if explicit is not None:
        return explicit
    named = os.environ.get(CONFIG_ENV)
    if named:
        return Path(named)
    return next(
        (Path(name) for name in DEFAULT_CONFIG_FILES if Path(name).exists()), None
    )


def _secret_from(path: Path, what: str) -> SecretStr:
    try:
        text = path.read_text().strip()
    except OSError as exc:
        raise ConfigError(f"cannot read the {what} file {path}: {exc}") from None
    if not text:
        raise ConfigError(f"the {what} file {path} is empty")
    return SecretStr(text)


def _with_secrets(configuration: Configuration) -> Configuration:
    token = configuration.token
    if token is None and configuration.token_file is not None:
        token = _secret_from(configuration.token_file, "token")
    return configuration.model_copy(update={"token": token})


def _problems(error: ValidationError) -> str:
    lines: list[str] = []
    for item in error.errors():
        where = ".".join(str(part) for part in item["loc"]) or "(top level)"
        lines.append(f"  {where}: {item['msg']}")
    return "\n".join(lines)


def load_configuration(path: Path | None = None) -> tuple[Configuration, Path | None]:
    """The configuration and the file it came from (None: environment only).

    Later wins: the file, then `STRAWBERRY_*` variables."""
    source = _locate(path)
    if source is not None and not source.is_file():
        raise ConfigError(f"no config file at {source}")
    try:
        configuration = Configuration(**({} if source is None else _read(source)))
    except ValidationError as exc:
        where = str(source) if source else "the environment"
        raise ConfigError(
            f"{where} is not a valid configuration:\n{_problems(exc)}"
        ) from None
    logger.info("configuration from {}", source or "the environment alone")
    return _with_secrets(configuration), source


def require_token(configuration: Configuration) -> str:
    token = configuration.token
    if token is None or not token.get_secret_value():
        raise ConfigError(
            "no Discord token: set STRAWBERRY_TOKEN, or `token` or `token_file` "
            + "in the configuration file"
        )
    try:
        _ = user_id_of(token.get_secret_value())
    except InvalidToken as exc:
        raise ConfigError(f"the token: {exc}") from None
    return token.get_secret_value()
