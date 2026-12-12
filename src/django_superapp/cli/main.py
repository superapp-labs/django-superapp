import re
from pathlib import Path

import click
import yaml

from .contribute import contribute
from .docs import docs, package_version
from .templates import add_app, default_project_template, new_project, update


def validate_github_repo(ctx, param, value):
    # GitHub repository URLs, HTTPS (with or without .git) or SSH
    github_https_regex = r"^https://github\.com/[\w.-]+/[\w.-]+?(\.git)?/?$"
    github_ssh_regex = r"^git@github\.com:[\w.-]+/[\w.-]+\.git$"

    # Check if the value matches either regex
    if not re.match(github_https_regex, value) and not re.match(github_ssh_regex, value):
        raise click.BadParameter("The repository URL must be a valid GitHub HTTPS or SSH URL.")

    return value


def load_copier_configuration(*directories):
    """Return the first copier.yml / copier.yaml found in the given directories, or {}."""
    for directory in directories:
        for name in ("copier.yml", "copier.yaml"):
            path = Path(directory) / name
            if path.is_file():
                with open(path) as file:
                    return yaml.safe_load(file) or {}
    return {}


TOP_HELP = """Create, extend and maintain django-superapp projects.

A project is a thin Django shell; every feature is an app in superapp/apps/<app>/. Projects and shared apps are
copied from templates (copier templates; copier runs inside these commands, nothing to install). The copies remember
their template and version, so they can be updated later and fixes can be sent back.
"""

TOP_EPILOG = """\b
Typical workflow:
  django_superapp new-project ./my_superapp      create a project
  cd my_superapp && git init && git add -A && git commit -m "chore: create project"
  django_superapp add-app admin_portal           add a shared app by name (and the apps it requires)
  django_superapp add-app billing                create a new app of your own (new-app template)
  django_superapp update --all                   later: newer template versions, with their upgrade notes
  django_superapp contribute superapp/apps/admin_portal
                                                 send a generic fix back to the app's template
  django_superapp docs                           best practices in .superapp/docs/ (read llms.txt there)

Run django_superapp <command> --help for each command's options and examples.
"""


@click.group(
    help=TOP_HELP, epilog=TOP_EPILOG, context_settings={"help_option_names": ["-h", "--help"], "max_content_width": 110}
)
@click.version_option(package_version(), prog_name="django_superapp")
def cli():
    pass


cli.add_command(new_project)
cli.add_command(add_app)
cli.add_command(update)


def deprecated(old: str, new: str) -> None:
    click.secho(f"`django_superapp {old}` is deprecated; use `django_superapp {new}`.", fg="yellow", err=True)


@cli.command(hidden=True)
@click.option("--template-repo", default=None, help="Project template URL.")
@click.argument("target_directory")
@click.pass_context
def bootstrap_project(ctx, template_repo, target_directory):
    """Deprecated: use `django_superapp new-project`."""
    deprecated("bootstrap-project", "new-project")
    ctx.invoke(new_project, directory=Path(target_directory), template=template_repo or default_project_template())


@cli.command(hidden=True)
@click.option("--template-repo", required=True, help="App template URL.")
@click.argument("target_directory")
@click.pass_context
def bootstrap_app(ctx, template_repo, target_directory):
    """Deprecated: use `django_superapp add-app`."""
    deprecated("bootstrap-app", "add-app")
    target = Path(target_directory).resolve()
    ctx.invoke(add_app, name=target.name, template=template_repo, project_dir=target.parent.parent.parent)


@cli.command(hidden=True)
@click.argument("target_directory")
@click.pass_context
def pull_template(ctx, target_directory):
    """Deprecated: use `django_superapp update`."""
    deprecated("pull-template", "update")
    ctx.invoke(update, target=Path(target_directory))


@cli.command(hidden=True)
@click.argument("target_directory")
@click.pass_context
def push_template(ctx, target_directory):
    """Deprecated: use `django_superapp contribute`."""
    deprecated("push-template", "contribute")
    click.secho(
        "The old command copied the whole folder over the template's latest version, which reverted the template's "
        "newer changes and sent project code along; contribute offers only your own edits, hunk by hunk.",
        fg="yellow",
        err=True,
    )
    ctx.invoke(contribute, target_directory=Path(target_directory))


cli.add_command(docs)
cli.add_command(contribute)


if __name__ == "__main__":
    cli()
