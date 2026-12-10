"""superapp.yml `migrations: shipped | project`: add-app, update and contribute against local bare template repos."""

import json
import os
import subprocess

import pytest
from click.testing import CliRunner

from django_superapp.cli import migrations
from django_superapp.cli.main import cli

PROJECT_MARKER = "migrations: project\n"
SHIPPED_MARKER = "migrations: shipped\n"
# What a project-generated app's copier.yml lists (the default excludes are listed again because _exclude replaces
# them).
PROJECT_COPIER = "_exclude:\n  - copier.yml\n  - .git\n  - migrations/*\n  - '!migrations/__init__.py'\n"


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def run(*args, cwd):
    old = os.getcwd()
    os.chdir(cwd)
    try:
        return CliRunner().invoke(cli, list(args))
    finally:
        os.chdir(old)


@pytest.fixture
def project(tmp_path):
    """An empty project (git repository, Makefile with makemigrations, docker-compose.yml)."""
    root = tmp_path / "my_superapp"
    (root / "superapp" / "apps").mkdir(parents=True)
    (root / "manage.py").write_text("")
    (root / "docker-compose.yml").write_text("services: {}\n")
    (root / "Makefile").write_text("makemigrations:\n\tdocker compose run --rm web python manage.py makemigrations\n")
    git("init", "-q", "-b", "main", cwd=root)
    git("add", "-A", cwd=root)
    git("commit", "-q", "-m", "chore: create project", cwd=root)
    return root


def add(project, name, template):
    result = run("add-app", name, "--template", str(template.bare), cwd=project)
    assert result.exit_code == 0, result.output
    git("add", "-A", cwd=project)
    git("commit", "-q", "-m", f"feat: add {name}", cwd=project)
    return result


def commit_own(project, app, files):
    for name, text in files.items():
        (project / "superapp" / "apps" / app / "migrations" / name).write_text(text)
    git("add", "-A", cwd=project)
    git("commit", "-q", "-m", "feat: own migrations", cwd=project)


def migration_texts(project, app):
    folder = project / "superapp" / "apps" / app / "migrations"
    return {p.name: p.read_text() for p in sorted(folder.glob("*.py"))}


# ---------------------------------------------------------------------------------------------------------------------
# The marker


def test_marker_values(tmp_path):
    assert migrations.migrations_kind(tmp_path) is None
    (tmp_path / "superapp.yml").write_text("# comment\nmigrations: Project\n")
    assert migrations.migrations_kind(tmp_path) == "project" and migrations.is_project_generated(tmp_path)
    (tmp_path / "superapp.yml").write_text(SHIPPED_MARKER)
    assert migrations.migrations_kind(tmp_path) == "shipped"
    (tmp_path / "superapp.yml").write_text("migrations: sometimes\n")
    assert migrations.migrations_kind(tmp_path) is None
    (tmp_path / "superapp.yml").write_text(": not yaml : [\n")
    assert migrations.migrations_kind(tmp_path) is None


def test_migration_paths():
    assert migrations.is_migration_path("migrations/0001_initial.py")
    assert migrations.is_migration_path("migrations/sql/trigger.sql")
    assert not migrations.is_migration_path("migrations/__init__.py")
    assert not migrations.is_migration_path("models/migrations.py")


# ---------------------------------------------------------------------------------------------------------------------
# add-app


def test_add_app_project_generated_starts_without_migrations_and_says_so(project, make_template):
    template = make_template(
        "reports",
        {
            "copier.yml": "_exclude:\n  - copier.yml\n  - .git\n",  # forgot the migrations exclusion
            "superapp.yml": PROJECT_MARKER,
            "models.py": "x = 1\n",
            "migrations/__init__.py": "",
            "migrations/0001_initial.py": "# generated in the template's dev project by mistake\n",
        },
    )
    template.release("v0.1.0")
    result = run("add-app", "reports", "--template", str(template.bare), cwd=project)
    assert result.exit_code == 0, result.output
    assert migration_texts(project, "reports") == {"__init__.py": ""}
    assert "Left out the template's migration files" in result.output
    assert "its migrations are this project's (superapp.yml: migrations: project)" in result.output
    assert "make makemigrations creates superapp/apps/reports/migrations/0001_initial.py" in result.output
    assert "docker compose exec web python manage.py makemigrations --check --dry-run reports" in result.output


def test_add_app_shipped_says_nothing_about_migrations(project, make_template):
    template = make_template(
        "audit",
        {"superapp.yml": SHIPPED_MARKER, "migrations/__init__.py": "", "migrations/0001_initial.py": "# app\n"},
    )
    template.release("v0.1.0")
    result = add(project, "audit", template)
    assert migration_texts(project, "audit") == {"0001_initial.py": "# app\n", "__init__.py": ""}
    assert "migrations are this project's" not in result.output


# ---------------------------------------------------------------------------------------------------------------------
# update: project-generated


@pytest.fixture
def backups_like(make_template):
    """A project-generated app, v0.1.0: no migrations shipped, copier excludes migrations/."""
    template = make_template(
        "backups",
        {
            "copier.yml": PROJECT_COPIER,
            "superapp.yml": PROJECT_MARKER,
            "models.py": "fields = ['name']\n",
            "migrations/__init__.py": "",
        },
    )
    template.release("v0.1.0")
    return template


def test_update_keeps_the_projects_chain_and_asks_for_makemigrations(project, backups_like):
    add(project, "backups", backups_like)
    own = {"0001_initial.py": "# own 0001\n", "0002_add_error.py": "# own 0002\n"}
    commit_own(project, "backups", own)
    backups_like.release("v0.2.0", {"models.py": "fields = ['name', 'error']\n"})
    result = run("update", "superapp/apps/backups", cwd=project)
    assert result.exit_code == 0, result.output
    assert migration_texts(project, "backups") == {**own, "__init__.py": ""}
    assert "superapp/apps/backups: v0.1.0 -> v0.2.0" in result.output
    assert "Create a migration for the app's model changes, if any: make makemigrations" in result.output
    assert "Commit the migrations you generate" in result.output
    assert git("status", "--porcelain", "--", "superapp/apps/backups/migrations", cwd=project) == ""


def test_update_undoes_what_a_template_without_the_exclusion_does(project, make_template):
    """The template forgets the copier exclusion and ships a 0001_initial (add/add with the project's own): copier
    would conflict; the CLI keeps the project's files, index included, and the update is clean."""
    template = make_template(
        "backups",
        {"superapp.yml": PROJECT_MARKER, "models.py": "a = 1\n", "migrations/__init__.py": ""},
    )
    template.release("v0.1.0")
    add(project, "backups", template)
    commit_own(project, "backups", {"0001_initial.py": "# own 0001\n"})
    template.release(
        "v0.2.0",
        {"models.py": "a = 2\n", "migrations/0001_initial.py": "# shipped\n", "migrations/0002_x.py": "# shipped\n"},
    )
    result = run("update", "superapp/apps/backups", cwd=project)
    assert result.exit_code == 0, result.output
    assert migration_texts(project, "backups") == {"0001_initial.py": "# own 0001\n", "__init__.py": ""}
    assert "kept the project's migrations as they were" in result.output
    assert git("status", "--porcelain", "--", "superapp/apps/backups/migrations", cwd=project) == ""
    assert (project / "superapp/apps/backups/models.py").read_text() == "a = 2\n"


def test_switch_from_a_shipped_initial_migration_to_project_generated(project, make_template):
    """v0.1.0 shipped a 0001_initial (applied in the project's database); v0.2.0 is project-generated and deletes it
    from the template. The project keeps the file: it is its own migration now."""
    template = make_template(
        "backups",
        {"models.py": "a = 1\n", "migrations/__init__.py": "", "migrations/0001_initial.py": "# shipped 0001\n"},
    )
    template.release("v0.1.0")
    add(project, "backups", template)
    commit_own(project, "backups", {"0002_own.py": "# own 0002\n"})
    (template.source / "migrations" / "0001_initial.py").unlink()
    template.release("v0.2.0", {"superapp.yml": PROJECT_MARKER, "models.py": "a = 2\n"})  # no copier exclusion
    result = run("update", "superapp/apps/backups", cwd=project)
    assert result.exit_code == 0, result.output
    assert migration_texts(project, "backups") == {
        "0001_initial.py": "# shipped 0001\n",
        "0002_own.py": "# own 0002\n",
        "__init__.py": "",
    }
    assert git("status", "--porcelain", "--", "superapp/apps/backups/migrations", cwd=project) == ""


def test_update_all_lists_the_apps_that_need_makemigrations(project, backups_like, make_template):
    add(project, "backups", backups_like)
    backups_like.release("v0.2.0", {"models.py": "fields = ['name', 'error']\n"})
    result = run("update", "--all", cwd=project)
    assert result.exit_code == 0, result.output
    assert (
        "It has no migrations yet: make makemigrations creates superapp/apps/backups/migrations/0001_initial.py"
        in result.output
    )
    assert "Next: make makemigrations, then make migrate - backups generate their migrations" in result.output
    assert git("status", "--porcelain", cwd=project) == ""


def test_without_a_makefile_the_manage_py_command_is_shown(project, backups_like):
    (project / "Makefile").unlink()
    git("commit", "-qam", "chore: no Makefile", cwd=project)
    add(project, "backups", backups_like)
    backups_like.release("v0.2.0", {"models.py": "b = 1\n"})
    result = run("update", "superapp/apps/backups", cwd=project)
    assert (
        "python manage.py makemigrations backups creates superapp/apps/backups/migrations/0001_initial.py"
        in result.output
    )


# ---------------------------------------------------------------------------------------------------------------------
# update: shipped, with a chain of the project's own


def test_shipped_app_with_the_projects_own_chain_gets_the_switch_steps(project, make_template):
    template = make_template("audit", {"models.py": "a = 1\n", "migrations/__init__.py": ""})
    template.release("v0.1.0")  # shipped nothing yet: the project generated its own
    add(project, "audit", template)
    commit_own(project, "audit", {"0001_initial.py": "# own 0001\n", "0002_own_field.py": "# own 0002\n"})
    template.release(
        "v0.2.0",
        {
            "superapp.yml": SHIPPED_MARKER,
            "models.py": "a = 2\n",
            "migrations/0001_initial.py": "# app 0001\n",
            "migrations/0002_trigger.py": "# app 0002\n",
        },
    )
    result = run("update", "superapp/apps/audit", "--conflict", "rej", cwd=project)
    assert "ships its migrations (superapp.yml: migrations: shipped), but this copy has its own" in result.output
    assert "not shipped by the app: 0002_own_field.py" in result.output
    assert "python manage.py migrate audit <last one your tables already match> --fake" in result.output
    assert "(all of them: 0002_trigger)" in result.output


def test_shipped_app_in_step_with_the_template_prints_no_switch_steps(project, make_template):
    template = make_template(
        "audit",
        {"superapp.yml": SHIPPED_MARKER, "migrations/__init__.py": "", "migrations/0001_initial.py": "# app\n"},
    )
    template.release("v0.1.0")
    add(project, "audit", template)
    template.release("v0.2.0", {"migrations/0002_more.py": "# app 0002\n"})
    result = run("update", "superapp/apps/audit", cwd=project)
    assert result.exit_code == 0, result.output
    assert set(migration_texts(project, "audit")) == {"0001_initial.py", "0002_more.py", "__init__.py"}
    assert "but this copy has its own" not in result.output and "makemigrations" not in result.output


# ---------------------------------------------------------------------------------------------------------------------
# contribute


def test_contribute_never_offers_project_generated_migrations(project, backups_like):
    add(project, "backups", backups_like)
    commit_own(project, "backups", {"0001_initial.py": "# own 0001\n"})
    app = project / "superapp" / "apps" / "backups"
    (app / "models.py").write_text("fields = ['name', 'size']\n")
    result = run("contribute", str(app), "--json", cwd=project)
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert [h["path"] for h in data["hunks"]] == ["models.py"]
    skipped = {s["path"]: s["reason"] for s in data["skipped"]}
    assert skipped["migrations/0001_initial.py"] == "the project's own migrations (superapp.yml: migrations: project)"
