import subprocess
from pathlib import Path

import pytest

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


class TemplateRepo:
    """A copier template as a bare git repository, with a working clone to publish new versions from."""

    def __init__(self, root: Path, name: str, files: dict, answers_file: bool = True):
        self.source = root / f"{name}-src"
        self.bare = root / f"{name}.git"
        self.source.mkdir()
        self.write({**({"{{_copier_conf.answers_file}}.jinja": ANSWERS_TEMPLATE} if answers_file else {}), **files})
        git("init", "-q", "-b", "main", cwd=self.source)
        git("add", "-A", cwd=self.source)
        git("commit", "-q", "-m", "first", cwd=self.source)
        git("clone", "-q", "--bare", str(self.source), str(self.bare), cwd=root)
        git("remote", "add", "origin", str(self.bare), cwd=self.source)

    def write(self, files: dict):
        for path, text in files.items():
            target = self.source / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)

    def release(self, tag: str, files: dict = None, message: str = None):
        if files:
            self.write(files)
            git("add", "-A", cwd=self.source)
            git("commit", "-q", "-m", message or tag, cwd=self.source)
        git("tag", tag, cwd=self.source)
        git("push", "-q", "origin", "main", "--tags", cwd=self.source)


@pytest.fixture
def make_template(tmp_path):
    def make(name, files, answers_file=True):
        return TemplateRepo(tmp_path, name, files, answers_file)

    return make
