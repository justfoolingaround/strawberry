"""A restart must keep the password and the logins: that is what 'durable' means."""

from __future__ import annotations

import hashlib
import hmac
import stat

import pytest
from hypothesis import given
from hypothesis import strategies as st
from itsdangerous import URLSafeSerializer

from strawberry_remote.web.auth import Authenticator
from strawberry_remote.web.constants import (
    PASSWORD_FILE_NAME,
    PRIVATE_DIR_MODE,
    SESSION_KEY_BYTES,
    SESSION_KEY_FILE_NAME,
    SESSION_TOKEN_SALT,
)
from strawberry_remote.web.credentials import (
    Revocations,
    hash_password,
    is_hash,
    load_session_key,
    resolve_credential,
    revocations_in,
    verify_password,
    write_private,
)
from tests.support.clock import Clock


def resolve(state, **given):
    return resolve_credential(
        state_dir=state,
        **{"password": None, "password_hash": None, "password_file": None, **given},
    )


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def test_a_hash_checks_the_password_and_nothing_else():
    hashed = hash_password("correct horse")
    assert is_hash(hashed) and "correct horse" not in hashed
    assert verify_password(hashed, "correct horse")
    assert not verify_password(hashed, "correct horse ")
    assert not verify_password("not a hash", "correct horse")
    assert hash_password("correct horse") != hashed, "each hash has its own salt"


def test_a_generated_password_is_shown_once_and_survives_a_restart(tmp_path):
    first = resolve(tmp_path)
    assert first.origin == "generated" and first.shown_once is not None
    shown = first.shown_once.get_secret_value()
    stored = (tmp_path / PASSWORD_FILE_NAME).read_text()
    assert shown not in stored, "only the hash is kept"
    assert mode(tmp_path / PASSWORD_FILE_NAME) == 0o600

    again = resolve(tmp_path)
    assert again.origin == "stored" and again.shown_once is None
    assert again.hashed == first.hashed
    assert verify_password(again.hashed.get_secret_value(), shown)


def test_resetting_makes_a_new_password(tmp_path):
    first = resolve(tmp_path)
    fresh = resolve(tmp_path, reset=True)
    assert fresh.origin == "generated" and fresh.hashed != first.hashed


def test_a_chosen_password_wins_over_the_stored_one_in_this_order(tmp_path):
    _ = resolve(tmp_path)
    secret = tmp_path / "pw.txt"
    secret.write_text("from-a-file\n")
    chosen = hash_password("from-a-hash")
    assert resolve(tmp_path, password_hash=chosen, password="x").origin == "hash"
    by_file = resolve(tmp_path, password_file=secret, password="x")
    assert by_file.origin == "file"
    assert verify_password(by_file.hashed.get_secret_value(), "from-a-file")
    plain = resolve(tmp_path, password="from-config")
    assert plain.origin == "config"
    assert verify_password(plain.hashed.get_secret_value(), "from-config")


def test_a_bad_hash_or_empty_file_is_refused_not_guessed(tmp_path):
    import pytest

    with pytest.raises(ValueError, match="hash"):
        resolve(tmp_path, password_hash="plaintext")
    empty = tmp_path / "empty"
    empty.write_text("\n")
    with pytest.raises(ValueError, match="empty"):
        resolve(tmp_path, password_file=empty)


def test_the_session_key_is_made_once_and_kept_private(tmp_path):
    key = load_session_key(tmp_path)
    assert load_session_key(tmp_path) == key and len(key) >= 32
    assert mode(tmp_path / SESSION_KEY_FILE_NAME) == 0o600
    assert load_session_key(tmp_path / "other") != key


def make(tmp_path, password="pw", clock=None):
    state = tmp_path
    return Authenticator(
        password,
        key=load_session_key(state),
        revocations=revocations_in(state),
        **({"clock": clock} if clock else {}),
    )


def test_a_login_survives_a_restart_unless_the_password_changed(tmp_path):
    hashed = hash_password("pw")
    token = make(tmp_path, hashed).login("me", "pw")
    assert token is not None
    assert make(tmp_path, hashed).valid(token), "a new process, the same login"
    assert make(tmp_path, "other").valid(token) is False, "a new password"


def test_a_forged_or_edited_token_is_refused(tmp_path):
    auth = make(tmp_path)
    token = auth.login("me", "pw")
    body, _, signature = token.rpartition(".")
    flipped = ("A" if body[0] != "A" else "B") + body[1:]
    assert not auth.valid(f"{flipped}.{signature}"), "an edited body"
    assert not auth.valid(f"{body}.{'0' * len(signature)}"), "a wrong signature"
    assert not auth.valid("v1.1.2")
    assert not auth.valid("")
    other = Authenticator("pw", key=b"x" * 32)
    assert not other.valid(token), "signed by another server's key"


@pytest.fixture(scope="module")
def signed():
    """One login, made once: hashing the password is the slow part."""
    auth = Authenticator("pw", key=b"k" * 32)
    return auth, auth.login("me", "pw")


@given(at=st.integers(min_value=0), other=st.characters(codec="ascii"))
def test_no_edit_to_a_token_keeps_it_valid(signed, at, other):
    auth, token = signed
    spot = at % len(token)
    edited = token[:spot] + other + token[spot + 1 :]
    assert auth.valid(edited) == (edited == token)


def test_a_logout_is_remembered_after_a_restart(tmp_path):
    hashed = hash_password("pw")
    token = make(tmp_path, hashed).login("me", "pw")
    make(tmp_path, hashed).logout(token)
    assert not make(tmp_path, hashed).valid(token)
    assert mode(tmp_path / "revoked.json") == 0o600


def test_revocations_forget_what_has_expired(tmp_path):
    now = [1000.0]
    revoked = Revocations(tmp_path / "r.json", lambda: now[0])
    revoked.add("old", 1500.0)
    assert "old" in revoked
    now[0] = 2000.0
    revoked.add("new", 3000.0)
    assert "old" not in revoked and "new" in revoked
    assert "old" not in (tmp_path / "r.json").read_text()


HASHED = hash_password("pw")
KEY = b"k" * 32


def session(clock: Clock, **options):
    return Authenticator(HASHED, key=KEY, clock=clock, **options)


def signer(*, salt: str = SESSION_TOKEN_SALT, digest=hashlib.sha256):
    """What signs a token for `session`: its key is bound to the password hash."""
    return URLSafeSerializer(
        hmac.digest(KEY, HASHED.encode(), hashlib.sha256),
        salt=salt,
        signer_kwargs={"digest_method": digest},
    )


def test_a_login_lasts_through_its_last_second_and_a_logout_does_too():
    clock = Clock(1000.0)
    auth = session(clock, session_seconds=100)
    token = auth.login("me", "pw")
    other = auth.login("me", "pw")
    assert token and other

    clock.now = 1100.0  # the expiry itself is still inside the session
    assert auth.valid(token)
    auth.logout(token)
    assert not auth.valid(token), "a logged-out session must not come back"
    assert auth.valid(other)

    clock.now = 1100.5
    assert not auth.valid(other)


def test_the_lockout_ends_exactly_when_its_time_is_up():
    clock = Clock(100.0)
    auth = session(clock, max_failures=2, lockout_seconds=10)
    assert auth.login("me", "bad") is None and auth.login("me", "bad") is None
    for waited, locked in [(0, True), (5, True), (9.99, True), (10, False)]:
        clock.now = 100.0 + waited
        assert auth.locked_out("me") is locked, waited
    assert not auth.locked_out("someone else")


def test_a_good_login_forgives_the_failures_before_it():
    clock = Clock(0.0)
    auth = session(clock, max_failures=3)
    assert auth.login("me", "bad") is None and auth.login("me", "bad") is None
    assert auth.login("me", "pw")
    assert auth.login("me", "bad") is None and auth.login("me", "bad") is None
    assert not auth.locked_out("me"), "four failures, but never three in a row"


def test_tokens_signed_the_documented_way_are_accepted_and_others_are_not():
    clock = Clock(1000.0)
    auth = session(clock)
    good = signer().dumps([2000, "nonce-1"])
    assert auth.valid(good)
    assert not auth.valid(signer(salt="another").dumps([2000, "nonce-1"]))
    assert not auth.valid(signer(digest=hashlib.sha1).dumps([2000, "nonce-1"]))
    middle = (
        len(good) - 8
    )  # inside the signature; the last character carries padding bits
    flipped = "A" if good[middle] != "A" else "B"
    assert not auth.valid(good[:middle] + flipped + good[middle + 1 :])


@pytest.mark.parametrize(
    "body",
    [["soon", "n"], [2000, 7], [2000], [2000, "n", "extra"], "text", {"a": 1}, None],
    ids=["text-expiry", "number-nonce", "short", "long", "string", "object", "null"],
)
def test_a_signed_token_of_the_wrong_shape_is_refused_not_a_crash(body):
    auth = session(Clock(1000.0))
    assert auth.valid(signer().dumps(body)) is False
    auth.logout(signer().dumps(body))


@pytest.mark.parametrize("token", [None, ""])
def test_logging_out_of_nothing_does_nothing(token):
    auth = session(Clock(0.0))
    auth.logout(token)
    assert not auth.valid(token)


def test_a_password_is_required():
    with pytest.raises(ValueError, match=r"^a password is required$"):
        Authenticator("")


def test_the_session_key_is_kept_when_long_enough_and_made_again_when_not(tmp_path):
    (tmp_path / SESSION_KEY_FILE_NAME).write_text("x" * SESSION_KEY_BYTES + "\n")
    assert load_session_key(tmp_path) == b"x" * SESSION_KEY_BYTES

    (tmp_path / SESSION_KEY_FILE_NAME).write_text("x" * (SESSION_KEY_BYTES - 1))
    fresh = load_session_key(tmp_path)
    assert len(fresh) >= SESSION_KEY_BYTES and fresh != b"x" * (SESSION_KEY_BYTES - 1)
    assert load_session_key(tmp_path) == fresh, "and then it is kept"


def test_private_files_get_private_folders_made_on_the_way(tmp_path):
    target = tmp_path / "a" / "b" / "secret"
    write_private(target, "hidden")
    assert target.read_text() == "hidden"
    assert mode(target.parent) == PRIVATE_DIR_MODE
    assert [p.name for p in target.parent.iterdir()] == ["secret"], "no temp left"


def test_a_password_hash_that_is_not_one_and_an_empty_password_file_are_refused(
    tmp_path,
):
    with pytest.raises(ValueError, match=r"^password_hash is not a hash made by "):
        resolve(tmp_path, password_hash="plain text")
    blank = tmp_path / "blank"
    blank.write_text("\n")
    with pytest.raises(ValueError, match=rf"^the password file {blank} is empty$"):
        resolve(tmp_path, password_file=blank)


def test_a_hash_given_is_the_one_checked_against(tmp_path):
    chosen = resolve(tmp_path, password_hash=HASHED)
    assert (chosen.origin, chosen.hashed.get_secret_value()) == ("hash", HASHED)
    assert verify_password(chosen.hashed.get_secret_value(), "pw")


def test_a_token_has_one_spelling_only(signed):
    """Base64's last character carries unused bits: changing them decodes to the
    same signature, and used to be accepted as if it were the token."""
    auth, token = signed
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    same = [
        token[:-1] + c for c in alphabet if c != token[-1] and token[:-1] + c != token
    ]
    accepted = [t for t in same if auth.valid(t)]
    assert accepted == []


@pytest.mark.parametrize("terminal", [True, False])
def test_a_new_password_reaches_a_kept_log_only_as_a_path(
    tmp_path, capsys, monkeypatch, terminal
):
    """The bug this catches: a service's or container's output is kept, and the
    new password was printed into it."""
    import sys

    from strawberry_remote.settings import load_configuration
    from strawberry_remote.web import cli
    from strawberry_remote.web.constants import NEW_PASSWORD_FILE_NAME

    config_file = tmp_path / "strawberry.yaml"
    config_file.write_text(f"paths:\n  state: {tmp_path / 'state'}\n")
    configuration, _ = load_configuration(config_file)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: terminal)
    cli._show_once("s3cret-new-password", configuration)
    printed = capsys.readouterr().out
    kept = tmp_path / "state" / NEW_PASSWORD_FILE_NAME
    if terminal:
        assert "s3cret-new-password" in printed and not kept.exists()
    else:
        assert "s3cret-new-password" not in printed and str(kept) in printed
        assert kept.read_text().strip() == "s3cret-new-password"
        assert stat.S_IMODE(kept.stat().st_mode) == 0o600
