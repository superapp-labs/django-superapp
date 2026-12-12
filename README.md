# Django SuperApp

**django-superapp** builds Django projects out of standalone apps. Every feature lives in its own app under
`superapp/apps/<app>/`, and each app plugs itself into the project through its own `settings.py` and `urls.py`.
Projects and shared apps (admin portal, authentication, Celery tasks, ...) are copier templates: the `django_superapp`
CLI creates them and updates them from their templates later.

![django-superapp-demo](https://django-superapp.bringes.io/assets/docs/admin-portal/admin-portal.png "Django SuperApp")

## Getting started

You need pipx, git and Docker with Compose.

```bash
pipx install django-superapp

# Create a project from the default template, with the admin portal (and the email app it needs) and authentication
django_superapp new-project ./my_superapp
cd my_superapp
django_superapp add-app admin_portal     # also adds email: the two need each other
django_superapp add-app authentication

# Template updates need a git repository
git init && git add -A && git commit -m "chore: create project from django-superapp templates"

# Start it
make setup-sample-env   # creates .env and .env.local; set SECRET_KEY in .env
make start-docker
make migrate
make createsuperuser
# Admin: http://localhost:8080/portal/
```

## Documentation

The docs and best practices (create a project, add apps, build your own, update from templates, contribute back)
come with the CLI. In a project, `django_superapp docs` downloads the latest version into `.superapp/docs/`
(skipped while the local copy is less than a day old; offline it uses the copy bundled in the package):

```console
$ django_superapp docs
Downloaded the latest best practices to .superapp/docs
$ ls .superapp/docs
llms-full.txt  llms.txt  pages
```

Read `.superapp/docs/llms.txt`, the index, and open the pages it links. For coding agents, run
`django_superapp docs --quiet --print-index` when a session starts: it updates the folder and prints the index.

## Commands

| Command | What it does |
|---|---|
| `django_superapp new-project DIR` | Create a project from a project template (default: the default project; `--template` for another). |
| `django_superapp add-app NAME` | Create `superapp/apps/NAME`: a known shared app by name (with the apps it requires: admin_portal and email come together), otherwise a new app from the new-app template (`--template`, `--data k=v`). |
| `django_superapp update [DIR] [--to V]` / `--all` | Bring in newer template versions, then print the template's changes and Upgrade notes in between; warn about a missing required app. |
| `django_superapp contribute [DIR]` | Send only your own, generic edits of an app (or the project) to its template: pick hunks, review in GitHub Desktop, pull request; decisions remembered. |
| `django_superapp docs` | Download the latest best practices into `.superapp/docs/` (`--refresh`, `--offline`, `--quiet`, `--print-index`). |

`django_superapp --help` shows a typical workflow, and each command's `--help` its options and examples. Templates are
copier templates; copier is part of `django_superapp` (pinned), so there is nothing else to install. The old names
`bootstrap-project`, `bootstrap-app`, `pull-template` and `push-template` still work and print the new ones.

## Development

```bash
make venv install-requirements
make check          # ruff (line length 120) and the CLI tests
make docs-llms      # after changing docs/pages: regenerate llms.txt / llms-full.txt and the bundled copy
cd docs && yarn install && yarn dev   # docs site on http://localhost:3000

make release        # build (runs docs-llms) and upload to PyPI
```

See [AGENTS.md](AGENTS.md) for the repository layout and rules, and [CHANGELOG.md](CHANGELOG.md) (index; one file per version in `changelog/`, generated from the commit messages:
Conventional Commits with `Upgrade-note:` trailers) for changes per version.
