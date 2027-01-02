"""`strawberry-remote`: run the server, or look after its password."""

import asyncio
import sys
from pathlib import Path

import click
import uvicorn
from strawberry_cord import (
    Cord,
    Discord,
    PlayerUnavailable,
    ProbeResult,
    SurveyFailed,
)

from strawberry_remote.diagnostics import (
    DEVICE_FILE_NAME,
    DeviceProfile,
    DeviceStore,
    report,
    result_line,
    survey_now,
    surveyor,
)
from strawberry_remote.library.files import MediaFolder
from strawberry_remote.log import get_logger
from strawberry_remote.log_options import log_options, start_logging
from strawberry_remote.player.controller import Controller
from strawberry_remote.resume.ledger import Ledger
from strawberry_remote.settings import ConfigError, Configuration, load_configuration
from strawberry_remote.settings.loader import require_token
from strawberry_remote.settings.paths import ledger_path, state_directory
from strawberry_remote.settings.schema import Web
from strawberry_remote.web import __version__
from strawberry_remote.web.app import create_app
from strawberry_remote.web.auth import Authenticator
from strawberry_remote.web.constants import NEW_PASSWORD_FILE_NAME
from strawberry_remote.web.credentials import (
    Credential,
    hash_password,
    load_session_key,
    resolve_credential,
    revocations_in,
    write_private,
)

logger = get_logger("webui")

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def _configuration(
    config_path: Path | None,
    *,
    host: str | None,
    port: int | None,
    media_dir: Path | None,
    state_dir: Path | None,
    password: str | None,
    secure_cookies: bool,
) -> Configuration:
    try:
        loaded, _ = load_configuration(config_path)
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    web = loaded.web.model_copy(
        update={
            key: value
            for key, value in {
                "host": host,
                "port": port,
                "secure_cookies": secure_cookies or None,
            }.items()
            if value is not None
        }
    )
    if password:
        web = Web.model_validate({**web.model_dump(), "password": password})
    paths = loaded.paths.model_copy(
        update={
            key: value
            for key, value in {"media": media_dir, "state": state_dir}.items()
            if value is not None
        }
    )
    return loaded.model_copy(update={"web": web, "paths": paths})


def _password(configuration: Configuration, *, reset: bool) -> Credential:
    web = configuration.web
    try:
        return resolve_credential(
            state_dir=state_directory(configuration),
            password=web.password.get_secret_value() if web.password else None,
            password_hash=web.password_hash,
            password_file=web.password_file,
            reset=reset,
        )
    except (OSError, ValueError) as exc:
        raise click.ClickException(f"the login password: {exc}") from exc


def _announce(configuration: Configuration, credential: Credential) -> None:
    web = configuration.web
    if credential.shown_once is not None:
        _show_once(credential.shown_once.get_secret_value(), configuration)
    click.echo(f"serving on http://{web.host}:{web.port}")
    if web.host not in LOCAL_HOSTS:
        click.echo(
            "note: this is reachable from the network and speaks as your Discord "
            + "account. Put it behind HTTPS and a trusted network."
        )


def _show_once(password: str, configuration: Configuration) -> None:
    """A new password, on a terminal; elsewhere (a service's or container's kept
    output) only in a file no one else can read, whose path is printed."""
    click.echo("=" * 60)
    if sys.stdout.isatty():
        click.echo(f"login password: {password}")
        click.echo("It is shown only now. Only its hash is kept, so that restarts")
        click.echo("keep working.")
    else:
        kept = state_directory(configuration) / NEW_PASSWORD_FILE_NAME
        write_private(kept, password + "\n")
        click.echo(f"a login password was made: it is in {kept}, readable only")
        click.echo("by you. Delete that file once noted: only its hash is kept.")
    click.echo("To choose your own: set `web.password_file`, or make a hash with")
    click.echo("`strawberry-remote hash-password`.")
    click.echo("=" * 60)


def serve(configuration: Configuration, *, reset_password: bool) -> None:
    web = configuration.web
    media = configuration.paths.media
    if media is not None and not media.expanduser().is_dir():
        raise click.ClickException(f"paths.media {media} is not a directory")
    try:
        token = require_token(configuration)
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    state = state_directory(configuration)
    credential = _password(configuration, reset=reset_password)
    auth = Authenticator(
        credential.hashed.get_secret_value(),
        key=load_session_key(state),
        revocations=revocations_in(state),
        session_seconds=web.session_days * 24 * 3600,
        max_failures=web.max_failures,
        lockout_seconds=web.lockout_seconds,
    )
    survey = state / DEVICE_FILE_NAME
    cord = Cord(configuration.wire.straw_player, survey=survey)
    controller = Controller(
        lambda: Discord(token),
        cord,
        MediaFolder(media.expanduser()) if media else None,
        ledger=Ledger(ledger_path(configuration)),
        settings=configuration.stream,
        tuning=configuration.tuning,
        wire=configuration.wire,
        device=DeviceProfile(DeviceStore(survey), surveyor(cord)),
    )
    app = create_app(
        controller,
        auth,
        secure_cookies=web.secure_cookies,
        trust_proxy=web.trust_proxy,
        base_path=web.base_path,
        developer_tools=configuration.developer_tools,
    )
    logger.info(
        "web remote on {}:{}; media folder {}; state in {}; secure cookies {}; "
        + "password {}",
        web.host,
        web.port,
        media or "none",
        state,
        web.secure_cookies,
        credential.origin,
    )
    _announce(configuration, credential)
    uvicorn.run(
        app,
        host=web.host,
        port=web.port,
        log_config=None,
        log_level="info",
        access_log=False,
    )


@click.group(
    invoke_without_command=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)
@click.option(
    "--config",
    "-c",
    "config_path",
    type=click.Path(path_type=Path, dir_okay=False),
    default=None,
    help="The YAML configuration (default: ./strawberry.yaml, or $STRAWBERRY_CONFIG).",
)
@click.option("--host", default=None, help="Bind address.")
@click.option("--port", type=int, default=None, help="Port.")
@click.option(
    "--media-dir",
    type=click.Path(path_type=Path, file_okay=False),
    default=None,
    help="A folder the library tab may browse.",
)
@click.option(
    "--state-dir",
    type=click.Path(path_type=Path, file_okay=False),
    default=None,
    help="Where the queue, history, password hash and keys are kept.",
)
@click.option(
    "--password",
    default=None,
    envvar="STRAWBERRY_WEBUI_PASSWORD",
    help="The login password. Prefer web.password_file: this one shows in `ps`.",
)
@click.option(
    "--reset-password",
    is_flag=True,
    help="Forget the stored password and make a new one.",
)
@click.option("--secure-cookies", is_flag=True, help="Mark the cookie Secure.")
@log_options
@click.version_option(__version__)
@click.pass_context
def main(
    context: click.Context,
    config_path: Path | None,
    host: str | None,
    port: int | None,
    media_dir: Path | None,
    state_dir: Path | None,
    password: str | None,
    reset_password: bool,
    secure_cookies: bool,
    verbose: int,
    log_file: Path | None,
    log_json: bool,
    log_addresses: bool,
) -> None:
    """A web remote for strawberry: queue, seek and control a stream."""
    configuration = _configuration(
        config_path,
        host=host,
        port=port,
        media_dir=media_dir,
        state_dir=state_dir,
        password=password,
        secure_cookies=secure_cookies,
    )
    _ = start_logging(
        configuration.logging,
        verbose=verbose,
        log_file=log_file,
        log_json=log_json,
        log_addresses=log_addresses,
    )
    context.obj = configuration
    if context.invoked_subcommand is None:
        serve(configuration, reset_password=reset_password)


@main.command("hash-password")
def hash_password_command() -> None:
    """Print a hash for `web.password_hash`, so no plain password is stored."""
    chosen = click.prompt("password", hide_input=True, confirmation_prompt=True)
    click.echo(hash_password(chosen))


@main.command("diagnose")
@click.option("--json", "as_json", is_flag=True, help="Print the survey as JSON.")
@click.pass_obj
def diagnose(configuration: Configuration, as_json: bool) -> None:
    """Survey this machine's encoders and decoders, keep the advice, and print it."""
    store = DeviceStore(state_directory(configuration) / DEVICE_FILE_NAME)
    survey = surveyor(Cord(configuration.wire.straw_player))

    def progress(result: ProbeResult) -> None:
        click.echo(result_line(result), err=True)

    try:
        made = asyncio.run(survey_now(store, survey, progress))
    except (PlayerUnavailable, SurveyFailed) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(made.model_dump_json(indent=1) if as_json else "\n".join(report(made)))


@main.command("check-config")
@click.pass_obj
def check_config(configuration: Configuration) -> None:
    """Show what the configuration resolved to (secrets hidden), and stop."""
    click.echo(configuration.model_dump_json(indent=2))
    token_set = configuration.token is not None
    click.echo(f"\ntoken: {'set' if token_set else 'MISSING'}")
    click.echo(f"state folder: {state_directory(configuration)}")
