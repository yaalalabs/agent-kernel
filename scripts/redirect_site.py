#!/usr/bin/env python3
"""Build the redirect site that keeps kernel.yaala.ai links working after the move (#1031).

The input is the Docusaurus build of the site (the `github-pages` artifact of deploy-docs.yml). The
output is a static site for GitHub Pages at the old host:

- every page becomes a stub at the same path that sends the visitor to the same path on the new
  origin: a script keeps the query and fragment, and a meta refresh and canonical link cover clients
  without script and search engines;
- 404.html sends any path the build does not have to the same path on the new origin;
- images, the sitemap and the other static files are copied unchanged, so hotlinked images keep
  loading; scripts, styles and search indexes are left out, since no stub uses them;
- the RSS and Atom feeds keep their entries and gain one at the top that announces the move;
- llms.txt and llms-full.txt become a short notice with their new URLs;
- CNAME, .nojekyll and robots.txt are written for the old host.

Usage:
    python scripts/redirect_site.py --build <docs build dir> --out <empty dir or redirect repo clone>
"""

from __future__ import annotations

import argparse
import html
import json
import re
import shutil
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import format_datetime
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlparse

NEW_ORIGIN = "https://openagentkernel.ai"
OLD_HOST = "kernel.yaala.ai"

# Characters a URL path may hold unescaped (RFC 3986 pchar plus "/").
_PATH_SAFE = "/-._~!$&'()*+,;=:@"
_LLMS_FILES = ("llms.txt", "llms-full.txt")
_FEEDS = {"blog/rss.xml": "rss", "blog/atom.xml": "atom"}


@dataclass
class RedirectSiteSummary:
    """What a build wrote: stub pages, files copied unchanged, files rewritten, files left out."""

    pages: int = 0
    copied: int = 0
    rewritten: int = 0
    skipped: int = 0


class RedirectSiteBuilder:
    """Turns a Docusaurus build into a redirect site for the old host."""

    def __init__(
        self,
        build_dir: Path,
        out_dir: Path,
        new_origin: str = NEW_ORIGIN,
        old_host: str = OLD_HOST,
        moved_at: datetime | None = None,
    ) -> None:
        self.build_dir = build_dir
        self.out_dir = out_dir
        self.new_origin = new_origin.rstrip("/")
        self.old_host = old_host
        self.moved_at = moved_at or datetime.now(UTC)
        self.new_host = urlparse(self.new_origin).netloc

    def build(self) -> RedirectSiteSummary:
        """Write the redirect site into out_dir and return what was written."""
        self._check_dirs()
        summary = RedirectSiteSummary()
        for source in sorted(p for p in self.build_dir.rglob("*") if p.is_file()):
            rel = PurePosixPath(source.relative_to(self.build_dir).as_posix())
            target = self.out_dir / rel
            if self._is_skipped(rel):
                summary.skipped += 1
            elif rel == PurePosixPath("404.html"):
                self._write(target, self.not_found_page())
                summary.pages += 1
            elif rel.suffix == ".html":
                self._write(target, self.stub_page(self.route_for(rel)))
                summary.pages += 1
            elif rel.as_posix() in _FEEDS:
                feed = source.read_text(encoding="utf-8")
                self._write(target, self.announce_in_feed(feed, _FEEDS[rel.as_posix()]))
                summary.rewritten += 1
            elif rel.as_posix() in _LLMS_FILES:
                self._write(target, self.llms_notice())
                summary.rewritten += 1
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
                summary.copied += 1
        self._write(self.out_dir / "CNAME", f"{self.old_host}\n")
        self._write(self.out_dir / ".nojekyll", "")
        self._write(self.out_dir / "robots.txt", self.robots_txt())
        summary.rewritten += 3
        return summary

    @staticmethod
    def route_for(rel: PurePosixPath) -> str:
        """The URL path GitHub Pages serves a page at (the site is built with trailingSlash: false)."""
        if rel.name == "index.html":
            parent = rel.parent.as_posix()
            return "/" if parent == "." else f"/{parent}/"
        return "/" + rel.with_suffix("").as_posix()

    def new_url(self, route: str) -> str:
        return self.new_origin + quote(route, safe=_PATH_SAFE)

    def stub_page(self, route: str) -> str:
        """A page that sends the visitor to the same path, query and fragment on the new origin."""
        url = html.escape(self.new_url(route))
        return (
            "<!DOCTYPE html>\n"
            '<html lang="en">\n'
            "<head>\n"
            '<meta charset="utf-8">\n'
            f"<title>Moved to {html.escape(self.new_host)}</title>\n"
            f"{self._redirect_script()}\n"
            f'<link rel="canonical" href="{url}">\n'
            f'<meta http-equiv="refresh" content="0; url={url}">\n'
            "</head>\n"
            "<body>\n"
            f'<p>This page has moved to <a href="{url}">{url}</a>.</p>\n'
            "</body>\n"
            "</html>\n"
        )

    def not_found_page(self) -> str:
        """404.html: the same path on the new origin with script on, its home page without."""
        url = html.escape(self.new_url("/"))
        return (
            "<!DOCTYPE html>\n"
            '<html lang="en">\n'
            "<head>\n"
            '<meta charset="utf-8">\n'
            f"<title>Moved to {html.escape(self.new_host)}</title>\n"
            f"{self._redirect_script()}\n"
            f'<meta http-equiv="refresh" content="0; url={url}">\n'
            "</head>\n"
            "<body>\n"
            f'<p>This site has moved to <a href="{url}">{url}</a>.</p>\n'
            "</body>\n"
            "</html>\n"
        )

    def announce_in_feed(self, feed: str, kind: str) -> str:
        """The feed with one entry added before its first, announcing the move and the new feed."""
        new_feed = f"{self.new_origin}/blog/{kind}.xml"
        title = f"The Open Agent Kernel blog has moved to {self.new_host}"
        text = (
            f"The Open Agent Kernel site, docs and blog now live at {self.new_origin}. This feed is no "
            f"longer updated: subscribe to {new_feed} for new posts."
        )
        if kind == "rss":
            entry = (
                "<item>\n"
                f"            <title><![CDATA[{title}]]></title>\n"
                f"            <link>{self.new_origin}/blog</link>\n"
                f'            <guid isPermaLink="false">{new_feed}#moved</guid>\n'
                f"            <pubDate>{format_datetime(self.moved_at, usegmt=True)}</pubDate>\n"
                f"            <description><![CDATA[{text}]]></description>\n"
                "        </item>"
            )
            first, closing = "<item>", "</channel>"
        else:
            updated = self.moved_at.strftime("%Y-%m-%dT%H:%M:%S.000Z")
            entry = (
                "<entry>\n"
                f'        <title type="html"><![CDATA[{title}]]></title>\n'
                f"        <id>{new_feed}#moved</id>\n"
                f'        <link href="{self.new_origin}/blog"/>\n'
                f"        <updated>{updated}</updated>\n"
                f'        <summary type="html"><![CDATA[{text}]]></summary>\n'
                "    </entry>"
            )
            first, closing = "<entry>", "</feed>"
        match = re.search(rf"(\n[ \t]*){re.escape(first)}", feed) or re.search(rf"(\n[ \t]*){re.escape(closing)}", feed)
        if match is None:
            raise ValueError(f"no {first} or {closing} in the {kind} feed")
        return feed[: match.start()] + match.group(1) + entry + feed[match.start() :]

    def llms_notice(self) -> str:
        """The text that replaces llms.txt and llms-full.txt: where both files are now."""
        present = [name for name in _LLMS_FILES if (self.build_dir / name).is_file()]
        lines = [
            "# Open Agent Kernel has moved",
            "",
            f"The Open Agent Kernel documentation now lives at {self.new_origin}.",
            "",
            *(f"- {self.new_origin}/{name}" for name in present),
        ]
        return "\n".join(lines) + "\n"

    def robots_txt(self) -> str:
        return (
            f"# The site has moved to {self.new_origin}; every page here redirects there.\n"
            "User-agent: *\n"
            "Allow: /\n"
            "\n"
            f"Sitemap: https://{self.old_host}/sitemap.xml\n"
        )

    def _redirect_script(self) -> str:
        origin = json.dumps(self.new_origin)
        return f"<script>location.replace({origin} + location.pathname + location.search + location.hash);</script>"

    @staticmethod
    def _is_skipped(rel: PurePosixPath) -> bool:
        """Files no stub needs (scripts, styles, search indexes), and the ones written fresh."""
        if rel.parts[:2] in (("assets", "js"), ("assets", "css")):
            return True
        if rel.name.startswith("search-index") and rel.suffix == ".json":
            return True
        return rel.as_posix() in ("CNAME", ".nojekyll", "robots.txt")

    def _check_dirs(self) -> None:
        build = self.build_dir.resolve()
        out = self.out_dir.resolve()
        if not (build / "index.html").is_file():
            raise ValueError(f"{self.build_dir} is not a site build: it has no index.html")
        if out == build or build in out.parents or out in build.parents:
            raise ValueError("the build and output directories must not contain each other")
        if out.exists() and any(p.name != ".git" for p in out.iterdir()):
            raise ValueError(f"{self.out_dir} must be empty (a .git folder is allowed)")

    @staticmethod
    def _write(target: Path, text: str) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--build", type=Path, required=True, help="the Docusaurus build (github-pages artifact)")
    parser.add_argument("--out", type=Path, required=True, help="an empty directory, or a clone of the redirect repository")
    parser.add_argument("--new-origin", default=NEW_ORIGIN, help=f"default {NEW_ORIGIN}")
    parser.add_argument("--old-host", default=OLD_HOST, help=f"default {OLD_HOST}")
    args = parser.parse_args(argv)
    try:
        summary = RedirectSiteBuilder(args.build, args.out, args.new_origin, args.old_host).build()
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(
        f"{summary.pages} pages, {summary.copied} files copied, {summary.rewritten} rewritten or written, "
        f"{summary.skipped} left out -> {args.out}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
