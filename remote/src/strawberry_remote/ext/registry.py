"""Finding extensions cheaply, and loading one only when a link calls for it."""

import asyncio
import importlib
import importlib.util
import inspect
import pkgutil
import re
import threading
import tomllib
from collections.abc import Callable, Iterable, Mapping
from importlib import metadata
from itertools import chain
from pathlib import Path
from typing import Annotated, Literal, final
from urllib.parse import urlsplit

from pydantic import JsonValue, TypeAdapter

from strawberry_remote.common.logs import get_logger
from strawberry_remote.common.models import Frozen
from strawberry_remote.ext.api import (
    Capability,
    DependencyExtension,
    Extension,
    ExtensionError,
    ExtensionSettings,
    Icon,
    ListedVideo,
    Listing,
    Manifest,
    MediaInfo,
    SearchHit,
    SettingsStore,
    SourceExtension,
    SourcePreference,
    Streams,
    StreamWrapper,
)
from strawberry_remote.ext.constants import (
    CAPABILITY_METHODS,
    CAPABILITY_NAMES,
    ENTRY_POINT_GROUP,
    NAMESPACE,
    PACKAGE_MANIFEST,
    PROXY_ID,
    RESERVED,
)
from strawberry_remote.ext.settings import (
    SettingsForm,
    changed,
    form,
    kept,
    plain,
    settings_class,
)

logger = get_logger("ext")


type State = Literal["dormant", "ready", "failed"]
type Factory = Callable[[], Extension]


class Report(Frozen):
    """One extension as the app found it, for anyone who wants to know."""

    id: str
    name: str
    kind: Literal["source", "dependency"]
    version: str
    description: str
    icon: Icon | None
    requires: tuple[str, ...]
    capabilities: int
    """The declared capabilities as one integer; see `Capability`."""
    offers: tuple[str, ...]
    """The same, by name."""
    state: State
    """`dormant`: found, its code not needed yet; `ready`; or `failed`."""
    problem: str | None = None
    settings: bool = False
    """It has settings: see `GET /api/extensions/{id}/settings`."""


class Found(Frozen):
    """An extension as discovery saw it: its manifest, and how to build it."""

    origin: str
    manifest: Manifest | None
    build: Factory | None = None
    problem: str | None = None

    def __init__(
        self,
        origin: str,
        manifest: Manifest | None,
        build: Factory | None = None,
        problem: str | None = None,
    ) -> None:
        fields: dict[str, object] = dict(
            origin=origin, manifest=manifest, build=build, problem=problem
        )
        super().__init__(**fields)


def implemented(extension: Extension) -> Capability:
    """Count only capabilities with every required method overridden."""
    if not isinstance(extension, SourceExtension):
        return Capability.NONE
    own = type(extension)
    found = Capability.NONE
    for capability, names in CAPABILITY_METHODS.items():
        if all(getattr(own, n) is not getattr(SourceExtension, n) for n in names):
            found |= capability
    return found


def names_of(capabilities: Capability) -> tuple[str, ...]:
    """Return manifest names for the enabled bits."""
    return tuple(n for n, c in CAPABILITY_NAMES.items() if capabilities & c)


@final
class _Host:
    """What one extension may ask: only the services it declared."""

    def __init__(self, owner: Manifest, services: Mapping[str, object]) -> None:
        self._owner: Manifest = owner
        self._services: Mapping[str, object] = services

    def service[T](self, extension_id: str, kind: type[T]) -> T:
        """Return the declared service."""
        if extension_id not in self._owner.requires:
            raise ExtensionError(
                f"{self._owner.id} did not list {extension_id} in `requires`"
            )
        found = self._services.get(extension_id)
        if not isinstance(found, kind):
            raise ExtensionError(f"{extension_id} offers no {kind.__name__}")
        return found


def _manifest_path(module_name: str) -> Path:
    """Where the manifest of a module is, without running the module."""
    spec = importlib.util.find_spec(module_name)
    if spec is None or spec.origin is None:
        raise FileNotFoundError(f"{module_name} cannot be found")
    origin = Path(spec.origin)
    if spec.submodule_search_locations is not None:
        return origin.parent / PACKAGE_MANIFEST
    return origin.with_suffix(".toml")


def _read_manifest(module_name: str) -> Manifest:
    path = _manifest_path(module_name)
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise FileNotFoundError(f"it has no manifest ({path.name})") from None
    return Manifest.model_validate(raw)


def _extension_class(module_name: str, class_name: str | None) -> type[Extension]:
    module = importlib.import_module(module_name)
    if class_name is not None:
        found = TypeAdapter(object).validate_python(getattr(module, class_name))
        if not (inspect.isclass(found) and issubclass(found, Extension)):
            raise TypeError(f"{module_name}:{class_name} is not an Extension")
        return found
    own = [
        c
        for _, c in inspect.getmembers(module, inspect.isclass)
        if issubclass(c, Extension)
        and not inspect.isabstract(c)
        and c.__module__ == module.__name__
    ]
    if len(own) != 1:
        raise TypeError(
            f"{module_name} defines {len(own)} extensions; name the one in the "
            + "manifest's `entry` (module:Class)"
        )
    return own[0]


def _found_in(origin: str, module_name: str, class_name: str | None) -> Found:
    try:
        manifest = _read_manifest(module_name)
    except Exception as exc:
        logger.warning("{} cannot be used: {}", origin, type(exc).__name__)
        return Found(origin, None, problem=f"{type(exc).__name__}: {exc}")
    target, _, named = (manifest.entry or "").partition(":")
    module = target or module_name
    cls_name = named or class_name

    def build() -> Extension:
        return _extension_class(module, cls_name)()

    return Found(origin, manifest, build)


def _from_namespace() -> list[Found]:
    """Discover installed namespace modules without importing them."""
    package = importlib.import_module(NAMESPACE)
    paths = list(package.__path__)
    found: list[Found] = []
    for info in pkgutil.iter_modules(paths, f"{NAMESPACE}."):
        short = info.name.rsplit(".", 1)[1]
        if short in RESERVED or short.startswith("_"):
            continue
        found.append(_found_in(info.name, info.name, None))
    return found


def discovered() -> list[Found]:
    """Read namespace manifests followed by declared entry points."""
    found = _from_namespace()
    for point in metadata.entry_points(group=ENTRY_POINT_GROUP):
        module, _, named = point.value.partition(":")
        found.append(_found_in(f"entry point {point.name!r}", module, named or None))
    return found


@final
class _Slot:
    """Shared loading state referenced by every index for one extension."""

    def __init__(self, build: Factory, manifest: Manifest) -> None:
        self.build: Factory = build
        self.manifest: Manifest = manifest
        self.state: State = "dormant"
        self.extension: Extension | None = None
        self.problem: str | None = None
        self.settings: ExtensionSettings | None = None


def _index(index: dict[str, list[_Slot]], keys: tuple[str, ...], slot: _Slot) -> None:
    for key in keys:
        index.setdefault(key, []).append(slot)


def _hosts_of(url: str) -> tuple[str, str]:
    """The scheme and host of a link, lowercase; empty where it has none."""
    try:
        parts = urlsplit(url)
        return parts.scheme.lower(), (parts.hostname or "").lower()
    except ValueError:
        logger.debug("cannot parse link host")
        return "", ""


def _log_target(url: str) -> str:
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
    except ValueError:
        logger.debug("invalid source address")
        return "invalid link"
    if not host or ":" in host or host.replace(".", "").isdigit():
        return parts.scheme
    return host + parts.path


@final
class Extensions:
    """The extensions found, loaded when first used."""

    def __init__(self, candidates: Iterable[Found]) -> None:
        self._lock = threading.RLock()
        self._slots: dict[str, _Slot] = {}
        self._preference: SourcePreference = SourcePreference()
        self._broken: list[Report] = []
        self._services: dict[str, object] = {}
        self._closed: bool = False
        self._store: SettingsStore | None = None
        self.adult: Annotated[
            bool, "adult sources take part: claim links, appear in search and reports"
        ] = False
        self._by_host: dict[str, list[_Slot]] = {}
        self._by_scheme: dict[str, list[_Slot]] = {}
        self._by_pattern: list[tuple[re.Pattern[str], _Slot]] = []
        for found in candidates:
            self._add(found)

    def _add(self, found: Found) -> None:
        manifest = found.manifest
        if manifest is None or found.build is None:
            self._broken.append(_broken(found.origin, found.problem or "unusable"))
            return
        if manifest.id in self._slots:
            logger.warning("{} repeats the id {!r}; ignored", found.origin, manifest.id)
            self._broken.append(
                _broken(
                    manifest.id,
                    f"another extension is already called {manifest.id!r}",
                )
            )
            return
        slot = _Slot(found.build, manifest)
        self._slots[manifest.id] = slot
        _index(self._by_host, manifest.hosts, slot)
        _index(self._by_scheme, manifest.schemes, slot)
        for pattern in manifest.patterns:
            self._by_pattern.append((re.compile(pattern), slot))

    def _load(self, slot: _Slot, path: tuple[str, ...] = ()) -> Extension:
        """Attach dependencies first under the registry lock."""
        with self._lock:
            if slot.state == "ready" and slot.extension is not None:
                return slot.extension
            if slot.state == "failed":
                raise ExtensionError(slot.problem or "it did not load")
            manifest = slot.manifest
            if manifest.id in path:
                return self._fail(slot, "it and what it requires need each other")
            for needed in manifest.requires:
                other = self._slots.get(needed)
                if other is None:
                    return self._fail(slot, f"needs {needed}, which is not installed")
                try:
                    _ = self._load(other, (*path, manifest.id))
                except ExtensionError as exc:
                    return self._fail(slot, f"needs {needed}, which failed: {exc}")
            try:
                extension = slot.build()
                extension.bind(manifest)
                self._check(extension)
                if manifest.settings is not None:
                    extension.configure(self._settings_of(slot))
                extension.attach(_Host(manifest, self._services))
                if isinstance(extension, DependencyExtension):
                    self._services[manifest.id] = extension.service()
            except Exception as exc:
                return self._fail(slot, f"{type(exc).__name__}: {exc}")
            slot.extension, slot.state = extension, "ready"
            extension.prefer(self._preference)
            logger.info("extension {} {} loaded", manifest.id, manifest.version)
            return extension

    def prefer(self, preference: SourcePreference) -> None:
        """Tell every source which renditions this device plays best."""
        with self._lock:
            self._preference = preference
            ready = [s.extension for s in self._slots.values() if s.extension]
        for extension in ready:
            extension.prefer(preference)
        logger.info(
            "sources prefer {} at {}",
            ", ".join(preference.codecs) or "any codec",
            ", ".join(f"{h}p{f}" for h, f in preference.points) or "any size",
        )

    @staticmethod
    def _check(extension: Extension) -> None:
        """The code does what the manifest says: no more, no less."""
        manifest = extension.manifest
        if isinstance(extension, DependencyExtension) != (
            manifest.kind == "dependency"
        ):
            raise TypeError(f"the manifest says {manifest.kind}; the code is the other")
        declared, real = manifest.capabilities, implemented(extension)
        if declared != real:
            raise TypeError(
                "the manifest declares "
                + (", ".join(names_of(declared)) or "nothing")
                + " but the code implements "
                + (", ".join(names_of(real)) or "nothing")
            )

    def _fail(self, slot: _Slot, problem: str) -> Extension:
        logger.warning(
            "extension {} is not used: {}", slot.manifest.id, problem.partition(":")[0]
        )
        slot.state, slot.problem = "failed", problem
        raise ExtensionError(problem)

    def keep_settings_in(self, store: SettingsStore) -> None:
        """Read and keep what is set for each extension in `store`."""
        with self._lock:
            self._store = store
            for slot in self._slots.values():
                slot.settings = None

    def _settings_of(self, slot: _Slot) -> ExtensionSettings:
        """What is set for the extension: kept, or its defaults."""
        with self._lock:
            if slot.settings is None:
                entry = slot.manifest.settings
                if entry is None:
                    raise ExtensionError(f"{slot.manifest.id} has no settings")
                stored = (
                    None
                    if self._store is None
                    else self._store.stored(slot.manifest.id)
                )
                slot.settings = kept(settings_class(entry), stored)
            return slot.settings

    def _configurable(self, extension_id: str) -> _Slot:
        slot = self._slots.get(extension_id)
        if slot is None or not self._shown(slot) or slot.manifest.settings is None:
            raise LookupError(f"no extension {extension_id!r} with settings")
        return slot

    def settings_form(self, extension_id: str) -> SettingsForm:
        """An extension's settings, as the settings screen shows them; LookupError
        when there is no such extension with settings."""
        return form(self._settings_of(self._configurable(extension_id)))

    def change_settings(
        self, extension_id: str, patch: Mapping[str, JsonValue]
    ) -> SettingsForm:
        """Set some of an extension's settings, keep them, and give them to it if
        it is loaded. `SettingsRefused` says which values do not fit."""
        slot = self._configurable(extension_id)
        with self._lock:
            new = changed(self._settings_of(slot), patch)
            if self._store is not None:
                self._store.store(extension_id, plain(new))
            slot.settings = new
            if slot.state == "ready" and slot.extension is not None:
                slot.extension.configure(new)
        logger.info("settings of {} changed: {}", extension_id, sorted(patch))
        return form(new)

    async def load(self, extension_id: str) -> None:
        """Load an extension now or raise its reported failure."""
        _ = await self._ready(self._slots[extension_id].manifest)

    async def _ready(self, manifest: Manifest) -> Extension:
        slot = self._slots[manifest.id]
        if slot.state == "ready" and slot.extension is not None:
            return slot.extension
        return await asyncio.to_thread(self._load, slot)

    def _domains(self, host: str) -> Iterable[_Slot]:
        labels = host.split(".") if host else []
        for i in range(len(labels)):
            yield from self._by_host.get(".".join(labels[i:]), ())

    def _matches(self, url: str) -> Iterable[_Slot]:
        scheme, host = _hosts_of(url)
        direct = chain(self._domains(host), self._by_scheme.get(scheme, ()))
        found = {slot.manifest.id: slot for slot in direct}
        for pattern, slot in self._by_pattern:
            if slot.manifest.id not in found and pattern.match(url):
                found[slot.manifest.id] = slot
        return found.values()

    def _shown(self, slot: _Slot) -> bool:
        return self.adult or not slot.manifest.adult

    def blocked(self, url: str) -> Manifest | None:
        """The adult source that owns this link, while adult sources are off."""
        return next(
            (s.manifest for s in self._matches(url) if not self._shown(s)), None
        )

    def claim(self, url: str, need: Capability = Capability.NONE) -> Manifest | None:
        """Choose the highest priority eligible manifest without loading code."""
        usable = [
            s
            for s in self._matches(url)
            if s.state != "failed"
            and s.manifest.capabilities & need == need
            and self._shown(s)
        ]
        return min(usable, key=_order).manifest if usable else None

    def referer_for_picture(self, url: str) -> str | None:
        """The referer a source's thumbnail host insists on, if `url` is one."""
        host = (urlsplit(url).hostname or "").lower()
        for slot in self._slots.values():
            m = slot.manifest
            if (
                m.referer
                and self._shown(slot)
                and any(host == p or host.endswith("." + p) for p in m.pictures)
            ):
                return m.referer
        return None

    def searchable(self) -> list[Manifest]:
        """The places that can be searched, in the order to offer them."""
        slots = [
            s
            for s in self._slots.values()
            if s.state != "failed"
            and s.manifest.capabilities & Capability.SEARCH
            and self._shown(s)
        ]
        return [s.manifest for s in sorted(slots, key=_order)]

    def report(self) -> list[Report]:
        """Every extension that was found, ready or not."""
        reports = [
            _report(s.manifest, s.state, s.problem)
            for s in sorted(self._slots.values(), key=_order)
            if self._shown(s)
        ]
        return [*reports, *self._broken]

    async def _source(self, url: str, need: Capability) -> SourceExtension | None:
        manifest = self.claim(url, need)
        if manifest is None:
            return None
        logger.debug(
            "{} handles {} for {}",
            manifest.id,
            need.name,
            _log_target(url),
        )
        extension = await self._ready(manifest)
        if not isinstance(extension, SourceExtension):
            raise ExtensionError(f"{manifest.id} is not a source")
        return extension

    async def peek(self, url: str) -> MediaInfo | None:
        """The title and length if they are at hand; never raises."""
        try:
            source = await self._source(url, Capability.PEEK)
            return None if source is None else await source.peek(url)
        except ExtensionError as exc:
            logger.warning("no quick facts for a link: {}", type(exc).__name__)
            return None

    async def metadata(self, url: str) -> MediaInfo | None:
        """What is known about a link, taking the time it takes; never raises."""
        try:
            source = await self._source(url, Capability.METADATA)
            return None if source is None else await source.metadata(url)
        except ExtensionError as exc:
            logger.warning("no metadata for a link: {}", type(exc).__name__)
            return None

    async def following(self, url: str) -> ListedVideo | None:
        """What to play after `url`, if its extension knows; never raises."""
        try:
            source = await self._source(url, Capability.NEXT)
            return None if source is None else await source.following(url)
        except ExtensionError as exc:
            logger.warning("no follow-up for a link: {}", type(exc).__name__)
            return None

    async def multiple(self, url: str) -> bool:
        """The link names several things, as its extension reads the address."""
        try:
            source = await self._source(url, Capability.LISTING)
        except ExtensionError as exc:
            logger.warning(
                "cannot tell whether a link holds several things: {}",
                type(exc).__name__,
            )
            return False
        return source is not None and source.multiple(url)

    async def listing(self, url: str, *, limit: int) -> Listing | None:
        """List up to the requested number of independently playable items."""
        source = await self._source(url, Capability.LISTING)
        return None if source is None else await source.listing(url, limit=limit)

    async def streams(self, url: str, *, max_height: int) -> Streams | None:
        """Direct addresses for a link, from the extension that owns it."""
        source = await self._source(url, Capability.STREAMS)
        if source is None:
            raise ExtensionError("no extension plays this kind of link")
        found = await source.streams(url, max_height=max_height)
        return found if found is None else await self._served(found)

    async def release(self, url: str) -> None:
        """The item at `url` is done with; never raises."""
        try:
            source = await self._source(url, Capability.STREAMS)
            if source is not None:
                await source.release(url)
        except ExtensionError as exc:
            logger.warning("could not let go of a link: {}", type(exc).__name__)

    async def _served(self, found: Streams) -> Streams:
        """`found` as the player opens it: through the stream proxy when needed."""
        slot = self._slots.get(PROXY_ID)
        if slot is None or slot.state == "failed":
            return found
        try:
            proxy = await self._ready(slot.manifest)
        except ExtensionError:
            logger.warning("the stream proxy is unavailable; opening streams directly")
            return found
        if not isinstance(proxy, DependencyExtension):
            return found
        service = proxy.service()
        return service.wrap(found) if isinstance(service, StreamWrapper) else found

    def captured_at(self, address: str, seconds: float) -> float | None:
        """When the moment `seconds` into the stream at `address` was captured
        (Unix time), if the stream proxy serves it and the stream says."""
        slot = self._slots.get(PROXY_ID)
        proxy = slot.extension if slot is not None and slot.state == "ready" else None
        if not isinstance(proxy, DependencyExtension):
            return None
        service = proxy.service()
        if not isinstance(service, StreamWrapper):
            return None
        return service.captured_at(address, seconds)

    async def search(
        self, source_id: str, query: str, *, limit: int
    ) -> list[SearchHit]:
        """Return the first matching videos in source order."""
        for manifest in self.searchable():
            if manifest.id == source_id:
                extension = await self._ready(manifest)
                if not isinstance(extension, SourceExtension):
                    raise ExtensionError(f"{source_id} is not a source")
                hits = await extension.search(query, limit=limit)
                logger.debug("{} returned {} search results", source_id, len(hits))
                return hits
        raise KeyError(source_id)

    async def close(self) -> None:
        """Release resources held for playback."""
        if self._closed:
            return
        self._closed = True
        with self._lock:
            ready = [s.extension for s in self._slots.values() if s.extension]
        results = await asyncio.gather(
            *(e.close() for e in reversed(ready)), return_exceptions=True
        )
        for extension, result in zip(reversed(ready), results, strict=True):
            if isinstance(result, BaseException):
                logger.warning(
                    "{} failed to close ({})", extension.id, type(result).__name__
                )
        logger.info("closed {} extensions", len(ready))


def _order(slot: _Slot) -> tuple[int, str]:
    return slot.manifest.rank, slot.manifest.id


def _report(manifest: Manifest, state: State, problem: str | None) -> Report:
    return Report(
        id=manifest.id,
        name=manifest.name,
        kind=manifest.kind,
        version=manifest.version,
        description=manifest.description,
        icon=manifest.icon,
        requires=manifest.requires,
        capabilities=int(manifest.capabilities),
        offers=names_of(manifest.capabilities),
        state=state,
        problem=problem,
        settings=manifest.settings is not None,
    )


def _broken(name: str, problem: str) -> Report:
    return Report(
        id=name,
        name=name,
        kind="source",
        version="",
        description="",
        icon=None,
        requires=(),
        capabilities=0,
        offers=(),
        state="failed",
        problem=problem,
    )


def load_extensions(extra: tuple[Found, ...] = ()) -> Extensions:
    """Everything found in the namespace and the entry points, and any given here."""
    return Extensions([*discovered(), *extra])
