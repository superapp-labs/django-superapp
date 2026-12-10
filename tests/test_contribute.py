"""Tests for `django_superapp contribute` with a local bare git repository as the template (no network)."""

import json
import subprocess
from pathlib import Path

import click
import pytest
from click.testing import CliRunner
from copier import run_copy

from django_superapp.cli import contribute as contribute_module
from django_superapp.cli.main import cli

SETTINGS_V1 = """def extend_superapp_settings(main_settings):
    main_settings["INSTALLED_APPS"] += ["superapp.apps.demo"]
    main_settings["DEMO_PAGE_SIZE"] = 10
"""

SERVICES_V1 = """def total(values):
    result = 0
    for value in values:
        result += value
    return result


def average(values):
    return total(values) / len(values)
"""

COPIER_YML = """_answers_relpath: ".copier-answers.yml"
_exclude:
  - copier.yml
  - .git
  - __pycache__
  - "*.py[co]"
  - config
  - migrations
  - "!migrations/__init__.py"
"""

ANSWERS_TEMPLATE = "# Changes here will be overwritten by Copier\n{{ _copier_answers|to_nice_yaml -}}\n"


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    for key, value in {
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(contribute_module, "gh_available", lambda: False)  # never call gh


@pytest.fixture
def setup(tmp_path):
    """A template (bare repo, tag v0.1.0, then a newer commit on main) and a project copy made at v0.1.0."""
    source = tmp_path / "template-src"
    source.mkdir()
    (source / "copier.yml").write_text(COPIER_YML)
    (source / "{{_copier_conf.answers_file}}.jinja").write_text(ANSWERS_TEMPLATE)
    (source / "settings.py").write_text(SETTINGS_V1)
    (source / "services.py").write_text(SERVICES_V1)
    (source / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n\n## [0.1.0]\n\n- First version.\n")
    git("init", "-q", "-b", "main", cwd=source)
    git("add", "-A", cwd=source)
    git("commit", "-q", "-m", "v0.1.0", cwd=source)
    git("tag", "v0.1.0", cwd=source)
    bare = tmp_path / "template.git"
    git("clone", "-q", "--bare", str(source), str(bare), cwd=tmp_path)
    git("remote", "add", "origin", str(bare), cwd=source)

    project = tmp_path / "project"
    app = project / "superapp" / "apps" / "demo"
    run_copy(str(bare), str(app), vcs_ref="v0.1.0", defaults=True, quiet=True)
    (project / "manage.py").write_text("")
    git("init", "-q", "-b", "main", cwd=project)
    git("add", "-A", cwd=project)
    git("commit", "-q", "-m", "project", cwd=project)
    return {"source": source, "bare": bare, "project": project, "app": app}


def upstream_change(setup, path, old, new):
    """The template moves on after v0.1.0 (pushed to main of the bare repo)."""
    file = setup["source"] / path
    file.write_text(file.read_text().replace(old, new))
    git("commit", "-q", "-am", f"upstream: {path}", cwd=setup["source"])
    git("push", "-q", "origin", "main", cwd=setup["source"])


def edit(setup, path, old, new):
    file = setup["app"] / path
    file.write_text(file.read_text().replace(old, new))


def run(*args):
    return CliRunner().invoke(cli, ["contribute", *args])


def hunks(setup):
    result = run(str(setup["app"]), "--json")
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def branch_files(setup, branch):
    changed = git("diff", "--name-only", f"main..{branch}", cwd=setup["bare"]).split()
    return sorted(changed)


def test_json_lists_only_the_projects_own_edits(setup):
    upstream_change(setup, "services.py", "result = 0", "result = 0.0")  # drift since v0.1.0: not ours
    edit(setup, "settings.py", '["DEMO_PAGE_SIZE"] = 10', '.setdefault("DEMO_PAGE_SIZE", 10)')
    data = hunks(setup)
    assert data["commit"] == "v0.1.0"
    assert [(h["path"], h["kind"]) for h in data["hunks"]] == [("settings.py", "modify")]
    assert '+    main_settings.setdefault("DEMO_PAGE_SIZE", 10)' in data["hunks"][0]["diff"]
    assert data["guidance"] and "--apply-hunks" in data["next"]


def test_excluded_paths_answers_file_and_marked_blocks_are_skipped(setup):
    (setup["app"] / "config").mkdir()
    (setup["app"] / "config" / "__init__.py").write_text('BACKUPS = {"customer": "acme"}\n')
    (setup["app"] / "migrations").mkdir()
    (setup["app"] / "migrations" / "0001_initial.py").write_text("# project migration\n")
    edit(
        setup,
        "services.py",
        "    return result\n",
        "    # superapp: project-specific\n    log_to_acme_erp(result)\n    # superapp: end\n    return result\n",
    )
    edit(
        setup,
        "services.py",
        "return total(values) / len(values)",
        "return total(values) / len(values) if values else 0",
    )
    data = hunks(setup)
    assert [h["path"] for h in data["hunks"]] == ["services.py"]
    assert "acme" not in json.dumps(data["hunks"]).lower()
    assert "if values else 0" in data["hunks"][0]["diff"]
    skipped = {s["path"]: s["reason"] for s in data["skipped"]}
    assert skipped["config/__init__.py"] == "excluded by the template's copier.yml"
    assert skipped["migrations/0001_initial.py"] == "excluded by the template's copier.yml"
    assert skipped["services.py"] == "1 marked project-specific block(s) left out"
    assert ".copier-answers.yml" not in skipped


def test_apply_hunks_pushes_a_rebased_branch_with_only_the_selected_change(setup):
    upstream_change(setup, "services.py", "result = 0", "result = 0.0")
    edit(setup, "settings.py", '["DEMO_PAGE_SIZE"] = 10', '.setdefault("DEMO_PAGE_SIZE", 10)')
    edit(setup, "services.py", "def average(values):", "def acme_average(values):")  # project-specific
    data = hunks(setup)
    wanted = [h["id"] for h in data["hunks"] if h["path"] == "settings.py"]
    result = run(
        str(setup["app"]),
        "--apply-hunks",
        ",".join(wanted),
        "-m",
        "page size as a setdefault",
        "--upgrade-note",
        "Set DEMO_PAGE_SIZE in your settings to keep a custom size",
        "--yes",
        "--branch",
        "contribute/demo",
    )
    assert result.exit_code == 0, result.output
    assert "Pushed branch contribute/demo" in result.output
    assert branch_files(setup, "contribute/demo") == ["settings.py"]  # no changelog edits: it comes from commits
    services = git("show", "contribute/demo:services.py", cwd=setup["bare"])
    assert "result = 0.0" in services  # rebased onto the template's newer main
    assert "acme_average" not in services
    message = git("log", "-1", "--format=%B", "contribute/demo", cwd=setup["bare"]).strip()
    assert message == (
        "fix(demo): page size as a setdefault\n\n"
        "Upgrade-note: Set DEMO_PAGE_SIZE in your settings to keep a custom size"
    )


def test_interactive_selection_split_and_skip(setup, monkeypatch):
    monkeypatch.setattr(contribute_module, "stdin_is_terminal", lambda: True)
    edit(setup, "services.py", "    result = 0\n", "    result = 0  # start\n")
    edit(setup, "services.py", "        result += value\n", "        result += value  # acme\n")
    edit(setup, "settings.py", '["DEMO_PAGE_SIZE"] = 10', '["DEMO_PAGE_SIZE"] = 25')
    # services.py: one hunk with two changes -> split -> take the first only; settings.py -> no.
    result = CliRunner().invoke(cli, ["contribute", str(setup["app"]), "--dry-run"], input="s\ny\nl\nl\n")
    assert result.exit_code == 0, result.output
    assert "[y,n,l,s,a,q,?]" in result.output
    patch = result.output.split("Contribute this hunk")[-1]
    assert "+    result = 0  # start" in patch
    assert "acme" not in patch
    assert "DEMO_PAGE_SIZE" not in patch


def test_selected_file_keeps_lines_far_from_the_change():
    base = "".join(f"line {n}\n" for n in range(40))
    local = base.replace("line 20\n", "line twenty\n") + "project line\n"
    fc = contribute_module.diff_file("big.py", base, local, None)
    first = fc.changes[0]
    assert contribute_module.selected_text(fc, {first.id}) == base.replace("line 20\n", "line twenty\n")
    assert contribute_module.selected_text(fc, set()) == base


def test_dry_run_prints_the_patch_and_pushes_nothing(setup):
    edit(setup, "settings.py", '["DEMO_PAGE_SIZE"] = 10', '.setdefault("DEMO_PAGE_SIZE", 10)')
    result = run(str(setup["app"]), "--apply-hunks", "all", "--dry-run")
    assert result.exit_code == 0, result.output
    assert "--- a/settings.py\n+++ b/settings.py" in result.output
    assert git("branch", "--list", "contribute/*", cwd=setup["bare"]).strip() == ""


def test_rebase_conflict_stops_with_instructions(setup):
    upstream_change(setup, "settings.py", "= 10", "= 20")
    edit(setup, "settings.py", "= 10", "= 30")
    result = run(str(setup["app"]), "--apply-hunks", "all", "-m", "Page size 30", "--yes", "--branch", "contribute/x")
    assert result.exit_code == 1
    assert "Conflicts while moving your change onto the template's latest main" in result.output
    assert "git rebase --continue" in result.output
    assert git("branch", "--list", "contribute/x", cwd=setup["bare"]).strip() == ""
    clone = Path(result.output.split("  cd ", 1)[1].split("\n", 1)[0])
    assert (clone / "settings.py").is_file()


def test_new_files_and_unknown_ids(setup):
    (setup["app"] / "helpers.py").write_text("def clamp(v, low, high):\n    return max(low, min(v, high))\n")
    data = hunks(setup)
    assert [(h["path"], h["kind"]) for h in data["hunks"]] == [("helpers.py", "add")]
    bad = run(str(setup["app"]), "--apply-hunks", "deadbeef", "-m", "x", "--yes")
    assert bad.exit_code == 1 and "Unknown hunk ids: deadbeef" in bad.output


def test_no_changes_and_not_a_template_copy(setup, tmp_path):
    result = run(str(setup["app"]), "--apply-hunks", "all", "-m", "x", "--yes")
    assert "No changes of your own" in result.output
    plain = tmp_path / "plain"
    plain.mkdir()
    missing = run(str(plain), "--json")
    assert missing.exit_code == 1 and "wasn't created from a template" in missing.output


def test_requires_a_terminal_or_json(setup):
    result = run(str(setup["app"]))
    assert result.exit_code == 1
    assert "use --json" in result.output


def test_push_template_is_a_deprecated_alias(setup):
    result = CliRunner().invoke(cli, ["push-template", str(setup["app"])])
    assert "`django_superapp push-template` is deprecated; use `django_superapp contribute`." in result.output
    assert "use --json" in result.output  # it ran contribute (no terminal here)


def test_commit_message_in_conventional_commits():
    message = contribute_module.commit_message
    assert message("guard empty lists", "fix", "reports", [], None) == "fix(reports): guard empty lists"
    assert message("feat(api)!: drop v1", "fix", "x", [], None) == "feat(api)!: drop v1"  # a full subject is kept
    full = message("rename the setting", "refactor", None, ["Rename X to Y", ""], "X is gone")
    assert full == "refactor!: rename the setting\n\nUpgrade-note: Rename X to Y\nBREAKING CHANGE: X is gone"
    with pytest.raises(click.ClickException):
        message("x" * 120, "fix", None, [], None)


def test_type_is_inferred_and_scope_defaults_to_the_app(setup):
    (setup["app"] / "helpers.py").write_text("def clamp(v, low, high):\n    return max(low, min(v, high))\n")
    result = run(str(setup["app"]), "--apply-hunks", "all", "-m", "clamp helper", "--yes", "--branch", "contribute/h")
    assert result.exit_code == 0, result.output
    assert git("log", "-1", "--format=%s", "contribute/h", cwd=setup["bare"]).strip() == "feat(demo): clamp helper"


def test_whitespace_only_hunks_are_flagged(setup):
    edit(setup, "services.py", "    return result\n", "    return result\n\n\n")
    edit(setup, "settings.py", "= 10", "= 11")
    flags = {h["path"]: h["whitespace_only"] for h in hunks(setup)["hunks"]}
    assert flags == {"services.py": True, "settings.py": False}


def test_marker_without_end_skips_the_file(setup):
    edit(setup, "services.py", "def average", "# superapp: project-specific\ndef average")
    data = hunks(setup)
    assert data["hunks"] == []
    assert any("has no `superapp: end`" in s["reason"] for s in data["skipped"])


def test_commit_ref_and_github_repo():
    assert contribute_module.commit_ref("v0.0.29") == "v0.0.29"
    assert contribute_module.commit_ref("v0.0.29-3-gabc1234") == "abc1234"
    assert contribute_module.github_repo("https://github.com/org/repo.git") == "org/repo"
    assert contribute_module.github_repo("git@github.com:org/repo.git") == "org/repo"
    assert contribute_module.github_repo("/tmp/template.git") is None
    assert contribute_module.git_url("gh:org/repo") == "https://github.com/org/repo.git"


# ---------------------------------------------------------------------------------------------------------------------
# Remembered decisions and the GitHub Desktop flow


def records(setup):
    path = setup["app"] / ".superapp-contribute.yml"
    import yaml

    return (yaml.safe_load(path.read_text()) or {}).get("hunks", {}) if path.is_file() else {}


def interactive(monkeypatch):
    monkeypatch.setattr(contribute_module, "stdin_is_terminal", lambda: True)


def test_kept_local_is_hidden_next_time_and_shown_with_all(setup, monkeypatch):
    edit(setup, "settings.py", "= 10", "= 25")  # a project value
    interactive(monkeypatch)
    result = CliRunner().invoke(cli, ["contribute", str(setup["app"])], input="n\n")
    assert result.exit_code == 0, result.output
    assert "Recorded 1 hunk(s) as kept local" in result.output
    (record,) = records(setup).values()
    assert record["outcome"] == "local" and record["path"] == "settings.py"
    assert hunks(setup)["hunks"] == []
    again = CliRunner().invoke(cli, ["contribute", str(setup["app"])])  # interactive: nothing to ask
    assert "Hidden: 1 local. --all shows them." in again.output
    full = json.loads(run(str(setup["app"]), "--json", "--all").stdout)
    assert [(h["path"], h["status"]) for h in full["hunks"]] == [("settings.py", "local")]


def test_fingerprints_survive_line_shifts(setup):
    edit(setup, "services.py", "def average(values):", "def average(values):  # mean")
    (first,) = hunks(setup)["hunks"]
    assert run(str(setup["app"]), "--keep-local", first["id"]).exit_code == 0
    edit(setup, "services.py", "def total(values):", "import math\n\n\ndef total(values):")  # shifts every line
    data = hunks(setup)
    assert [h["id"] for h in data["hunks"]] != [first["id"]]
    assert first["id"] not in [h["id"] for h in data["hunks"]]
    assert len(data["hunks"]) == 1 and "import math" in data["hunks"][0]["diff"]


def test_contributed_hidden_until_the_template_has_it_then_dropped(setup):
    edit(setup, "settings.py", '["DEMO_PAGE_SIZE"] = 10', '.setdefault("DEMO_PAGE_SIZE", 10)')
    (hunk,) = hunks(setup)["hunks"]
    sent = run(str(setup["app"]), "--apply-hunks", hunk["id"], "-m", "setdefault", "--yes", "--branch", "contribute/d")
    assert sent.exit_code == 0, sent.output
    assert records(setup)[hunk["id"]]["outcome"] == "contributed"
    assert hunks(setup)["hunks"] == []  # not merged yet: hidden
    # The template merges the pull request.
    git("fetch", "-q", "origin", "contribute/d", cwd=setup["source"])
    git("merge", "-q", "--ff-only", "FETCH_HEAD", cwd=setup["source"])
    git("push", "-q", "origin", "main", cwd=setup["source"])
    result = run(str(setup["app"]), "--json", "--all")
    data = json.loads(result.stdout)
    assert [(h["id"], h["status"]) for h in data["hunks"]] == [(hunk["id"], "in the template")]
    assert records(setup) == {}
    assert not (setup["app"] / ".superapp-contribute.yml").exists()


def desktop_stub(commit_paths):
    """Stands in for GitHub Desktop: commits only `commit_paths` with the suggested message, and pushes the branch."""
    opened = []

    def stub(path):
        opened.append(path)
        git("add", *commit_paths, cwd=path)
        git("commit", "-q", "-F", ".git/CONTRIBUTE_MSG", cwd=path)
        git("push", "-q", "-u", "origin", "HEAD", cwd=path)
        return True

    return stub, opened


def test_desktop_flow_records_only_what_was_committed(setup, monkeypatch):
    edit(setup, "settings.py", '["DEMO_PAGE_SIZE"] = 10', '.setdefault("DEMO_PAGE_SIZE", 10)')
    edit(
        setup,
        "services.py",
        "return total(values) / len(values)",
        "return total(values) / len(values) if values else 0",
    )
    stub, opened = desktop_stub(["settings.py"])
    monkeypatch.setattr(contribute_module, "open_in_desktop", stub)
    interactive(monkeypatch)
    result = CliRunner().invoke(
        cli,
        ["contribute", str(setup["app"]), "--branch", "contribute/desk"],
        input="y\ny\nfix\n\npage size and empty lists\nCheck your page size\n\n\n\n",
    )
    assert result.exit_code == 0, result.output
    assert opened and "opened in GitHub Desktop" in result.output
    assert "Press Enter when you've pushed" in result.output
    assert "Pushed contribute/desk to origin" in result.output
    assert "1 selected hunk(s) weren't committed and are offered again next time" in result.output
    recorded = records(setup)
    assert [r["path"] for r in recorded.values()] == ["settings.py"]
    assert "Summary:     fix(demo): page size and empty lists" in result.output
    assert git("diff", "--name-only", "main..contribute/desk", cwd=setup["bare"]).split() == ["settings.py"]
    assert git("log", "-1", "--format=%B", "contribute/desk", cwd=setup["bare"]).strip() == (
        "fix(demo): page size and empty lists\n\nUpgrade-note: Check your page size"
    )
    assert [h["path"] for h in hunks(setup)["hunks"]] == ["services.py"]  # asked again


def test_desktop_flow_cancelled_or_nothing_committed(setup, monkeypatch):
    edit(setup, "settings.py", "= 10", "= 11")
    monkeypatch.setattr(contribute_module, "open_in_desktop", lambda path: False)
    interactive(monkeypatch)
    cancelled = CliRunner().invoke(cli, ["contribute", str(setup["app"])], input="y\n\n\nsummary\n\n\nq\n")
    assert "GitHub Desktop isn't installed; in a terminal:" in cancelled.output
    assert "Cancelled." in cancelled.output and records(setup) == {}
    nothing = CliRunner().invoke(cli, ["contribute", str(setup["app"])], input="y\n\n\nsummary\n\n\n\n")
    assert "Nothing was committed" in nothing.output and records(setup) == {}


def test_all_lists_what_is_never_sent(setup, monkeypatch):
    (setup["app"] / "config").mkdir()
    (setup["app"] / "config" / "__init__.py").write_text("X = 1\n")
    edit(
        setup,
        "services.py",
        "    return result\n",
        "    # superapp: project-specific\n    acme()\n    # superapp: end\n    return result\n",
    )
    edit(setup, "settings.py", "= 10", "= 11")
    interactive(monkeypatch)
    result = CliRunner().invoke(cli, ["contribute", str(setup["app"]), "--all", "--dry-run"], input="l\n")
    assert "Never sent (listed so you can see them):" in result.output
    assert "config/__init__.py: excluded by the template's copier.yml" in result.output
    assert "    |     acme()" in result.output


def test_forget_and_reset(setup):
    edit(setup, "settings.py", "= 10", "= 11")
    edit(setup, "services.py", "def average", "def mean")
    ids = [h["id"] for h in hunks(setup)["hunks"]]
    run(str(setup["app"]), "--keep-local", "all")
    assert len(records(setup)) == 2
    result = run(str(setup["app"]), "--forget", ids[0][:6])
    assert "Forgot 1 decision(s)" in result.output and list(records(setup)) == [ids[1]]
    run(str(setup["app"]), "--reset")
    assert records(setup) == {} and not (setup["app"] / ".superapp-contribute.yml").exists()


def test_record_file_is_left_alone_by_update_and_never_offered(setup):
    edit(setup, "settings.py", "= 10", "= 11")
    run(str(setup["app"]), "--keep-local", "all")
    record_file = setup["app"] / ".superapp-contribute.yml"
    before = record_file.read_text()
    git("add", "-A", cwd=setup["project"])
    git("commit", "-q", "-m", "decisions", cwd=setup["project"])
    upstream_change(setup, "services.py", "result = 0", "result = 0.0")
    git("tag", "v0.2.0", cwd=setup["source"])
    git("push", "-q", "origin", "v0.2.0", cwd=setup["source"])
    updated = CliRunner().invoke(cli, ["update", str(setup["app"])])
    assert updated.exit_code == 0, updated.output
    assert "v0.1.0 -> v0.2.0" in updated.output
    assert record_file.read_text() == before
    data = hunks(setup)
    assert data["hunks"] == [] and ".superapp-contribute.yml" not in [s["path"] for s in data["skipped"]]


def test_desktop_flow_warns_about_subjects_the_commit_check_rejects(setup, monkeypatch):
    edit(setup, "settings.py", "= 10", "= 11")

    def stub(path):
        git("add", "-A", cwd=path)
        git("commit", "-q", "-m", "Updated stuff", cwd=path)
        git("push", "-q", "-u", "origin", "HEAD", cwd=path)
        return True

    monkeypatch.setattr(contribute_module, "open_in_desktop", stub)
    interactive(monkeypatch)
    result = CliRunner().invoke(
        cli, ["contribute", str(setup["app"]), "--branch", "contribute/w"], input="y\nfix\n\nsize\n\n\n\n"
    )
    assert "don't follow Conventional Commits" in result.output and "  Updated stuff" in result.output
