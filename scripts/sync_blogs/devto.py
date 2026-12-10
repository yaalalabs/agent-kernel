#!/usr/bin/env python3
"""
Sync docs/blog/*.md posts to DEV Community (dev.to).

Every post is published by the single account that owns the API key (optionally under
a DEV organization); the real authors from `authors.json` are credited in a byline at
the top of the body. The Docusaurus site stays the source of truth:

  - A blog file that has never been synced gets a new DEV article, published
    immediately, pointing its canonical URL back at the site (`--site-url`).
  - A blog file that was already synced and then edited gets its DEV article
    updated in place.
  - What has already been synced is tracked in a small JSON state file next to
    the posts, so re-runs are idempotent.
  - A post missing from that state file is matched against the organization's
    articles on DEV by canonical URL first, so a lost state file updates the
    existing article instead of publishing a duplicate.

DEV's API cannot backdate an article, so the date the post went live on the website is
stated in the "Originally published" footer instead.

Usage:
    # Write the Markdown that would be sent to DEV next to each post (no API key needed)
    python scripts/sync_blogs/devto.py --preview

    # See what would be created/updated, without calling the DEV API
    python scripts/sync_blogs/devto.py --dry-run

    # Find the organization id for DEVTO_ORGANIZATION_ID
    python scripts/sync_blogs/devto.py --find-organization agentkernel

    # Publish new posts and update changed ones
    python scripts/sync_blogs/devto.py

    # Sync just one post
    python scripts/sync_blogs/devto.py --post 2026-09-14-scheduled-tasks.md

Environment:
    DEVTO_API_KEY             Required (except for --preview/--dry-run/--find-organization).
                              A DEV API key (Settings -> Extensions -> DEV Community API Keys).
    DEVTO_ORGANIZATION_ID     Optional. Publish new articles under this DEV organization
                              (the key's owner must be a member of it).

A post is skipped entirely if its frontmatter sets `devto: false`, or `draft: true` /
`unlisted: true` (it isn't public on the website, so it isn't published here either).
"""

import argparse
import json
import os
import re
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from utils.common import (
    DEFAULT_BLOG_DIR,
    DEFAULT_SITE_URL,
    IMPORT_RE,
    TABS_RE,
    TAB_ITEM_RE,
    HTML_BLOCK_RE,
    LINKED_IMG_RE,
    IMG_RE,
    CAPTION_RE,
    LEADING_H1_RE,
    list_posts,
    load_state,
    save_state,
    parse_post,
    is_hidden_on_site,
    load_authors,
    resolve_authors,
    join_names,
    convert_admonitions,
    absolutize_url,
    resolve_post_date,
    build_canonical_url,
    content_hash,
    convert_code_fences,
    raster_shields_badges,
    rate_limit_wait,
    RATE_LIMIT_RETRIES,
)
from utils.images import check_blog_dir

DEVTO_API_URL = "https://dev.to/api"
# DEV ignores width/height on body images (it re-measures the source), so fixed-size images
# are served through DEV's own resizer at the size we want, scaled down a little since DEV's
# body column renders them larger than the website does.
DEVTO_FIXED_IMAGE_SCALE = 0.7
# Minimum non-breaking spaces padding each cell of a logo-row table (see image_row_table).
IMAGE_ROW_MIN_SPACER = 20
DEVTO_IMAGE_RESIZER = "https://media2.dev.to/dynamic/image/width={width},height={height},fit=scale-down,gravity=auto,format=auto/{url}"
STATE_FILENAME = ".devto-sync-state.json"
PREVIEW_SUFFIX = ".devto-preview.md"
# DEV allows at most 4 tags per article, each lowercase alphanumeric only.
MAX_TAGS = 4
MAX_TAG_LENGTH = 30
# Page size when listing the organization's articles (DEV's maximum).
ARTICLES_PAGE_SIZE = 1000

STYLE_PX_RE = r"\b{}:\s*'(\d+)px'"
SIZED_IMG_RE = re.compile(r'<img src="(https?://[^"]+)" alt="([^"]*)"(?: width="(\d+)")?(?: height="(\d+)")? />')
# Code (fenced blocks, inline spans) is matched first and kept, so a <video> shown as an example
# stays as written; otherwise one <video> element: self-closing, or up to its own </video>
# without running into another <video>.
VIDEO_RE = re.compile(
    r"(?P<code>^[ \t]*(?P<fence>(?P<fc>[`~])(?P=fc){2,}).*?^[ \t]*(?P=fence)(?P=fc)*[ \t]*$|`[^`\n]+`)"
    r"|<video(?=[\s/>])(?:[^>]*/>|[^>]*>(?:(?!<video[\s/>]).)*?</video>)",
    re.DOTALL | re.MULTILINE,
)
# The video's own src, or its first <source>'s (`\s` so data-src doesn't count); a JSX string
# literal like src={"/x.mp4"} counts too.
VIDEO_SRC_RE = re.compile(r"""\ssrc\s*=\s*\{?(?P<q>["'`])(?P<url>[^\n]+?)(?P=q)\}?""")


class DevtoAPIError(RuntimeError):
    pass


def devto_request(api_key: str | None, method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    for attempt in range(RATE_LIMIT_RETRIES + 1):
        request = urllib.request.Request(f"{DEVTO_API_URL}{path}", data=data, method=method)
        if api_key:
            request.add_header("api-key", api_key)
        request.add_header("Content-Type", "application/json")
        request.add_header("Accept", "application/vnd.forem.api-v1+json")
        # DEV's CDN rejects requests without a User-Agent.
        request.add_header("User-Agent", "agent-kernel-blog-sync")
        try:
            with urllib.request.urlopen(request) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            if exc.code == 429 and attempt < RATE_LIMIT_RETRIES:
                wait = rate_limit_wait(exc.headers.get("Retry-After"))
                print(f"  rate-limited by DEV, retrying in {wait}s...")
                time.sleep(wait)
                continue
            raise DevtoAPIError(f"DEV API request failed ({exc.code}): {detail}") from exc
    raise AssertionError("unreachable")


class ExistingArticles:
    """The organization's articles already on DEV, by canonical URL; fetched once, only when needed.

    A post with no sync-state record (a new post, or a lost or stale state file) is looked up
    here first, so an article that is already on DEV gets updated instead of published twice.
    """

    def __init__(self, api_key: str | None, organization_id: str | None):
        self.api_key = api_key
        self.organization_id = organization_id
        self.by_canonical_url = None

    def find(self, canonical_url: str) -> dict | None:
        if not self.organization_id:
            return None
        if self.by_canonical_url is None:
            self.by_canonical_url = self.fetch()
        return self.by_canonical_url.get(canonical_url.rstrip("/"))

    def fetch(self) -> dict:
        # The articles list is keyed by the organization's username, not its id. Both calls are
        # public reads; a 429 is retried by devto_request.
        username = devto_request(self.api_key, "GET", f"/organizations/{self.organization_id}")["username"]
        articles, page = {}, 1
        while True:
            batch = devto_request(
                self.api_key, "GET", f"/organizations/{username}/articles?per_page={ARTICLES_PAGE_SIZE}&page={page}"
            )
            for article in batch:
                url = (article.get("canonical_url") or "").rstrip("/")
                # If a post is somehow on DEV more than once already, keep using the oldest article.
                if url and (url not in articles or article["id"] < articles[url]["id"]):
                    articles[url] = article
            if len(batch) < ARTICLES_PAGE_SIZE:
                return articles
            page += 1


def build_byline(authors: list) -> str:
    """DEV has no subtitle field, so the body byline is the only place the real authors are credited."""
    if not authors:
        return ""
    names = [f"[{a['name']}]({a['url']})" if a["url"] else a["name"] for a in authors]
    return f"*By {join_names(names)}*"


def convert_tabs(body: str) -> str:
    """Flatten Docusaurus <Tabs>/<TabItem> framework-switcher blocks into headed sections.

    DEV has no tabs concept; without this, the <Tabs>/<TabItem> tags are unknown
    HTML and get stripped, taking each tab's label with them.
    """
    body = IMPORT_RE.sub("", body)

    def replace_tabs(match: re.Match) -> str:
        sections = [
            f"#### {label}\n\n{content.strip()}"
            for label, content in TAB_ITEM_RE.findall(match.group(1))
        ]
        return "\n\n".join(sections)

    return TABS_RE.sub(replace_tabs, body)


def png_size(path: Path) -> tuple | None:
    """Read a PNG's intrinsic (width, height) from its IHDR header, without an image library."""
    try:
        with path.open("rb") as f:
            header = f.read(24)
    except OSError:
        return None
    if len(header) < 24 or header[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return struct.unpack(">II", header[16:24])


def img_fixed_size(tag: str, src: str, static_dir: Path | None) -> tuple | None:
    """Return (width, height) for an <img> whose JSX style pins a px width/height, else None.

    Logos are sized via `style={{height: '60px'}}`; dropping that would make DEV show them
    at full column width, so a pinned dimension is kept and the other one is derived from
    the image's intrinsic aspect ratio when the file is available locally.
    """
    width = re.search(STYLE_PX_RE.format("width"), tag)
    height = re.search(STYLE_PX_RE.format("height"), tag)
    if not width and not height:
        return None
    width = int(width.group(1)) if width else None
    height = int(height.group(1)) if height else None
    intrinsic = png_size(static_dir / src.lstrip("/")) if static_dir and src.startswith("/") else None
    if intrinsic and all(intrinsic):
        if width is None:
            width = round(height * intrinsic[0] / intrinsic[1])
        elif height is None:
            height = round(width * intrinsic[1] / intrinsic[0])
    return width, height


def img_to_markdown(tag: str, static_dir: Path | None = None) -> str:
    src = re.search(r'src="([^"]+)"', tag)
    alt = re.search(r'alt="([^"]*)"', tag)
    if not src:
        return ""
    alt_text = alt.group(1) if alt else ""
    size = img_fixed_size(tag, src.group(1), static_dir)
    if size:
        # Kept as a sized <img> here; resize_fixed_images() turns it into a pre-resized image.
        attrs = "".join(f' {name}="{value}"' for name, value in zip(("width", "height"), size) if value)
        return f'<img src="{src.group(1)}" alt="{alt_text}"{attrs} />'
    return f"![{alt_text}]({src.group(1)})"


def image_row_table(cells: list) -> str:
    """Render [(img, caption | None), ...] as a one-row table: images as the header, captions below.

    DEV sizes table columns to their content, so each image cell gets a line of non-breaking
    spaces above and below it (DEV shows images as blocks): that gives every column the same
    width, wider than the longest caption, so the logos are evenly spaced with some breathing room.
    """
    longest_caption = max((len(caption) for _, caption in cells if caption), default=0)
    spacer = "&nbsp;" * max(IMAGE_ROW_MIN_SPACER, 2 * longest_caption + 4)
    rows = [
        "| " + " | ".join(f"{spacer} {img} {spacer}" for img, _ in cells) + " |",
        "|" + ":---:|" * len(cells),
    ]
    if any(caption for _, caption in cells):
        rows.append("| " + " | ".join(caption or "" for _, caption in cells) + " |")
    return "\n".join(rows)


def group_image_rows(lines: list) -> list:
    """Collapse runs of 2+ fixed-size images (each optionally followed by a caption) into tables."""
    paragraphs, cells = [], []

    def flush() -> None:
        if len(cells) > 1:
            paragraphs.append(image_row_table(cells))
        else:
            paragraphs.extend(part for cell in cells for part in cell if part)
        cells.clear()

    for line in lines:
        if line.startswith("<img "):
            cells.append((line, None))
        elif cells and cells[-1][1] is None and line.startswith("*") and line.endswith("*"):
            cells[-1] = (cells[-1][0], line)
        else:
            flush()
            paragraphs.append(line)
    flush()
    return paragraphs


def convert_html_blocks(body: str, static_dir: Path | None = None) -> str:
    """Rewrite the JSX `<div>` image/badge/caption blocks our posts use into plain Markdown.

    DEV sanitizes most raw HTML (and the JSX `style={{...}}` props are not valid HTML,
    and `{{` would be read as a Liquid tag anyway), so images, linked badges and captions
    are converted to their Markdown equivalents and the layout-only <div> wrappers are removed.
    Images with a fixed px size become a plain sized <img>. DEV wraps every body image in a
    block-level link, so a row of two or more of them (logos, each optionally followed by a
    caption) is laid out as a Markdown table to keep them side by side.
    """

    def replace_block(match: re.Match) -> str:
        inner = LINKED_IMG_RE.sub(
            lambda m: f"[{img_to_markdown(m.group(2), static_dir)}]({m.group(1)})", match.group(1)
        )
        inner = IMG_RE.sub(lambda m: img_to_markdown(m.group(0), static_dir), inner)
        inner = CAPTION_RE.sub(lambda m: f"*{m.group(1).strip()}*", inner)
        lines = [line.strip() for line in inner.split("\n")]
        lines = [line for line in lines if line and not re.fullmatch(r"</?div[^>]*>", line)]
        return "\n\n".join(group_image_rows(lines))

    return HTML_BLOCK_RE.sub(replace_block, body)


def video_to_link(match: re.Match) -> str:
    if match.group("code"):
        return match.group(0)
    src = VIDEO_SRC_RE.search(match.group(0))
    if src:
        return f"**[▶ Watch the video]({src.group('url')})**"
    # e.g. src={importedVideo}: the URL is only known at build time, so DEV can't be given it.
    print(f"warning: no literal src in {match.group(0)[:80]!r}; left as-is on DEV", file=sys.stderr)
    return match.group(0)


def strip_jsx(body: str) -> str:
    """Drop the handful of JSX-only bits our MDX posts use that DEV can't render."""
    body = re.sub(r"<!--\s*truncate\s*-->\n?", "", body)
    body = re.sub(r"\sstyle=\{\{[^}]*\}\}", "", body)
    # DEV plays a <video> only as a muted GIF with no controls, so link to the file instead.
    body = VIDEO_RE.sub(video_to_link, body)
    return body


def clean_mdx(body: str, static_dir: Path | None = None) -> str:
    body = convert_code_fences(body)
    return strip_jsx(convert_html_blocks(convert_admonitions(convert_tabs(body)), static_dir))


def absolutize_urls(body: str, site_url: str) -> str:
    """Rewrite root-relative links/images so DEV can resolve and mirror them."""

    def repl(match: re.Match) -> str:
        return f"{match.group(1)}{site_url}{match.group(2)}"

    body = re.sub(r"(\]\()(/[^)\s]*)", repl, body)
    body = re.sub(r'((?:src|href)=["\'])(/[^"\']*)', repl, body)
    return body


def resize_fixed_images(body: str) -> str:
    """Swap each sized <img> (absolute src) for a Markdown image pre-resized by DEV's resizer."""

    def repl(match: re.Match) -> str:
        src, alt, width, height = match.groups()
        width, height = (round(int(value) * DEVTO_FIXED_IMAGE_SCALE) if value else "" for value in (width, height))
        url = DEVTO_IMAGE_RESIZER.format(width=width, height=height, url=urllib.parse.quote(src, safe=""))
        return f"![{alt}]({url})"

    return SIZED_IMG_RE.sub(repl, body)


def build_tags(frontmatter: dict) -> list:
    """DEV tags are lowercase alphanumeric (no hyphens), so `ai-agents` becomes `aiagents`."""
    tags = []
    for tag in frontmatter.get("tags") or []:
        name = re.sub(r"[^a-z0-9]+", "", str(tag).lower())[:MAX_TAG_LENGTH]
        if name and name not in tags:
            tags.append(name)
        if len(tags) == MAX_TAGS:
            break
    return tags


def render_markdown(path: Path, frontmatter: dict, body: str, site_url: str, authors: list) -> tuple:
    # Posts live in docs/blog/, their root-relative images in docs/static/.
    body = resize_fixed_images(absolutize_urls(clean_mdx(body, path.parent.parent / "static"), site_url))
    body = raster_shields_badges(body)
    # DEV renders the article title itself, so drop the duplicate leading H1.
    body = LEADING_H1_RE.sub("", body, count=1).strip()

    byline = build_byline(authors)
    if byline:
        body = f"{byline}\n\n{body}"

    canonical_url = build_canonical_url(site_url, frontmatter["slug"])
    published_on = resolve_post_date(path, frontmatter)
    when = f" on {published_on.strftime('%B')} {published_on.day}, {published_on.year}" if published_on else ""
    site_host = urllib.parse.urlparse(site_url).netloc
    body += f"\n\n---\n\n*Originally published at [{site_host}]({canonical_url}){when}.*\n"
    return body, canonical_url


def build_article(
        path: Path,
        frontmatter: dict,
        body: str,
        site_url: str,
        authors_map: dict,
) -> dict:
    authors = resolve_authors(frontmatter, authors_map)
    content, canonical_url = render_markdown(path, frontmatter, body, site_url, authors)
    article = {
        "title": frontmatter["title"],
        "body_markdown": content,
        "published": True,
        "tags": build_tags(frontmatter),
        "canonical_url": canonical_url,
        "main_image": absolutize_url(frontmatter.get("image"), site_url),
        "description": frontmatter.get("description"),
    }
    return {key: value for key, value in article.items() if value is not None}


def article_hash(article: dict) -> str:
    """Hash what is sent (not the source), so converter fixes also refresh already-synced articles."""
    return content_hash(json.dumps(article, sort_keys=True))


def publish_article(api_key: str, organization_id: str | None, article: dict) -> dict:
    if organization_id:
        article = {**article, "organization_id": int(organization_id)}
    data = devto_request(api_key, "POST", "/articles", {"article": article})
    return {"devto_article_id": data["id"], "devto_url": data.get("url")}


def update_article(api_key: str, article_id: int, article: dict) -> dict:
    data = devto_request(api_key, "PUT", f"/articles/{article_id}", {"article": article})
    return {"devto_article_id": data["id"], "devto_url": data.get("url")}


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync docs/blog markdown posts to DEV Community.")
    parser.add_argument("--blog-dir", type=Path, default=DEFAULT_BLOG_DIR)
    parser.add_argument("--state-file", type=Path, default=None)
    parser.add_argument("--site-url", default=DEFAULT_SITE_URL)
    parser.add_argument("--dry-run", action="store_true", help="Print what would happen; call no APIs that write.")
    parser.add_argument(
        "--preview",
        action="store_true",
        help=f"Write the Markdown that would be sent to DEV to <post>{PREVIEW_SUFFIX}; call no APIs.",
    )
    parser.add_argument(
        "--find-organization",
        metavar="USERNAME",
        help="Print the id of the DEV organization with this username (dev.to/USERNAME), then exit.",
    )
    parser.add_argument(
        "--post",
        action="append",
        default=[],
        metavar="FILE",
        help="Only sync this post (file name or path under --blog-dir); repeat for several. Default: all posts.",
    )
    args = parser.parse_args()

    api_key = os.environ.get("DEVTO_API_KEY")
    organization_id = os.environ.get("DEVTO_ORGANIZATION_ID") or None
    writes = not (args.dry_run or args.preview)

    if args.find_organization:
        # Organization lookups are public, so no API key is needed.
        try:
            organization = devto_request(api_key, "GET", f"/organizations/{args.find_organization}")
        except DevtoAPIError as exc:
            print(f"No organization found at dev.to/{args.find_organization}: {exc}", file=sys.stderr)
            sys.exit(1)
        print(f"  {organization['id']}  {organization['name']!r}  (https://dev.to/{organization['username']})")
        return

    if writes and not api_key:
        print("Error: DEVTO_API_KEY is not set.", file=sys.stderr)
        sys.exit(1)

    if not organization_id and not args.preview:
        print(
            "warning: DEVTO_ORGANIZATION_ID is not set, so posts missing from the sync state can't be matched "
            "to articles already on DEV and would be published again.",
            file=sys.stderr,
        )

    site_url = args.site_url.rstrip("/")
    existing_articles = ExistingArticles(api_key, organization_id)
    state_file = args.state_file or (args.blog_dir / STATE_FILENAME)
    state = load_state(state_file)
    authors_map = load_authors(args.blog_dir)

    # Fail before anything is published if any post (not just --post ones) uses an SVG image.
    check_blog_dir(args.blog_dir)
    paths = list_posts(args.blog_dir)
    if args.post:
        wanted = {Path(name).name for name in args.post}
        missing = wanted - {path.name for path in paths}
        if missing:
            print(f"Error: no such post in {args.blog_dir}: {', '.join(sorted(missing))}", file=sys.stderr)
            sys.exit(1)
        paths = [path for path in paths if path.name in wanted]

    for path in paths:

        post = parse_post(path)
        frontmatter, body = post["frontmatter"], post["body"]

        if frontmatter.get("devto") is False:
            continue

        # --preview only writes local files, so a draft can still be previewed before it goes live.
        if is_hidden_on_site(frontmatter) and not args.preview:
            print(f"skipping {path.name}: draft/unlisted on the website")
            continue

        if not frontmatter.get("title") or not frontmatter.get("slug"):
            print(f"skipping {path.name}: missing required frontmatter (title/slug)")
            continue

        article = build_article(path, frontmatter, body, site_url, authors_map)

        if args.preview:
            preview_path = path.with_name(path.name[: -len(".md")] + PREVIEW_SUFFIX)
            meta = {key: value for key, value in article.items() if key != "body_markdown"}
            preview_path.write_text(
                f"<!--\n{json.dumps(meta, indent=2)}\n-->\n\n{article['body_markdown']}", encoding="utf-8"
            )
            print(f"wrote {preview_path}")
            continue

        digest = article_hash(article)
        record = state.get(path.name)

        if record and record.get("content_hash") == digest:
            continue

        if not record:
            # Not in the sync state: make sure it isn't already on DEV before publishing it.
            existing = existing_articles.find(article["canonical_url"])
            if existing:
                print(f"{path.name} is not in the sync state but is already on DEV ({existing.get('url')}); updating that article")
                record = {"devto_article_id": existing["id"], "devto_url": existing.get("url")}

        action = "update" if record else "publish"
        if args.dry_run:
            print(
                f"[dry-run] would {action} DEV article {article['title']!r} "
                f"(tags={article['tags']}, canonical={article['canonical_url']})"
            )
            continue

        if record:
            result = update_article(api_key, record["devto_article_id"], article)
        else:
            result = publish_article(api_key, organization_id, article)

        state[path.name] = {"content_hash": digest, **result}
        # Save after every post so a later failure can't cause this one to be published twice.
        save_state(state_file, state)
        print(f"{'updated' if record else 'published'} {path.name} -> {result.get('devto_url')}")


if __name__ == "__main__":
    main()
