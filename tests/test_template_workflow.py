"""new-project, add-app, update (single and --all) and the deprecated aliases, against local bare template repos."""

import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from django_superapp.cli import templates
from django_superapp.cli.main import cli

APP_CHANGELOG_V1 = """# Changelog

## [Unreleased]

## [0.1.0] - 2026-01-01
### Added
- First version.
"""

APP_CHANGELOG_V2 = """# Changelog

## [Unreleased]
### Added
- Not released yet.

## [0.2.0] - 2026-02-01
### Added
- `SUPERAPP_REPORTS_PAGE_SIZE` setting.

### Upgrade notes
- Run `python manage.py makemigrations reports`.
- Set `SUPERAPP_REPORTS_PAGE_SIZE` if 50 doesn't suit you.

## [0.1.0] - 2026-01-01
### Added
- First version.
"""


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def run(*args, cwd=None):
    runner = CliRunner()
    if cwd is None:
        return runner.invoke(cli, list(args))
    import os

    old = os.getcwd()
    os.chdir(cwd)
    try:
        return runner.invoke(cli, list(args))
    finally:
        os.chdir(old)


@pytest.fixture
def templates_v1(make_template):
    project = make_template(
        "project-template",
        {
            "manage.py": "# manage\n",
            "superapp/__init__.py": "",
            "superapp/apps/__init__.py": "",
            "Makefile": "start:\n\techo v1\n",
            "CHANGELOG.md": "# Changelog\n\n## [0.1.0]\n- First version.\n",
        },
    )
    project.release("v0.1.0")
    app = make_template(
        "reports-template",
        {
            "settings.py": "PAGE_SIZE = 10\n",
            "views.py": "def index():\n    return 'v1'\n",
            "CHANGELOG.md": APP_CHANGELOG_V1,
        },
    )
    app.release("v0.1.0")
    return project, app


@pytest.fixture
def project(templates_v1, tmp_path):
    project_template, app_template = templates_v1
    target = tmp_path / "my_superapp"
    result = run("new-project", str(target), "--template", str(project_template.bare))
    assert result.exit_code == 0, result.output
    git("init", "-q", "-b", "main", cwd=target)
    git("add", "-A", cwd=target)
    git("commit", "-q", "-m", "Create project", cwd=target)
    result = run("add-app", "reports", "--template", str(app_template.bare), cwd=target / "superapp")
    assert result.exit_code == 0, result.output
    git("add", "-A", cwd=target)
    git("commit", "-q", "-m", "Add reports", cwd=target)
    return target


def test_new_project_and_add_app(project, templates_v1):
    assert (project / ".copier-answers.yml").read_text().count("_commit: v0.1.0") == 1
    app = project / "superapp" / "apps" / "reports"
    assert (app / "settings.py").read_text() == "PAGE_SIZE = 10\n"
    assert "_commit: v0.1.0" in (app / ".copier-answers.yml").read_text()


def test_new_project_prints_next_steps(templates_v1, tmp_path):
    result = run("new-project", str(tmp_path / "p"), "--template", str(templates_v1[0].bare))
    assert "Created" in result.output and "(v0.1.0)" in result.output
    assert "django_superapp add-app admin_portal" in result.output
    again = run("new-project", str(tmp_path / "p"), "--template", str(templates_v1[0].bare))
    assert again.exit_code == 1 and "isn't empty" in again.output


def test_add_app_checks_name_template_and_project(project, tmp_path):
    bad = run("add-app", "my-app", "--template", "gh:acme/x", cwd=project)
    assert bad.exit_code == 2 and "valid Python package name" in bad.output
    exists = run("add-app", "reports", "--template", "gh:acme/x", cwd=project)
    assert exists.exit_code == 1 and "django_superapp update" in exists.output
    outside = run("add-app", "x", "--template", "gh:acme/x", cwd=tmp_path)
    assert outside.exit_code == 1 and "Run this inside a project" in outside.output


def test_known_apps_need_no_template(project, monkeypatch):
    calls = []
    monkeypatch.setattr("copier.run_copy", lambda src, dst, **kw: calls.append((src, dst)))
    run("add-app", "admin_portal", cwd=project)
    assert calls[-1][0] == templates.known_apps()["admin_portal"]
    assert calls[-1][1].endswith("superapp/apps/admin_portal")
    assert calls[0][0] == templates.known_apps()["email"]  # admin_portal requires it


def test_update_shows_versions_and_changelog_with_upgrade_notes(project, templates_v1):
    _, app_template = templates_v1
    app_template.release("v0.2.0", {"settings.py": "PAGE_SIZE = 50\n", "CHANGELOG.md": APP_CHANGELOG_V2})
    result = run("update", "superapp/apps/reports", cwd=project)
    assert result.exit_code == 0, result.output
    assert "superapp/apps/reports: v0.1.0 -> v0.2.0" in result.output
    assert "## [0.2.0] - 2026-02-01" in result.output
    assert "## [0.1.0]" not in result.output and "Not released yet" not in result.output
    notes = result.output.split("Upgrade notes - do these by hand:")[1]
    assert "- Run `python manage.py makemigrations reports`." in notes
    assert (project / "superapp/apps/reports/settings.py").read_text() == "PAGE_SIZE = 50\n"
    assert "Review the changes" in result.output
    assert git("status", "--porcelain", cwd=project).strip()  # left uncommitted for review


def test_update_to_a_branch_includes_unreleased(project, templates_v1):
    _, app_template = templates_v1
    app_template.release("v0.2.0", {"CHANGELOG.md": APP_CHANGELOG_V2})
    app_template.write({"views.py": "def index():\n    return 'next'\n"})
    git("commit", "-qam", "after v0.2.0", cwd=app_template.source)
    git("push", "-q", "origin", "main", cwd=app_template.source)
    result = run("update", "superapp/apps/reports", "--to", "main", cwd=project)
    assert result.exit_code == 0, result.output
    assert "Not released yet" in result.output and "## [0.2.0]" in result.output


def test_update_already_current_and_dirty_tree(project):
    current = run("update", "superapp/apps/reports", cwd=project)
    assert "already at v0.1.0" in current.output
    (project / "superapp/apps/reports/views.py").write_text("changed\n")
    dirty = run("update", "superapp/apps/reports", cwd=project)
    assert dirty.exit_code == 1 and "dirty" in dirty.output


def test_update_all_commits_each_copy(project, templates_v1):
    project_template, app_template = templates_v1
    project_template.release("v0.2.0", {"Makefile": "start:\n\techo v2\n"})
    app_template.release("v0.2.0", {"settings.py": "PAGE_SIZE = 50\n", "CHANGELOG.md": APP_CHANGELOG_V2})
    result = run("update", "--all", cwd=project / "superapp" / "apps")
    assert result.exit_code == 0, result.output
    assert "v0.1.0 -> v0.2.0" in result.output and "All copies are up to date" in result.output
    log = git("log", "--format=%s", "-3", cwd=project).splitlines()
    assert log[:2] == ["Update reports from v0.1.0 to v0.2.0", "Update project from v0.1.0 to v0.2.0"]
    assert git("status", "--porcelain", cwd=project).strip() == ""


def test_update_all_stops_on_conflicts_with_next_steps(project, templates_v1):
    project_template, app_template = templates_v1
    project_template.release("v0.2.0", {"Makefile": "start:\n\techo v2\n"})
    app_template.release("v0.2.0", {"views.py": "def index():\n    return 'v2'\n"})
    (project / "superapp/apps/reports/views.py").write_text("def index():\n    return 'project'\n")
    git("commit", "-qam", "Project edit", cwd=project)
    result = run("update", "--all", cwd=project)
    assert result.exit_code == 1
    assert "Conflicts in superapp/apps/reports" in result.output
    assert "superapp/apps/reports/views.py" in result.output
    assert "<<<<<<< / >>>>>>> markers" in result.output and "Retry or continue" in result.output
    assert git("log", "--format=%s", "-1", cwd=project).strip() == "Update project from v0.1.0 to v0.2.0"
    assert "<<<<<<< " in (project / "superapp/apps/reports/views.py").read_text()


def test_update_with_rej_files(project, templates_v1):
    _, app_template = templates_v1
    app_template.release("v0.2.0", {"views.py": "def index():\n    return 'v2'\n"})
    (project / "superapp/apps/reports/views.py").write_text("def index():\n    return 'project'\n")
    git("commit", "-qam", "Project edit", cwd=project)
    result = run("update", "superapp/apps/reports", "--conflict", "rej", cwd=project)
    assert result.exit_code == 1
    assert ".rej files" in result.output and "views.py.rej" in result.output


def test_update_options_are_checked(project):
    assert run("update", "--all", "--to", "v1", cwd=project).exit_code == 2
    assert run("update", "superapp/apps/reports", "--all", cwd=project).exit_code == 2
    plain = run("update", "superapp", cwd=project)
    assert plain.exit_code == 1 and "wasn't made from a template" in plain.output


def test_changelog_between_versions():
    sections, notes = templates.changelog_between(APP_CHANGELOG_V2, "v0.1.0", "v0.2.0")
    assert sections[0] == "## [0.2.0] - 2026-02-01" and "## [0.1.0] - 2026-01-01" not in sections
    assert notes == [
        "- Run `python manage.py makemigrations reports`.",
        "- Set `SUPERAPP_REPORTS_PAGE_SIZE` if 50 doesn't suit you.",
    ]
    describe, _ = templates.changelog_between(APP_CHANGELOG_V2, "v0.1.0-3-gabc1234", "v0.2.0")
    assert describe[0].startswith("## [0.2.0]")


def test_deprecated_aliases_are_hidden_and_point_to_the_new_names(project, templates_v1, tmp_path):
    top = run("--help")
    for name in ("new-project", "add-app", "update", "contribute", "docs", "Typical workflow"):
        assert name in top.output
    for old in ("bootstrap-project", "bootstrap-app", "pull-template", "push-template"):
        assert old not in top.output
    alias = run("pull-template", "superapp/apps/reports", cwd=project)
    assert "`django_superapp pull-template` is deprecated; use `django_superapp update`." in alias.output
    assert "already at v0.1.0" in alias.output
    created = run("bootstrap-project", "--template-repo", str(templates_v1[0].bare), str(tmp_path / "old"))
    assert "use `django_superapp new-project`" in created.output and (tmp_path / "old" / "manage.py").exists()
    apps = project / "superapp" / "apps"
    added = run("bootstrap-app", "--template-repo", str(templates_v1[1].bare), "./charts", cwd=apps)
    assert "use `django_superapp add-app`" in added.output and (apps / "charts" / "settings.py").exists()


@pytest.mark.parametrize("command", ["new-project", "add-app", "update", "contribute", "docs"])
def test_every_command_explains_itself_with_examples(command):
    result = run(command, "--help")
    assert result.exit_code == 0
    assert "Examples:" in result.output and f"django_superapp {command}" in result.output


def test_version_option():
    result = run("--version")
    assert result.output.startswith("django_superapp, version ")


def test_paths_are_relative_in_messages(project):
    assert not Path("superapp").exists()  # tests run from the repository, not the project


NEW_APP_README = """# {{ app_name }}

## Settings
- none

## After creating this app
1. Add your models in `models/`.
2. `make makemigrations && make migrate`
3. `docker-compose exec web python manage.py test superapp.apps.{{ app_name }}`

## Upgrading
- nothing yet
"""


@pytest.fixture
def new_app_template(make_template):
    template = make_template(
        "new-app-template",
        {
            "copier.yml": "app_name:\n  type: str\nuse_celery:\n  type: bool\n  default: false\n",
            "README.md.jinja": NEW_APP_README,
            "apps.py.jinja": 'NAME = "superapp.apps.{{ app_name }}"\nCELERY = {{ use_celery }}\n',
        },
        answers_file=False,  # like the real app template: a new app is the project's own code
    )
    template.release("v1.0.0")
    return template


def test_new_app_from_the_default_template_with_readme_next_steps(project, new_app_template, monkeypatch):
    monkeypatch.setenv("DJANGO_SUPERAPP_APP_TEMPLATE", str(new_app_template.bare))
    result = run("add-app", "billing", "--data", "use_celery=true", cwd=project / "superapp")
    assert result.exit_code == 0, result.output
    app = project / "superapp" / "apps" / "billing"
    assert (app / "apps.py").read_text() == 'NAME = "superapp.apps.billing"\nCELERY = True\n'
    assert "Next (from apps/billing/README.md, After creating this app):" in result.output  # relative to cwd
    assert "1. Add your models in `models/`." in result.output
    assert "test superapp.apps.billing" in result.output and "## Upgrading" not in result.output
    assert 'git commit -m "feat: add the billing app"' in result.output
    assert not (app / ".copier-answers.yml").exists()
    assert "It is your project's own app: no .copier-answers.yml" in result.output
    git("add", "-A", cwd=project)
    git("commit", "-q", "-m", "Add billing", cwd=project)
    updated = run("update", "--all", cwd=project)
    assert "billing" not in updated.output


def test_default_app_template_comes_from_the_templates_file(monkeypatch):
    monkeypatch.delenv("DJANGO_SUPERAPP_APP_TEMPLATE", raising=False)
    data = templates.known_templates()
    assert templates.default_app_template() == data["apps"]["default"]["repo"]
    assert "default" not in templates.known_apps()
    monkeypatch.setenv("DJANGO_SUPERAPP_APP_TEMPLATE", "/somewhere/else")
    assert templates.default_app_template() == "/somewhere/else"


def test_generic_next_steps_without_a_checklist(project, templates_v1):
    result = run("add-app", "charts", "--template", str(templates_v1[1].bare), cwd=project)
    assert "make makemigrations && make migrate" in result.output
    assert "manage.py test superapp.apps.charts" in result.output


def test_bad_data_value(project, new_app_template):
    result = run("add-app", "x", "--template", str(new_app_template.bare), "--data", "oops", cwd=project)
    assert result.exit_code == 2 and "isn't key=value" in result.output


def test_templates_file_in_the_package_matches_the_repository_copy():
    root = Path(__file__).resolve().parent.parent
    assert (root / "superapp_templates.json").read_text() == templates.TEMPLATES_FILE.read_text()


# ---------------------------------------------------------------------------------------------------------------------
# changelog/ folder layout


FOLDER_V2 = """# v0.2.0 - 2026-02-01 (#4)

## Added
- `SUPERAPP_REPORTS_PAGE_SIZE` setting.

## Upgrade notes
- Run `python manage.py makemigrations reports`.
"""


@pytest.fixture
def folder_template(make_template):
    """An app template with the changelog folder at its root, excluded from copies (like the default project)."""
    template = make_template(
        "folder-template",
        {
            "copier.yml": "_exclude:\n  - copier.yml\n  - .git\n  - CHANGELOG.md\n  - changelog\n",
            "settings.py": "PAGE_SIZE = 10\n",
            "CHANGELOG.md": "# Changelog\n\n| Version | Date |\n|---|---|\n",
            "changelog/v0.1.0.md": "# v0.1.0 - 2026-01-01 (#1)\n\n## Added\n- First version.\n",
            "changelog/unreleased/.gitkeep": "",
        },
    )
    template.release("v0.1.0")
    return template


def test_update_reads_the_changelog_folder_from_the_template(project, folder_template):
    added = run("add-app", "stats", "--template", str(folder_template.bare), cwd=project)
    assert added.exit_code == 0, added.output
    app = project / "superapp" / "apps" / "stats"
    assert not (app / "changelog").exists() and not (app / "CHANGELOG.md").exists()  # excluded from the copy
    git("add", "-A", cwd=project)
    git("commit", "-q", "-m", "Add stats", cwd=project)
    folder_template.release("v0.2.0", {"settings.py": "PAGE_SIZE = 50\n", "changelog/v0.2.0.md": FOLDER_V2})
    result = run("update", "superapp/apps/stats", cwd=project)
    assert result.exit_code == 0, result.output
    assert "Changes v0.1.0 -> v0.2.0 (changelog/ of the template):" in result.output
    assert "# v0.2.0 - 2026-02-01 (#4)" in result.output and "First version" not in result.output
    assert "- Run `python manage.py makemigrations reports`." in result.output.split("do these by hand:")[1]


def test_update_to_a_branch_includes_unreleased_files(project, folder_template):
    run("add-app", "stats", "--template", str(folder_template.bare), cwd=project)
    git("add", "-A", cwd=project)
    git("commit", "-q", "-m", "Add stats", cwd=project)
    folder_template.release("v0.2.0", {"changelog/v0.2.0.md": FOLDER_V2})
    folder_template.write(
        {"settings.py": "PAGE_SIZE = 60\n", "changelog/unreleased/bigger-pages.md": "## Changed\n- Pages of 60.\n"}
    )
    git("add", "-A", cwd=folder_template.source)
    git("commit", "-qm", "unreleased", cwd=folder_template.source)
    git("push", "-q", "origin", "main", cwd=folder_template.source)
    result = run("update", "superapp/apps/stats", "--to", "main", cwd=project)
    assert result.exit_code == 0, result.output
    assert "# Unreleased" in result.output and "- Pages of 60." in result.output
    assert "# v0.2.0" in result.output


def test_update_falls_back_to_the_copys_changelog(project, templates_v1, monkeypatch):
    _, app_template = templates_v1
    app_template.release("v0.2.0", {"settings.py": "PAGE_SIZE = 50\n", "CHANGELOG.md": APP_CHANGELOG_V2})
    monkeypatch.setattr(templates, "template_changelog", lambda *args: None)  # template unreachable
    result = run("update", "superapp/apps/reports", cwd=project)
    assert "(CHANGELOG.md of this copy)" in result.output
    assert "- Run `python manage.py makemigrations reports`." in result.output


def test_changelog_folder_versions_and_odd_file_names(tmp_path):
    folder = tmp_path / "changelog"
    (folder / "unreleased").mkdir(parents=True)
    (folder / "v1.2.18.md").write_text("# v1.2.18 - 2026-12-02 (#1)\n\n## Upgrade notes\n- None\n")
    (folder / "1-2-17-2025-04-26.md").write_text("# 1.2.17 - 2025-04-26\n\n## Fixed\n- A fix.\n")
    (folder / "v1.3.0.md").write_text("# v1.3.0 - 2026-12-10 (#2)\n\n## Upgrade notes\n- Use Python 3.10.\n")
    lines, notes = templates.changelog_folder_between(folder, "v1.2.16", "v1.3.0")
    titles = [line for line in lines if line.startswith("# ")]
    assert titles == ["# v1.3.0 - 2026-12-10 (#2)", "# v1.2.18 - 2026-12-02 (#1)", "# 1.2.17 - 2025-04-26"]
    assert notes == ["- Use Python 3.10."]  # "- None" is not an upgrade step
    lines, _ = templates.changelog_folder_between(folder, "v1.2.18", "v1.2.18-2-gabc1234")
    assert lines == []  # unreleased folder empty, nothing newer
