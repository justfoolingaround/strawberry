"""Read the configuration: the file, then the environment, then secrets."""

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import cast

import yaml
from pydantic import SecretStr, ValidationError

from strawberry.app.settings.constants import (
    CONFIG_ENV,
    DEFAULT_CONFIG_FILES,
    ENV_NESTING,
    ENV_PREFIX,
    NOT_SETTINGS,
)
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


def _as_table(node: object) -> dict[str, object] | None:
    """A parsed mapping with its keys as text, or None if it is not one."""
    if not isinstance(node, dict):
        return None
    table = cast("dict[object, object]", node)
    return {str(key): item for key, item in table.items()}


def _expanded(node: object, env: Mapping[str, str]) -> object:
    if isinstance(node, str):
        return _expand(node, env)
    table = _as_table(node)
    if table is not None:
        return {key: _expanded(item, env) for key, item in table.items()}
    if isinstance(node, list):
        items = cast("list[object]", node)
        return [_expanded(item, env) for item in items]
    return node


def _locate(explicit: Path | None, env: Mapping[str, str]) -> Path | None:
    if explicit is not None:
        return explicit
    named = env.get(CONFIG_ENV)
    if named:
        return Path(named)
    return next(
        (Path(name) for name in DEFAULT_CONFIG_FILES if Path(name).exists()), None
    )


def _parse(text: str) -> object:
    return cast("object", yaml.safe_load(text))


def _read_tree(path: Path, env: Mapping[str, str]) -> dict[str, object]:
    try:
        raw = _parse(path.read_text())
    except FileNotFoundError:
        raise ConfigError(f"no config file at {path}") from None
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from None
    if raw is None:
        return {}
    table = _as_table(_expanded(raw, env))
    if table is None:
        raise ConfigError(f"{path} must be a mapping of settings at the top level")
    return table


def _set(tree: dict[str, object], keys: list[str], value: object) -> None:
    here = tree
    for key in keys[:-1]:
        child = _as_table(here.get(key))
        if child is None:
            child = {}
        here[key] = child
        here = child
    here[keys[-1]] = value


def _scalar(text: str) -> object:
    try:
        parsed = _parse(text)
    except yaml.YAMLError:
        return text
    return text if parsed is None else parsed


def _from_environment(env: Mapping[str, str]) -> dict[str, object]:
    """`STRAWBERRY_WEB__PORT=9000` sets `web.port`; `STRAWBERRY_TOKEN` the token."""
    overrides: dict[str, object] = {}
    for name, text in env.items():
        if not name.startswith(ENV_PREFIX):
            continue
        key = name.removeprefix(ENV_PREFIX)
        if key in NOT_SETTINGS or not text:
            continue
        path = [part.lower() for part in key.split(ENV_NESTING)]
        value: object = text if path[-1] in ("token", "password") else _scalar(text)
        _set(overrides, path, value)
    return overrides


def _merge(base: dict[str, object], top: dict[str, object]) -> dict[str, object]:
    merged = dict(base)
    for key, value in top.items():
        below, above = _as_table(merged.get(key)), _as_table(value)
        merged[key] = _merge(below, above) if below and above else value
    return merged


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


def load_configuration(
    path: Path | None = None, *, environment: Mapping[str, str] | None = None
) -> tuple[Configuration, Path | None]:
    """The configuration and the file it came from (None: environment only).

    Later wins: the file, then `STRAWBERRY_*` variables."""
    env = os.environ if environment is None else environment
    source = _locate(path, env)
    tree = _read_tree(source, env) if source is not None else {}
    merged = _merge(tree, _from_environment(env))
    try:
        configuration = Configuration.model_validate(merged)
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
