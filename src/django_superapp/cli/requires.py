"""Apps that need other apps: the `requires` list of a known app in superapp_templates.json.

    "admin_portal": {"name": "Admin Portal", "repo": "...", "requires": ["email"]}

An app is present in a project when its folder superapp/apps/<name> exists: apps import each other by that name.
`add-app` adds an app's missing required apps first (required apps before the apps that need them, each once),
`update` warns about an installed app whose required app is missing, and `new-project` suggests the required apps
together with the apps a project starts with. Every required app must be a known app, and no app may come back to
itself through its requirements (`manifest_problems`, checked by the tests), except two apps that list each other:
such a pair always comes together, and adding either one adds the other first.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, List, Sequence, Tuple


def requirements(apps: dict, name: str) -> List[str]:
    """The apps `name` requires directly, as listed in its entry (none for an unknown app)."""
    return list(apps.get(name, {}).get("requires", []))


def install_order(apps: dict, names: Iterable[str]) -> List[str]:
    """`names` and every app they require, each once, required apps before the apps that need them.

    A cycle doesn't loop: an app already visited isn't visited again."""
    order: List[str] = []
    seen = set()

    def visit(name: str) -> None:
        if name in seen:
            return
        seen.add(name)
        for required in requirements(apps, name):
            visit(required)
        order.append(name)

    for name in names:
        visit(name)
    return order


def required_by(apps: dict, name: str, among: Iterable[str]) -> List[str]:
    """The apps of `among` that require `name` directly."""
    return [app for app in among if name in requirements(apps, app)]


def is_present(project: Path, name: str) -> bool:
    return (project / "superapp" / "apps" / name).exists()


def installed_apps(project: Path) -> List[str]:
    """The app folders in the project's superapp/apps/ (not __pycache__ or other private folders)."""
    folder = project / "superapp" / "apps"
    if not folder.is_dir():
        return []
    return sorted(p.name for p in folder.iterdir() if p.is_dir() and p.name.isidentifier() and p.name[0] != "_")


def missing_for(apps: dict, project: Path, name: str) -> List[str]:
    """The apps `name` needs, directly or through others, that the project doesn't have, in the order to add them."""
    needed = install_order(apps, [name])[:-1]  # `name` itself comes last
    return [app for app in needed if not is_present(project, app)]


def missing_requirements(apps: dict, project: Path, names: Sequence[str]) -> List[Tuple[str, str]]:
    """(app, required app) for every app of `names` whose direct requirement the project doesn't have."""
    return [
        (name, required) for name in names for required in requirements(apps, name) if not is_present(project, required)
    ]


def cycle_from(apps: dict, name: str, path: Tuple[str, ...] = ()) -> List[str]:
    """The first chain of requirements from `name` that comes back to an app on it ([a, b, c, a]); [] when none does.

    Two apps that list each other ([a, b, a]) are a pair that always comes together, not a cycle; an app that
    requires itself ([a, a]) is one."""
    if name in path:
        cycle = [*path[path.index(name) :], name]
        return [] if len(cycle) == 3 else cycle
    for required in requirements(apps, name):
        cycle = cycle_from(apps, required, (*path, name))
        if cycle:
            return cycle
    return []


def manifest_problems(apps: dict) -> List[str]:
    """What is wrong with the `requires` lists of `apps` (known apps): unknown required apps, and cycles."""
    problems = [
        f"{name} requires {required!r}, which isn't a known app"
        for name in apps
        for required in requirements(apps, name)
        if required not in apps
    ]
    cycles = {}
    for name in apps:
        cycle = cycle_from(apps, name)
        if cycle:
            cycles.setdefault(frozenset(cycle), " -> ".join(cycle))
    return problems + [f"requirements go round in a cycle: {cycle}" for cycle in cycles.values()]
