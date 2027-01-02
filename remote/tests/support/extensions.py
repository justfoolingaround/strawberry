"""Building extensions for tests without files: a manifest and a way to make the code."""

from collections.abc import Callable, Mapping
from typing import Annotated, Literal

from pydantic import Field, JsonValue, SecretStr

from strawberry_remote.ext.api import (
    Capability,
    DependencyExtension,
    Extension,
    ExtensionSettings,
    Manifest,
)
from strawberry_remote.ext.registry import Found, implemented


def manifest(id: str, **fields) -> Manifest:
    """A manifest with what a source needs filled in: a name, and a host to claim."""
    kind = fields.get("kind", "source")
    defaults: dict[str, object] = {"id": id, "name": id.title()}
    if kind == "source":
        defaults["hosts"] = (f"{id}.example",)
    return Manifest.model_validate({**defaults, **fields})


def found(id: str, build: Callable[[], Extension], **fields) -> Found:
    """An extension to give `Extensions`, whose code is made by `build`."""
    return Found(f"test {id}", manifest(id, **fields), build)


def of(extension: Extension | type[Extension], id: str, **fields) -> Found:
    """Infer a manifest from the methods an extension implements."""
    made = extension() if isinstance(extension, type) else extension
    if isinstance(made, DependencyExtension):
        fields.setdefault("kind", "dependency")
    else:
        caps = fields.setdefault("capabilities", implemented(made))
        if caps & Capability.SEARCH:
            fields.setdefault("hint", f"Search {id}")
    return found(id, lambda: made, **fields)


def discovered_one(extension_id: str) -> Found:
    """A built-in extension as discovery found it (manifest and all)."""
    from strawberry_remote.ext.registry import discovered

    return next(f for f in discovered() if f.manifest and f.manifest.id == extension_id)


class ToySettings(ExtensionSettings):
    """Settings for the test extensions: a bounded number, a choice and a secret."""

    delay: Annotated[int, Field(ge=1, le=4, title="Delay")] = 2
    mood: Literal["calm", "loud"] = "calm"
    key: SecretStr | None = None


TOY_SETTINGS = "tests.support.extensions:ToySettings"
"""Where a manifest finds `ToySettings`."""


class NeedsAValue(ExtensionSettings):
    """Settings that break the rule: a field with no default."""

    must: int


BROKEN_SETTINGS = "tests.support.extensions:NeedsAValue"
"""Where a manifest finds `NeedsAValue`."""


class MemoryStore:
    """A `SettingsStore` in memory, counting what was kept."""

    def __init__(self, kept: dict[str, dict[str, object]] | None = None) -> None:
        self.kept: dict[str, dict[str, object]] = dict(kept or {})
        self.stores = 0

    def stored(self, extension_id: str) -> dict[str, object] | None:
        return self.kept.get(extension_id)

    def store(self, extension_id: str, values: Mapping[str, JsonValue]) -> None:
        self.stores += 1
        self.kept[extension_id] = dict(values)
