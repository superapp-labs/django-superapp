"""Template commands: `new-project`, `add-app` and `update`.

Projects and shared apps are copier templates. copier is a pinned dependency of django-superapp and runs inside
these commands, so nobody installs or calls it directly: `new-project` and `add-app` copy a template, `update` merges
a newer template version into a copy (always trusting the template, like `copier update --trust`), then prints the
template's changelog entries between the old and the new version (read from the template at the new version), with
their Upgrade notes.

Migrations follow the app's superapp.yml (see migrations.py): copier never touches a project-generated app's
migrations/ (the CLI undoes anything it did there), and the commands say when the project has to run makemigrations,
or when a project still has its own chain for an app that ships migrations.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

import click
import yaml

from . import migrations, requires
from .docs import find_project_root

ANSWERS_FILE = ".copier-answers.yml"
TEMPLATES_FILE = Path(__file__).resolve().parent.parent / "superapp_templates.json"
APP_TEMPLATE_ENV = "DJANGO_SUPERAPP_APP_TEMPLATE"
PROJECT_TEMPLATE_ENV = "DJANGO_SUPERAPP_PROJECT_TEMPLATE"
# The apps new-project suggests; the apps they require (superapp_templates.json) come with them.
STARTER_APPS = ("admin_portal", "authentication")


def known_templates() -> dict:
    """superapp_templates.json: the default project, the default app template ("default") and the known apps."""
    try:
        return json.loads(TEMPLATES_FILE.read_text())
    except (OSError, ValueError):
        return {"projects": {}, "apps": {}}


def default_project_template() -> str:
    projects = known_templates().get("projects", {})
    entry = next((p for p in projects.values() if p.get("default")), projects.get("default", {}))
    return os.environ.get(PROJECT_TEMPLATE_ENV) or entry.get("repo", "")


def known_app_entries() -> dict:
    """Known app names -> their superapp_templates.json entry (without the "default" entry)."""
    return {name: entry for name, entry in known_templates().get("apps", {}).items() if name != "default"}


def known_apps() -> dict:
    """Known app names -> template URL (without the "default" entry)."""
    return {name: entry["repo"] for name, entry in known_app_entries().items()}


def default_app_template() -> str:
    entry = known_templates().get("apps", {}).get("default", {})
    return os.environ.get(APP_TEMPLATE_ENV) or entry.get("repo", "")


def validate_template(ctx, param, value):
    """A template is a git URL (HTTPS, SSH, git+...), copier's gh:/gl: shortcut, or a local folder or repository."""
    if value is None:
        return value
    if re.match(r"^(https?|ssh|git)://|^git@|^git\+|^gh:|^gl:", value) or Path(value).expanduser().exists():
        return value
    raise click.BadParameter(
        "Use a git URL (https://github.com/<owner>/<repo>, git@...), gh:<owner>/<repo>, or a path."
    )


def copier_error(error: Exception) -> click.ClickException:
    return click.ClickException(str(error) or type(error).__name__)


def read_answers(folder: Path) -> dict:
    path = folder / ANSWERS_FILE
    return yaml.safe_load(path.read_text()) or {} if path.is_file() else {}


def git(args: List[str], cwd: Path, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=check)


# ---------------------------------------------------------------------------------------------------------------------
# new-project, add-app


@click.command("new-project", short_help="Create a new project from a project template.")
@click.argument("directory", type=click.Path(file_okay=False, path_type=Path))
@click.option(
    "--template",
    callback=validate_template,
    help=f"Project template: a git URL, gh:<owner>/<repo>, or a local path. Default: the default project "
    f"(superapp_templates.json, or ${PROJECT_TEMPLATE_ENV}).",
)
@click.option("--version", "ref", metavar="VERSION", help="Template version (tag or branch). Default: the newest tag.")
def new_project(directory, template, ref):
    """Create a new project from a project template.

    Copies the project template into DIRECTORY (Django settings, Docker files, Makefile) and records the template and
    its version in DIRECTORY/.copier-answers.yml, so `django_superapp update` can bring in newer versions later.
    Then it prints the next steps: an add-app command for each app a project starts with (admin_portal,
    authentication), saying which required apps it adds too (email, with the admin portal).

    \b
    Examples:
      django_superapp new-project ./my_superapp
      django_superapp new-project ./shop --template https://github.com/acme/django-superapp-shop-project
    """
    from copier import run_copy

    if directory.exists() and any(directory.iterdir()):
        raise click.ClickException(f"{directory} exists and isn't empty.")
    template = template or default_project_template()
    try:
        run_copy(
            template,
            str(directory),
            data={"project_name": directory.resolve().name},
            vcs_ref=ref,
            quiet=True,
            defaults=True,
        )
    except Exception as e:  # copier's own errors (unreachable template, unknown version, ...)
        raise copier_error(e) from e
    version = read_answers(directory).get("_commit", "?")
    click.echo(f"Created {directory} from {template} ({version}).")
    click.echo(
        "Next:\n"
        f"  cd {directory}\n"
        '  git init && git add -A && git commit -m "chore: create project"   # updates need a git repository\n'
        + "".join(f"  {line}\n" for line in starter_app_commands())
        + "  make setup-sample-env && make start-docker && make migrate && make createsuperuser"
    )


def starter_app_commands() -> List[str]:
    """One add-app command for each of STARTER_APPS that an earlier command doesn't add already, each saying which
    required apps it adds too."""
    apps = known_app_entries()
    added = set()
    commands = []
    for name in STARTER_APPS:
        if name in added:
            continue
        brings = [app for app in requires.install_order(apps, [name]) if app not in added and app != name]
        added.update([name, *brings])
        note = f"   # also adds {and_list(brings)}, which it needs" if brings else ""
        commands.append(f"django_superapp add-app {name}{note}")
    return commands


def parse_data(values) -> dict:
    data = {}
    for value in values:
        key, sep, answer = value.partition("=")
        if not sep or not key.strip():
            raise click.BadParameter(f"'{value}' isn't key=value.", param_hint="--data")
        data[key.strip()] = answer
    return data


def readme_checklist(readme: Path) -> List[str]:
    """The lines under the README heading that contains "After creating this app", up to the next such heading."""
    if not readme.is_file():
        return []
    lines, level, out = readme.read_text(errors="ignore").splitlines(), None, []
    for line in lines:
        heading = re.match(r"^(#{1,6})\s+(.*)$", line)
        if heading and level is not None and len(heading.group(1)) <= level:
            break
        if heading and "after creating this app" in heading.group(2).lower():
            level = len(heading.group(1))
            continue
        if level is not None:
            out.append(line)
    while out and not out[-1].strip():
        out.pop()
    while out and not out[0].strip():
        out.pop(0)
    return out


@click.command("add-app", short_help="Add an app to the project from an app template.")
@click.argument("name")
@click.option(
    "--template",
    callback=validate_template,
    help="App template: a git URL, gh:<owner>/<repo>, or a local path. Default: the template known for NAME, else "
    f"the new-app template (superapp_templates.json, or ${APP_TEMPLATE_ENV}).",
)
@click.option("--version", "ref", metavar="VERSION", help="Template version (tag or branch). Default: the newest tag.")
@click.option(
    "--data",
    "data_values",
    multiple=True,
    metavar="KEY=VALUE",
    help="Answer one of the template's questions (repeatable). Without it, questions are asked in a terminal and take "
    "their defaults otherwise.",
)
@click.option(
    "--project",
    "project_dir",
    type=click.Path(file_okay=False, path_type=Path),
    help="Project folder (default: the nearest folder upwards with manage.py or superapp/).",
)
def add_app(name, template, ref, data_values, project_dir):
    """Add an app to the project: superapp/apps/NAME, from an app template.

    Run it anywhere inside the project. NAME is the app's folder and Python package name (apps import each other by
    it). A known name (admin_portal, authentication, tasks, ...) uses that app's template; any other name creates a
    new app from the new-app template, with app_name=NAME. Afterwards it prints the next steps from the new app's
    README ("After creating this app"), or a short generic list. An app whose superapp.yml says `migrations: project`
    comes without migration files: create them in the project with `make makemigrations` and commit them.

    An app that needs other apps (its `requires` in superapp_templates.json: admin_portal and email need each other,
    backups needs tasks) comes with them: add-app first adds each required app the project doesn't have yet (and the
    apps those need), from its known template at its newest version, and says which and why. --template, --version
    and --data apply to NAME only.

    \b
    Examples:
      django_superapp add-app billing                      a new app from the new-app template
      django_superapp add-app admin_portal                 a known shared app (and email, which it needs)
      django_superapp add-app tasks --version v0.0.9
      django_superapp add-app crm --template https://github.com/acme/django-superapp-crm --data use_celery=true
    """
    if not name.isidentifier():
        raise click.BadParameter(f"'{name}' isn't a valid Python package name (letters, digits, _).", param_hint="NAME")
    template = template or known_apps().get(name) or default_app_template()
    if not template:
        raise click.ClickException("No app template configured: pass --template <git URL or path>.")
    project = project_dir or find_project_root(Path.cwd())
    if project is None:
        raise click.ClickException(
            "Run this inside a project (a folder with manage.py or superapp/), or use --project."
        )
    target = project / "superapp" / "apps" / name
    if target.exists():
        raise click.ClickException(f"{target} exists already. For a newer version: django_superapp update {target}")
    data = {"app_name": name, **parse_data(data_values)}
    required = required_apps_to_add(name, project)
    tracked = []
    for app, why in required:
        click.echo(why)
        tracked.append(copy_app(app, known_apps()[app], None, {"app_name": app}, project))
    tracked.append(copy_app(name, template, ref, data, project))
    added = [name, *(app for app, _ in required)]
    message = f"feat: add the {name} app" if len(added) == 1 else f"feat: add the {and_list(added)} apps"
    hint = f"  # include {ANSWERS_FILE} for updates" if any(tracked) else ""
    click.echo(f'  git add -A && git commit -m "{message}"{hint}')


def and_list(names: List[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def required_apps_to_add(name: str, project: Path) -> List[Tuple[str, str]]:
    """(app, why) for each app NAME needs, directly or through other apps, that the project doesn't have yet, in the
    order to add them (required apps first). Fails before anything is copied when one isn't a known app."""
    apps = known_app_entries()
    chain = requires.install_order(apps, [name])
    found = []
    for app in requires.missing_for(apps, project, name):
        needers = requires.required_by(apps, app, chain)
        verb = "requires" if len(needers) == 1 else "require"
        if app not in apps:
            raise click.ClickException(f"{and_list(needers)} {verb} {app}, which isn't a known app.")
        found.append((app, f"{and_list(needers)} {verb} {app}, which this project doesn't have yet: adding it first."))
    return found


def copy_app(name: str, template: str, ref: Optional[str], data: dict, project: Path) -> bool:
    """Copy an app template into superapp/apps/NAME and print what to do next, except the commit.

    Returns whether the copy can be updated later (it has a .copier-answers.yml)."""
    from copier import run_copy

    target = project / "superapp" / "apps" / name
    try:
        run_copy(template, str(target), data=data, vcs_ref=ref, quiet=True, defaults=not sys.stdin.isatty())
    except Exception as e:
        raise copier_error(e) from e
    answers = read_answers(target)
    rel = os.path.relpath(target, Path.cwd())
    project_generated = migrations.is_project_generated(target)
    if project_generated:
        # The template should exclude them already; a project-generated app never starts with someone else's chain.
        removed = migrations.restore(migrations.Snapshot(target))
        if removed:
            click.echo(f"Left out the template's migration files (the project generates them): {', '.join(removed)}")
    if answers:
        click.echo(f"Added {rel} from {template} ({answers.get('_commit', '?')}).")
    else:
        click.echo(
            f"Created {rel} from {template}. It is your project's own app: no {ANSWERS_FILE}, so "
            "`django_superapp update --all` leaves it alone."
        )
    checklist = readme_checklist(target / "README.md")
    if checklist:
        click.echo(f"Next (from {rel}/README.md, After creating this app):")
        for line in checklist:
            click.echo(f"  {line}" if line else "")
    else:
        click.echo(
            "Next:\n"
            f"  read {rel}/README.md (settings it reads, apps it needs)\n"
            "  make start-docker                          # installs its requirements.txt\n"
            "  make makemigrations && make migrate\n"
            "  docker-compose exec web python manage.py check\n"
            f"  docker-compose exec web python manage.py test superapp.apps.{name}"
        )
    if project_generated:
        for line in migrations.project_generated_notice(target, project, rel):
            click.echo(f"  {line}")
    return bool(answers)


# ---------------------------------------------------------------------------------------------------------------------
# update


def version_key(version: str):
    from packaging.version import InvalidVersion, Version  # packaging comes with copier

    try:
        return Version(version.lstrip("vV"))
    except InvalidVersion:
        return None


def describe_beyond_tag(version: str) -> bool:
    """`git describe` output past a tag ("v0.2.0-3-gabc1234"): the copy has unreleased changes too."""
    return bool(re.search(r"-\d+-g[0-9a-f]+$", version))


def in_range(label: str, old: str, new: str) -> bool:
    """Whether a changelog version is newer than `old` and not newer than `new` (PEP 440 comparison)."""
    old_key, new_key, key = version_key(old.split("-")[0]), version_key(new.split("-")[0]), version_key(label)
    if label.lower() == "unreleased":
        return new_key is None or describe_beyond_tag(new)
    if key is None:
        return False
    return (old_key is None or key > old_key) and (new_key is None or key <= new_key)


def upgrade_notes(lines: List[str]) -> List[str]:
    """Bullet lines under "Upgrade notes" headings (## or ###), skipping "- None" and "- TODO" placeholders."""
    notes, inside = [], False
    for line in lines:
        heading = re.match(r"^#{1,4}\s+(.+?)\s*$", line)  # a version title (#) ends the notes too
        if heading:
            inside = heading.group(1).strip().lower() == "upgrade notes"
        elif inside and line.strip() and not line.strip().lower().startswith(("- none", "- todo")):
            notes.append(line)
    return notes


def changelog_between(text: str, old: str, new: str) -> Tuple[List[str], List[str]]:
    """Single-file CHANGELOG.md (Keep a Changelog): the sections newer than `old` up to `new`, and their Upgrade notes.

    Versions are compared as PEP 440 versions ("v0.2.0" and "[0.2.0]" match). [Unreleased] is included when `new`
    isn't a version (a branch) or is past the newest tag.
    """
    sections: List[Tuple[str, List[str]]] = []
    for line in text.splitlines():
        if line.startswith("## "):
            sections.append((line, []))
        elif sections:
            sections[-1][1].append(line)
    picked: List[str] = []
    for heading, body in sections:
        match = re.match(r"^##\s*\[?([^\]\s]+)\]?", heading)
        if match and in_range(match.group(1), old, new):
            picked += [heading, *body]
    while picked and not picked[-1].strip():
        picked.pop()
    return picked, upgrade_notes(picked)


def changelog_folder_between(folder: Path, old: str, new: str) -> Tuple[List[str], List[str]]:
    """changelog/ folder: one file per version (`# vX.Y.Z - date (#PR)`, then `## Added`, ..., `## Upgrade notes`),
    plus changelog/unreleased/*.md. Returns the files newer than `old` up to `new`, newest first, and their notes."""
    versions: List[Tuple[object, str, List[str]]] = []
    for path in folder.glob("*.md"):
        lines = path.read_text(errors="ignore").splitlines()
        title = next((line for line in lines if line.startswith("# ")), "")
        match = re.match(r"^#\s*\[?v?(\d+\.\d+\.\d+[^\]\s]*)", title) or re.match(
            r"^v?(\d+)[.-](\d+)[.-](\d+)", path.stem
        )
        if not match:
            continue
        label = match.group(1) if match.lastindex == 1 else ".".join(match.groups()[:3])
        if in_range(label, old, new):
            versions.append((version_key(label), title or f"# v{label}", [line for line in lines if line != title]))
    picked: List[str] = []
    unreleased = sorted((folder / "unreleased").glob("*.md")) if (folder / "unreleased").is_dir() else []
    if unreleased and in_range("unreleased", old, new):
        picked.append("# Unreleased")
        for path in unreleased:
            picked += path.read_text(errors="ignore").strip().splitlines() + [""]
    for _, title, body in sorted(versions, key=lambda v: v[0], reverse=True):
        picked += [title, *body]
    while picked and not picked[-1].strip():
        picked.pop()
    return picked, upgrade_notes(picked)


def changelog_in(root: Path, old: str, new: str) -> Optional[Tuple[str, List[str], List[str]]]:
    """The changes between two versions from a template checkout (or a copy): the changelog/ folder, else the old
    single CHANGELOG.md. None when there is neither. Returns (where it came from, lines, upgrade notes)."""
    folder = root / "changelog"
    if folder.is_dir() and any(folder.glob("*.md")):
        lines, notes = changelog_folder_between(folder, old, new)
        return "changelog/", lines, notes
    single = root / "CHANGELOG.md"
    if single.is_file():
        lines, notes = changelog_between(single.read_text(errors="ignore"), old, new)
        return "CHANGELOG.md", lines, notes
    return None


@contextlib.contextmanager
def template_checkout(src_path: str, version: str) -> Iterator[Optional[Path]]:
    """A temporary clone of the template at `version` (what copier just used); None when it can't be cloned."""
    with tempfile.TemporaryDirectory(prefix="superapp-template-") as tmp:
        clone = Path(tmp) / "template"
        url = src_path[4:] if src_path.startswith("git+") else src_path
        if url.startswith(("gh:", "gl:")):
            url = f"https://{'github' if url.startswith('gh:') else 'gitlab'}.com/{url[3:]}.git"
        ref = re.search(r"-g([0-9a-f]{7,40})$", version)
        if (
            not src_path
            or git(["clone", "--quiet", url, str(clone)], Path(tmp)).returncode != 0
            or git(["checkout", "--quiet", ref.group(1) if ref else version], clone).returncode != 0
        ):
            yield None
        else:
            yield clone


def template_changelog(
    src_path: str, old: str, new: str, checkout: Optional[Path] = None
) -> Optional[Tuple[str, List[str], List[str]]]:
    """Read the template's changelog at the new version (what copier just used) from the repository root.

    Projects' copies may not contain the template's changelog (the default project excludes it), so the template
    itself is the source: `checkout` when given, else a fresh clone. None when it can't be cloned or has no changelog.
    """
    if checkout is not None:
        return changelog_in(checkout, old, new)
    with template_checkout(src_path, new) as clone:
        return changelog_in(clone, old, new) if clone is not None else None


def conflicts_in(target: Path) -> Tuple[List[str], List[str]]:
    """Files with copier's inline conflict markers, and .rej files, under `target`."""
    status = git(["status", "--porcelain", "--untracked-files=all", "--", "."], target).stdout.splitlines()
    top = git(["rev-parse", "--show-toplevel"], target).stdout.strip() or str(target)
    marked, rejected = [], []
    for line in status:
        path = line[3:].strip().strip('"')
        full = f"{top}/{path}"
        if path.endswith(".rej"):
            rejected.append(path)
            continue
        try:
            text = Path(full).read_text(errors="ignore")
        except OSError:
            continue
        if re.search(r"^<{7} ", text, re.M) and re.search(r"^>{7} ", text, re.M):
            marked.append(path)
    return marked, rejected


def update_one(target: Path, to: Optional[str], conflict: str) -> Tuple[str, str, bool]:
    """Update one copy. Returns (old version, new version, clean).

    A project-generated app's migrations/ (superapp.yml after the update) is put back exactly as it was before.
    """
    from copier import run_update

    old = str(read_answers(target).get("_commit", "?"))
    before = migrations.snapshot(target)
    noise = io.StringIO()
    try:
        with contextlib.redirect_stderr(noise):
            run_update(
                str(target),
                vcs_ref=to,
                overwrite=True,
                unsafe=True,
                defaults=True,
                skip_answered=True,
                quiet=True,
                conflict=conflict,
            )
    except Exception as e:  # "Destination repository is dirty", not a git repository, unknown version, ...
        raise copier_error(e) from e
    finally:
        for line in noise.getvalue().splitlines():
            # copier prints this when newer git rejects --inter-hunk-context=-1; it then retries, so it's only noise.
            if line.strip() and "Make sure Git >= 2.24" not in line:
                click.echo(line, err=True)
    new = str(read_answers(target).get("_commit", "?"))
    if migrations.is_project_generated(target):
        kept = migrations.restore(before)
        if kept:
            rel = os.path.relpath(target, Path.cwd())
            click.echo(f"{rel}: kept the project's migrations as they were ({', '.join(kept)}).")
    marked, rejected = conflicts_in(target)
    return old, new, not (marked or rejected)


def report_update(target: Path, old: str, new: str) -> bool:
    """Print the versions, the changelog and the upgrade notes, then what the app's migrations need.

    Returns whether the project has to run makemigrations for this copy (a project-generated app was updated)."""
    rel = os.path.relpath(target, Path.cwd())
    name = rel if rel != "." else "project"
    if old == new:
        click.echo(f"{name}: already at {new}.")
        return False
    click.echo(click.style(f"{name}: {old} -> {new}", bold=True))
    src_path = str(read_answers(target).get("_src_path", ""))
    with template_checkout(src_path, new) as checkout:
        report_changes(target, old, new, src_path, checkout)
        kind = migrations.migrations_kind(target)
        project = find_project_root(target.parent)
        if kind == migrations.PROJECT:
            for line in migrations.project_generated_notice(target, project, name):
                click.echo(line)
            return True
        if kind == migrations.SHIPPED and checkout is not None:
            shipped = migrations.template_migrations(checkout)
            for line in migrations.shipped_chain_notice(target, project, name, shipped, src_path, new):
                click.echo(line)
    return False


def report_changes(target: Path, old: str, new: str, src_path: str, checkout: Optional[Path]) -> None:
    found = template_changelog(src_path, old, new, checkout) if src_path else None
    origin = "the template"
    if found is None:
        found, origin = changelog_in(target, old, new), "this copy"
    if found is None:
        click.echo("  The template has no changelog; check its README for upgrade steps.")
        return
    where, lines, notes = found
    if lines:
        click.echo(f"  Changes {old} -> {new} ({where} of {origin}):")
        for line in lines:
            click.echo(f"    {line}" if line else "")
    else:
        click.echo(f"  The changelog of {origin} has no entries between {old} and {new}.")
    if notes:
        click.echo(click.style("  Upgrade notes - do these by hand:", fg="yellow", bold=True))
        for line in notes:
            click.echo(f"    {line.strip()}")


def conflict_help(target: Path, marked: List[str], rejected: List[str], retry: str) -> str:
    lines = [f"Conflicts in {os.path.relpath(target, Path.cwd())}: the template and your copy changed the same lines."]
    if marked:
        lines.append("  Files with <<<<<<< / >>>>>>> markers (keep the right side, delete the markers):")
        lines += [f"    {path}" for path in marked]
    if rejected:
        lines.append("  .rej files (changes that didn't apply; apply them by hand, then delete the .rej file):")
        lines += [f"    {path}" for path in rejected]
    lines += [
        "  Then: git diff --check (no markers left), run your checks, git add -A && git commit.",
        "  Prefer the template's side and move your change to a setting, so the next update doesn't conflict again.",
        f"  Retry or continue: {retry}",
    ]
    return "\n".join(lines)


def copies_in(project: Path) -> List[Path]:
    """The project root (if it was made from a template) and every app with a .copier-answers.yml."""
    found = [project] if (project / ANSWERS_FILE).is_file() else []
    apps = project / "superapp" / "apps"
    if apps.is_dir():
        found += sorted(p.parent for p in apps.glob(f"*/{ANSWERS_FILE}"))
    return found


@click.command("update", short_help="Update a project or app to a newer template version.")
@click.argument("target", required=False, type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--all", "update_all", is_flag=True, help="Update the project root and every app, one at a time.")
@click.option("--to", "to", metavar="VERSION", help="Version to update to: a tag or a branch. Default: the newest tag.")
@click.option(
    "--conflict",
    type=click.Choice(["inline", "rej"]),
    default="inline",
    show_default=True,
    help="How conflicts are written: markers inside the files, or separate .rej files.",
)
def update(target, update_all, to, conflict):
    """Update a project or app to a newer version of its template.

    Merges the template's changes since the version in TARGET/.copier-answers.yml into your copy and keeps your own
    edits. Shows which version it moves from and to, then prints the template's changes in between (its
    changelog/vX.Y.Z.md files, read from the template itself), with the Upgrade notes you have to do by hand
    (settings, migrations, files to delete). TARGET defaults to the current folder.

    Migrations follow the app's superapp.yml. `migrations: shipped`: the app's migration files are updated like any
    other file; a copy that still has a chain of its own gets the one-time steps to switch to the app's. `migrations:
    project`: the project generates and owns them, so migrations/ stays exactly as it was and the update says to run
    `make makemigrations` (it never runs it for you: that happens in the project's Docker setup).

    The git tree must be clean. A single update leaves its changes uncommitted for you to review. --all updates the
    project root and then each app in superapp/apps, committing each update on its own ("Update <name> from <old> to
    <new>"), and stops at the first conflict with what to do next.

    Afterwards it warns, without failing, about an updated app that requires another app (`requires` in
    superapp_templates.json) the project doesn't have, with the add-app command that adds it. --all, or an update of
    the project root, checks every app.

    \b
    Examples:
      django_superapp update superapp/apps/admin_portal
      django_superapp update --all
      django_superapp update superapp/apps/tasks --to v0.0.9
    """
    if update_all and target is not None:
        raise click.UsageError("Use either TARGET or --all.")
    if not update_all:
        target = (target or Path(".")).resolve()
        if not (target / ANSWERS_FILE).is_file():
            raise click.ClickException(f"{target} has no {ANSWERS_FILE}: it wasn't made from a template.")
        old, new, clean = update_one(target, to, conflict)
        needs_migrations = report_update(target, old, new)
        if not clean:
            marked, rejected = conflicts_in(target)
            click.echo(conflict_help(target, marked, rejected, f"django_superapp update {target}"), err=True)
            raise SystemExit(1)
        if old != new:
            click.echo("Review the changes (git diff), run your checks, then commit this update on its own.")
            if needs_migrations:
                click.echo("Commit the migrations you generate for it in the same commit or right after.")
        project = find_project_root(target)
        warn_about_missing_requirements(project, apps_of(target, project))
        return

    if to:
        raise click.UsageError("--to applies to one copy; use it with TARGET, not --all.")
    project = find_project_root(Path.cwd())
    if project is None:
        raise click.ClickException("Run --all inside a project (a folder with manage.py or superapp/).")
    targets = copies_in(project)
    if not targets:
        raise click.ClickException(f"Nothing to update: no {ANSWERS_FILE} in {project} or its apps.")
    generate = []
    for index, copy in enumerate(targets):
        old, new, clean = update_one(copy, None, conflict)
        if report_update(copy, old, new):
            generate.append(copy.name)
        if not clean:
            rest = " ".join(os.path.relpath(t, Path.cwd()) for t in targets[index + 1 :])
            retry = "django_superapp update --all (after committing)"
            if rest:
                retry += f"; or one by one: django_superapp update {rest.split()[0]}"
            marked, rejected = conflicts_in(copy)
            click.echo(conflict_help(copy, marked, rejected, retry), err=True)
            raise SystemExit(1)
        if old != new:
            name = "project" if copy == project else copy.name
            git(["add", "-A", "--", str(copy)], project, check=True)
            git(["commit", "-q", "-m", f"Update {name} from {old} to {new}"], project, check=True)
    click.echo("All copies are up to date. Each update is its own commit: review them with git log -p.")
    if generate:
        click.echo(
            click.style("Next: ", bold=True)
            + f"{migrations.makemigrations_command(project, ' '.join(generate))}, then make migrate - "
            f"{', '.join(generate)} generate their migrations in this project (superapp.yml). Commit them."
        )
    warn_about_missing_requirements(project, requires.installed_apps(project))


def apps_of(target: Path, project: Optional[Path]) -> List[str]:
    """The app `target` is (superapp/apps/<name>), else every app of the project (`target` is the project root)."""
    if project is None:
        return []
    if target.parent == project / "superapp" / "apps":
        return [target.name]
    return requires.installed_apps(project)


def warn_about_missing_requirements(project: Optional[Path], names: List[str]) -> None:
    """Warn, without failing, about each app of `names` whose required app the project doesn't have."""
    if project is None:
        return
    for app, required in requires.missing_requirements(known_app_entries(), project, names):
        click.secho(
            f"Warning: {app} requires {required}, which this project doesn't have. "
            f"Add it: {add_app_command(project, required)}",
            fg="yellow",
            err=True,
        )


def add_app_command(project: Path, name: str) -> str:
    """`django_superapp add-app NAME`, with --project when the current folder isn't inside the project."""
    here = Path.cwd().resolve()
    if project.resolve() in (here, *here.parents):
        return f"django_superapp add-app {name}"
    return f"django_superapp add-app {name} --project {os.path.relpath(project.resolve(), here)}"
