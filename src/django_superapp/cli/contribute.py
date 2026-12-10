"""`django_superapp contribute`: send only the generic part of a project's edits back to the app's template.

How it works:

1. `.copier-answers.yml` in the target folder names the template (`_src_path`) and the version the copy was made
   from (`_commit`). The template is cloned and rendered at exactly that version, with the same answers: that is the
   base the project started from.
2. The base is compared with the local copy, so only the project's own edits show up: nothing the template changed
   since, and nothing the project never touched. Skipped automatically: paths the template's copier `_exclude`
   lists (project-owned folders such as `config/`, migrations), the migrations of an app whose superapp.yml says
   `migrations: project` (the project generated them), copier's answers file, other templates' copies
   inside the folder, new Django apps, files git ignores, and blocks between `superapp: project-specific` and
   `superapp: end` marker comments.
3. The remaining changes are offered hunk by hunk (like `git add -p`), or written as JSON with ids for a coding agent
   to classify (`--json`), then applied with `--apply-hunks`.
4. The selected changes are committed on a branch made from `_commit` (so they apply cleanly), rebased onto the
   template's default branch, with a Conventional Commit message (the template's changelog is generated from it,
   `Upgrade-note:` trailers included), reviewed in GitHub Desktop (or pushed directly with --auto) and opened as a
   pull request.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

import click
import yaml

from . import migrations

ANSWERS_FILE = ".copier-answers.yml"
# Decisions per hunk, next to .copier-answers.yml. Not part of any template, so copier never creates, changes or
# deletes it (copier update only touches files the template renders); the project commits it.
RECORDS_FILE = ".superapp-contribute.yml"
# copier's own defaults for _exclude; they apply when a template sets none, and are always safe to skip here.
COPIER_DEFAULT_EXCLUDES = ["copier.yml", "copier.yaml", "~*", "*.py[co]", "__pycache__", ".git", ".DS_Store", ".svn"]
MARKER_START = re.compile(r"superapp:\s*project-specific", re.IGNORECASE)
MARKER_END = re.compile(r"superapp:\s*end\b", re.IGNORECASE)
CONTEXT_LINES = 3
GUIDANCE = [
    "Generic (contribute): bug fixes, generic features, settings hooks with safe defaults, docs, tests.",
    "Project-specific (keep): project names and branding, project models or apps, values that belong in the "
    "project's settings, customer data, credentials.",
    "When a change mixes both, contribute neither part and make the generic part a setting first.",
    "Hunks marked whitespace_only (blank lines, e.g. left around a marked block) are usually not worth sending.",
]


class ContributeError(click.ClickException):
    pass


def run_git(args: Sequence[str], cwd: Path, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and result.returncode != 0:
        raise ContributeError(f"git {' '.join(args)} failed: {result.stderr.strip() or result.stdout.strip()}")
    return result


# ---------------------------------------------------------------------------------------------------------------------
# Changes


@dataclass
class Change:
    """One block of changed lines (or a whole added, deleted or binary file): the unit that is selected or not."""

    id: str  # the fingerprint: path + changed lines, no line numbers, so it survives edits elsewhere in the file
    path: str
    kind: str  # modify | add | delete | binary
    opcode: Optional[Tuple[str, int, int, int, int]] = None
    diff: str = ""
    removed: List[str] = field(default_factory=list)
    added: List[str] = field(default_factory=list)
    before: List[str] = field(default_factory=list)  # context lines around the change, for "is it in the template?"
    after: List[str] = field(default_factory=list)
    status: Optional[str] = None  # recorded outcome (local, contributed) or "in the template"


@dataclass
class FileChanges:
    path: str
    kind: str
    base: Optional[List[str]]
    local: Optional[List[str]]
    local_bytes: Optional[bytes] = None
    changes: List[Change] = field(default_factory=list)
    opcodes: List[Tuple[str, int, int, int, int]] = field(default_factory=list)
    hunks: List[List[Change]] = field(default_factory=list)  # changes grouped for display, like a unified diff
    hunk_texts: Dict[Tuple[str, ...], str] = field(default_factory=dict)  # display text of each multi-change hunk


def change_id(*parts) -> str:
    return hashlib.sha1("\0".join(str(p) for p in parts).encode()).hexdigest()[:8]


def normalized(lines: Sequence[str]) -> List[str]:
    return [line.rstrip() for line in lines]


def fingerprint(path: str, kind: str, removed: Sequence[str], added: Sequence[str]) -> str:
    """Stable id of a change: the file and the changed lines (trailing whitespace ignored), not where they are."""
    return change_id(path, kind, "\n".join(normalized(removed)), "\n".join(normalized(added)))


def unique_ids(changes: List[Change]) -> None:
    seen: Dict[str, int] = {}
    for change in changes:
        seen[change.id] = seen.get(change.id, 0) + 1
        if seen[change.id] > 1:
            change.id = f"{change.id}-{seen[change.id]}"


def contains_change(text: Optional[str], change: Change) -> bool:
    """Whether a version of the file (e.g. the template's latest) already has this change."""
    if change.kind == "delete":
        return text is None
    if text is None or change.kind == "binary":
        return False
    lines = normalized(text.splitlines())
    if change.kind == "add":
        return lines == normalized(change.added)

    def has(seq: List[str]) -> bool:
        n = len(seq)
        return n == 0 or any(lines[i : i + n] == seq for i in range(len(lines) - n + 1))

    new = normalized(change.before + change.added + change.after)
    old = normalized(change.before + change.removed + change.after)
    return has(new) and (old == new or not has(old))


def strip_marked_blocks(text: str) -> Tuple[str, int]:
    """Remove lines from a `superapp: project-specific` marker to the next `superapp: end` marker, inclusive."""
    out, blocks, inside = [], 0, False
    for line in text.splitlines(keepends=True):
        if not inside and MARKER_START.search(line):
            inside, blocks = True, blocks + 1
            continue
        if inside:
            if MARKER_END.search(line):
                inside = False
            continue
        out.append(line)
    if inside:
        raise ValueError("a `superapp: project-specific` block has no `superapp: end`")
    return "".join(out), blocks


def render_hunk(base: List[str], local: List[str], opcodes: List[Tuple[str, int, int, int, int]]) -> str:
    first, last = opcodes[0], opcodes[-1]
    i1, j1, i2, j2 = first[1], first[3], last[2], last[4]
    lines = [f"@@ -{i1 + 1},{i2 - i1} +{j1 + 1},{j2 - j1} @@\n"]
    for tag, a1, a2, b1, b2 in opcodes:
        if tag == "equal":
            lines += [" " + line for line in base[a1:a2]]
            continue
        lines += ["-" + line for line in base[a1:a2]]
        lines += ["+" + line for line in local[b1:b2]]
    return "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in lines)


def diff_file(path: str, base_text: Optional[str], local_text: Optional[str], local_bytes: Optional[bytes]):
    if base_text is None and local_text is None and local_bytes is not None:
        fc = FileChanges(path, "binary", None, None, local_bytes)
        fc.changes = [Change(fingerprint(path, "binary", [], [hashlib.sha1(local_bytes).hexdigest()]), path, "binary")]
        fc.changes[0].diff = f"Binary file {path} changed\n"
        fc.hunks = [fc.changes]
        return fc
    if base_text is None:
        local = local_text.splitlines(keepends=True)
        fc = FileChanges(path, "add", None, local)
        change = Change(fingerprint(path, "add", [], local), path, "add", added=local)
        change.diff = f"@@ -0,0 +1,{len(local)} @@ (new file)\n" + "".join("+" + line for line in local)
        fc.changes, fc.hunks = [change], [[change]]
        return fc
    if local_text is None:
        base = base_text.splitlines(keepends=True)
        fc = FileChanges(path, "delete", base, None)
        change = Change(fingerprint(path, "delete", base, []), path, "delete", removed=base)
        change.diff = f"@@ -1,{len(base)} +0,0 @@ (file deleted)\n" + "".join("-" + line for line in base)
        fc.changes, fc.hunks = [change], [[change]]
        return fc

    base, local = base_text.splitlines(keepends=True), local_text.splitlines(keepends=True)
    matcher = difflib.SequenceMatcher(None, base, local, autojunk=False)
    # A copy: get_grouped_opcodes() below trims the first and last opcodes of difflib's cached list in place.
    fc = FileChanges(path, "modify", base, local, opcodes=[tuple(op) for op in matcher.get_opcodes()])
    by_opcode: Dict[Tuple, Change] = {}
    for op in fc.opcodes:
        if op[0] == "equal":
            continue
        tag, i1, i2, j1, j2 = op
        change = Change(
            fingerprint(path, "modify", base[i1:i2], local[j1:j2]),
            path,
            "modify",
            op,
            removed=base[i1:i2],
            added=local[j1:j2],
            before=local[max(0, j1 - 2) : j1],
            after=local[j2 : j2 + 2],
        )
        # The change on its own, with context: what an agent or a split shows.
        context = [
            ("equal", max(0, i1 - CONTEXT_LINES), i1, max(0, j1 - CONTEXT_LINES), j1),
            op,
            ("equal", i2, min(len(base), i2 + CONTEXT_LINES), j2, min(len(local), j2 + CONTEXT_LINES)),
        ]
        change.diff = render_hunk(base, local, [c for c in context if c[0] != "equal" or c[2] > c[1]])
        fc.changes.append(change)
        by_opcode[op] = change
    unique_ids(fc.changes)
    for group in matcher.get_grouped_opcodes(CONTEXT_LINES):
        hunk = [by_opcode[op] for op in group if op[0] != "equal" and op in by_opcode]
        fc.hunks.append(hunk)
        fc.hunk_texts[tuple(c.id for c in hunk)] = render_hunk(base, local, group)
    return fc


def selected_text(fc: FileChanges, selected: Set[str]) -> Optional[str]:
    """The file as the template should have it: the base plus the selected changes. None means delete."""
    if fc.kind == "add":
        return "".join(fc.local)
    if fc.kind == "delete":
        return None
    out: List[str] = []
    for op in fc.opcodes:
        tag, i1, i2, j1, j2 = op
        change = next((c for c in fc.changes if c.opcode == op), None)
        if tag != "equal" and change is not None and change.id in selected:
            out += fc.local[j1:j2]
        else:
            out += fc.base[i1:i2]
    return "".join(out)


# ---------------------------------------------------------------------------------------------------------------------
# Collecting the project's edits


def matcher_for(patterns: Sequence[str]):
    import pathspec  # a dependency of copier, which matches _exclude with the same gitignore-style rules

    if hasattr(pathspec, "GitIgnoreSpec"):  # pathspec >= 0.10
        return pathspec.GitIgnoreSpec.from_lines(patterns)
    return pathspec.PathSpec.from_lines("gitwildmatch", patterns)


def local_files(target: Path) -> List[str]:
    """Files of the local copy that git tracks or would track (ignored files such as .env never show up)."""
    result = run_git(["ls-files", "--cached", "--others", "--exclude-standard", "-z"], target, check=False)
    if result.returncode == 0:
        return sorted({p for p in result.stdout.split("\0") if p and (target / p).is_file()})
    files = []
    for root, dirs, names in os.walk(target):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", "node_modules", "venv")]
        files += [str((Path(root) / n).relative_to(target).as_posix()) for n in names]
    return sorted(files)


def tree_files(root: Path) -> List[str]:
    return sorted(str(p.relative_to(root).as_posix()) for p in root.rglob("*") if p.is_file() and ".git" not in p.parts)


def read(path: Path) -> Tuple[Optional[str], Optional[bytes]]:
    data = path.read_bytes()
    try:
        return data.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, data


def collect_changes(target: Path, base_dir: Path, excludes: Sequence[str]):
    """Compare the rendered base with the local copy. Returns (file changes, skipped [(path, reason)])."""
    spec = matcher_for([*COPIER_DEFAULT_EXCLUDES, *excludes])
    # A project-generated app's migrations are the project's (superapp.yml), whatever the template's copier.yml says.
    own_migrations = migrations.is_project_generated(target)
    local = local_files(target)
    base = tree_files(base_dir)
    skipped: List[Tuple[str, str]] = []

    nested = sorted(str(Path(p).parent.as_posix()) for p in local if p.endswith("/" + ANSWERS_FILE))
    base_dirs = {str(Path(p).parent.as_posix()) for p in base}
    new_apps = sorted(
        str(Path(p).parent.as_posix())
        for p in local
        if p.endswith("/apps.py") and str(Path(p).parent.as_posix()) not in base_dirs
    )

    def skip_reason(path: str) -> Optional[str]:
        if path == ANSWERS_FILE:
            return "copier's answers file"
        if path == RECORDS_FILE:
            return "contribute's record of decisions"
        for folder in nested:
            if path.startswith(folder + "/"):
                return f"another template's copy ({folder}/{ANSWERS_FILE})"
        for folder in new_apps:
            if path.startswith(folder + "/"):
                return f"a new app ({folder}); an app goes into its own template"
        if own_migrations and migrations.is_migration_path(path):
            return f"the project's own migrations ({migrations.MARKER_FILE}: migrations: {migrations.PROJECT})"
        if spec.match_file(path):
            return "excluded by the template's copier.yml"
        return None

    files: List[FileChanges] = []
    for path in sorted(set(local) | set(base)):
        reason = skip_reason(path)
        if reason:
            if path in local and path not in (ANSWERS_FILE, RECORDS_FILE):
                skipped.append((path, reason))
            continue
        base_text = base_bytes = local_text = local_bytes = None
        if path in base:
            base_text, base_bytes = read(base_dir / path)
        if path in local:
            local_text, local_bytes = read(target / path)
        if base_bytes is not None or local_bytes is not None:
            if base_bytes != local_bytes or (base_text is None) != (local_text is None):
                if local_bytes is not None:
                    files.append(diff_file(path, None, None, local_bytes))
            continue
        try:
            if local_text is not None:
                local_text, blocks = strip_marked_blocks(local_text)
                if blocks:
                    skipped.append((path, f"{blocks} marked project-specific block(s) left out"))
            if base_text is not None:
                base_text, _ = strip_marked_blocks(base_text)
        except ValueError as e:
            skipped.append((path, str(e)))
            continue
        if base_text == local_text:
            continue
        files.append(diff_file(path, base_text, local_text, None))
    return files, skipped


# ---------------------------------------------------------------------------------------------------------------------
# Template: clone, render the base, branch


def git_url(src_path: str) -> str:
    """copier's shortcuts (gh:, gl:) as git URLs; anything else as is."""
    if src_path.startswith("gh:"):
        return f"https://github.com/{src_path[3:]}.git"
    if src_path.startswith("gl:"):
        return f"https://gitlab.com/{src_path[3:]}.git"
    return src_path[4:] if src_path.startswith("git+") else src_path


def commit_ref(commit: str) -> str:
    """copier records `git describe` output; 'v1.2-3-gabc1234' is commit abc1234."""
    match = re.search(r"-g([0-9a-f]{7,40})$", commit)
    return match.group(1) if match else commit


def default_branch(clone: Path) -> str:
    result = run_git(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], clone, check=False)
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip().split("/", 1)[1]
    for name in ("main", "master"):
        if run_git(["rev-parse", "--verify", "-q", f"origin/{name}"], clone, check=False).returncode == 0:
            return name
    raise ContributeError("Can't tell the template's default branch.")


@dataclass
class Template:
    src_path: str
    commit: str
    answers: dict
    clone: Path
    base: Path
    config: dict

    @property
    def subdirectory(self) -> str:
        return str(self.config.get("_subdirectory") or "").strip("/")

    @property
    def excludes(self) -> List[str]:
        return [str(p) for p in self.config.get("_exclude") or []]


def read_answers(target: Path) -> dict:
    path = target / ANSWERS_FILE
    if not path.is_file():
        raise ContributeError(f"{path} doesn't exist: this folder wasn't created from a template.")
    answers = yaml.safe_load(path.read_text()) or {}
    if not answers.get("_src_path") or not answers.get("_commit"):
        raise ContributeError(f"{path} has no _src_path / _commit.")
    return answers


def prepare_template(target: Path, workdir: Path) -> Template:
    from copier import run_copy

    answers = read_answers(target)
    clone = workdir / "template"
    click.echo(f"Cloning the template ({answers['_src_path']})...", err=True)
    result = subprocess.run(
        ["git", "clone", "--quiet", git_url(answers["_src_path"]), str(clone)], capture_output=True, text=True
    )
    if result.returncode != 0:
        raise ContributeError(f"Can't clone {answers['_src_path']}: {result.stderr.strip()}")
    ref = commit_ref(str(answers["_commit"]))
    if run_git(["rev-parse", "--verify", "-q", f"{ref}^{{commit}}"], clone, check=False).returncode != 0:
        raise ContributeError(f"The template has no version {answers['_commit']} (from {ANSWERS_FILE}).")
    show = run_git(["show", f"{ref}:copier.yml"], clone, check=False)
    if show.returncode != 0:
        show = run_git(["show", f"{ref}:copier.yaml"], clone, check=False)
    config = yaml.safe_load(show.stdout) if show.returncode == 0 else {}

    base = workdir / "base"
    data = {k: v for k, v in answers.items() if not k.startswith("_")}
    click.echo(f"Rendering the template at {answers['_commit']} (the version this copy was made from)...", err=True)
    try:
        run_copy(
            str(clone),
            str(base),
            data=data,
            vcs_ref=ref,
            defaults=True,
            overwrite=True,
            quiet=True,
            skip_tasks=True,
            unsafe=True,  # the template the project already uses, trusted like `update` does
        )
    except Exception as e:  # copier raises its own error types (unsafe template, missing answers, ...)
        raise ContributeError(f"Can't render the template at {answers['_commit']}: {e}.") from e
    return Template(answers["_src_path"], str(answers["_commit"]), answers, clone, base, config or {})


# ---------------------------------------------------------------------------------------------------------------------
# Selecting hunks


def color_diff(text: str) -> str:
    out = []
    for line in text.splitlines():
        if line.startswith("@@"):
            out.append(click.style(line, fg="cyan"))
        elif line.startswith("+"):
            out.append(click.style(line, fg="green"))
        elif line.startswith("-"):
            out.append(click.style(line, fg="red"))
        else:
            out.append(line)
    return "\n".join(out)


def whitespace_only(diff: str) -> bool:
    """True when the hunk only adds or removes blank lines or trailing spaces (often left around a marked block)."""
    removed = [line[1:].strip() for line in diff.splitlines() if line.startswith("-")]
    added = [line[1:].strip() for line in diff.splitlines() if line.startswith("+")]
    return bool(removed or added) and [x for x in removed if x] == [x for x in added if x]


def hunk_text(fc: FileChanges, hunk: List[Change]) -> str:
    return fc.hunk_texts.get(tuple(c.id for c in hunk)) or hunk[0].diff


def visible_hunks(fc: FileChanges, visible: Set[str]) -> List[List[Change]]:
    """The file's hunks, restricted to the visible changes; a partly hidden hunk is shown change by change."""
    hunks: List[List[Change]] = []
    for hunk in fc.hunks:
        kept = [c for c in hunk if c.id in visible]
        if kept == hunk:
            hunks.append(hunk)
        else:
            hunks += [[c] for c in kept]
    return hunks


def select_interactively(files: List[FileChanges], visible: Set[str]) -> Tuple[Set[str], Set[str]]:
    """Ask hunk by hunk. Returns (ids to contribute, ids to keep local)."""
    selected: Set[str] = set()
    local: Set[str] = set()
    help_text = (
        "y - contribute this hunk\n"
        "n - keep it in this project: remembered, not offered again\n"
        "l - later: not now, ask again next time\n"
        "s - split it into smaller hunks\n"
        "a - contribute this and the rest of the file\n"
        "q - stop here (the rest is asked again next time)\n"
        "? - help"
    )
    queues = [(fc, visible_hunks(fc, visible)) for fc in files]
    total = sum(len(hunks) for _, hunks in queues)
    number = 0
    for fc, queue in queues:
        while queue:
            hunk = queue.pop(0)
            number += 1
            notes = []
            if all(whitespace_only(c.diff) for c in hunk):
                notes.append("whitespace only")
            statuses = sorted({c.status for c in hunk if c.status})
            if statuses:
                notes.append("recorded: " + ", ".join(statuses))
            note = f" - {'; '.join(notes)}" if notes else ""
            click.echo(click.style(f"\n{fc.path} ({fc.kind}{note}) - hunk {number}/{total}", bold=True))
            click.echo(color_diff(hunk_text(fc, hunk)))
            options = "y,n,l,s,a,q,?" if len(hunk) > 1 else "y,n,l,a,q,?"
            while True:
                answer = click.prompt(f"Contribute this hunk [{options}]", default="l", show_default=False).strip()
                if answer == "?":
                    click.echo(help_text)
                    continue
                if answer in ("y", "n", "l", "a", "q") or (answer == "s" and len(hunk) > 1):
                    break
                click.echo(f"Answer one of {options}.")
            ids = {c.id for c in hunk}
            if answer == "y":
                selected |= ids
            elif answer == "n":
                local |= ids
            elif answer == "s":
                total += len(hunk) - 1
                number -= 1
                queue[0:0] = [[c] for c in hunk]
            elif answer == "a":
                selected |= ids
                for rest in queue:
                    selected |= {c.id for c in rest}
                break
            elif answer == "q":
                return selected, local
    return selected, local


def as_json(template: Template, target: Path, files, skipped, visible: Set[str], records_path: Path, hint: str) -> str:
    hunks = [
        {
            "id": c.id,
            "path": c.path,
            "kind": c.kind,
            "status": c.status,
            "whitespace_only": whitespace_only(c.diff),
            "diff": c.diff,
        }
        for fc in files
        for c in fc.changes
        if c.id in visible
    ]
    return json.dumps(
        {
            "template": template.src_path,
            "commit": template.commit,
            "target": str(target),
            "records_file": str(records_path),
            "guidance": GUIDANCE,
            "hunks": hunks,
            "skipped": [{"path": p, "reason": r} for p, r in skipped],
            "next": f"django_superapp contribute {hint} --apply-hunks <ids> --keep-local <ids> "
            '-m "<one-line summary>" --yes',
        },
        indent=2,
    )


# ---------------------------------------------------------------------------------------------------------------------
# Remembered decisions


def load_records(target: Path) -> Dict[str, dict]:
    path = target / RECORDS_FILE
    if not path.is_file():
        return {}
    data = yaml.safe_load(path.read_text()) or {}
    return dict(data.get("hunks") or {})


def save_records(target: Path, records: Dict[str, dict]) -> None:
    path = target / RECORDS_FILE
    if not records:
        path.unlink(missing_ok=True)
        return
    header = (
        "# Decisions of `django_superapp contribute` for this copy; commit this file with the project.\n"
        "# local: project-specific, never offered again. contributed: sent in a pull request, hidden until the\n"
        "# template has it (then the record is dropped). Clear: django_superapp contribute --forget ID / --reset.\n"
    )
    body = yaml.safe_dump({"hunks": dict(sorted(records.items()))}, sort_keys=False, allow_unicode=True, width=120)
    path.write_text(header + body)


def record(records: Dict[str, dict], change: Change, outcome: str, **extra) -> None:
    first = next((line.strip() for line in change.added or change.removed if line.strip()), change.kind)
    records[change.id] = {
        "outcome": outcome,
        "path": change.path,
        "change": first[:100],
        "date": time.strftime("%Y-%m-%d"),
        **extra,
    }


# ---------------------------------------------------------------------------------------------------------------------
# Branch, changelog, push, pull request


def write_selection(template: Template, files: List[FileChanges], selected: Set[str]) -> List[str]:
    """Write the selected changes into the clone. Returns the files written; refuses templated (.jinja) files."""
    root = template.clone / template.subdirectory if template.subdirectory else template.clone
    suffix = str(template.config.get("_templates_suffix", ".jinja"))
    written = []
    for fc in files:
        if not any(c.id in selected for c in fc.changes):
            continue
        destination = root / fc.path
        if suffix and not destination.exists() and Path(str(destination) + suffix).exists():
            raise ContributeError(
                f"{fc.path} is a templated file ({fc.path}{suffix}) in the template; contribute that change by hand."
            )
        if fc.kind == "binary":
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(fc.local_bytes)
        else:
            text = selected_text(fc, selected)
            if text is None:
                destination.unlink(missing_ok=True)
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text(text, encoding="utf-8")
        written.append(fc.path)
    return written


# The template's changelog and release notes are generated from commit messages in Conventional Commits:
# `type(scope)!: summary`, with `Upgrade-note:` and `BREAKING CHANGE:` trailers. The same pattern as the
# templates' commit-lint check.
COMMIT_TYPES = ["feat", "fix", "perf", "refactor", "deps", "security", "deprecate", "remove", "docs"]
SUBJECT_RE = re.compile(
    r"^(feat|fix|perf|refactor|deps|security|deprecate|remove|docs|chore|ci|test|style|build|revert)"
    r"(\([\w./-]+\))?!?: \S.{0,99}$"
)


def infer_type(files: List[FileChanges], selected: Set[str]) -> str:
    """feat when the selection only adds files, else fix; the person (or agent) confirms or overrides it."""
    kinds = {c.kind for fc in files for c in fc.changes if c.id in selected}
    return "feat" if kinds == {"add"} else "fix"


def commit_message(summary: str, kind: str, scope: Optional[str], notes: Sequence[str], breaking: Optional[str]) -> str:
    """A Conventional Commit: `kind(scope)!: summary`, then `Upgrade-note:` and `BREAKING CHANGE:` trailers.

    A summary that already is a Conventional Commit subject is used as it is.
    """
    summary = summary.strip()
    if SUBJECT_RE.match(summary):
        subject = summary
    else:
        subject = f"{kind}{f'({scope})' if scope else ''}{'!' if breaking else ''}: {summary}"
    if not SUBJECT_RE.match(subject):
        raise ContributeError(
            f"'{subject}' isn't a valid commit subject: type(scope)!: summary, a summary of at most 100 characters."
        )
    trailers = [f"Upgrade-note: {note.strip()}" for note in notes if note.strip()]
    if breaking:
        trailers.append(f"BREAKING CHANGE: {breaking.strip()}")
    return subject + ("\n\n" + "\n".join(trailers) if trailers else "")


def ask_commit_message(files, selected: Set[str], scope: Optional[str]) -> str:
    click.echo(
        "\nThe template's changelog is generated from the commit message (Conventional Commits): "
        "type(scope): summary, plus Upgrade-note lines for what projects must do by hand."
    )
    kind = click.prompt("Type", type=click.Choice(COMMIT_TYPES), default=infer_type(files, selected))
    scope = click.prompt("Scope (empty for none)", default=scope or "", show_default=bool(scope)).strip() or None
    summary = click.prompt("Summary (one line, what changes for projects)")
    notes = []
    while True:
        note = click.prompt("Upgrade note for projects (empty when done)", default="", show_default=False)
        if not note.strip():
            break
        notes.append(note)
    breaking = click.prompt("What breaks for projects (empty when nothing)", default="", show_default=False)
    return commit_message(summary, kind, scope, notes, breaking.strip() or None)


def bad_subjects(clone: Path, base_branch: str) -> List[str]:
    log = run_git(["log", "--no-merges", "--format=%s", f"origin/{base_branch}..HEAD"], clone, check=False).stdout
    return [subject for subject in log.splitlines() if subject and not SUBJECT_RE.match(subject)]


def github_repo(url: str) -> Optional[str]:
    match = re.match(r"^(?:https://github\.com/|git@github\.com:)([\w.-]+/[\w.-]+?)(?:\.git)?/?$", url)
    return match.group(1) if match else None


def gh_available() -> bool:
    return shutil.which("gh") is not None


def gh(args: Sequence[str], cwd: Path) -> str:
    result = subprocess.run(["gh", *args], cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        raise ContributeError(f"gh {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def publish(clone: Path, branch: str, base_branch: str, title: str, body: str) -> bool:
    """Push the branch and open the pull request. False when the user has to finish by hand (no gh)."""
    origin = run_git(["remote", "get-url", "origin"], clone).stdout.strip()
    repo = github_repo(origin)
    if repo and gh_available():
        permission = gh(["repo", "view", repo, "--json", "viewerPermission", "-q", ".viewerPermission"], clone)
        if permission in ("ADMIN", "MAINTAIN", "WRITE"):
            remote, head = "origin", branch
        else:
            click.echo(f"No write access to {repo}: pushing to your fork.", err=True)
            gh(["repo", "fork", repo, "--remote", "--remote-name", "fork"], clone)
            remote, head = "fork", f"{gh(['api', 'user', '-q', '.login'], clone)}:{branch}"
        run_git(["push", "-u", remote, branch], clone)
        url = gh(
            ["pr", "create", "--repo", repo, "--base", base_branch, "--head", head, "--title", title, "--body", body],
            clone,
        )
        click.echo(f"Opened the pull request: {url}")
        return True
    if repo:
        click.echo(
            f"The GitHub CLI (gh) isn't installed. To finish:\n"
            f"  cd {clone}\n"
            f"  git push <your fork or origin> {branch}\n"
            f"  then open a pull request against {repo}:{base_branch}."
        )
        return False
    run_git(["push", "-u", "origin", branch], clone)
    click.echo(f"Pushed branch {branch} to {origin}; open a pull request (merge request) there against {base_branch}.")
    return True


def finish_instructions(clone: Path, branch: str, base_branch: str) -> str:
    return (
        f"  cd {clone}\n"
        f"  git status                  # the files with conflicts\n"
        f"  # edit them, then: git add <files> && git rebase --continue\n"
        f"  git push origin {branch}    # or your fork; then open a pull request against {base_branch}"
    )


# ---------------------------------------------------------------------------------------------------------------------
# Command


def stdin_is_terminal() -> bool:
    return sys.stdin.isatty()


def parse_ids(value: Optional[str]) -> Optional[Set[str]]:
    if value is None:
        return set()
    if value.strip().lower() == "all":
        return None
    return {part.strip() for part in value.replace(" ", ",").split(",") if part.strip()}


def open_in_desktop(path: Path) -> bool:
    """Open the clone in GitHub Desktop: its `github` CLI if installed, else the macOS app. False if neither."""
    if shutil.which("github"):
        return subprocess.run(["github", str(path)], capture_output=True).returncode == 0
    if sys.platform == "darwin":
        if subprocess.run(["open", "-Ra", "GitHub Desktop"], capture_output=True).returncode == 0:
            return subprocess.run(["open", "-a", "GitHub Desktop", str(path)], capture_output=True).returncode == 0
    return False


def file_in(clone_root: Path, ref: str, path: str) -> Optional[str]:
    result = run_git(["show", f"{ref}:{path}"], clone_root, check=False)
    return result.stdout if result.returncode == 0 else None


def show_never_sent(target: Path, skipped: List[Tuple[str, str]]) -> None:
    if not skipped:
        return
    click.echo(click.style("\nNever sent (listed so you can see them):", bold=True))
    for path, reason in skipped:
        click.echo(f"  {path}: {reason}")
        if "marked project-specific" in reason:
            inside = False
            for line in (target / path).read_text(errors="ignore").splitlines():
                if MARKER_START.search(line):
                    inside = True
                if inside:
                    click.echo(f"    | {line}")
                if inside and MARKER_END.search(line):
                    inside = False


def prepare_branch(template: Template, files, selected: Set[str], branch: str, message: str):
    """Commit the selection on a branch from _commit and rebase it onto the default branch."""
    clone = template.clone
    run_git(["checkout", "-q", "-b", branch, commit_ref(template.commit)], clone)
    written = write_selection(template, files, selected)
    run_git(["add", "-A"], clone)
    run_git(["commit", "-q", "-m", message], clone)
    base_branch = default_branch(clone)
    if run_git(["rebase", f"origin/{base_branch}"], clone, check=False).returncode != 0:
        click.echo(
            f"Conflicts while moving your change onto the template's latest {base_branch}: the template changed the "
            f"same lines since {template.commit}.\nYour change is committed on branch {branch} in a clone; to finish "
            f"by hand:\n{finish_instructions(clone, branch, base_branch)}",
            err=True,
        )
        return None, written
    return base_branch, written


def pr_body(message: str, template: Template, base_branch: str, written: List[str]) -> str:
    subject, _, trailers = message.partition("\n\n")
    return (
        f"{subject}\n\n"
        f"Contributed with `django_superapp contribute` from a project's copy of this template (made from "
        f"{template.commit}). Only edits the project made itself and selected as generic are included; the branch "
        f"is based on {base_branch}.\n\n"
        "Files:\n"
        + "".join(f"- `{path}`\n" for path in written)
        + "\n"
        + (f"Changelog trailers of the commit:\n\n```\n{trailers}\n```\n" if trailers else "")
    )


def desktop_flow(template: Template, base_branch: str, branch: str, message: str, written: List[str]):
    """Leave the changes uncommitted for GitHub Desktop, wait, then check what was committed and pushed.

    Returns (pushed head commit or None, remote name, keep the clone).
    """
    clone = template.clone
    run_git(["reset", "-q", "--mixed", f"origin/{base_branch}"], clone)
    message_file = clone / ".git" / "CONTRIBUTE_MSG"
    message_file.write_text(message + "\n", encoding="utf-8")
    opened = open_in_desktop(clone)
    subject, _, trailers = message.partition("\n\n")
    click.echo(
        f"\nYour selected changes are in {clone}, on branch {branch}, not committed yet"
        f"{' (opened in GitHub Desktop)' if opened else ''}.\n"
        "Review them, commit what should go to the template with this message (summary, then description), and push "
        "the branch (GitHub Desktop offers to fork if you can't push):\n"
        f"  Summary:     {subject}\n"
        + (f"  Description: {trailers}\n".replace("\n", "\n               ") if trailers else "")
    )
    if not opened:
        click.echo(
            f"GitHub Desktop isn't installed; in a terminal:\n  cd {clone}\n  git add -A\n"
            f"  git commit -F .git/CONTRIBUTE_MSG\n  git push -u origin {branch}"
        )
    answer = click.prompt("Press Enter when you've pushed, or q to cancel", default="", show_default=False)
    if answer.strip().lower() == "q":
        click.echo(f"Cancelled. The clone stays in {clone}; the selected hunks are offered again next time.")
        return None, None, True
    if run_git(["rev-list", "--count", f"origin/{base_branch}..HEAD"], clone).stdout.strip() == "0":
        click.echo(f"Nothing was committed on {branch}; the selected hunks are offered again next time.")
        return None, None, False
    run_git(["fetch", "--all", "--quiet"], clone, check=False)
    refs = run_git(
        ["for-each-ref", "--contains", "HEAD", "--format=%(refname:short)", "refs/remotes"], clone
    ).stdout.split()
    pushed = [ref for ref in refs if not ref.endswith(("/HEAD", f"/{base_branch}"))]
    if not pushed:
        click.echo(
            f"The commits on {branch} aren't pushed yet. Push them (GitHub Desktop: Push origin / Publish branch), "
            "then run contribute again or open the pull request yourself; the hunks are offered again until then."
        )
        return None, None, True
    bad = bad_subjects(clone, base_branch)
    if bad:
        click.echo(
            "These commit subjects don't follow Conventional Commits, so the template's commit check will fail and "
            "the changelog can't use them; reword them (type(scope): summary) and push again:\n"
            + "".join(f"  {subject}\n" for subject in bad),
            err=True,
        )
    head = run_git(["rev-parse", "HEAD"], clone).stdout.strip()
    return head, pushed[0].split("/", 1)[0], False


def open_pull_request(clone: Path, remote: str, branch: str, base_branch: str, title: str, body: str) -> str:
    """Open the PR for a pushed branch with gh, or print how. Returns the PR URL or ''."""
    origin_repo = github_repo(run_git(["remote", "get-url", "origin"], clone).stdout.strip())
    remote_repo = github_repo(run_git(["remote", "get-url", remote], clone).stdout.strip())
    upstream_repo = github_repo(run_git(["remote", "get-url", "upstream"], clone, check=False).stdout.strip())
    repo = upstream_repo if remote_repo and remote_repo == origin_repo and upstream_repo else origin_repo
    if not repo or not remote_repo:
        click.echo(f"Pushed {branch} to {remote}; open a pull request there against {base_branch}.")
        return ""
    head = branch if remote_repo == repo else f"{remote_repo.split('/')[0]}:{branch}"
    if gh_available():
        result = subprocess.run(
            [
                "gh",
                "pr",
                "create",
                "--repo",
                repo,
                "--base",
                base_branch,
                "--head",
                head,
                "--title",
                title,
                "--body",
                body,
            ],
            cwd=clone,
            capture_output=True,
            text=True,
        )
        url = result.stdout.strip() or re.search(r"https://\S+", result.stderr or "")
        url = url if isinstance(url, str) else (url.group(0) if url else "")
        if result.returncode == 0 or "already exists" in (result.stderr or ""):
            click.echo(f"Pull request: {url}")
            return url
        click.echo(f"gh couldn't open the pull request ({result.stderr.strip()}).")
    compare = f"https://github.com/{repo}/compare/{base_branch}...{head}?expand=1"
    click.echo(f"Open the pull request: {compare}")
    return compare


@click.command(short_help="Send the generic part of your edits back to a template.")
@click.argument("target_directory", default=".", type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option(
    "--all",
    "show_all",
    is_flag=True,
    help="Full check: also show hunks recorded as local or contributed, "
    "changes already in the template, and what is never sent (excluded paths, marked blocks).",
)
@click.option(
    "--json", "json_output", is_flag=True, help="Print the hunks with ids as JSON (for coding agents) and stop."
)
@click.option(
    "--apply-hunks", "apply_hunks", metavar="IDS", help="Contribute these hunk ids (comma-separated, or 'all')."
)
@click.option(
    "--keep-local", "keep_local", metavar="IDS", help="Record these hunk ids as project-specific (not offered again)."
)
@click.option(
    "-m",
    "--message",
    help="Commit summary; the template's changelog is generated from it. Plain text becomes `type(scope): text` "
    "(see --type, --scope); a full Conventional Commit subject is used as it is. Also the pull request title.",
)
@click.option(
    "--type", "kind", type=click.Choice(COMMIT_TYPES), help="Commit type (default: feat for new files only, else fix)."
)
@click.option("--scope", help="Commit scope (default: the app folder; none for the project root).")
@click.option(
    "--upgrade-note",
    "upgrade_notes",
    multiple=True,
    help="A manual step for projects (repeatable): an Upgrade-note trailer.",
)
@click.option(
    "--breaking", metavar="TEXT", help="What breaks for projects: a BREAKING CHANGE trailer and `!` in the subject."
)
@click.option("--branch", help="Branch name in the template (default: contribute/<folder>-<date>).")
@click.option(
    "--auto",
    "--no-desktop",
    "auto",
    is_flag=True,
    help="Commit, push and open the PR without GitHub Desktop (implied by --apply-hunks).",
)
@click.option("--dry-run", is_flag=True, help="Show the selected patch only; don't make a branch, push or open a PR.")
@click.option("--yes", is_flag=True, help="With --auto: push and open the pull request without asking.")
@click.option("--forget", metavar="IDS", help="Forget the recorded decisions for these hunk ids, then stop.")
@click.option("--reset", is_flag=True, help="Forget all recorded decisions for this copy, then stop.")
def contribute(
    target_directory,
    show_all,
    json_output,
    apply_hunks,
    keep_local,
    message,
    kind,
    scope,
    upgrade_notes,
    breaking,
    branch,
    auto,
    dry_run,
    yes,
    forget,
    reset,
):
    """Send the generic part of your edits back to the template of TARGET_DIRECTORY.

    TARGET_DIRECTORY is a shared app (superapp/apps/<app>) or the project root: any folder with a
    .copier-answers.yml. The template is rendered at the version the copy was made from, so only your own edits are
    offered, hunk by hunk: y contribute, n keep in this project (remembered), l later, s split, a rest of file, q
    stop. Template-excluded paths, the migrations of a project-generated app (superapp.yml: `migrations: project`)
    and `superapp: project-specific` ... `superapp: end` blocks are never sent.

    By default the selected hunks land, uncommitted, on a new branch of a template clone that opens in GitHub
    Desktop: review, commit and push there, press Enter, and contribute opens the pull request. --auto commits,
    pushes and opens it itself. Decisions are kept in TARGET_DIRECTORY/.superapp-contribute.yml (commit it): hunks
    kept local are not offered again, contributed ones stay hidden until the template has them.

    The template's changelog is generated from the commit message, in Conventional Commits: `type(scope): summary`
    (feat, fix, perf, refactor, deps, security, deprecate, remove, docs), plus an `Upgrade-note:` line for every step
    projects must do by hand and `BREAKING CHANGE:` when it breaks something. contribute asks for them (or takes -m,
    --type, --scope, --upgrade-note, --breaking).

    \b
    Examples:
      django_superapp contribute superapp/apps/admin_portal            pick hunks, review in GitHub Desktop
      django_superapp contribute superapp/apps/admin_portal --all      full check, including recorded hunks
      django_superapp contribute superapp/apps/admin_portal --json     hunks with ids, for coding agents
      django_superapp contribute superapp/apps/admin_portal --apply-hunks 3f9a1c2e --keep-local 77b0d1e4 \\
          --type fix -m "login form keeps the email after an error" --upgrade-note "run make migrate" --yes
    """
    target = target_directory.resolve()
    records = load_records(target)
    if reset or forget:
        wanted = parse_ids(forget) or set()
        removed = [rid for rid in list(records) if reset or any(rid.startswith(w) for w in wanted)]
        for rid in removed:
            records.pop(rid)
        save_records(target, records)
        click.echo(
            f"Forgot {len(removed)} decision(s) in {target / RECORDS_FILE}." if removed else "No such decisions."
        )
        return

    agent = json_output or apply_hunks is not None or keep_local is not None
    interactive = stdin_is_terminal() and not agent
    if not (agent or interactive):
        raise ContributeError("Not a terminal: use --json to list the hunks, then --apply-hunks <ids>.")
    auto = auto or apply_hunks is not None

    workdir = Path(tempfile.mkdtemp(prefix="superapp-contribute-"))
    keep_workdir = False
    try:
        template = prepare_template(target, workdir)
        files, skipped = collect_changes(target, template.base, template.excludes)
        base_branch = default_branch(template.clone)
        root = Path(template.subdirectory) if template.subdirectory else Path()

        # What the template has by now, and what was decided before.
        dropped = 0
        for fc in files:
            latest = (
                file_in(template.clone, f"origin/{base_branch}", str(root / fc.path)) if fc.kind != "binary" else None
            )
            for change in fc.changes:
                if contains_change(latest, change):
                    change.status = "in the template"
                    if records.get(change.id, {}).get("outcome") == "contributed":
                        records.pop(change.id)
                        dropped += 1
                elif change.id in records:
                    change.status = records[change.id].get("outcome")
        if dropped:
            save_records(target, records)
            click.echo(f"{dropped} contributed hunk(s) are in the template now; their records were dropped.", err=True)
        all_changes = [c for fc in files for c in fc.changes]
        visible = {c.id for c in all_changes if show_all or c.status is None}
        hidden = [c for c in all_changes if c.id not in visible]

        if json_output:
            click.echo(as_json(template, target, files, skipped, visible, target / RECORDS_FILE, str(target_directory)))
            return
        if not show_all:
            for path, reason in skipped:
                click.echo(f"Skipped {path}: {reason}", err=True)
            if hidden:
                counts: Dict[str, int] = {}
                for change in hidden:
                    counts[change.status] = counts.get(change.status, 0) + 1
                summary = ", ".join(f"{n} {status}" for status, n in sorted(counts.items()))
                click.echo(f"Hidden: {summary}. --all shows them.", err=True)

        if keep_local is not None:
            wanted = parse_ids(keep_local)
            unknown = (wanted or set()) - {c.id for c in all_changes}
            if unknown:
                raise ContributeError(f"Unknown hunk ids: {', '.join(sorted(unknown))}. List them with --json.")
            for change in all_changes:
                if wanted is None or change.id in wanted:
                    record(records, change, "local")
            save_records(target, records)
            click.echo(f"Recorded {len(wanted or all_changes)} hunk(s) as kept local in {target / RECORDS_FILE}.")
            if apply_hunks is None:
                return

        if not visible:
            click.echo("No changes of your own to offer" + (" (--all shows recorded ones)." if hidden else "."))
            if show_all:
                show_never_sent(target, skipped)
            return

        if apply_hunks is not None:
            wanted = parse_ids(apply_hunks)
            unknown = (wanted or set()) - {c.id for c in all_changes}
            if unknown:
                raise ContributeError(f"Unknown hunk ids: {', '.join(sorted(unknown))}. List them with --json.")
            selected = visible if wanted is None else wanted
        else:
            selected, kept = select_interactively(files, visible)
            for change in all_changes:
                if change.id in kept:
                    record(records, change, "local")
            if kept:
                save_records(target, records)
                click.echo(f"Recorded {len(kept)} hunk(s) as kept local in {target / RECORDS_FILE} (commit it).")
            if show_all:
                show_never_sent(target, skipped)
        if not selected:
            click.echo("Nothing selected.")
            return

        if dry_run:
            for fc in files:
                if not any(c.id in selected for c in fc.changes):
                    continue
                if fc.kind == "binary":
                    click.echo(f"Binary file {fc.path} changed")
                    continue
                old, new = "".join(fc.base or []), selected_text(fc, selected) or ""
                patch = difflib.unified_diff(
                    old.splitlines(keepends=True), new.splitlines(keepends=True), f"a/{fc.path}", f"b/{fc.path}"
                )
                click.echo("".join(patch), nl=False)
            return

        scope = scope if scope is not None else (None if (target / "manage.py").exists() else target.name)
        if message:
            message = commit_message(
                message, kind or infer_type(files, selected), scope or None, upgrade_notes, breaking
            )
        elif interactive:
            message = ask_commit_message(files, selected, scope)
        else:
            raise ContributeError(
                "-m/--message is needed: the commit summary (Conventional Commits), also the PR title."
            )
        branch = branch or f"contribute/{target.name.replace('_', '-')}-{time.strftime('%Y%m%d-%H%M')}"
        base_branch, written = prepare_branch(template, files, selected, branch, message)
        if base_branch is None:  # rebase conflict: the clone stays for finishing by hand
            keep_workdir = True
            raise SystemExit(1)
        chosen = [c for c in all_changes if c.id in selected]

        if not auto:
            head, remote, keep_workdir = desktop_flow(template, base_branch, branch, message, written)
            if head is None:
                return
            committed = [c for c in chosen if contains_change(file_in(template.clone, head, str(root / c.path)), c)]
            url = open_pull_request(
                template.clone,
                remote,
                branch,
                base_branch,
                message.partition("\n\n")[0],
                pr_body(message, template, base_branch, written),
            )
            for change in committed:
                record(records, change, "contributed", **({"pr": url} if url else {}))
            save_records(target, records)
            left = len(chosen) - len(committed)
            click.echo(
                f"Recorded {len(committed)} contributed hunk(s) in {target / RECORDS_FILE} (commit it)."
                + (f" {left} selected hunk(s) weren't committed and are offered again next time." if left else "")
            )
            return

        click.echo(f"Prepared branch {branch} ({len(written)} file(s)) on top of {base_branch}.", err=True)
        if not yes and (not interactive or not click.confirm("Push it and open a pull request?", default=True)):
            keep_workdir = True
            click.echo(f"Not pushed. To finish by hand:\n  cd {template.clone}\n  git push origin {branch}")
            return
        published = publish(
            template.clone,
            branch,
            base_branch,
            message.partition("\n\n")[0],
            pr_body(message, template, base_branch, written),
        )
        keep_workdir = not published
        if published:
            for change in chosen:
                record(records, change, "contributed")
            save_records(target, records)
            click.echo(f"Recorded {len(chosen)} contributed hunk(s) in {target / RECORDS_FILE} (commit it).")
    finally:
        if keep_workdir:
            shutil.rmtree(workdir / "base", ignore_errors=True)
        else:
            shutil.rmtree(workdir, ignore_errors=True)
