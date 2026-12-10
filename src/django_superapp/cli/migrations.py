"""Who owns a shared app's migrations: the app ("shipped") or the project that uses it ("project").

Every shared app declares it in `superapp.yml` at the app's root, which is copied into projects with the app:

    migrations: shipped   # the models don't depend on the project: the app ships its migrations, projects apply them
    migrations: project   # the models depend on the project (a foreign key to a model the project configures, fields
                          # that exist only with another app installed, choices from settings): the app ships none,
                          # the project generates them with makemigrations and commits them

A project-generated app's template also lists `migrations/*` and `!migrations/__init__.py` in its copier.yml
`_exclude`, so copier never adds, changes or deletes the project's migration files, on the first copy and on every
update. `update` and `add-app` enforce the same on top of copier: whatever copier did inside migrations/ of such an
app is undone (a template that forgets the exclusion, or an older template version that still shipped files, can't
touch the project's chain). `contribute` never offers those files.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import click
import yaml

MARKER_FILE = "superapp.yml"
SHIPPED = "shipped"
PROJECT = "project"
KINDS = (SHIPPED, PROJECT)
FOLDER = "migrations"
# What a project-generated app's template may still bring into migrations/: the package marker.
TEMPLATE_FILES = ("__init__.py",)
# The copier.yml _exclude entries of a project-generated app.
COPIER_EXCLUDE = [f"{FOLDER}/*", f"!{FOLDER}/__init__.py"]


def migrations_kind(app: Path) -> Optional[str]:
    """`shipped` or `project` from the app's superapp.yml; None without a marker (or with an unknown value)."""
    path = app / MARKER_FILE
    if not path.is_file():
        return None
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except (OSError, yaml.YAMLError):
        return None
    value = str(data.get("migrations", "")).strip().lower() if isinstance(data, dict) else ""
    return value if value in KINDS else None


def is_project_generated(app: Path) -> bool:
    return migrations_kind(app) == PROJECT


def is_migration_path(path: str) -> bool:
    """A path (relative to the app) inside migrations/ other than the files a template may ship there."""
    parts = Path(path).parts
    return len(parts) >= 2 and parts[0] == FOLDER and path not in [f"{FOLDER}/{name}" for name in TEMPLATE_FILES]


def migration_files(app: Path) -> List[str]:
    """The migration modules in the app's migrations/ (file names, sorted), without __init__.py."""
    folder = app / FOLDER
    if not folder.is_dir():
        return []
    return sorted(p.name for p in folder.glob("*.py") if p.name != "__init__.py")


# ---------------------------------------------------------------------------------------------------------------------
# Keeping copier out of a project-generated app's migrations/


@dataclass
class Snapshot:
    """The files under an app's migrations/ (bytes by relative path), taken before copier runs."""

    app: Path
    files: Dict[str, bytes] = field(default_factory=dict)


def _files_under(app: Path) -> Dict[str, Path]:
    folder = app / FOLDER
    if not folder.is_dir():
        return {}
    found = {}
    for path in folder.rglob("*"):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix not in (".pyc", ".pyo"):
            found[path.relative_to(app).as_posix()] = path
    return found


def snapshot(app: Path) -> Snapshot:
    return Snapshot(app, {rel: path.read_bytes() for rel, path in _files_under(app).items()})


def restore(before: Snapshot) -> List[str]:
    """Put migrations/ back as it was in `before`: files copier added are removed (except a new __init__.py), files
    it changed or deleted come back. Returns the relative paths it touched. In a git repository the index of the
    folder is reset too, so a conflict copier left there (unmerged entries) is gone as well."""
    app, touched = before.app, []
    for rel, path in _files_under(app).items():
        if rel not in before.files and not (
            rel == f"{FOLDER}/__init__.py" and f"{FOLDER}/__init__.py" not in before.files
        ):
            path.unlink()
            touched.append(rel)
    for rel, data in before.files.items():
        path = app / rel
        if not path.is_file() or path.read_bytes() != data:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            touched.append(rel)
    if touched:
        inside = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=app, capture_output=True, text=True)
        if inside.returncode == 0 and inside.stdout.strip() == "true":
            subprocess.run(["git", "reset", "-q", "--", FOLDER], cwd=app, capture_output=True, text=True)
    return sorted(set(touched))


# ---------------------------------------------------------------------------------------------------------------------
# What to tell the user


def makemigrations_command(project: Optional[Path], app_name: str) -> str:
    """`make makemigrations` when the project's Makefile has it (it runs in Docker), else the manage.py command."""
    makefile = project / "Makefile" if project else None
    if makefile and makefile.is_file() and re.search(r"^makemigrations\s*:", makefile.read_text(errors="ignore"), re.M):
        return "make makemigrations"
    return f"python manage.py makemigrations {app_name}"


def check_command(project: Optional[Path], app_name: str) -> str:
    compose = project and any((project / name).is_file() for name in ("docker-compose.yml", "compose.yml"))
    prefix = "docker compose exec web " if compose else ""
    return f"{prefix}python manage.py makemigrations --check --dry-run {app_name}"


def project_generated_notice(app: Path, project: Optional[Path], label: str) -> List[str]:
    """After `update` or `add-app` of a project-generated app: the project creates its migrations."""
    name, own = app.name, migration_files(app)
    make = makemigrations_command(project, name)
    lines = [
        f"{label}: its migrations are this project's (superapp.yml: migrations: {PROJECT}); "
        f"{FOLDER}/ was left as it was.",
    ]
    if own:
        lines.append(f"  Create a migration for the app's model changes, if any: {make} (then make migrate).")
    else:
        lines.append(f"  It has no migrations yet: {make} creates {label}/{FOLDER}/0001_initial.py; then make migrate.")
    lines += [
        f"  Commit the new migration files with the app. Check: {check_command(project, name)}",
    ]
    return lines


def foreign_chain(app: Path, shipped: Dict[str, bytes]) -> Dict[str, List[str]]:
    """For an app that ships its migrations: the copy's migration files the app doesn't ship, and the ones whose
    content differs from the app's (a project chain made before the app shipped one)."""
    own = migration_files(app)
    extra = [name for name in own if name not in shipped]
    changed = [name for name in own if name in shipped and (app / FOLDER / name).read_bytes() != shipped[name]]
    return {"extra": extra, "changed": changed}


def shipped_chain_notice(
    app: Path, project: Optional[Path], label: str, shipped: Dict[str, bytes], src_path: str, version: str
) -> List[str]:
    """For an app that ships its migrations while the project still has a chain of its own: the one-time switch."""
    found = foreign_chain(app, shipped)
    if not (found["extra"] or found["changed"]):
        return []
    name = app.name
    last = sorted(shipped)[-1][:-3] if shipped else "zero"
    lines = [
        click.style(
            f"{label} ships its migrations (superapp.yml: migrations: {SHIPPED}), but this copy has its own:",
            fg="yellow",
            bold=True,
        )
    ]
    if found["extra"]:
        lines.append(f"  not shipped by the app: {', '.join(found['extra'])}")
    if found["changed"]:
        lines.append(f"  different from the app's: {', '.join(found['changed'])}")
    lines += [
        "  The project generated them before the app shipped migrations. Switch to the app's chain once:",
        "    1. make migrate with your current files, so the database is at the end of your own chain.",
        f"    2. Replace {label}/{FOLDER}/0*.py with the app's files (the template {src_path} at {version}, "
        f"folder {FOLDER}/): delete your own, copy the app's.",
        f"    3. Mark the app's migrations your chain already created as applied, without running them: "
        f"python manage.py migrate {name} <last one your tables already match> --fake (all of them: {last}).",
        "       Then make migrate applies the rest. Compare with python manage.py sqlmigrate when unsure.",
        f"    4. A migration of another app that depends on one of your deleted files: point it at the app's {last}.",
        f"    5. {check_command(project, name)} must be clean; commit the switch on its own.",
        "  Models changed only in this project (fields the app doesn't have) belong in a project app instead.",
    ]
    return lines


def template_migrations(checkout: Path) -> Dict[str, bytes]:
    """The migration modules a template ships (its migrations/ folder, under `_subdirectory` if set)."""
    root = checkout
    for config in ("copier.yml", "copier.yaml"):
        path = checkout / config
        if path.is_file():
            try:
                data = yaml.safe_load(path.read_text()) or {}
            except yaml.YAMLError:
                data = {}
            sub = str(data.get("_subdirectory") or "").strip("/") if isinstance(data, dict) else ""
            root = checkout / sub if sub else checkout
            break
    folder = root / FOLDER
    if not folder.is_dir():
        return {}
    return {p.name: p.read_bytes() for p in folder.glob("*.py") if p.name != "__init__.py"}
