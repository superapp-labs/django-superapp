# Project guide for Claude

`django-superapp` is a CLI that scaffolds modular Django projects from Copier templates. **Read [`./CONVENTIONS.md`](./CONVENTIONS.md) first — it is the source of truth for downstream apps.** This file is the contributor brief.

## What this repo is

- A `pipx`-installable CLI (`django_superapp`) with three commands: `bootstrap-project`, `bootstrap-app`, `pull-template`/`push-template`.
- A small Django plumbing package (`src/django_superapp/`) that downstream projects depend on for auto-discovery: each app under `superapp/apps/<name>/` is imported, its `settings.py extend_superapp_settings(main_settings)` is invoked, and its `urls.py extend_superapp_urlpatterns(main_urlpatterns)` / `extend_superapp_admin_urlpatterns(main_admin_urlpatterns)` are spliced into the project's URL conf.
- The CLI itself does NOT ship the templates — those are separate GitHub repos referenced by `--template-repo`. See `superapp_templates.json` for the canonical list.

## Hard rules when contributing

1. **Templates are the contract, not the implementation.** Downstream projects copy them with Copier. Anything that lives in a template (project structure, settings keys, naming) is observable to thousands of generated projects. Treat layout changes as ABI changes — flag them in the PR description.
2. **Conventions live in `CONVENTIONS.md`, not in CLI docstrings.** When you change a convention, update `CONVENTIONS.md` first; CLI help text follows. Downstream tooling (including agents like the one reading this file) reads `CONVENTIONS.md` at the start of every session.
3. **Native Unfold only on the admin path.** Every downstream `<app>/admin/<slug>.py` must subclass `unfold.admin.ModelAdmin` (typically via `SuperAppModelAdmin` from `admin_portal`) and register on `superapp_admin_site`. Do not write custom admin templates or hand-rolled changelists in any template repo. If the framework needs admin behavior, extend Unfold — don't bypass it.
4. **One class per file.** Models, admins, forms, serializers, GraphQL types/queries/mutations — every public class lives in its own file named after the class (snake_case), and the owning package's `__init__.py` re-exports the public names. This rule lives in `CONVENTIONS.md` and is enforced in downstream projects (see e.g. `awesome-repositories.com`'s `backend/CLAUDE.md`).
5. **Auto-discovery is path-based.** `superapp/apps/<name>/` MUST contain `__init__.py`, `apps.py`, and at minimum a `settings.py` with `extend_superapp_settings`. The CLI assumes this shape — do not break it.
6. **The CLI is not a build system.** It scaffolds and syncs. Real-world commands (migrate, runserver, deploy) belong in the project template's `Makefile` / `scripts/`.

## Common edits

- **Add a new template** → register it in `superapp_templates.json`. The CLI surfaces it via `bootstrap-app`/`bootstrap-project`.
- **Add a CLI command** → `src/django_superapp/cli/main.py`. Use Click; small functions; mirror the existing pattern (validate input, call into Copier / git, exit cleanly).
- **Change discovery semantics** → `src/django_superapp/settings.py` and `src/django_superapp/urls.py`. These are tiny by design — keep them that way. They power every downstream project.
- **Convention change** → start with `CONVENTIONS.md`, then ripple through the default-project + admin-portal templates.

## Companion files for agents

`AGENTS.md` is a symlink to this file so agent tools that look for either filename pick up the same rules. If you split `AGENTS.md` into something else, document why; otherwise leave the symlink alone.

## Release / dependency notes

`django-unfold` is the canonical admin UI. The admin-portal template pins it loosely — keep that pin moving forward (currently `0.94.*`) so downstream projects pick up Unfold features quickly. `Django >= 5.0` is the hard floor declared in `setup.py`; do not silently raise that without updating downstream pinning.
