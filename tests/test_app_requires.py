"""Apps that require other apps (`requires` in superapp_templates.json): the manifest, add-app, update, new-project."""

import json
import os
import subprocess

import pytest
from click.testing import CliRunner

from django_superapp.cli import requires, templates
from django_superapp.cli.main import cli


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def run(*args, cwd):
    old = os.getcwd()
    os.chdir(cwd)
    try:
        return CliRunner().invoke(cli, list(args))
    finally:
        os.chdir(old)


# ---------------------------------------------------------------------------------------------------------------------
# The manifest


def test_every_required_app_is_a_known_app_and_none_comes_back_to_itself():
    assert requires.manifest_problems(templates.known_app_entries()) == []


def test_the_admin_portal_and_email_need_each_other_and_backups_needs_tasks():
    apps = templates.known_app_entries()
    assert requires.requirements(apps, "admin_portal") == ["email"]
    assert requires.requirements(apps, "email") == ["admin_portal"]  # not tasks: its docs say what needs tasks
    assert requires.requirements(apps, "backups") == ["tasks"]


@pytest.mark.parametrize(
    "name, copied", [("email", ["admin_portal", "email"]), ("admin_portal", ["email", "admin_portal"])]
)
def test_adding_the_admin_portal_or_email_copies_both_once(project, monkeypatch, name, copied):
    calls = []
    monkeypatch.setattr("copier.run_copy", lambda src, dst, **kw: calls.append(os.path.basename(dst)))
    result = run("add-app", name, cwd=project)
    assert result.exit_code == 0, result.output
    assert calls == copied


def test_manifest_problems_name_unknown_apps_and_cycles():
    apps = {
        "portal": {"requires": ["mail", "ghost"]},
        "mail": {"requires": ["queue"]},
        "queue": {"requires": ["portal"]},
        "solo": {},
    }
    assert requires.manifest_problems(apps) == [
        "portal requires 'ghost', which isn't a known app",
        "requirements go round in a cycle: portal -> mail -> queue -> portal",
    ]


def test_two_apps_may_require_each_other_but_no_app_itself_or_a_longer_cycle():
    pair = {"portal": {"requires": ["mail"]}, "mail": {"requires": ["portal"]}}
    assert requires.manifest_problems(pair) == []
    assert requires.manifest_problems({"solo": {"requires": ["solo"]}}) == [
        "requirements go round in a cycle: solo -> solo"
    ]
    through_the_pair = {**pair, "mail": {"requires": ["portal", "queue"]}, "queue": {"requires": ["portal"]}}
    assert requires.manifest_problems(through_the_pair) == [
        "requirements go round in a cycle: portal -> mail -> queue -> portal"
    ]


def test_install_order_puts_required_apps_first_each_once_even_in_a_cycle():
    apps = {"portal": {"requires": ["mail", "queue"]}, "mail": {"requires": ["queue"]}, "queue": {}}
    assert requires.install_order(apps, ["portal"]) == ["queue", "mail", "portal"]
    assert requires.install_order(apps, ["portal", "mail", "other"]) == ["queue", "mail", "portal", "other"]
    looping = {"a": {"requires": ["b"]}, "b": {"requires": ["a"]}}
    assert requires.install_order(looping, ["a"]) == ["b", "a"]


# ---------------------------------------------------------------------------------------------------------------------
# add-app


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "my_superapp"
    (root / "superapp" / "apps").mkdir(parents=True)
    (root / "manage.py").write_text("")
    git("init", "-q", "-b", "main", cwd=root)
    git("add", "-A", cwd=root)
    git("commit", "-q", "-m", "chore: create project", cwd=root)
    return root


@pytest.fixture
def manifest(make_template, tmp_path, monkeypatch):
    """Known apps portal -> mail -> queue (and solo), each a local template at v0.1.0."""

    def app(name, requires=()):
        template = make_template(f"{name}-template", {"settings.py": f"NAME = {name!r}\n"})
        template.release("v0.1.0")
        return {"name": name.title(), "repo": str(template.bare), "branch": "main", "requires": list(requires)}

    apps = {
        "portal": app("portal", ["mail"]),
        "mail": app("mail", ["queue"]),
        "queue": app("queue"),
        "solo": app("solo"),
    }
    path = tmp_path / "superapp_templates.json"
    path.write_text(json.dumps({"projects": {}, "apps": apps}))
    monkeypatch.setattr(templates, "TEMPLATES_FILE", path)
    return apps


def apps_in(project):
    return requires.installed_apps(project)


def test_installed_apps_are_the_app_folders(project):
    apps = project / "superapp" / "apps"
    for name in ("billing", "__pycache__", ".idea", "not-an-app"):
        (apps / name).mkdir()
    (apps / "__init__.py").write_text("")
    assert apps_in(project) == ["billing"]


def test_add_app_adds_the_required_apps_first_and_says_why(project, manifest):
    result = run("add-app", "portal", cwd=project)
    assert result.exit_code == 0, result.output
    assert apps_in(project) == ["mail", "portal", "queue"]
    lines = result.output.splitlines()
    order = [
        "mail requires queue, which this project doesn't have yet: adding it first.",
        f"Added superapp/apps/queue from {manifest['queue']['repo']} (v0.1.0).",
        "portal requires mail, which this project doesn't have yet: adding it first.",
        f"Added superapp/apps/mail from {manifest['mail']['repo']} (v0.1.0).",
        f"Added superapp/apps/portal from {manifest['portal']['repo']} (v0.1.0).",
    ]
    assert [lines.index(line) for line in order] == sorted(lines.index(line) for line in order)
    assert lines[-1] == (
        '  git add -A && git commit -m "feat: add the portal, queue and mail apps"  # include .copier-answers.yml for '
        "updates"
    )
    for name in ("queue", "mail", "portal"):
        assert "_commit: v0.1.0" in (project / "superapp" / "apps" / name / ".copier-answers.yml").read_text()


def test_add_app_adds_only_the_required_apps_the_project_lacks(project, manifest):
    (project / "superapp" / "apps" / "mail").mkdir()  # present, but what it requires isn't
    result = run("add-app", "portal", cwd=project)
    assert result.exit_code == 0, result.output
    assert apps_in(project) == ["mail", "portal", "queue"]
    assert "mail requires queue" in result.output and "portal requires mail" not in result.output

    plain = run("add-app", "solo", cwd=project)
    assert "requires" not in plain.output
    assert plain.output.splitlines()[-1].startswith('  git add -A && git commit -m "feat: add the solo app"')


def test_add_app_checks_the_app_itself_before_adding_anything(project, manifest):
    (project / "superapp" / "apps" / "portal").mkdir()
    result = run("add-app", "portal", cwd=project)
    assert result.exit_code == 1 and "exists already" in result.output
    assert apps_in(project) == ["portal"]


def test_add_app_refuses_a_required_app_it_has_no_template_for(project, manifest):
    manifest["mail"]["requires"] = ["ghost"]
    templates.TEMPLATES_FILE.write_text(json.dumps({"projects": {}, "apps": manifest}))
    result = run("add-app", "portal", cwd=project)
    assert result.exit_code == 1
    assert "mail requires ghost, which isn't a known app." in result.output
    assert apps_in(project) == []


def test_template_options_apply_to_the_app_only(project, manifest, make_template):
    fork = make_template("portal-fork", {"settings.py": "NAME = 'fork'\n"})
    fork.release("v9.0.0")
    result = run("add-app", "portal", "--template", str(fork.bare), "--version", "v9.0.0", cwd=project)
    assert result.exit_code == 0, result.output
    apps = project / "superapp" / "apps"
    assert (apps / "portal" / "settings.py").read_text() == "NAME = 'fork'\n"
    assert "_commit: v0.1.0" in (apps / "mail" / ".copier-answers.yml").read_text()


# ---------------------------------------------------------------------------------------------------------------------
# update


@pytest.fixture
def portal_without_mail(project, manifest):
    """A project whose portal lost the mail app it requires (queue, which mail requires, is still there)."""
    assert run("add-app", "portal", cwd=project).exit_code == 0
    git("add", "-A", cwd=project)
    git("commit", "-q", "-m", "feat: add the portal, queue and mail apps", cwd=project)
    git("rm", "-rq", "superapp/apps/mail", cwd=project)
    git("commit", "-q", "-m", "remove: mail", cwd=project)
    return project


def test_update_warns_about_a_missing_required_app_without_failing(portal_without_mail, tmp_path):
    project = portal_without_mail
    result = run("update", "superapp/apps/portal", cwd=project)
    assert result.exit_code == 0, result.output
    assert "already at v0.1.0" in result.output
    assert (
        "Warning: portal requires mail, which this project doesn't have. Add it: django_superapp add-app mail"
        in result.output
    )
    queue = run("update", "superapp/apps/queue", cwd=project)
    assert queue.exit_code == 0 and "Warning" not in queue.output

    outside = run("update", str(project / "superapp" / "apps" / "portal"), cwd=tmp_path)
    assert "Add it: django_superapp add-app mail --project my_superapp" in outside.output


def test_update_all_warns_about_every_app(portal_without_mail, manifest):
    project = portal_without_mail
    manifest["queue"]["requires"] = ["solo"]
    templates.TEMPLATES_FILE.write_text(json.dumps({"projects": {}, "apps": manifest}))
    result = run("update", "--all", cwd=project / "superapp")
    assert result.exit_code == 0, result.output
    assert "All copies are up to date" in result.output
    warnings = [line for line in result.output.splitlines() if line.startswith("Warning:")]
    assert warnings == [
        "Warning: portal requires mail, which this project doesn't have. Add it: django_superapp add-app mail",
        "Warning: queue requires solo, which this project doesn't have. Add it: django_superapp add-app solo",
    ]


# ---------------------------------------------------------------------------------------------------------------------
# new-project


def test_new_project_suggests_one_add_app_per_starter_app_with_what_it_adds(make_template, tmp_path):
    template = make_template("project-template", {"manage.py": "", "superapp/apps/__init__.py": ""})
    template.release("v0.1.0")
    result = run("new-project", "p", "--template", str(template.bare), cwd=tmp_path)
    assert result.exit_code == 0, result.output
    lines = [line.strip() for line in result.output.splitlines() if "add-app" in line]
    assert lines == [
        "django_superapp add-app admin_portal   # also adds email, which it needs",
        "django_superapp add-app authentication",
    ]


# ---------------------------------------------------------------------------------------------------------------------
# Two apps that require each other


@pytest.fixture
def mutual(manifest):
    """portal and mail require each other; mail also requires queue."""
    manifest["mail"]["requires"] = ["queue", "portal"]
    templates.TEMPLATES_FILE.write_text(json.dumps({"projects": {}, "apps": manifest}))
    return manifest


def test_adding_either_app_of_a_pair_adds_the_other_first_once(project, mutual):
    result = run("add-app", "mail", cwd=project)
    assert result.exit_code == 0, result.output
    assert apps_in(project) == ["mail", "portal", "queue"]
    added = [line.split()[1] for line in result.output.splitlines() if line.startswith("Added ")]
    assert added == ["superapp/apps/queue", "superapp/apps/portal", "superapp/apps/mail"]
    assert "mail requires portal, which this project doesn't have yet: adding it first." in result.output

    other = project.parent / "other"
    (other / "superapp" / "apps").mkdir(parents=True)
    (other / "manage.py").write_text("")
    result = run("add-app", "portal", cwd=other)
    added = [line.split()[1] for line in result.output.splitlines() if line.startswith("Added ")]
    assert added == ["superapp/apps/queue", "superapp/apps/mail", "superapp/apps/portal"]


def test_update_warns_when_either_app_of_a_pair_is_missing(project, mutual):
    assert run("add-app", "portal", cwd=project).exit_code == 0
    git("add", "-A", cwd=project)
    git("commit", "-q", "-m", "feat: add the portal, queue and mail apps", cwd=project)

    git("rm", "-rq", "superapp/apps/portal", cwd=project)
    git("commit", "-q", "-m", "remove: portal", cwd=project)
    result = run("update", "superapp/apps/mail", cwd=project)
    assert result.exit_code == 0, result.output
    assert "Warning: mail requires portal, which this project doesn't have. Add it: django_superapp add-app portal" in (
        result.output
    )

    git("revert", "--no-edit", "HEAD", cwd=project)
    git("rm", "-rq", "superapp/apps/mail", cwd=project)
    git("commit", "-q", "-m", "remove: mail", cwd=project)
    result = run("update", "superapp/apps/portal", cwd=project)
    assert result.exit_code == 0, result.output
    assert "Warning: portal requires mail, which this project doesn't have. Add it: django_superapp add-app mail" in (
        result.output
    )
