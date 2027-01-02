"""An extension's settings: its schema, what was kept, and what the UI may see."""

import importlib
import inspect
from collections.abc import Mapping
from typing import Annotated, final, get_args

from pydantic import Field, JsonValue, SecretStr, TypeAdapter, ValidationError

from strawberry_remote.common.logs import get_logger
from strawberry_remote.common.models import Frozen
from strawberry_remote.ext.api import ExtensionError, ExtensionSettings

logger = get_logger("ext")

_OBJECT: TypeAdapter[dict[str, JsonValue]] = TypeAdapter(dict[str, JsonValue])


class SettingsForm(Frozen):
    """One extension's settings as the UI shows them."""

    schema_: Annotated[
        dict[str, JsonValue],
        Field(
            serialization_alias="schema",
            description="its JSON Schema: fields in order, each with a title, "
            + "description, type, bounds or choices, and default",
        ),
    ]
    values: Annotated[
        dict[str, JsonValue], Field(description="what each field is set to; no secrets")
    ]
    secrets: Annotated[
        dict[str, bool], Field(description="each secret field, and whether it is set")
    ]


@final
class SettingsRefused(ExtensionError):
    """Values that do not fit an extension's settings: what is wrong, by field."""

    def __init__(self, problems: Mapping[str, str]) -> None:
        super().__init__("; ".join(f"{k}: {v}" for k, v in problems.items()))
        self.problems: dict[str, str] = dict(problems)


def settings_class(entry: str) -> type[ExtensionSettings]:
    """The settings class a manifest names, checked: every field has a default."""
    module_name, _, class_name = entry.partition(":")
    try:
        found = TypeAdapter(object).validate_python(
            getattr(importlib.import_module(module_name), class_name)
        )
    except (ImportError, AttributeError) as exc:
        raise ExtensionError(f"its settings cannot be read: {exc}") from exc
    if not (inspect.isclass(found) and issubclass(found, ExtensionSettings)):
        raise ExtensionError(f"{entry} is not ExtensionSettings")
    required = [n for n, f in found.model_fields.items() if f.is_required()]
    if required:
        raise ExtensionError(f"its setting {required[0]!r} has no default")
    return found


def kept(
    kind: type[ExtensionSettings], stored: Mapping[str, object] | None
) -> ExtensionSettings:
    """The settings from what was kept; a value that no longer fits (the
    extension changed) is dropped for its default, and the rest are kept."""
    values = dict(stored or {})
    for _ in range(len(values) + 1):
        try:
            return kind.model_validate(values)
        except ValidationError as exc:
            bad = {str(e["loc"][0]) for e in exc.errors() if e["loc"]}
            if not bad & values.keys():
                break
            logger.warning(
                "kept settings {} no longer fit {}; their defaults are used",
                sorted(bad & values.keys()),
                kind.__name__,
            )
            values = {k: v for k, v in values.items() if k not in bad}
    return kind()


def plain(settings: ExtensionSettings) -> dict[str, JsonValue]:
    """Every value as JSON, secrets as their text: what is kept."""
    shown = settings.model_dump(mode="json")
    for name in secret_fields(type(settings)):
        value = getattr(settings, name, None)
        shown[name] = value.get_secret_value() if isinstance(value, SecretStr) else None
    return _OBJECT.validate_python(shown)


def form(settings: ExtensionSettings) -> SettingsForm:
    """The schema and the values to show; a secret only says whether it is set."""
    kind = type(settings)
    secrets = secret_fields(kind)
    values = settings.model_dump(mode="json", exclude=set(secrets))
    return SettingsForm(
        schema_=_OBJECT.validate_python(kind.model_json_schema()),
        values=_OBJECT.validate_python(values),
        secrets={name: getattr(settings, name, None) is not None for name in secrets},
    )


def changed(
    settings: ExtensionSettings, patch: Mapping[str, JsonValue]
) -> ExtensionSettings:
    """`settings` with the fields in `patch` set; a field left out keeps its value
    (a secret too), and null clears a secret."""
    values = {**plain(settings), **patch}
    try:
        return type(settings).model_validate(values)
    except ValidationError as exc:
        raise SettingsRefused(
            {".".join(map(str, e["loc"])) or "settings": e["msg"] for e in exc.errors()}
        ) from None


def secret_fields(kind: type[ExtensionSettings]) -> tuple[str, ...]:
    """The fields that hold a `SecretStr` (alone or optional)."""
    return tuple(
        name
        for name, field in kind.model_fields.items()
        if SecretStr in (field.annotation, *get_args(field.annotation))
    )
