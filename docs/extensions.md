# Writing an extension

An extension is where media comes from (a *source*), or something sources
build on (a *dependency*). YouTube, Twitch, web pages and yt-dlp are all
extensions that ship with Strawberry, each in its own directory under
`strawberry/ext/`; yours is the same shape.

## The shape

```
strawberry/ext/dailymotion/
    __init__.py
    manifest.toml        who it is, what it can do, which links are its
    extension.py         the code
```

`strawberry.ext` is a namespace package (it has no `__init__.py`, like
`discord.ext`). A package that ships `strawberry/ext/dailymotion/` is found at
start-up with no configuration:

```
pip install strawberry-ext-dailymotion
```

A small extension may be one module with a manifest beside it
(`vimeo.py` and `vimeo.toml`). For a package that lives somewhere else (an
editable install, another directory) declare it as an entry point whose value is
the module, or `module:Class`:

```toml
[project.entry-points."strawberry.ext"]
dailymotion = "strawberry_dailymotion.extension:DailymotionExtension"
```

## Why a manifest

Starting Strawberry reads the manifests and **nothing else**: no extension's
code is imported until a link needs it, so a hundred extensions cost what a
hundred small files cost. (Streamlink and yt-dlp work the same way, with a
generated index.) A link is matched against the manifests by host, scheme or
pattern; the extension that claims it is imported then, together with whatever
it `requires`.

```toml
id = "dailymotion"                 # lowercase ASCII, digits, - and _
name = "Dailymotion"
description = "Videos from Dailymotion."
version = "1.0"
rank = 30                          # lists and claims: lower first, then by id
requires = ["yt-dlp"]              # loaded first; absent or failed => not loaded
capabilities = ["metadata", "streams", "search", "ytdlp"]
hint = "Search Dailymotion"        # the search box's prompt; with `search`, and only then
hosts = ["dailymotion.com"]        # this domain and its subdomains
# schemes = ["magnet"]             # links by scheme
# patterns = ['https://cdn\.example/v/\d+']   # regular expressions, matched from the start
entry = "strawberry.ext.dailymotion.extension:DailymotionExtension"  # optional
settings = "strawberry.ext.dailymotion.settings:DailymotionSettings"  # optional

[icon]
path = "M12 2 ..."                 # path data only; painted in the page's colours
viewbox = "0 0 24 24"
```

A source claims links with `hosts`, `schemes` or `patterns` (at least one); a
dependency (`kind = "dependency"`) claims none and has no capabilities. Several
extensions may claim one link: the lowest `rank` that has the capability being
asked for wins, which is how the catch-all `web` extension (rank 1000) takes
whatever nobody else does.

## Capabilities

Each is one bit of an integer, like Discord's permissions (`strawberry.ext.api.Capability`).
Declare exactly what your code answers: **at load time the code is checked against
the manifest, and an extension where they differ is not loaded.** The web
interface receives the integer too.

| capability | you implement | meaning |
|---|---|---|
| `peek` | `peek(url)` | title and length *at once*, or `None`; asked when a link is added, which cannot wait |
| `metadata` | `metadata(url)` | the full facts, taking the time it takes |
| `streams` | `streams(url, max_height=...)` | direct addresses a player can open (`Streams`) |
| `listing` | `multiple(url)` and `listing(url, limit=...)` | links that name several things |
| `next` | `following(url)` | the `ListedVideo` to play after this one (autoplay), or `None` |
| `search` | `search(query, limit=...)` | needs a `hint` |
| `ytdlp` | `ytdlp_url(url)` | the address to give yt-dlp, when it can play your links too |

## A source

```python
from strawberry.ext.api import MediaInfo, SourceExtension, Streams
from strawberry.ext.yt_dlp.extension import YtDlp


class DailymotionExtension(SourceExtension):
    def attach(self, host):  # once, after `requires` are attached
        self.yt_dlp = host.service("yt-dlp", YtDlp)

    async def metadata(self, url): ...  # -> MediaInfo | None
    async def streams(self, url, *, max_height): ...  # -> Streams | None
    def ytdlp_url(self, url):
        return url

    async def search(self, query, *, limit): ...  # -> list[SearchHit]
```

`Streams` may also carry `subtitles`: `SubtitleLink(url, name, language?, forced?)` for
files that go with the video (a torrent's `Film.en.srt`). They are read once, when the
item starts, so `url` may be any address the host can fetch; give each its real file name,
as the language is guessed from it when you do not say.

Return `None` (or `[]`) for "no answer"; raise `ExtensionError` when something
broke, with a sentence a person can read: it is shown as it is.

### Links that name several things

A playlist, a torrent with many files: `multiple(url)` says so **from the address
alone** (no network: it is asked of every link added), and `listing(url, limit=...)`
returns what is inside. Every entry's `url` must **stand alone**: handed back to
you, it plays that one entry and nothing else (a playlist's video page; a
torrent's magnet link narrowed to one file). That is what lets the interface offer
"play all" or a choice of entries.

The built-in `webtorrent` extension is the worked example outside HTTP: it claims
`magnet:` links and `.torrent` URLs, lists a torrent's media files as the same
magnet narrowed with BEP 53's `so=<file number>` (in the fragment for a `.torrent`
URL), and plays one file while it downloads. The torrent work sits behind a small
`TorrentEngine` protocol (`engines/`); the shipped engine drives the Node
`webtorrent` library through a JSON-lines bridge, and another engine (libtorrent,
say) only has to implement `inspect`, `stream_url` and `close`.

## A dependency

```toml
id = "shared-client"
name = "Shared client"
kind = "dependency"
```

```python
from strawberry.ext.api import DependencyExtension


class SharedClient(DependencyExtension):
    def service(self):
        return self.client  # what host.service(...) returns
```

Another extension lists its id in `requires` and gets the service in `attach` with
`host.service("shared-client", Kind)`; an extension may ask only for what it
listed. `yt-dlp` is the built-in dependency: the one place that imports yt-dlp.

## Settings

An extension that can be set up names a settings class in its manifest
(`settings = "module:Class"`). The class is pydantic, from `ExtensionSettings`:

```python
from typing import Annotated
from pydantic import Field, SecretStr
from strawberry.ext.api import ExtensionSettings


class DailymotionSettings(ExtensionSettings):
    """How Dailymotion links are looked up."""

    max_results: Annotated[int, Field(ge=1, le=50, title="Search results")] = 20
    wait: Annotated[
        float, Field(ge=0, title="Wait", json_schema_extra={"unit": "seconds"})
    ] = 2.0
    api_key: SecretStr | None = None
```

- **Every field has a default**: the extension runs before anyone sets it.
- Keep the class in **its own small module**. The settings screen imports only that
  module, so it can show the form without loading the extension's code or its
  libraries.
- `title`, `description`, bounds, `Literal` choices and a `unit` become the form.
  A switch, a number, a choice, text and a secret are shown; anything else is listed
  as not editable here.
- A `SecretStr` is **write-only**: stored, handed to the extension, never logged,
  never sent back to the page (which only learns whether it is set).

The values are kept in the state ledger. The extension gets them in
`configure(settings)`, called before `attach` and again whenever they are saved,
while it runs: apply them there. A kept value that no longer fits the class (after
an update) is dropped on its own, and the rest are kept.

## When something is wrong

A manifest that is missing or invalid, code that cannot be imported, one that
differs from its manifest, a missing requirement, a failure in `attach` is
**left out and reported** with the reason (`GET /api/extensions`, and the log);
it never stops the app, and anything that `requires` it fails with it. An
extension's state there is `dormant` (found, not needed yet), `ready` or `failed`.

## Layering

`ui → app → ext → core → common`: extensions may use `strawberry.core` and
`strawberry.common`, never `strawberry.app`, and nothing in core knows an
extension exists. A built-in extension's package is listed in the layer contract
of `.importlinter` (import-linter cannot see namespace packages by itself).
