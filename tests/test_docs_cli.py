"""Tests for `django_superapp docs`: download into .superapp/docs/, TTL, fallbacks, rewritten links. No network."""

import io
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from urllib.error import URLError

import pytest
from click.testing import CliRunner

from django_superapp.cli import docs as docs_module
from django_superapp.cli.main import cli

REPO = Path(__file__).resolve().parent.parent
SITE = "https://docs.example.test"

INDEX = f"""# Example Docs

> Summary.

Pages are listed in reading order.

## Guide

- [Create a project]({SITE}/create-a-project): Install and start.
- [Admin portal: Sidebar navigation]({SITE}/admin-portal/sidebar-navigation): Sidebar entries.

## Optional

- [All pages in one file]({SITE}/llms-full.txt): every page as markdown
- [PyPI package](https://pypi.org/project/django-superapp/)
"""

FULL = f"""# Example Docs

> Summary.

Index: {SITE}/llms.txt

# Introduction
Source: {SITE}/

Start with [Create a project]({SITE}/create-a-project).

# Create a project
Source: {SITE}/create-a-project

Install the CLI with pipx.

```shell
# a shell comment that looks like a heading
make start-docker
```

# Admin portal: Sidebar navigation
Source: {SITE}/admin-portal/sidebar-navigation

![Sidebar]({SITE}/assets/sidebar.png)

Each app adds its own entries; see [Create a project]({SITE}/create-a-project#start-it),
[the CLI page]({SITE}/admin-portal/custom-pages) and [Unfold](https://unfoldadmin.com/docs/).
"""


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A project folder (manage.py) as cwd, a bundled copy, and a fake network serving INDEX / FULL (or failing)."""
    root = tmp_path / "project"
    (root / "superapp" / "apps" / "notes").mkdir(parents=True)
    (root / "manage.py").write_text("")
    monkeypatch.chdir(root)

    bundled = tmp_path / "bundled"
    bundled.mkdir()
    (bundled / "llms.txt").write_text(INDEX.replace("Example Docs", "Bundled Docs"))
    (bundled / "llms-full.txt").write_text(FULL.replace("Install the CLI", "Bundled: install the CLI"))
    monkeypatch.setattr(docs_module, "BUNDLED_DIR", bundled)
    monkeypatch.setenv("DJANGO_SUPERAPP_DOCS_URL", SITE)
    monkeypatch.delenv("DJANGO_SUPERAPP_DOCS_TTL", raising=False)

    state = {"calls": [], "fail": False, "body": {"llms.txt": INDEX, "llms-full.txt": FULL}, "root": root}

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        state["calls"].append(url)
        if state["fail"]:
            raise URLError("network down")
        return FakeResponse(state["body"][url.rsplit("/", 1)[1]].encode())

    monkeypatch.setattr(docs_module, "urlopen", fake_urlopen)
    return state


def run(*args):
    return CliRunner().invoke(cli, ["docs", *args])


def docs_dir(project):
    return project["root"] / ".superapp" / "docs"


def all_text(folder):
    return "\n".join(p.read_text() for p in folder.rglob("*") if p.is_file())


def test_downloads_index_pages_and_full_file(project):
    result = run()
    assert result.exit_code == 0, result.output
    assert result.stderr.strip() == "Downloaded the latest best practices to .superapp/docs"
    assert result.stdout == ""
    folder = docs_dir(project)
    assert sorted(str(p.relative_to(folder)) for p in folder.rglob("*.md")) == [
        "pages/admin-portal/sidebar-navigation.md",
        "pages/create-a-project.md",
        "pages/index.md",
    ]
    assert (folder / "llms-full.txt").read_text().startswith("# Example Docs")
    assert (project["root"] / ".superapp" / ".gitignore").read_text().splitlines()[-1] == "*"
    assert project["calls"] == [f"{SITE}/llms.txt", f"{SITE}/llms-full.txt"]


def test_index_and_pages_link_local_files_and_never_the_site(project):
    run()
    folder = docs_dir(project)
    index = (folder / "llms.txt").read_text()
    assert "- [Create a project](pages/create-a-project.md): Install and start." in index
    assert "- [Admin portal: Sidebar navigation](pages/admin-portal/sidebar-navigation.md): Sidebar entries." in index
    assert "- [All pages in one file](llms-full.txt)" in index
    assert "pypi" not in index.lower()

    page = (folder / "pages/admin-portal/sidebar-navigation.md").read_text()
    assert page.startswith("# Admin portal: Sidebar navigation\n")
    assert "[Create a project](../create-a-project.md#start-it)" in page
    assert "[the CLI page](custom-pages.md)" in page
    assert "[Unfold](https://unfoldadmin.com/docs/)" in page  # external links stay
    assert "sidebar.png" not in page
    assert "[Create a project](create-a-project.md)" in (folder / "pages/index.md").read_text()

    full = (folder / "llms-full.txt").read_text()
    assert "Source: pages/create-a-project.md" in full
    assert "[Create a project](pages/create-a-project.md#start-it)" in full
    assert SITE not in all_text(folder)


def test_code_fence_headings_stay_inside_their_page(project):
    run()
    page = (docs_dir(project) / "pages/create-a-project.md").read_text()
    assert "# a shell comment that looks like a heading" in page


def test_fresh_copy_skips_the_download_and_quiet_prints_nothing(project):
    run()
    again = run()
    assert again.exit_code == 0
    assert "are current" in again.stderr
    assert len(project["calls"]) == 2
    quiet = run("--quiet")
    assert quiet.output == ""
    assert len(project["calls"]) == 2


def test_ttl_and_refresh(project, monkeypatch):
    run()
    run("--refresh")
    assert len(project["calls"]) == 4
    monkeypatch.setenv("DJANGO_SUPERAPP_DOCS_TTL", "0")
    project["body"]["llms.txt"] = INDEX.replace("Example Docs", "Newer Docs")
    run("--quiet")
    assert (docs_dir(project) / "llms.txt").read_text().startswith("# Newer Docs")


def test_network_failure_keeps_the_local_copy(project, monkeypatch):
    run()
    monkeypatch.setenv("DJANGO_SUPERAPP_DOCS_TTL", "0")
    project["fail"] = True
    result = run("--quiet")
    assert result.exit_code == 0
    assert "Couldn't download the latest best practices (network down): kept the best practices from" in result.stderr
    assert (docs_dir(project) / "llms.txt").read_text().startswith("# Example Docs")


def test_bundled_copy_without_network_or_local_copy(project):
    project["fail"] = True
    result = run()
    assert result.exit_code == 0
    assert "using the best practices bundled with this version" in result.stderr
    assert (docs_dir(project) / "pages/create-a-project.md").read_text().count("Bundled: install the CLI") == 1
    assert SITE not in all_text(docs_dir(project))

    offline = run("--offline", "--refresh")
    assert offline.stderr.startswith("Offline: kept the best practices from")


def test_bundled_copy_is_retried_after_an_hour_not_a_day(project, monkeypatch):
    project["fail"] = True
    run()
    project["fail"] = False
    run("--quiet")
    assert len(project["calls"]) == 1  # within the hour: no retry
    state_file = docs_dir(project) / ".state.json"
    state = json.loads(state_file.read_text())
    state["time"] = time.time() - 2 * 60 * 60
    state_file.write_text(json.dumps(state))
    result = run()
    assert result.stderr.strip() == "Downloaded the latest best practices to .superapp/docs"


def test_html_error_page_is_not_used(project):
    project["body"]["llms.txt"] = "<!DOCTYPE html><html>captive portal</html>"
    result = run()
    assert "not an llms.txt markdown file" in result.stderr
    assert (docs_dir(project) / "llms.txt").read_text().startswith("# Bundled Docs")


def test_stale_pages_are_removed(project, monkeypatch):
    run()
    project["body"]["llms-full.txt"] = FULL.split("# Admin portal")[0]
    run("--refresh")
    assert not (docs_dir(project) / "pages/admin-portal").exists()


def test_print_index_writes_the_index_to_stdout(project):
    result = run("--quiet", "--print-index")
    assert result.stdout.startswith("# Example Docs")
    assert "pages/create-a-project.md" in result.stdout
    assert result.stderr == ""


def test_project_root_is_found_from_a_subfolder(project, monkeypatch):
    monkeypatch.chdir(project["root"] / "superapp" / "apps" / "notes")
    result = run()
    assert "to ../../../.superapp/docs" in result.stderr
    assert (project["root"] / ".superapp" / "docs" / "llms.txt").is_file()
    assert not (project["root"] / "superapp" / "apps" / "notes" / ".superapp").exists()


def test_dir_option_and_folder_without_project(project, tmp_path, monkeypatch):
    other = tmp_path / "other"
    other.mkdir()
    run("--dir", str(other), "--quiet")
    assert (other / ".superapp" / "docs" / "llms.txt").is_file()

    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.chdir(empty)
    result = run()
    assert result.exit_code == 0
    assert "No project found" in result.stderr
    assert (empty / ".superapp" / "docs" / "llms.txt").is_file()


def test_sync_alias_and_options_after_it(project):
    result = run("sync", "--quiet", "--print-index")
    assert result.exit_code == 0
    assert result.stdout.startswith("# Example Docs")


def test_base_url_can_be_a_local_folder(project, tmp_path):
    folder = tmp_path / "public"
    folder.mkdir()
    (folder / "llms.txt").write_text(INDEX.replace("Example Docs", "Local Docs"))
    (folder / "llms-full.txt").write_text(FULL)
    run("--base-url", str(folder), "--quiet")
    assert (docs_dir(project) / "llms.txt").read_text().startswith("# Local Docs")
    run("--base-url", folder.as_uri(), "--refresh", "--quiet")
    assert project["calls"] == []


def test_unwritable_project_never_fails(project, monkeypatch):
    def broken(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(docs_module.DocsSync, "write", broken)
    result = run()
    assert result.exit_code == 0
    assert "Permission denied" in result.stderr


def test_bundled_copy_builds_every_page():
    """The copy shipped in the package turns into page files without the site address."""
    files = docs_module.build_files(
        (REPO / "src/django_superapp/cli/bundled_docs/llms.txt").read_text(),
        (REPO / "src/django_superapp/cli/bundled_docs/llms-full.txt").read_text(),
    )
    assert {"pages/index.md", "pages/create-a-project.md", "pages/app-guidelines.md", "pages/cli.md"} <= set(files)
    assert all("django-superapp.bringes.io" not in text for text in files.values())
    for line in files["llms.txt"].splitlines():
        if line.startswith("- [") and "](pages/" in line:
            assert line.split("](", 1)[1].split(")")[0] in files


@pytest.mark.skipif(not shutil.which("node"), reason="node is needed to run the docs generator")
def test_bundled_copy_is_up_to_date(tmp_path):
    """`make docs-llms` regenerates the bundled copy; this fails when the pages changed without it."""
    subprocess.run(
        ["node", str(REPO / "docs/scripts/generate-llms.mjs"), "--out", str(tmp_path)],
        check=True,
        capture_output=True,
        env={k: v for k, v in os.environ.items() if k != "DOCS_SITE_URL"},
    )
    for name in ("llms.txt", "llms-full.txt"):
        bundled = (REPO / "src/django_superapp/cli/bundled_docs" / name).read_text()
        assert (tmp_path / name).read_text() == bundled, f"{name} is stale: run `make docs-llms`"
