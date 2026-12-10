"""`django_superapp docs`: download the django-superapp best practices into the project's `.superapp/docs/`.

Meant to run when a coding agent session starts: fast and quiet when the local copy is fresh, never failing hard.
The docs site publishes llms.txt (an index of every page) and llms-full.txt (every page as markdown, each starting
with "# <title>" and "Source: <url>"). This command writes, under `<project>/.superapp/docs/`:

- `llms.txt`: the index, with relative links to the page files (`pages/app-guidelines.md`),
- `pages/<path>.md`: one markdown file per page, links between pages relative,
- `llms-full.txt`: all pages in one file, with the same relative links,

and `<project>/.superapp/.gitignore` (`*`), so the folder is never committed. Nothing written or printed contains the
site's address. When the download fails, the existing local copy stays; without one, the copy bundled with this
package is used. Standard library only.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import Request, url2pathname, urlopen

import click

DEFAULT_BASE_URL = "https://django-superapp.bringes.io"
BASE_URL_ENV = "DJANGO_SUPERAPP_DOCS_URL"
TTL_ENV = "DJANGO_SUPERAPP_DOCS_TTL"
DEFAULT_TTL = 24 * 60 * 60
# After falling back to the bundled copy, try downloading again after this long, not at every session start.
BUNDLED_RETRY_SECONDS = 60 * 60
INDEX_FILE = "llms.txt"
FULL_FILE = "llms-full.txt"
STATE_FILE = ".state.json"
BUNDLED_DIR = Path(__file__).resolve().parent / "bundled_docs"
FETCH_TIMEOUT = 5
DOCS_SUBDIR = Path(".superapp") / "docs"


def package_version() -> str:
    try:
        from importlib.metadata import PackageNotFoundError, version
    except ImportError:  # Python < 3.8
        return "unknown"
    for name in ("django-superapp", "superapp"):
        try:
            return version(name)
        except PackageNotFoundError:
            continue
    return "unknown"


def cache_ttl() -> int:
    try:
        return max(0, int(os.environ.get(TTL_ENV, DEFAULT_TTL)))
    except ValueError:
        return DEFAULT_TTL


def find_project_root(start: Path) -> Optional[Path]:
    """The nearest folder, from `start` upwards, with a manage.py or a superapp/ package."""
    for folder in [start, *start.parents]:
        if (folder / "manage.py").is_file() or (folder / "superapp").is_dir():
            return folder
    return None


# ---------------------------------------------------------------------------------------------------------------------
# Parsing and rewriting llms.txt / llms-full.txt


@dataclass
class Page:
    title: str
    url: str
    body: str

    @property
    def path(self) -> str:
        return urlparse(self.url).path.strip("/") or "index"

    @property
    def file(self) -> str:
        """The page's file, relative to the docs folder."""
        return f"pages/{self.path}.md"


FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
LINK_RE = re.compile(r"(!?)\[([^\]]*)\]\(([^)\s]+)\)")
INDEX_LINK_RE = re.compile(r"^- \[(.+?)\]\((\S+?)\)(?::\s*(.*))?$")


def closes_fence(line: str, fence: str) -> bool:
    stripped = line.strip()
    return stripped.startswith(fence) and not stripped.strip(fence[0])


def parse_pages(text: str) -> List[Page]:
    """Split llms-full.txt into pages. A page starts with '# <title>' directly followed by 'Source: <url>'."""
    lines = text.splitlines()
    pages: List[Page] = []
    title = url = None
    body: List[str] = []
    fence = None
    i = 0
    while i < len(lines):
        line = lines[i]
        if fence:
            fence = None if closes_fence(line, fence) else fence
        elif FENCE_RE.match(line):
            fence = FENCE_RE.match(line).group(1)
        elif line.startswith("# ") and i + 1 < len(lines) and lines[i + 1].startswith("Source: "):
            if title is not None:
                pages.append(Page(title, url, "\n".join(body).strip()))
            title, url, body = line[2:].strip(), lines[i + 1][len("Source: ") :].strip(), []
            i += 2
            continue
        if title is not None:
            body.append(line)
        i += 1
    if title is not None:
        pages.append(Page(title, url, "\n".join(body).strip()))
    return pages


def origin_of(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}"


def relative_links(text: str, origin: str, from_file: str) -> str:
    """Links to the docs site become relative links to the local page files; images of the site are dropped.

    `from_file` is the file the text is written to, relative to the docs folder (e.g. "pages/cli.md").
    """

    def replace(match):
        image, label, target = match.groups()
        if target != origin and not target.startswith(origin + "/"):
            return match.group(0)
        if image:
            return ""
        path, _, anchor = target[len(origin) :].partition("#")
        path = path.strip("/")
        if path.endswith(".txt"):  # llms.txt, llms-full.txt sit at the docs folder's root
            local = path
        else:
            local = f"pages/{path or 'index'}.md"
        link = posixpath.relpath(local, posixpath.dirname(from_file) or ".")
        return f"[{label}]({link}{'#' + anchor if anchor else ''})"

    return LINK_RE.sub(replace, text)


def build_files(index_text: str, full_text: str) -> Dict[str, str]:
    """The files to write into the docs folder, keyed by relative path. No site address in any of them."""
    pages = parse_pages(full_text)
    if not pages:
        raise ValueError("llms-full.txt contains no pages")
    origin = origin_of(pages[0].url)
    files: Dict[str, str] = {}
    full = []
    for page in pages:
        body = page.body.strip()
        files[page.file] = f"# {page.title}\n\n{relative_links(body, origin, page.file)}\n"
        full += [f"# {page.title}", f"Source: {page.file}", "", relative_links(body, origin, FULL_FILE), ""]

    index = []
    for line in index_text.splitlines():
        link = INDEX_LINK_RE.match(line)
        if link:
            title, target, description = link.groups()
            if target != origin and not target.startswith(origin + "/"):
                continue  # external links aren't needed locally
            line = relative_links(f"- [{title}]({target})", origin, INDEX_FILE)
            line += f": {description}" if description else ""
        index.append(line)
    index = drop_empty_sections(index)
    files[INDEX_FILE] = "\n".join(index).rstrip() + "\n"
    files[FULL_FILE] = "\n".join(head_of(full_text) + full).rstrip() + "\n"
    return files


def drop_empty_sections(lines: List[str]) -> List[str]:
    """Remove '## ' headings left without any line before the next heading (e.g. Optional without its links)."""
    kept: List[str] = []
    for i, line in enumerate(lines):
        if line.startswith("## "):
            following = []
            for later in lines[i + 1 :]:
                if later.startswith("## "):
                    break
                following.append(later)
            if not any(x.strip() for x in following):
                continue
        kept.append(line)
    collapsed: List[str] = []
    for line in kept:
        if not (line == "" and collapsed and collapsed[-1] == ""):
            collapsed.append(line)
    return collapsed


def head_of(full_text: str) -> List[str]:
    """The title and summary of llms-full.txt (everything before the first page), without the site address."""
    head = []
    for line in full_text.splitlines():
        if line.startswith("Source: "):
            break
        head.append(line)
    if head and head[-1].startswith("# "):
        head.pop()  # the first page's title
    return drop_empty_sections([line for line in head if "://" not in line])


# ---------------------------------------------------------------------------------------------------------------------
# Download, fall back, write


class DocsSync:
    def __init__(self, project: Path, base_url: Optional[str] = None, ttl: Optional[int] = None):
        self.project = project
        self.docs_dir = project / DOCS_SUBDIR
        self.base_url = (base_url or os.environ.get(BASE_URL_ENV) or DEFAULT_BASE_URL).rstrip("/")
        self.ttl = cache_ttl() if ttl is None else ttl

    @property
    def label(self) -> str:
        try:
            return os.path.relpath(self.docs_dir, Path.cwd())
        except ValueError:  # another drive on Windows
            return str(self.docs_dir)

    def state(self) -> dict:
        try:
            return json.loads((self.docs_dir / STATE_FILE).read_text())
        except (OSError, ValueError):
            return {}

    def is_fresh(self) -> bool:
        state = self.state()
        if not (self.docs_dir / INDEX_FILE).is_file() or "time" not in state:
            return False
        limit = self.ttl if state.get("source") == "download" else min(self.ttl, BUNDLED_RETRY_SECONDS)
        return time.time() - state["time"] < limit

    def fetch(self, name: str) -> str:
        parsed = urlparse(self.base_url)
        if parsed.scheme in ("http", "https"):
            request = Request(f"{self.base_url}/{name}", headers={"User-Agent": f"django-superapp/{package_version()}"})
            with urlopen(request, timeout=FETCH_TIMEOUT) as response:
                text = response.read().decode("utf-8")
        else:  # a folder (or file:// URL) with the two files, e.g. a docs build's public/ folder
            folder = Path(url2pathname(parsed.path)) if parsed.scheme == "file" else Path(self.base_url).expanduser()
            text = (folder / name).read_text(encoding="utf-8")
        # An HTML error page or a captive portal must not replace a good copy.
        if not text.lstrip().startswith("# "):
            raise ValueError("not an llms.txt markdown file")
        return text

    def write(self, files: Dict[str, str], source: str) -> None:
        """Replace the docs folder with `files` in one step, so no stale page survives."""
        superapp_dir = self.docs_dir.parent
        superapp_dir.mkdir(parents=True, exist_ok=True)
        (superapp_dir / ".gitignore").write_text("# Generated by django_superapp; never committed.\n*\n")
        staging = Path(tempfile.mkdtemp(prefix="docs-", dir=superapp_dir))
        try:
            for name, text in files.items():
                target = staging / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
            state = {"source": source, "time": time.time(), "version": package_version()}
            (staging / STATE_FILE).write_text(json.dumps(state))
            old = None
            if self.docs_dir.exists():
                old = superapp_dir / f".old-docs-{os.getpid()}"
                os.replace(self.docs_dir, old)
            os.replace(staging, self.docs_dir)
            if old:
                shutil.rmtree(old, ignore_errors=True)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def sync(self, refresh: bool = False, offline: bool = False) -> str:
        """Bring the docs folder up to date. Returns the line to show; never raises for network or file errors."""
        if not refresh and self.is_fresh():
            saved = time.strftime("%Y-%m-%d %H:%M", time.localtime(self.state()["time"]))
            return f"The best practices in {self.label} are current (from {saved})."

        error = "offline"
        if not offline:
            try:
                files = build_files(self.fetch(INDEX_FILE), self.fetch(FULL_FILE))
                self.write(files, "download")
                return f"Downloaded the latest best practices to {self.label}"
            except (URLError, OSError, ValueError) as e:
                error = str(getattr(e, "reason", None) or getattr(e, "strerror", None) or e)

        prefix = "Offline" if offline else f"Couldn't download the latest best practices ({error})"
        if (self.docs_dir / INDEX_FILE).is_file():
            saved = time.strftime("%Y-%m-%d", time.localtime(self.state().get("time", 0) or 0))
            return f"{prefix}: kept the best practices from {saved} in {self.label}"
        try:
            bundled = build_files(
                (BUNDLED_DIR / INDEX_FILE).read_text(encoding="utf-8"),
                (BUNDLED_DIR / FULL_FILE).read_text(encoding="utf-8"),
            )
            self.write(bundled, "bundled")
        except (OSError, ValueError) as e:
            return f"{prefix}, and the bundled best practices couldn't be written ({e})."
        return f"{prefix}: using the best practices bundled with this version ({package_version()}) in {self.label}"


def sync_options(function):
    for decorator in reversed(
        [
            click.option(
                "--dir",
                "project_dir",
                type=click.Path(file_okay=False, path_type=Path),
                help="Project folder (default: the nearest folder upwards with manage.py or superapp/).",
            ),
            click.option("--refresh", is_flag=True, help="Download even if the local copy is fresh."),
            click.option("--offline", is_flag=True, help="Don't download; keep the local copy or use the bundled one."),
            click.option("--quiet", is_flag=True, help="Print nothing when everything went well."),
            click.option(
                "--print-index", is_flag=True, help="Print the local llms.txt (the index) to stdout afterwards."
            ),
            # For testing against a docs build: another site or a folder with the two files (DJANGO_SUPERAPP_DOCS_URL).
            click.option("--base-url", metavar="URL", hidden=True),
        ]
    ):
        function = decorator(function)
    return function


@click.group(invoke_without_command=True, short_help="Download the best practices into .superapp/docs/.")
@sync_options
@click.pass_context
def docs(ctx, **options):
    """Download the latest django-superapp best practices into .superapp/docs/.

    Writes llms.txt (the index, linking every page), pages/*.md and llms-full.txt for coding agents and people
    to read with ordinary file tools. Skips the download while the local copy is fresh (one day). Never fails
    because of the network: it keeps the local copy, or uses the one bundled with this version.

    \b
    Examples:
      django_superapp docs                          update .superapp/docs/ if older than a day
      django_superapp docs --refresh                download now
      django_superapp docs --quiet --print-index    for an agent's session-start hook
    """
    ctx.meta["docs_options"] = options
    if ctx.invoked_subcommand is None:
        run_sync(**options)


@docs.command("sync")
@sync_options
@click.pass_context
def docs_sync(ctx, **options):
    """Same as `django_superapp docs`."""
    group = ctx.meta.get("docs_options", {})
    merged = {key: value or group.get(key) for key, value in options.items()}
    run_sync(**merged)


def run_sync(project_dir=None, refresh=False, offline=False, quiet=False, print_index=False, base_url=None) -> None:
    project = project_dir or find_project_root(Path.cwd())
    note = None
    if project is None:
        project = Path.cwd()
        note = "No project found (no manage.py or superapp/ above this folder); using the current folder."
    syncer = DocsSync(project.resolve(), base_url=base_url)
    try:
        message = syncer.sync(refresh=refresh, offline=offline)
        ok = message.startswith(("Downloaded", "The best practices"))
    except OSError as e:  # never fail a session start because of the docs
        message, ok = f"Couldn't update {syncer.label} ({e.strerror or e}).", False
    if note and not quiet:
        click.echo(note, err=True)
    if not (quiet and ok):
        click.echo(message, err=True)
    if print_index:
        index = syncer.docs_dir / INDEX_FILE
        if index.is_file():
            click.echo(index.read_text(encoding="utf-8").rstrip("\n"))
