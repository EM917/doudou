"""A name that gets other capitals and nothing else. On most Macs, and in Docker there, both spellings open the same
file, so there these tests say more than on Linux."""
import pytest
from conftest import tree
from fakes import tool

from doudou import runner
from doudou.changes import swapped


def names(folder):
    return sorted(path.name for path in folder.iterdir())


def test_undo_gives_a_file_the_capitals_back_that_a_command_took(rig):
    (rig.workspace / "IMG.JPG").write_text("photo")
    rig.model.will(tool("run_command", command="mv IMG.JPG img.jpg", folder="."))
    rig.telegram.message("please")
    card = rig.keep_card(rig.card())
    rig.telegram.tap(card["approve"])
    rig.said("claude-test:\nok", card["next"])
    rig.idle()
    assert names(rig.workspace) == ["img.jpg"]
    start = len(rig.telegram.sent)
    rig.telegram.message("/undo")
    rig.said("", start)  # a card, or a refusal
    assert "is not as" not in rig.telegram.sent[start]["text"]
    card = rig.card(start)
    rig.telegram.tap(card["approve"])
    rig.said("#3 approved. Done: ", card["next"])
    assert names(rig.workspace) == ["IMG.JPG"]


@pytest.mark.parametrize("old, new", [("IMG.JPG", "img.jpg"), ("Notes", "notes")])
def test_the_runner_can_tell_if_a_change_of_capitals_is_in_place(tmp_path, old, new):
    """The daemon asks this after a crash, and tells the owner."""
    root, copy = tmp_path / "workspace", tmp_path / "copy"
    for folder in root, copy:
        (folder / "Notes").mkdir(parents=True)
        (folder / "Notes/today.md").write_text("one")
        (folder / "IMG.JPG").write_text("photo")
    before, first = runner.scan(copy)[0], tree(root)
    (copy / old).rename(copy / new)
    changes = runner.compare(root, copy, before, runner.scan(copy)[0])
    assert runner.check(root, changes)[0] == "old"
    runner.change_all(root, changes, False)
    assert new in names(root) and old not in names(root)
    assert runner.check(root, changes)[0] == "new"
    assert runner.check(root, swapped(changes))[0] == "old"
    runner.change_all(root, swapped(changes), False)
    assert tree(root) == first


def test_a_move_checks_the_folder_when_lstat_still_remembers_a_moved_file(tmp_path, monkeypatch):
    """In a Linux container on a Mac's disk, lstat can still see img.jpg for a second after IMG.JPG moved away."""
    import os

    root, waiting = tmp_path / "workspace", tmp_path / "waiting"
    for folder in root, waiting:
        folder.mkdir()
    (waiting / "new0").write_text("photo")
    real_lstat = os.lstat
    stale = real_lstat(waiting / "new0")
    monkeypatch.setattr(os, "lstat", lambda path, *a, **kw: stale if path == "img.jpg" else real_lstat(path, *a, **kw))
    here = os.open(waiting, os.O_RDONLY)
    try:
        runner.move(root, "img.jpg", here, "new0", back=True)
        assert (root / "img.jpg").read_text() == "photo"
        (waiting / "new1").write_text("other")
        with pytest.raises(runner.Refused):
            runner.move(root, "img.jpg", here, "new1", back=True)
    finally:
        os.close(here)
