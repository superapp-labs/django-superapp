# AGENTS.md

This repository is django-superapp itself: the `django_superapp` Python package (the settings/URL glue that loads a
project's apps, and the `django_superapp` CLI) and the documentation site. Projects and apps built with it live in
other repositories (project and app templates); don't add project-specific code or names here.

## Layout

| Path | What |
|---|---|
| `src/django_superapp/settings.py`, `urls.py` | `extend_superapp_settings` / `extend_with_superapp_urlpatterns`: walk `superapp/apps/` and call each app's hooks. Projects import these; keep their names and signatures working. |
| `src/django_superapp/cli/main.py` | CLI entry point (`django_superapp`): top-level help and workflow, hidden deprecated aliases (`bootstrap-project`, `bootstrap-app`, `pull-template`, `push-template`). |
| `src/django_superapp/cli/templates.py` | `new-project`, `add-app`, `update` (copier inside, pinned in `setup.py`; changelog excerpt and upgrade notes after updating). |
| `src/django_superapp/cli/migrations.py` | Who owns a shared app's migrations (`superapp.yml`: `migrations: shipped` or `project`): keeps copier out of a project-generated app's `migrations/` during `update` / `add-app`, the makemigrations and switch-chain messages, and the paths `contribute` never offers. |
| `src/django_superapp/cli/contribute.py` | `django_superapp contribute`: diff a copy against its template rendered at `_commit`, select generic hunks (interactive or `--json` / `--apply-hunks` / `--keep-local`), remember decisions in `.superapp-contribute.yml`, branch, rebase, CHANGELOG entry, GitHub Desktop review (or `--auto`) and pull request. |
| `src/django_superapp/cli/requires.py` | Apps that need other apps (`requires` of a known app): the order `add-app` adds missing required apps in, `update`'s warning about a missing one, `new-project`'s suggested apps, and the manifest check (known apps; no cycles, except two apps that list each other, like admin_portal and email). |
| `src/django_superapp/superapp_templates.json` | Default project template, new-app template (`apps.default`) and known apps, each with the apps it `requires`; the repository-root copy is for old CLIs and must stay identical. |
| `src/django_superapp/cli/docs.py` | `django_superapp docs`: downloads the site's llms.txt / llms-full.txt into a project's `.superapp/docs/` (index with relative links, one file per page), with TTL and offline fallback. |
| `src/django_superapp/cli/bundled_docs/` | Generated copy of llms.txt / llms-full.txt shipped in the package. Never edit by hand. |
| `docs/pages/` | The documentation site (Nextra 2, MDX). Sidebar order in each `_meta.json`. |
| `docs/scripts/generate-llms.mjs` | Builds llms.txt / llms-full.txt from `docs/pages` (runs before `yarn build` / `yarn dev`). |
| `tests/` | pytest tests for the CLI; no network. |
| `superapp_templates.json` | Template list fetched by old CLI versions from `main`; keep the format. |

## Running things

- Python: `make venv install-requirements`, then `make check` (ruff check + format check, line length 120, and
  pytest). Run it before every commit.
- Docs: `cd docs && yarn install && yarn dev` (or `yarn build`). Node only; the build regenerates
  `docs/public/llms*.txt`, which are git-ignored.

## Changing the docs

- Every page starts with frontmatter `description:` (one line). It becomes the page's meta description and its line
  in llms.txt.
- After adding, moving or editing a page, run `make docs-llms` and commit the updated `bundled_docs/`; a test fails
  otherwise.
- A moved or removed page gets a redirect in `docs/next.config.mjs`, so old links keep working.
- Verify commands against the code (`django_superapp <command> --help`) and the templates, not against older pages.
- Write for the reading path: what superapp is, create a project, add apps, build an app, update from templates,
  contribute back. Generic programming advice doesn't belong here.

## Rules

- Keep public names working: deprecate instead of deleting.
- Commit subjects follow Conventional Commits, `type(scope)!: summary` (feat, fix, perf, refactor, deps, security,
  deprecate, remove, docs; chore, ci, test, style, build stay out of the changelog), with an `Upgrade-note: <manual
  step>` trailer per step projects must do by hand and `BREAKING CHANGE: <what breaks>` when it breaks. The release
  workflow generates `changelog/vX.Y.Z.md`, the `CHANGELOG.md` index and the release notes from them on merge; the
  commit-lint check fails pull requests that don't follow the format. Never edit the generated files.
- One commit per concern, with a body that says why.
- The CLI uses only the standard library and the dependencies declared in `setup.py` (PyYAML, pathspec and packaging
  come with copier). Users never call copier: every template operation is a `django_superapp` command, and the docs
  only show those.
- Every command's `--help` has a one-line summary, a plain-words description, explained options and examples.
- Never commit secrets, `.env` files or build output (`docs/.next`, `dist/`).
