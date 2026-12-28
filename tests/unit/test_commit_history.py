"""A repository named on GitHub is fetched before it is read, and one that cannot be fetched is named rather than silently left out."""

from __future__ import annotations

import subprocess
from pathlib import Path

from pm.channelbrief.commit_history import ENV_HISTORY_DIR, people, readable


def from_disk(monkeypatch, tmp_path, hub):
    """Stand a folder of repositories in for https://github.com/, so fetching needs no network."""
    monkeypatch.setenv(ENV_HISTORY_DIR, str(tmp_path / "history"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{hub}/.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "https://github.com/")


def make_repo(folder: Path, message: str) -> None:
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    subprocess.run(["git", "-C", str(folder), "-c", "user.name=Ada", "-c", "user.email=a@example.test", "commit", "-q", "--allow-empty", "-m", message],
                   check=True, capture_output=True)


def test_a_repository_on_github_is_fetched_into_the_history_folder(monkeypatch, tmp_path):
    make_repo(tmp_path / "hub" / "me" / "thing.git", "from the organisation")
    from_disk(monkeypatch, tmp_path, tmp_path / "hub")

    folders, stale = readable([Path("github:me/thing")])

    assert stale == [] and folders == [tmp_path / "history" / "me__thing"]
    log = subprocess.run(["git", "-C", str(folders[0]), "log", "--remotes", "--format=%s"], check=True, capture_output=True, text=True).stdout
    assert log.split("\n")[0] == "from the organisation"


def test_a_repository_never_fetched_that_cannot_be_reached_is_left_out_and_named(monkeypatch, tmp_path):
    from_disk(monkeypatch, tmp_path, tmp_path / "no-such-hub")

    assert readable([Path("/a/folder"), Path("github:me/gone")]) == ([Path("/a/folder")], ["me/gone"])


def test_an_entry_that_is_not_an_owner_and_a_name_is_not_fetched(monkeypatch, tmp_path):
    monkeypatch.setenv(ENV_HISTORY_DIR, str(tmp_path / "history"))

    assert readable([Path("github:me/thing/../../x")]) == ([], ["me/thing/../../x"])
    assert not (tmp_path / "history").exists()


def test_each_git_name_stands_for_one_member_whatever_its_case():
    assert people("Ada King=Ada|ada-k ; Bo=bo;broken") == {"ada": "Ada King", "ada-k": "Ada King", "bo": "Bo"}
    assert people(None) == {}
