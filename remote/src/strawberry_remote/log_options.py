"""The command-line options every entry point shares for logging."""

import importlib.metadata
import platform
from collections.abc import Callable
from pathlib import Path

import click

from strawberry_remote.common.logs import (
    LogSettings,
    configure_logging,
    get_logger,
    settings_from_cli,
)
from strawberry_remote.constants import TRACKED_PACKAGES
from strawberry_remote.settings.schema import Logging

TRACE_VERBOSITY = 3

logger = get_logger("startup")

_OPTIONS = (
    click.option(
        "-v",
        "--verbose",
        count=True,
        help="More logging: -v info, -vv debug, -vvv every packet (trace).",
    ),
    click.option(
        "--log-file",
        type=click.Path(path_type=Path, dir_okay=False),
        default=None,
        envvar="STRAWBERRY_LOG_FILE",
        help="Also write the log to this file, rotated and compressed.",
    ),
    click.option(
        "--log-addresses",
        is_flag=True,
        envvar="STRAWBERRY_LOG_ADDRESSES",
        help="Keep IP addresses in the log. By default each is a short tag.",
    ),
    click.option(
        "--log-json",
        is_flag=True,
        envvar="STRAWBERRY_LOG_JSON",
        help="Write the log file as one JSON object per line.",
    ),
)


def log_options[Command: Callable[..., object]](command: Command) -> Command:
    for option in reversed(_OPTIONS):
        command = option(command)
    return command


def start_logging(
    section: Logging,
    *,
    verbose: int,
    log_file: Path | None,
    log_json: bool,
    log_addresses: bool,
) -> LogSettings:
    """The configuration's `logging` section, with the command line over it."""
    settings = settings_from_cli(
        verbose,
        log_file or section.file,
        log_json or section.json_file,
        log_addresses or section.addresses,
    )
    if not verbose:
        settings = settings.model_copy(update={"level": section.level.upper()})
    configure_logging(settings)
    logger.info("{}", runtime_summary())
    logger.info(
        "logging at {}{}",
        settings.level,
        f" and to {settings.file}" if settings.file else "",
    )
    return settings


def runtime_summary() -> str:
    versions = ", ".join(f"{name} {_version(name)}" for name in TRACKED_PACKAGES)
    return (
        f"python {platform.python_version()} on {platform.system()} "
        f"{platform.release()} ({platform.machine()}); {versions}"
    )


def _version(package: str) -> str:
    try:
        return importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return "not installed"
