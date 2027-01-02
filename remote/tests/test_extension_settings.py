"""What may be set for an extension: kept, checked, never shown back when secret."""

from __future__ import annotations

import pytest

from strawberry_remote.ext.api import ExtensionSettings, Manifest, SourceExtension
from strawberry_remote.ext.registry import Extensions
from strawberry_remote.ext.settings import SettingsRefused
from strawberry_remote.resume.ledger import Ledger

from .support.extensions import (
    BROKEN_SETTINGS,
    TOY_SETTINGS,
    MemoryStore,
    ToySettings,
    found,
)


class Tunable(SourceExtension):
    """Remembers every set of settings it was given, and whether it was attached."""

    def __init__(self) -> None:
        self.given: list[ExtensionSettings] = []
        self.attached_after: int | None = None

    def configure(self, settings: ExtensionSettings) -> None:
        self.given.append(settings)

    def attach(self, host) -> None:
        self.attached_after = len(self.given)


def registry(
    store: MemoryStore | None = None, *, entry: str = TOY_SETTINGS, adult=False
) -> tuple[Extensions, Tunable]:
    made = Tunable()
    extensions = Extensions(
        [
            found(
                "toy", lambda: made, hosts=("toy.example",), settings=entry, adult=adult
            )
        ]
    )
    if store is not None:
        extensions.keep_settings_in(store)
    return extensions, made


async def test_an_extension_is_given_its_settings_before_it_is_attached():
    extensions, made = registry(MemoryStore({"toy": {"delay": 3}}))
    await extensions.load("toy")
    assert made.given == [ToySettings(delay=3)] and made.attached_after == 1


async def test_without_anything_kept_it_is_given_the_defaults():
    extensions, made = registry()
    await extensions.load("toy")
    assert made.given == [ToySettings()]


def test_the_form_is_the_schema_and_values_with_a_secret_only_said_to_be_set():
    store = MemoryStore({"toy": {"delay": 3, "key": "hunter2"}})
    extensions, _ = registry(store)
    form = extensions.settings_form("toy").model_dump(by_alias=True)
    assert form["values"] == {"delay": 3, "mood": "calm"}
    assert form["secrets"] == {"key": True}
    fields = form["schema"]["properties"]
    assert list(fields) == ["delay", "mood", "key"], "in the order they are declared"
    assert (fields["delay"]["minimum"], fields["delay"]["maximum"]) == (1, 4)
    assert "hunter2" not in str(form)


async def test_a_change_is_kept_and_given_at_once_to_a_loaded_extension():
    store = MemoryStore()
    extensions, made = registry(store)
    await extensions.load("toy")
    form = extensions.change_settings("toy", {"mood": "loud", "key": "s3cret"})
    assert made.given[-1] == ToySettings(mood="loud", key="s3cret")
    assert store.kept["toy"] == {"delay": 2, "mood": "loud", "key": "s3cret"}
    assert form.values == {"delay": 2, "mood": "loud"} and form.secrets == {"key": True}


def test_a_secret_left_out_is_kept_and_null_clears_it():
    store = MemoryStore({"toy": {"key": "s3cret"}})
    extensions, _ = registry(store)
    _ = extensions.change_settings("toy", {"delay": 4})
    assert store.kept["toy"]["key"] == "s3cret"
    cleared = extensions.change_settings("toy", {"key": None})
    assert store.kept["toy"]["key"] is None and cleared.secrets == {"key": False}


async def test_values_that_do_not_fit_are_refused_by_field_and_nothing_changes():
    store = MemoryStore()
    extensions, made = registry(store)
    await extensions.load("toy")
    with pytest.raises(SettingsRefused) as refused:
        _ = extensions.change_settings("toy", {"delay": 9, "mood": "shy", "nope": 1})
    assert set(refused.value.problems) == {"delay", "mood", "nope"}
    assert store.stores == 0 and made.given == [ToySettings()]
    assert extensions.settings_form("toy").values["delay"] == 2


def test_kept_values_that_no_longer_fit_fall_back_one_by_one():
    store = MemoryStore({"toy": {"delay": 99, "mood": "loud", "gone": True}})
    extensions, _ = registry(store)
    assert extensions.settings_form("toy").values == {"delay": 2, "mood": "loud"}


def test_only_an_extension_with_settings_that_is_shown_has_a_form():
    extensions, _ = registry()
    with pytest.raises(LookupError):
        _ = extensions.settings_form("missing")
    hidden, _ = registry(adult=True)
    with pytest.raises(LookupError):
        _ = hidden.settings_form("toy")
    plain = Extensions([found("plain", SourceExtension, hosts=("p.example",))])
    with pytest.raises(LookupError):
        _ = plain.settings_form("plain")
    assert [r.settings for r in extensions.report()] == [True]
    assert [r.settings for r in plain.report()] == [False]


async def test_settings_with_a_field_that_has_no_default_stop_the_extension():
    extensions, _ = registry(entry=BROKEN_SETTINGS)
    with pytest.raises(Exception, match="no default"):
        await extensions.load("toy")


def test_a_manifest_names_its_settings_as_module_and_class():
    with pytest.raises(ValueError, match="module:Class"):
        _ = Manifest(id="x", name="X", hosts=("x.example",), settings="no colon")


def test_the_ledger_keeps_settings_across_a_restart(tmp_path):
    path = tmp_path / "ledger.sqlite"
    first = Ledger(path)
    extensions, _ = registry()
    extensions.keep_settings_in(first)
    _ = extensions.change_settings("toy", {"delay": 3, "key": "s3cret"})
    first.close()
    again, made = registry()
    again.keep_settings_in(Ledger(path))
    assert again.settings_form("toy").values["delay"] == 3
    assert Ledger(path).stored("toy") == {"delay": 3, "mood": "calm", "key": "s3cret"}
