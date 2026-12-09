#!/usr/bin/env python3
"""Tests for redirect_site.py, on a small temporary site build."""

import re
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).parent))
from redirect_site import RedirectSiteBuilder

NEW = "https://openagentkernel.ai"
MOVED_AT = datetime(2026, 12, 17, 9, 30, tzinfo=UTC)
PNG = bytes(range(256)) * 4

RSS = """<?xml version="1.0" encoding="utf-8"?><?xml-stylesheet type="text/xsl" href="rss.xsl"?>
<rss version="2.0">
    <channel>
        <title>Open Agent Kernel Blog</title>
        <link>https://kernel.yaala.ai/blog</link>
        <item>
            <title><![CDATA[First post]]></title>
            <link>https://kernel.yaala.ai/blog/first</link>
            <guid>https://kernel.yaala.ai/blog/first</guid>
        </item>
        <item>
            <title><![CDATA[Second post]]></title>
            <link>https://kernel.yaala.ai/blog/second</link>
            <guid>https://kernel.yaala.ai/blog/second</guid>
        </item>
    </channel>
</rss>"""

ATOM = """<?xml version="1.0" encoding="utf-8"?><?xml-stylesheet type="text/xsl" href="atom.xsl"?>
<feed xmlns="http://www.w3.org/2005/Atom">
    <id>https://kernel.yaala.ai/blog</id>
    <title>Open Agent Kernel Blog</title>
    <entry>
        <title type="html"><![CDATA[First post]]></title>
        <id>https://kernel.yaala.ai/blog/first</id>
    </entry>
</feed>"""

BUILD_FILES: dict[str, str | bytes] = {
    "index.html": "<html>home</html>",
    "docs.html": "<html>docs</html>",
    "docs/quick-start.html": "<html>quick start</html>",
    "docs/0.10.0.html": "<html>a versioned docs index</html>",
    "p/index.html": "<html>a folder index</html>",
    "404.html": "<html>not found</html>",
    "img/logo.png": PNG,
    "assets/images/diagram.png": PNG[::-1],
    "sitemap.xml": "<urlset><url><loc>https://kernel.yaala.ai/docs</loc></url></urlset>",
    "blog/rss.xsl": "<xsl/>",
    "blog/rss.css": "body {}",
    "blog/rss.xml": RSS,
    "blog/atom.xml": ATOM,
    "assets/js/main.123.js": "console.log(1)",
    "assets/css/styles.456.css": "body {}",
    "search-index.json": "[]",
    "docs/0.2.0/search-index.json": "[]",
    "CNAME": "kernel.yaala.ai",
    "robots.txt": "User-agent: *",
    "llms.txt": "# Open Agent Kernel\n> the old index",
    "llms-full.txt": "# Open Agent Kernel\n> the old full text",
}


def _build_site(root: Path) -> tuple[Path, Path]:
    build, out = root / "build", root / "out"
    for rel, content in BUILD_FILES.items():
        path = build / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
    return build, out


def _run(root: Path):
    build, out = _build_site(root)
    summary = RedirectSiteBuilder(build, out, moved_at=MOVED_AT).build()
    return build, out, summary


def _refresh_and_canonical(page: str) -> tuple[str, str]:
    refresh = re.search(r'http-equiv="refresh" content="0; url=([^"]+)"', page)
    canonical = re.search(r'rel="canonical" href="([^"]+)"', page)
    assert refresh and canonical, f"refresh or canonical missing:\n{page}"
    return refresh.group(1), canonical.group(1)


def test_page_becomes_stub():
    """A page becomes a stub whose refresh and canonical point to the same path on the new origin."""
    with tempfile.TemporaryDirectory() as tmp:
        _, out, _ = _run(Path(tmp))
        page = (out / "docs/quick-start.html").read_text()
        assert _refresh_and_canonical(page) == (f"{NEW}/docs/quick-start", f"{NEW}/docs/quick-start")
        assert "quick start" not in page, "the old page content must not be kept"
        print("✅ test_page_becomes_stub passed")


def test_script_keeps_path_query_and_fragment():
    """The script comes first and carries the path, query and fragment to the new origin."""
    with tempfile.TemporaryDirectory() as tmp:
        _, out, _ = _run(Path(tmp))
        page = (out / "docs/quick-start.html").read_text()
        script = f'location.replace("{NEW}" + location.pathname + location.search + location.hash)'
        assert script in page, page
        assert page.index("<script>") < page.index('rel="canonical"') < page.index('http-equiv="refresh"')
        print("✅ test_script_keeps_path_query_and_fragment passed")


def test_index_routes():
    """index.html maps to /, p/index.html to /p/, and a dotted name keeps its dots."""
    with tempfile.TemporaryDirectory() as tmp:
        _, out, _ = _run(Path(tmp))
        assert _refresh_and_canonical((out / "index.html").read_text())[0] == f"{NEW}/"
        assert _refresh_and_canonical((out / "p/index.html").read_text())[0] == f"{NEW}/p/"
        assert _refresh_and_canonical((out / "docs.html").read_text())[0] == f"{NEW}/docs"
        assert _refresh_and_canonical((out / "docs/0.10.0.html").read_text())[0] == f"{NEW}/docs/0.10.0"
        print("✅ test_index_routes passed")


def test_route_quoting():
    """A path with characters a URL cannot hold raw is percent-encoded, and the HTML is escaped."""
    assert RedirectSiteBuilder.route_for(PurePosixPath("a b/c.html")) == "/a b/c"
    builder = RedirectSiteBuilder(Path("build"), Path("out"))
    assert builder.new_url("/a b/c") == f"{NEW}/a%20b/c"
    assert builder.new_url("/docs/x:y@z") == f"{NEW}/docs/x:y@z"
    assert f'href="{NEW}/q%22r%3C"' in builder.stub_page('/q"r<')
    assert f'href="{NEW}/a&amp;b"' in builder.stub_page("/a&b")
    print("✅ test_route_quoting passed")


def test_not_found_page():
    """404.html redirects by script and refreshes to the new root."""
    with tempfile.TemporaryDirectory() as tmp:
        _, out, _ = _run(Path(tmp))
        page = (out / "404.html").read_text()
        assert f'location.replace("{NEW}" + location.pathname' in page
        assert f'http-equiv="refresh" content="0; url={NEW}/"' in page
        assert 'rel="canonical"' not in page
        print("✅ test_not_found_page passed")


def test_static_files_copied_byte_for_byte():
    """Images, the sitemap and feed styles are copied unchanged."""
    with tempfile.TemporaryDirectory() as tmp:
        build, out, _ = _run(Path(tmp))
        for rel in ("img/logo.png", "assets/images/diagram.png", "sitemap.xml", "blog/rss.xsl", "blog/rss.css"):
            assert (out / rel).read_bytes() == (build / rel).read_bytes(), rel
        print("✅ test_static_files_copied_byte_for_byte passed")


def test_scripts_styles_and_search_indexes_left_out():
    """assets/js, assets/css and every search-index.json are not copied."""
    with tempfile.TemporaryDirectory() as tmp:
        _, out, summary = _run(Path(tmp))
        for rel in ("assets/js", "assets/css", "search-index.json", "docs/0.2.0/search-index.json"):
            assert not (out / rel).exists(), rel
        assert summary.skipped == 6, summary  # js, css, 2 indexes, and CNAME and robots.txt, written fresh
        print("✅ test_scripts_styles_and_search_indexes_left_out passed")


def test_feeds_gain_one_entry_at_the_top():
    """rss.xml and atom.xml keep their entries and gain one at the top that links the new feed."""
    with tempfile.TemporaryDirectory() as tmp:
        _, out, _ = _run(Path(tmp))
        rss = (out / "blog/rss.xml").read_text()
        assert rss.count("<item>") == 3
        assert rss.index("#moved</guid>") < rss.index("First post") < rss.index("Second post")
        assert f"{NEW}/blog/rss.xml" in rss
        assert "<pubDate>Thu, 17 Dec 2026 09:30:00 GMT</pubDate>" in rss
        assert rss.startswith('<?xml version="1.0" encoding="utf-8"?><?xml-stylesheet type="text/xsl" href="rss.xsl"?>')
        atom = (out / "blog/atom.xml").read_text()
        assert atom.count("<entry>") == 2
        assert atom.index("#moved</id>") < atom.index("First post")
        assert f"{NEW}/blog/atom.xml" in atom
        assert "<updated>2026-12-17T09:30:00.000Z</updated>" in atom
        print("✅ test_feeds_gain_one_entry_at_the_top passed")


def test_feed_without_entries():
    """A feed with no entries gets the announcement before its closing tag."""
    builder = RedirectSiteBuilder(Path("build"), Path("out"), moved_at=MOVED_AT)
    rss = builder.announce_in_feed("<rss>\n    <channel>\n        <title>t</title>\n    </channel>\n</rss>", "rss")
    assert rss.index("<item>") < rss.index("</channel>")
    try:
        builder.announce_in_feed("<rss></rss>", "rss")
    except ValueError:
        pass
    else:
        raise AssertionError("a feed without <item> or </channel> must be refused")
    print("✅ test_feed_without_entries passed")


def test_fresh_files_and_llms_notice():
    """CNAME, .nojekyll and robots.txt are written for the old host; llms.txt is the notice."""
    with tempfile.TemporaryDirectory() as tmp:
        _, out, _ = _run(Path(tmp))
        assert (out / "CNAME").read_text() == "kernel.yaala.ai\n"
        assert (out / ".nojekyll").read_text() == ""
        robots = (out / "robots.txt").read_text()
        assert "Allow: /" in robots and "Sitemap: https://kernel.yaala.ai/sitemap.xml" in robots
        for name in ("llms.txt", "llms-full.txt"):
            notice = (out / name).read_text()
            assert f"{NEW}/llms.txt" in notice and f"{NEW}/llms-full.txt" in notice, notice
            assert "the old" not in notice
        print("✅ test_fresh_files_and_llms_notice passed")


def test_summary_counts():
    """The summary counts stubs, unchanged copies, rewritten or fresh files, and files left out."""
    with tempfile.TemporaryDirectory() as tmp:
        _, _, summary = _run(Path(tmp))
        assert (summary.pages, summary.copied, summary.rewritten, summary.skipped) == (6, 5, 7, 6), summary
        print("✅ test_summary_counts passed")


def test_output_dir_must_be_empty():
    """An output directory with files is refused; one holding only .git is accepted."""
    with tempfile.TemporaryDirectory() as tmp:
        build, out = _build_site(Path(tmp))
        (out / ".git").mkdir(parents=True)
        RedirectSiteBuilder(build, out).build()
        try:
            RedirectSiteBuilder(build, out).build()
        except ValueError as error:
            assert "must be empty" in str(error)
        else:
            raise AssertionError("a second build into the same directory must be refused")
        try:
            RedirectSiteBuilder(build, build / "out").build()
        except ValueError as error:
            assert "contain each other" in str(error)
        else:
            raise AssertionError("an output directory inside the build must be refused")
        print("✅ test_output_dir_must_be_empty passed")


if __name__ == "__main__":
    print("Running redirect_site tests...\n")
    test_page_becomes_stub()
    test_script_keeps_path_query_and_fragment()
    test_index_routes()
    test_route_quoting()
    test_not_found_page()
    test_static_files_copied_byte_for_byte()
    test_scripts_styles_and_search_indexes_left_out()
    test_feeds_gain_one_entry_at_the_top()
    test_feed_without_entries()
    test_fresh_files_and_llms_notice()
    test_summary_counts()
    test_output_dir_must_be_empty()
    print("\n✅ All tests passed!")
