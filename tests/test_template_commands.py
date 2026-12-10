"""Tests for the template commands' argument handling (no network, no copier runs)."""

import click
import pytest
from click.testing import CliRunner

from django_superapp.cli import main


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/superapp-labs/django-superapp-admin-portal",
        "https://github.com/superapp-labs/django-superapp-admin-portal.git",
        "https://github.com/owner/repo/",
        "https://github.com/owner/my.repo",
        "git@github.com:owner/repo.git",
    ],
)
def test_valid_template_urls(url):
    assert main.validate_github_repo(None, None, url) == url


@pytest.mark.parametrize(
    "url", ["https://gitlab.com/owner/repo", "https://github.com/owner", "https://github.com/a/b/c", "owner/repo"]
)
def test_invalid_template_urls(url):
    with pytest.raises(click.BadParameter):
        main.validate_github_repo(None, None, url)


def test_bootstrap_app_requires_template_repo():
    result = CliRunner().invoke(main.cli, ["bootstrap-app", "./my_app"])
    assert result.exit_code == 2
    assert "Missing option '--template-repo'" in result.output


def test_update_reports_copier_errors(monkeypatch, tmp_path):
    import copier
    from copier.errors import UserMessageError

    def fail(*args, **kwargs):
        raise UserMessageError("Updating is only supported in git-tracked subprojects.")

    (tmp_path / ".copier-answers.yml").write_text("_commit: v1\n_src_path: x\n")
    monkeypatch.setattr(copier, "run_update", fail)
    result = CliRunner().invoke(main.cli, ["update", str(tmp_path)])
    assert result.exit_code == 1
    assert result.output.strip() == "Error: Updating is only supported in git-tracked subprojects."


def test_copier_configuration_comes_from_the_template_first(tmp_path):
    template, copy = tmp_path / "fork", tmp_path / "copy"
    template.mkdir()
    copy.mkdir()
    (template / "copier.yml").write_text("_exclude:\n  - .github\n  - config\n")
    (copy / "copier.yml").write_text("_exclude:\n  - stale\n")
    assert main.load_copier_configuration(template, copy) == {"_exclude": [".github", "config"]}

    (template / "copier.yml").unlink()
    (template / "copier.yaml").write_text("_exclude: [a]\n")
    assert main.load_copier_configuration(template, copy) == {"_exclude": ["a"]}

    (template / "copier.yaml").unlink()
    assert main.load_copier_configuration(template, copy) == {"_exclude": ["stale"]}
    assert main.load_copier_configuration(tmp_path / "missing") == {}
