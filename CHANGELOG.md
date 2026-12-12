# Changelog

Generated on every merge to main from the commit messages: one file per version in `changelog/` (table below), and
the same notes on the GitHub release. Never edit these files by hand.

Every commit subject follows Conventional Commits, `type(scope)!: summary`, so it lands in the right section:

| Type | Section | | Type | Section |
|---|---|---|---|---|
| `feat` | Added | | `deprecate` | Deprecated |
| `fix` | Fixed | | `remove` | Removed |
| `perf`, `refactor`, `deps` | Changed | | `docs` | Documentation |
| `security` | Security | | `chore`, `ci`, `test`, `style`, `build` | left out |

Add a trailer line `Upgrade-note: <what a project must do by hand after updating>` for every manual step, and
`BREAKING CHANGE: <what breaks>` (or `!` after the type) when it breaks something. Versions: breaking → major (minor
while 0.x), `feat` → minor, anything else → patch; the pull request labels `release:minor` / `release:major` override.
Example:

    feat(admin): secret fields render masked

    Upgrade-note: list credential fields in secret_fields on each admin

After updating, read every version newer than the one you had and do each step under Upgrade notes. For a long
explanation that doesn't fit a commit, a pull request may also add `changelog/unreleased/<short-name>.md`.

| Version | Date | Pull request |
|---|---|---|
| [v1.5.0](changelog/v1.5.0.md) | 2026-12-12 | #7 |
| [v1.4.2](changelog/v1.4.2.md) | 2026-12-10 | #6 |
| [v1.4.1](changelog/v1.4.1.md) | 2026-12-10 | #5 |
| [v1.4.0](changelog/v1.4.0.md) | 2026-12-09 | #4 |
| [v1.3.0](changelog/v1.3.0.md) | 2026-12-02 | #3 |
| [v1.2.19](changelog/v1.2.19.md) | 2026-12-02 | #2 |
| [v1.2.18](changelog/v1.2.18.md) | 2026-12-02 | #1 |
| [1-2-17-2025-04-26](changelog/1-2-17-2025-04-26.md) | | |
