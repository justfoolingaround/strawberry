"""The extension system: manifests, capability flags, lazy loading, isolation."""

import subprocess
import sys
import textwrap
from importlib import invalidate_caches, metadata
from pathlib import Path

import pytest
from pydantic import ValidationError

import strawberry_remote.ext
from strawberry_remote.ext import registry
from strawberry_remote.ext.api import (
    CAPABILITY_NAMES,
    Capability,
    DependencyExtension,
    Extension,
    ExtensionError,
    Icon,
    Manifest,
    MediaInfo,
    SourceExtension,
    Streams,
    capabilities_from,
)
from strawberry_remote.ext.registry import (
    Extensions,
    Found,
    implemented,
    load_extensions,
    names_of,
)

from .support.extensions import found, manifest, of


class Library(DependencyExtension):
    def service(self):
        return {"ready": True}


class Plain(SourceExtension):
    pass


def states(extensions):
    return {r.id: r.state for r in extensions.report()}


def problem(extensions, id):
    return next(r.problem for r in extensions.report() if r.id == id)


def test_the_built_in_extensions_are_found_from_their_manifests():
    reports = {r.id: r for r in load_extensions().report()}
    assert {"yt-dlp", "youtube", "twitch", "web"} <= set(reports)
    assert reports["yt-dlp"].kind == "dependency"
    assert reports["youtube"].requires == ("yt-dlp",)
    assert all(r.state == "dormant" for r in reports.values())


def test_finding_and_matching_links_imports_no_extension_code():
    """The point of manifests: a hundred extensions cost a hundred small files."""
    program = textwrap.dedent(
        """
        import sys
        from strawberry_remote.ext.registry import load_extensions
        e = load_extensions()
        for url in ("https://youtu.be/x", "https://www.twitch.tv/a", "https://x.test/"):
            assert e.claim(url) is not None
        e.searchable(); e.report()
        machinery = {"strawberry_remote.ext.api", "strawberry_remote.ext.registry",
                     "strawberry_remote.ext.constants", "strawberry_remote.ext.settings"}
        loaded = [m for m in sys.modules
                  if m.startswith("strawberry_remote.ext.") and m not in machinery]
        print(sorted(loaded), "yt_dlp" in sys.modules)
        """
    )
    out = subprocess.run(
        [sys.executable, "-c", program], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip().endswith("[] False"), out.stdout + out.stderr


async def test_an_extension_is_loaded_when_a_link_needs_it_and_what_it_requires_with_it():
    extensions = load_extensions()
    assert await extensions.multiple("https://www.youtube.com/playlist?list=PL1")
    assert states(extensions)["youtube"] == "ready"
    assert states(extensions)["yt-dlp"] == "ready"
    assert states(extensions)["twitch"] == "dormant"
    await extensions.close()


@pytest.mark.parametrize("extension_id", ["yt-dlp", "youtube", "twitch", "web"])
async def test_every_built_in_does_what_its_manifest_says(extension_id):
    """Loading checks the code against the declared capabilities."""
    extensions = load_extensions()
    await extensions.load(extension_id)
    assert states(extensions)[extension_id] == "ready"
    await extensions.close()


def test_the_built_in_sources_come_in_rank_order_with_their_own_icons():
    extensions = load_extensions()
    assert [m.id for m in extensions.searchable()] == ["youtube", "twitch"]
    for report in extensions.report():
        if report.kind == "source":
            assert report.icon is not None, report.id


@pytest.mark.parametrize(
    ("url", "owner"),
    [
        ("https://www.youtube.com/watch?v=abc", "youtube"),
        ("https://music.youtube.com/watch?v=abc", "youtube"),
        ("https://youtu.be/abc", "youtube"),
        ("https://www.twitch.tv/xqc", "twitch"),
        ("https://m.twitch.tv/xqc", "twitch"),
        ("https://example.com/video", "web"),
        ("ftp://example.com/video", None),
        ("magnet:?xt=urn:btih:abc", "webtorrent"),
        ("https://example.com/f.torrent", "webtorrent"),
        ("https://example.com/f.torrent?x=1#so=2", "webtorrent"),
        ("https://example.com/f.torrent.html", "web"),
        ("not a url", None),
    ],
)
def test_each_site_claims_its_links_and_the_web_extension_the_rest(url, owner):
    claimed = load_extensions().claim(url)
    assert (claimed.id if claimed else None) == owner


def test_a_host_is_claimed_with_its_subdomains_but_not_look_alikes():
    extensions = Extensions([of(Plain, "site", hosts=("site.example",))])
    for url, yes in [
        ("https://site.example/x", True),
        ("https://www.site.example/x", True),
        ("https://deep.www.site.example/x", True),
        ("https://notsite.example/x", False),
        ("https://site.example.evil.test/x", False),
    ]:
        assert (extensions.claim(url) is not None) is yes, url


def test_a_link_is_claimed_by_scheme_or_by_pattern_too():
    extensions = Extensions(
        [
            of(Plain, "tor", hosts=(), schemes=("magnet",)),
            of(Plain, "pat", hosts=(), patterns=(r"https://cdn\.test/v/\d+",)),
        ]
    )
    assert extensions.claim("magnet:?xt=urn:btih:abc").id == "tor"
    assert extensions.claim("https://cdn.test/v/42").id == "pat"
    assert extensions.claim("https://cdn.test/v/x") is None


def test_the_lowest_rank_claims_a_link_two_extensions_want():
    extensions = Extensions(
        [
            of(Plain, "late", rank=50, hosts=("a.example",)),
            of(Plain, "early", rank=5, hosts=("a.example",)),
            of(Plain, "tie", rank=5, hosts=("a.example",)),
        ]
    )
    assert extensions.claim("https://a.example/").id == "early"


def test_a_link_is_claimed_only_by_an_extension_that_can_do_what_is_asked():
    class Names(SourceExtension):
        async def metadata(self, url):
            return None

    extensions = Extensions(
        [
            of(Plain, "mute", rank=1, hosts=("a.example",)),
            of(Names, "names", rank=2, hosts=("a.example",)),
        ]
    )
    assert extensions.claim("https://a.example/").id == "mute"
    assert extensions.claim("https://a.example/", Capability.METADATA).id == "names"
    assert extensions.claim("https://a.example/", Capability.STREAMS) is None


def test_every_capability_is_one_distinct_bit():
    values = [c.value for c in CAPABILITY_NAMES.values()]
    assert all(v & (v - 1) == 0 and v > 0 for v in values)
    assert len(set(values)) == len(values)


def test_capabilities_are_written_as_names_and_travel_as_an_integer():
    caps = capabilities_from(["streams", "Search"])
    assert caps == Capability.STREAMS | Capability.SEARCH
    assert capabilities_from(int(caps)) == caps
    assert names_of(caps) == ("streams", "search")
    assert names_of(Capability.NONE) == ()


def test_an_unknown_capability_name_is_refused_and_the_known_ones_listed():
    with pytest.raises(ValueError, match=r"unknown capability 'teleport'.*streams"):
        capabilities_from(["teleport"])


def test_the_report_carries_the_flags_as_one_integer_and_as_names():
    report = next(r for r in load_extensions().report() if r.id == "youtube")
    expected = (
        Capability.PEEK
        | Capability.METADATA
        | Capability.STREAMS
        | Capability.LISTING
        | Capability.SEARCH
        | Capability.YTDLP
        | Capability.NEXT
    )
    assert report.capabilities == int(expected)
    assert set(report.offers) == {
        "peek",
        "metadata",
        "streams",
        "listing",
        "search",
        "ytdlp",
        "next",
    }


def test_what_the_code_implements_is_read_from_the_methods_it_overrides():
    class OnlyListing(SourceExtension):
        async def listing(self, url, *, limit):
            return None

    class Both(OnlyListing):
        def multiple(self, url):
            return True

    class Named(SourceExtension):
        async def metadata(self, url):
            return MediaInfo(title="x")

        async def peek(self, url):
            return None

    assert implemented(Plain()) == Capability.NONE
    assert implemented(Library()) == Capability.NONE
    assert implemented(Named()) == Capability.METADATA | Capability.PEEK
    assert implemented(OnlyListing()) == Capability.NONE, "half a capability is none"
    assert implemented(Both()) == Capability.LISTING


async def test_code_that_does_less_than_its_manifest_declares_is_not_loaded():
    extensions = Extensions([of(Plain, "liar", capabilities=Capability.STREAMS)])
    with pytest.raises(
        ExtensionError, match="declares streams but the code implements nothing"
    ):
        await extensions.load("liar")
    assert states(extensions)["liar"] == "failed"


async def test_code_that_does_more_than_its_manifest_declares_is_not_loaded_either():
    class Quiet(SourceExtension):
        async def metadata(self, url):
            return None

    extensions = Extensions([of(Quiet, "quiet", capabilities=Capability.NONE)])
    with pytest.raises(
        ExtensionError, match="declares nothing but the code implements metadata"
    ):
        await extensions.load("quiet")


async def test_a_dependency_must_be_one_in_code_and_in_its_manifest():
    extensions = Extensions([of(Plain, "mixed", kind="dependency", hosts=())])
    with pytest.raises(ExtensionError, match="manifest says dependency"):
        await extensions.load("mixed")


async def test_a_failed_extension_stops_claiming_links():
    extensions = Extensions([of(Plain, "liar", capabilities=Capability.STREAMS)])
    assert extensions.claim("https://liar.example/") is not None
    with pytest.raises(ExtensionError):
        await extensions.load("liar")
    assert extensions.claim("https://liar.example/") is None


def test_a_search_needs_its_prompt_and_a_prompt_needs_a_search():
    ok = manifest("s", capabilities=["search"], hint="Search s")
    assert ok.capabilities == Capability.SEARCH
    with pytest.raises(ValidationError, match="go together"):
        manifest("s", capabilities=["search"])
    with pytest.raises(ValidationError, match="go together"):
        manifest("s", hint="Search s")


def test_a_source_claims_links_and_a_dependency_claims_none():
    with pytest.raises(ValidationError, match="hosts, schemes or patterns"):
        Manifest(id="s", name="S")
    with pytest.raises(ValidationError, match="claims no links"):
        manifest("d", kind="dependency", hosts=("d.example",))
    with pytest.raises(ValidationError, match="no capabilities"):
        manifest("d", kind="dependency", capabilities=["streams"])


@pytest.mark.parametrize("bad", ["", "Has Space", "UPPER", "bad!", "ünï"])
def test_an_id_is_lowercase_ascii_letters_digits_dash_and_underscore(bad):
    with pytest.raises(ValidationError):
        manifest(bad)


def test_a_pattern_that_is_not_a_regular_expression_is_refused():
    with pytest.raises(ValidationError):
        manifest("p", patterns=("(unclosed",))


def test_hosts_and_schemes_are_read_lowercase():
    made = manifest("m", hosts=("Site.EXAMPLE",), schemes=("MAGNET",))
    assert made.hosts == ("site.example",) and made.schemes == ("magnet",)


async def test_the_default_answers_are_nothing():
    source = Plain()
    assert await source.peek("https://x") is None
    assert await source.metadata("https://x") is None
    assert await source.streams("https://x", max_height=720) is None
    assert source.ytdlp_url("https://x") is None
    assert source.multiple("https://x") is False
    assert await source.listing("https://x", limit=5) is None
    assert await source.search("q", limit=5) == []


def test_an_extension_that_was_never_registered_has_no_identity():
    with pytest.raises(ExtensionError):
        _ = Plain().id


@pytest.mark.parametrize(
    "path",
    ["M0 0L10 10Z", "m 1.5,2 h-3 v4e1 C1 2 3 4 5 6", "M0 0\nL1 1"],
)
def test_an_icon_may_be_path_data(path):
    assert Icon(path=path).viewbox == "0 0 24 24"


@pytest.mark.parametrize(
    "path",
    ["", "   ", "<svg/>", "M0 0 L1 1 <script>", "url(#x)", "M0 0 " + "1 " * 5000],
)
def test_an_icon_that_is_not_only_path_data_is_refused(path):
    with pytest.raises(ValidationError):
        Icon(path=path)


@pytest.mark.parametrize("box", ["0 0 24", "a b c d", "0 0 24 24 1", ""])
def test_an_icon_needs_a_viewbox_of_four_numbers(box):
    with pytest.raises(ValidationError):
        Icon(path="M0 0", viewbox=box)


def test_a_viewbox_may_start_below_zero():
    assert Icon(path="M0 0", viewbox="0 -960 960 960").viewbox == "0 -960 960 960"


async def test_a_dependency_is_attached_before_what_needs_it_and_only_when_needed():
    order = []

    class Uses(SourceExtension):
        def attach(self, host):
            order.append(("uses", host.service("library", dict)))

    class First(Library):
        def attach(self, host):
            order.append(("library", None))

    extensions = Extensions(
        [
            of(Uses, "uses", requires=("library",)),
            of(First, "library"),
        ]
    )
    assert order == [], "nothing is attached until something is asked for"
    await extensions.load("uses")
    assert [name for name, _ in order] == ["library", "uses"]
    assert order[1][1] == {"ready": True}


async def test_an_extension_may_ask_only_for_what_it_declared():
    class Greedy(SourceExtension):
        def attach(self, host):
            host.service("library", dict)

    extensions = Extensions([of(Library, "library"), of(Greedy, "greedy")])
    with pytest.raises(ExtensionError, match="did not list library in `requires`"):
        await extensions.load("greedy")


async def test_the_wrong_kind_of_service_is_refused():
    class Wrong(SourceExtension):
        def attach(self, host):
            host.service("library", list)

    extensions = Extensions(
        [of(Library, "library"), of(Wrong, "wrong", requires=("library",))]
    )
    with pytest.raises(ExtensionError, match="offers no list"):
        await extensions.load("wrong")


async def test_one_that_needs_something_missing_says_why_and_the_rest_still_work():
    extensions = Extensions(
        [of(Plain, "needy", requires=("nothing-here",)), of(Plain, "fine")]
    )
    with pytest.raises(ExtensionError, match="nothing-here, which is not installed"):
        await extensions.load("needy")
    await extensions.load("fine")
    assert states(extensions) == {"needy": "failed", "fine": "ready"}


async def test_whatever_needs_a_failed_extension_fails_with_it():
    class Breaks(Library):
        def attach(self, host):
            raise RuntimeError("no luck")

    extensions = Extensions(
        [
            of(Breaks, "breaks"),
            of(Plain, "leans", requires=("breaks",)),
            of(Plain, "fine"),
        ]
    )
    with pytest.raises(
        ExtensionError, match="breaks, which failed: RuntimeError: no luck"
    ):
        await extensions.load("leans")
    assert "RuntimeError: no luck" in problem(extensions, "breaks")
    await extensions.load("fine")


async def test_a_cycle_loads_nothing_in_it_and_nothing_else_is_harmed():
    extensions = Extensions(
        [
            of(Plain, "a", requires=("b",)),
            of(Plain, "b", requires=("a",)),
            of(Plain, "fine"),
        ]
    )
    with pytest.raises(ExtensionError):
        await extensions.load("a")
    await extensions.load("fine")
    assert states(extensions)["fine"] == "ready"
    assert "failed" in {states(extensions)["a"], states(extensions)["b"]}


async def test_code_that_cannot_be_built_is_reported_when_first_needed():
    def explode():
        raise ImportError("no module named vimeo_sdk")

    extensions = Extensions([found("vimeo", explode), of(Plain, "fine")])
    assert extensions.claim("https://vimeo.example/") is not None
    with pytest.raises(ExtensionError, match="ImportError: no module named vimeo_sdk"):
        await extensions.load("vimeo")
    assert problem(extensions, "vimeo") == "ImportError: no module named vimeo_sdk"
    await extensions.load("fine")


def test_a_repeated_id_keeps_the_first():
    extensions = Extensions(
        [
            of(Plain, "same", name="First"),
            of(Plain, "same", name="Second"),
        ]
    )
    names = [r.name for r in extensions.report() if r.id == "same"]
    assert names == ["First", "same"] or names[0] == "First"
    assert any("already called" in (r.problem or "") for r in extensions.report())


def test_rank_orders_the_searchable_sources_then_id():
    class Finds(SourceExtension):
        async def search(self, query, *, limit):
            return []

    extensions = Extensions(
        [
            of(Finds, "alpha", rank=50),
            of(Finds, "beta", rank=50),
            of(Finds, "zeta", rank=1),
        ]
    )
    assert [m.id for m in extensions.searchable()] == ["zeta", "alpha", "beta"]


async def test_what_is_asked_goes_to_the_source_that_claims_the_link():
    class Knows(SourceExtension):
        async def peek(self, url):
            return MediaInfo(title=f"quick {url}")

        async def metadata(self, url):
            return MediaInfo(title=f"about {url}", duration=3.0)

        async def streams(self, url, *, max_height):
            return Streams(video=f"{url}/{max_height}.mp4")

    extensions = Extensions([of(Plain, "plain"), of(Knows, "knows")])
    url = "https://knows.example/a"
    assert (await extensions.peek(url)).title == f"quick {url}"
    assert (await extensions.metadata(url)).title == f"about {url}"
    assert (await extensions.streams(url, max_height=720)).video == f"{url}/720.mp4"
    assert await extensions.metadata("https://plain.example/a") is None
    assert await extensions.metadata("https://other.example/a") is None


async def test_a_link_nobody_plays_is_refused_with_a_reason():
    with pytest.raises(ExtensionError, match="no extension plays"):
        await Extensions([]).streams("magnet:?xt=x", max_height=720)


async def test_a_source_that_breaks_gives_no_facts_instead_of_failing_the_link():
    class Flaky(SourceExtension):
        async def peek(self, url):
            raise ExtensionError("the service is down")

        async def metadata(self, url):
            raise ExtensionError("the service is down")

    extensions = Extensions([of(Flaky, "flaky")])
    assert await extensions.peek("https://flaky.example/") is None
    assert await extensions.metadata("https://flaky.example/") is None


async def test_an_extension_that_will_not_load_gives_no_facts_either():
    extensions = Extensions([of(Plain, "liar", capabilities=Capability.METADATA)])
    assert await extensions.metadata("https://liar.example/") is None


async def test_several_things_are_asked_of_the_extension_that_lists():
    from strawberry_remote.ext.api import ListedVideo, Listing

    class Lists(SourceExtension):
        def multiple(self, url):
            return url.endswith("/all")

        async def listing(self, url, *, limit):
            return Listing(title="All", videos=(ListedVideo(url=f"{url}/1"),))

    extensions = Extensions([of(Lists, "lists")])
    assert await extensions.multiple("https://lists.example/all")
    assert not await extensions.multiple("https://lists.example/one")
    listing = await extensions.listing("https://lists.example/all", limit=5)
    assert listing is not None and listing.title == "All"
    assert await extensions.listing("https://other.example/all", limit=5) is None


async def test_closing_closes_what_was_loaded_even_when_one_fails_and_only_once():
    closed = []

    class Closes(SourceExtension):
        def __init__(self, name, fail=False):
            self.name, self.fail = name, fail

        async def close(self):
            closed.append(self.name)
            if self.fail:
                raise RuntimeError("stuck")

    extensions = Extensions(
        [
            of(Closes("one", fail=True), "one"),
            of(Closes("two"), "two"),
            of(Closes("never"), "never"),
        ]
    )
    await extensions.load("one")
    await extensions.load("two")
    await extensions.close()
    await extensions.close()
    assert sorted(closed) == ["one", "two"]


@pytest.fixture
def dropin(tmp_path, monkeypatch):
    """Where a package that installs into `strawberry_remote.ext` puts its files."""
    monkeypatch.setattr(
        strawberry_remote.ext,
        "__path__",
        [*strawberry_remote.ext.__path__, str(tmp_path)],
    )
    invalidate_caches()
    yield tmp_path
    for name, module in tuple(sys.modules.items()):
        origin = getattr(module, "__file__", None)
        if (
            name.startswith("strawberry_remote.ext.")
            and origin
            and Path(origin).is_relative_to(tmp_path)
        ):
            del sys.modules[name]


def write_package(root, name, *, manifest_text, code):
    package = root / name
    package.mkdir()
    (package / "__init__.py").write_text(code)
    (package / "manifest.toml").write_text(textwrap.dedent(manifest_text))


DAILYMOTION_CODE = """
from strawberry_remote.ext.api import SourceExtension

class DailymotionExtension(SourceExtension):
    async def search(self, query, *, limit):
        return []
"""

DAILYMOTION_MANIFEST = """
id = "dailymotion"
name = "Dailymotion"
capabilities = ["search"]
hint = "Search Dailymotion"
hosts = ["dailymotion.com"]

[icon]
path = "M0 0h10v10z"
"""


async def test_a_package_that_installs_into_the_namespace_is_wired_in_with_no_setup(
    dropin,
):
    write_package(
        dropin, "dailymotion", manifest_text=DAILYMOTION_MANIFEST, code=DAILYMOTION_CODE
    )
    extensions = load_extensions()
    assert extensions.claim("https://dailymotion.com/video/x").id == "dailymotion"
    assert [m.id for m in extensions.searchable()] == [
        "youtube",
        "twitch",
        "dailymotion",
    ] or "dailymotion" in [m.id for m in extensions.searchable()]
    assert "strawberry_remote.ext.dailymotion" not in sys.modules, (
        "dormant: not imported"
    )
    assert await extensions.search("dailymotion", "x", limit=1) == []
    assert "strawberry_remote.ext.dailymotion" in sys.modules
    assert states(extensions)["dailymotion"] == "ready"


async def test_a_single_module_with_a_toml_beside_it_is_an_extension_too(dropin):
    (dropin / "vimeo.py").write_text(
        "from strawberry_remote.ext.api import SourceExtension\n"
        "class VimeoExtension(SourceExtension):\n    pass\n"
    )
    (dropin / "vimeo.toml").write_text(
        'id = "vimeo"\nname = "Vimeo"\nhosts = ["vimeo.com"]\n'
    )
    extensions = load_extensions()
    assert extensions.claim("https://vimeo.com/1").id == "vimeo"
    await extensions.load("vimeo")


def test_a_package_without_a_manifest_is_reported_and_the_rest_load(dropin):
    write_package(dropin, "nomanifest", manifest_text="", code="")
    (dropin / "nomanifest" / "manifest.toml").unlink()
    extensions = load_extensions()
    broken = next(
        r for r in extensions.report() if r.id == "strawberry_remote.ext.nomanifest"
    )
    assert "no manifest" in (broken.problem or "") and broken.state == "failed"
    assert extensions.claim("https://youtu.be/x").id == "youtube"


def test_a_manifest_that_is_wrong_says_what_is_wrong(dropin):
    write_package(
        dropin,
        "wrong",
        manifest_text='id = "wrong"\nname = "Wrong"\ncapabilities = ["teleport"]\nhosts = ["w.test"]\n',
        code="",
    )
    extensions = load_extensions()
    broken = next(
        r for r in extensions.report() if r.id == "strawberry_remote.ext.wrong"
    )
    assert "teleport" in (broken.problem or "")


async def test_code_that_cannot_be_imported_is_reported_when_it_is_first_needed(dropin):
    write_package(
        dropin,
        "vimeo2",
        manifest_text='id = "vimeo2"\nname = "V"\nhosts = ["v2.test"]\n',
        code="import a_library_nobody_installed\n",
    )
    extensions = load_extensions()
    assert extensions.claim("https://v2.test/a").id == "vimeo2"
    with pytest.raises(ExtensionError, match="ModuleNotFoundError"):
        await extensions.load("vimeo2")
    assert extensions.claim("https://youtu.be/x").id == "youtube"


async def test_what_a_module_merely_imports_is_not_taken_for_its_extension(dropin):
    write_package(
        dropin,
        "reexport",
        manifest_text='id = "reexport"\nname = "R"\nhosts = ["r.test"]\n',
        code="from strawberry_remote.ext.web.extension import WebExtension\n",
    )
    extensions = load_extensions()
    with pytest.raises(ExtensionError, match="defines 0 extensions"):
        await extensions.load("reexport")


async def test_a_module_with_two_extensions_names_the_one_in_its_manifest(dropin):
    code = (
        "from strawberry_remote.ext.api import SourceExtension\n"
        "class One(SourceExtension):\n    pass\n"
        "class Two(SourceExtension):\n    pass\n"
    )
    write_package(
        dropin,
        "pair",
        manifest_text='id = "pair"\nname = "P"\nhosts = ["p.test"]\n',
        code=code,
    )
    write_package(
        dropin,
        "pair2",
        manifest_text='id = "pair2"\nname = "P"\nhosts = ["p2.test"]\n'
        'entry = "strawberry_remote.ext.pair2:Two"\n',
        code=code,
    )
    extensions = load_extensions()
    with pytest.raises(ExtensionError, match="defines 2 extensions"):
        await extensions.load("pair")
    await extensions.load("pair2")


def test_the_machinery_modules_are_never_taken_for_extensions():
    assert registry.RESERVED == {"api", "registry", "constants", "settings"}
    assert not any(r.id in registry.RESERVED for r in load_extensions().report())


async def test_a_package_can_also_declare_an_extension_as_an_entry_point(
    tmp_path, monkeypatch
):
    sys.path.insert(0, str(tmp_path))
    try:
        write_package(
            tmp_path,
            "elsewhere_ext",
            manifest_text='id = "elsewhere"\nname = "Elsewhere"\nhosts = ["e.test"]\n',
            code="from strawberry_remote.ext.api import SourceExtension\n"
            "class Elsewhere(SourceExtension):\n    pass\n",
        )
        invalidate_caches()

        class Point:
            def __init__(self, name, value):
                self.name, self.value = name, value

        monkeypatch.setattr(
            metadata,
            "entry_points",
            lambda group: (
                [
                    Point("elsewhere", "elsewhere_ext:Elsewhere"),
                    Point("absent", "no_such_package_anywhere"),
                ]
                if group == "strawberry_remote.ext"
                else []
            ),
        )
        extensions = load_extensions()
        assert extensions.claim("https://e.test/a").id == "elsewhere"
        await extensions.load("elsewhere")
        bad = next(r for r in extensions.report() if "absent" in r.id)
        assert bad.state == "failed"
    finally:
        sys.path.remove(str(tmp_path))
        for name in [m for m in sys.modules if m.startswith("elsewhere_ext")]:
            del sys.modules[name]


def test_the_api_module_lists_what_contributors_may_use():
    from strawberry_remote.ext import api

    assert set(api.__all__) >= {
        "Capability",
        "Extension",
        "Manifest",
        "SourceExtension",
        "DependencyExtension",
        "Icon",
        "MediaInfo",
        "Streams",
        "SearchHit",
        "ExtensionError",
    }
    assert issubclass(SourceExtension, Extension) and issubclass(
        DependencyExtension, Extension
    )
    assert Found


def test_wire_bits_remain_stable():
    assert {c.name: c.value for c in Capability} == dict(
        METADATA=1, STREAMS=2, LISTING=4, SEARCH=8, PEEK=16, YTDLP=32, NEXT=64
    )


async def test_lookup_logs_hide_credentials_queries_and_addresses(logs):
    class Facts(SourceExtension):
        async def metadata(self, url):
            raise ExtensionError(url)

    extensions = Extensions([of(Facts, "facts", schemes=("https", "magnet"))])
    for url in (
        "https://user:secret@site.example/path?token=secret#secret",
        "https://192.0.2.1/?key=secret",
        "https://[2001:db8::1]/",
        "magnet:?xt=secret",
    ):
        assert await extensions.metadata(url) is None
    assert "site.example/path" in logs.text
    assert (
        "secret" not in logs.text
        and "192.0.2.1" not in logs.text
        and "2001:db8" not in logs.text
    )


def test_reading_an_extensions_settings_imports_its_settings_and_not_its_code():
    program = textwrap.dedent(
        """
        import sys
        from strawberry_remote.ext.registry import load_extensions
        e = load_extensions()
        for name in ("twitch", "youtube", "stream-proxy"):
            e.settings_form(name)
        loaded = [m for m in sys.modules if m.startswith("strawberry_remote.ext.")
                  and m.rsplit(".", 1)[-1] in ("extension", "service", "server")]
        heavy = [m for m in ("yt_dlp", "m3u8") if m in sys.modules]
        print(sorted(loaded), heavy)
        """
    )
    out = subprocess.run(
        [sys.executable, "-c", program], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip().endswith("[] []"), out.stdout + out.stderr
