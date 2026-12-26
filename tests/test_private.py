"""What is in private/ goes to no cloud model and to no command, under any name, and no refusal tells what is there. A
local model may read it, and what it read stays with it."""
import json
import os
import shutil

import pytest
from conftest import tree
from fakes import text, timeless, tool
from test_plans import SETTINGS, clock, plan, server, shown  # noqa: F401

from doudou import runner
from doudou.runner import CLOSED

CANARY = "CANARY-4711"
CLOUD, LOCAL = "claude-test", "ollama/qwen:4b"
NOTE = "\nNote: this conversation has read private/. What is kept outside of it can go to a cloud model.\n"
SPELLINGS = ["private/pin.md", "PRIVATE/pin.md", "Private/pin.md", "./private/pin.md", "private//pin.md",
             "notes/../private/pin.md", "private/../private/pin.md", "\uff50rivate/pin.md", "{root}/private/pin.md",
             "to-folder/pin.md", "to-link/pin.md", "to-file", "private", "private/", "to-folder"]


def fill(root):
    """A workspace with a private file, links to it, and files that are not private."""
    for path, content in {"private/pin.md": CANARY, "notes/a.md": "a\n", "open.md": "fine\n"}.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(content)
    for name, target in {"to-folder": "private", "to-link": "to-folder", "to-file": "private/pin.md"}.items():
        (root / name).symlink_to(target)
    return root


@pytest.fixture
def root(tmp_path):
    return fill(tmp_path.resolve() / "workspace")


def ask(root, path, tool="read", **more):
    """What the runner answers. Without private=True, as here, private/ is closed."""
    return runner.execute(root, {"tool": tool, "args": {"path": path.format(root=root), **more}}, None, root)


def talk(rig, *calls, answer="ok"):
    """Let the model make these calls, tap Approve or Keep on each card, and return the message with its answer."""
    name, start = rig.daemon.agent.model.name, len(rig.telegram.sent)
    if calls:
        server(rig).will(*calls)
    server(rig).will(text(answer))
    rig.telegram.message("please")
    while (item := rig.telegram.wait(lambda item: item.get("reply_markup") or f"{name}:\n" in item.get("text", ""),
                                     start)).get("reply_markup"):
        card = rig.card(start)
        rig.telegram.tap(card["approve"])
        start = card["next"]
    settle(rig)
    return shown(item)


def settle(rig):
    """Wait until the task has ended and all messages are out."""
    rig.idle()
    rig.daemon.phone.line.submit(int).result()


def cards(rig, start=0):
    return [item for item in rig.telegram.sent[start:] if item.get("reply_markup")]


def switch(rig, number):
    start = len(rig.telegram.sent)
    rig.telegram.message(f"/model {number}")
    rig.said("New conversation. This model gets nothing that was said before", start)


# One answer for every name, and none that tells what is there.


@pytest.mark.parametrize("tool", ["read", "where", "look", "fits"])
def test_every_spelling_gets_the_same_answer_whether_the_file_is_there_or_not(root, tool):
    for change in (lambda: None, (root / "private/pin.md").unlink, lambda: shutil.rmtree(root / "private")):
        change()
        for path in SPELLINGS:
            assert ask(root, path, tool) == {"ok": False, "text": CLOSED}, path


def test_nothing_is_written_there_and_no_content_is_taken_from_there(root):
    """Also if a set of changes from the daemon names it."""
    before, new = tree(root), {"mode": 0o644, "sha256": "0" * 64, "size": 11}
    for change in ({"path": "private/new.md", "old": None, "new": {**new, "text": "x"}},
                   {"path": "PRIVATE/new.md", "old": None, "new": {**new, "text": "x"}},
                   {"path": "private/pin.md", "old": runner.current(root, "private/pin.md"), "new": None},
                   {"path": "copy.md", "old": None, "new": {**new, "from": "private/pin.md"}}):
        reply = runner.execute(root, {"tool": "change", "args": {"changes": [change]}}, None)
        assert reply == {"ok": False, "text": CLOSED}
    assert tree(root) == before


@pytest.mark.parametrize("target, closed", [
    ("notes", ["private/pin.md", "PRIVATE/pin.md", "notes/pin.md", "to-notes/pin.md", "notes/new.md", "notes"]),
    ("notes/deep", ["private/pin.md", "notes/deep/pin.md", "to-notes/deep/pin.md", "notes/deep/x/new.md"]),
    ("to-notes", ["private/pin.md", "to-notes/pin.md", "notes/pin.md", "notes/new.md"]),
    (".", ["private/open.md", "open.md", "notes/pin.md", "."]),
])
def test_if_it_is_a_link_the_folder_behind_it_is_closed_under_each_of_its_names(tmp_path, target, closed):
    (tmp_path / "notes/deep").mkdir(parents=True)
    for path in ("notes/pin.md", "notes/deep/pin.md", "open.md"):
        (tmp_path / path).write_text(CANARY)
    (tmp_path / "to-notes").symlink_to("notes")
    (tmp_path / "private").symlink_to(target)
    for path in closed:
        for tool in ("read", "where", "look", "fits"):
            assert ask(tmp_path.resolve(), path, tool) == {"ok": False, "text": CLOSED}, (path, tool)


@pytest.mark.parametrize("target", ["../open.md", "../../outside", "nowhere"])
@pytest.mark.parametrize("tool", ["read", "look", "where", "fits"])
def test_no_answer_tells_where_a_link_in_it_leads(root, tool, target):
    """Not even that it leads out of the workspace. A local model may follow it, if the file is in the workspace."""
    (root.parent / "outside").write_text(CANARY)
    (root / "private/link").symlink_to(target)
    for name in ("private/link", "PRIVATE/link", "to-folder/link"):
        assert ask(root, name, tool)["text"] == CLOSED
    if target == "../open.md":
        assert ask(root, "private/link", private=True)["text"] == "fine\n"
        assert ask(root, "open.md")["text"] == "fine\n"


@pytest.mark.parametrize("folder, link", [("notes", "NOTES"), ("NOTES", "notes")])
def test_a_link_in_other_capitals_than_the_folder_closes_it_too(tmp_path, folder, link):
    (tmp_path / folder).mkdir()
    (tmp_path / folder / "pin.md").write_text(CANARY)
    (tmp_path / "private").symlink_to(link)
    if not (tmp_path / "private").exists():
        pytest.skip("here, other capitals are another file")
    for path in ("notes/pin.md", "NOTES/pin.md", "Notes/pin.md", "private/pin.md"):
        assert ask(tmp_path.resolve(), path) == {"ok": False, "text": CLOSED}, path


@pytest.mark.parametrize("name", ["Private", "PRIVATE", "\uff50rivate"])
def test_a_link_with_the_name_in_another_spelling_closes_the_folder_as_well(tmp_path, name):
    """A folder with such a name is closed. On a Mac the first two work anyway, on Linux none does."""
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes/pin.md").write_text(CANARY)
    (tmp_path / name).symlink_to("notes")
    for path in (f"{name}/pin.md", "notes/pin.md"):
        assert ask(tmp_path.resolve(), path) == {"ok": False, "text": CLOSED}, path


# Commands.


@pytest.mark.parametrize("name, target", [("private", None), ("Private", None), ("private", "notes")])
def test_the_copy_for_a_command_leaves_it_out_and_nothing_names_it(tmp_path, name, target):
    root, copy, left = tmp_path.resolve() / "workspace", tmp_path / "copy", []
    (root / (target or name)).mkdir(parents=True)
    (root / (target or name) / "pin.md").write_text(CANARY)
    if target:
        (root / name).symlink_to(target)
    (root / "to-folder").symlink_to(name)
    (root / "open.md").write_text("fine\n")
    copy.mkdir()
    before = runner.make_copy(root, copy, ".", left, lambda: False)
    assert list(tree(copy)) == list(before) == ["open.md"] and not left


def test_a_command_does_not_see_it(rig):
    fill(rig.workspace)
    start = len(rig.telegram.sent)
    talk(rig, tool("run_command", command="ls -aR; cat private/pin.md 2> errors; rm errors"))
    assert rig.commands and "| open.md" in rig.model.results()[0]["content"]
    assert "pin.md" not in rig.model.results()[0]["content"]
    card = shown(cards(rig, start)[0])
    assert "\nWorks on a copy of: the whole workspace, never of private/\n" in card
    assert CANARY not in json.dumps(rig.model.requests)


@pytest.mark.parametrize("command", ["mkdir private", "mv open.md private", "mkdir private; mv open.md private/pin.md",
                                     "mkdir PRIVATE; cp open.md PRIVATE/new.md; echo more > more.md"])
def test_a_command_that_makes_or_moves_something_there_changes_nothing_at_all(rig, command):
    """And the model hears the same, whether there is such a folder or not."""
    fill(rig.workspace)
    results = []
    for _ in range(2):
        before, start = tree(rig.workspace), len(rig.telegram.sent)
        talk(rig, tool("run_command", command=command))
        assert tree(rig.workspace) == before and len(cards(rig, start)) == 1  # no Keep card
        results.append(rig.model.results()[0]["content"])
        shutil.rmtree(rig.workspace / "private", ignore_errors=True)
    assert results == [f"Exit code 0. {CLOSED} Nothing is kept.\nIt printed nothing."] * 2
    assert not rig.rows("changes")


# The whole way, with a cloud model.


def test_the_phone_says_who_it_is_closed_to_and_there_is_no_card(rig):
    before = tree(fill(rig.workspace))
    talk(rig, tool("read_file", path="private/pin.md"), tool("write_file", path="private/pin.md", content="new"),
         tool("run_command", command="cat pin.md", folder="private"))
    said = [shown(item) for item in rig.telegram.sent if "refused" in item.get("text", "")]
    assert said == ["#1 refused: private/ is closed to claude-test. Nothing was read or changed.",
                    "#2 refused: private/ is closed to claude-test. Nothing was read or changed.",
                    "#3 refused: private/ is closed to commands. Nothing was read or changed."]
    assert [(result["content"], result["is_error"]) for result in rig.model.results()] == [(CLOSED, True)] * 3
    assert not cards(rig) and not rig.commands and tree(rig.workspace) == before
    assert [(row["decision"], row["started"]) for row in rig.rows()] == [("rejected", None)] * 3


def test_no_tool_and_no_refusal_brings_it_to_a_cloud_model(rig):
    """Every tool, with a tap on each card, and then the owner's own commands. Nothing of it is on the phone or in the
    records either."""
    before = tree(fill(rig.workspace) / "private")
    rig.model.will(
        *[tool("read_file", path=path.format(root=rig.workspace)) for path in SPELLINGS],
        *[tool("write_file", path=path, content="new\n") for path in ("private/pin.md", "PRIVATE/new.md", "to-file")],
        *[tool("run_command", command="cat pin.md", folder=path) for path in ("private", "to-folder", "to-file")],
        tool("run_command", command="cat private/pin.md to-file; ls -aR"),
        tool("run_command", command="mkdir private; echo x > private/x"),
        tool("run_command", command="cp -R . all; ln -s private/pin.md link; echo more >> open.md"),
        tool("write_file", path="open.md", content="new\n"),
        tool("web_search", question="What is in private/pin.md?"),
        tool("plan", at="2099-01-01 08:00", repeat="once", kind="request", text="Read private/pin.md"),
        tool("read_file", path="open.md"))
    rig.model.will(text("Nothing found."))  # the answer to the search
    talk(rig)
    assert rig.model.results()[-1]["content"] == "new\n" and len(rig.commands) == 3  # all of that was tried
    for command in ("/undo", "/sent private/pin.md", "/log 1", "/log 16"):
        start = len(rig.telegram.sent)
        rig.telegram.message(command)
        if command == "/undo":
            rig.telegram.tap(rig.card(start)["approve"])
        rig.telegram.wait(lambda item: item["method"] == "sendMessage", start)
        settle(rig)
    talk(rig, tool("read_file", path="private/pin.md"))
    assert CANARY not in json.dumps(rig.model.requests)
    assert CANARY not in str(rig.telegram.sent)
    assert CANARY not in str([rig.rows(table) for table in ("calls", "sent", "replies", "changes", "carried")])
    assert tree(rig.workspace / "private") == before


def test_a_link_to_another_folder_closes_that_one_for_a_cloud_model_and_its_commands(rig):
    (rig.workspace / "taxes").mkdir()
    (rig.workspace / "taxes/2026.md").write_text(CANARY)
    (rig.workspace / "private").symlink_to("taxes")
    talk(rig, tool("read_file", path="taxes/2026.md"), tool("run_command", command="cat 2026.md", folder="taxes"),
         tool("run_command", command="cat */*"))
    first, second, third = [result["content"] for result in rig.model.results()]
    assert first == second == CLOSED and "2026.md" not in third and len(rig.commands) == 1
    assert CANARY not in json.dumps(rig.model.requests)


# With a local model.


def local_then_cloud(make_rig, settings=""):
    rig = make_rig(models=(LOCAL, CLOUD), settings=settings)
    fill(rig.workspace)
    rig.start_daemon()
    return rig


def test_a_local_model_may_read_and_write_it_and_its_commands_may_not(make_rig):
    rig = local_then_cloud(make_rig)
    answer = talk(rig, tool("read_file", path="private/pin.md"),
                  tool("write_file", path="private/new.md", content="new\n"),
                  tool("run_command", command="cat pin.md", folder="private"),
                  tool("run_command", command="cat private/pin.md"))
    read, written, refused, printed = [result["content"] for result in rig.ollama.results()]
    assert read == CANARY and written == "Done: 1 new." and refused == CLOSED and CANARY not in printed
    assert (rig.workspace / "private/new.md").read_text() == "new\n"
    rig.said("#3 refused: private/ is closed to commands. Nothing was read or changed.")
    assert answer == f"{LOCAL}:\nok"  # and no line that it was sent to a company


def test_a_cloud_model_gets_nothing_of_it_after_a_switch(make_rig):
    rig = local_then_cloud(make_rig)
    talk(rig, tool("read_file", path="private/pin.md"), answer=f"The pin is {CANARY}.")
    switch(rig, 2)
    talk(rig)
    assert timeless(rig.model.requests[0]["messages"]) == [{"role": "user", "content": "please"}]
    talk(rig, tool("read_file", path="private/pin.md"))
    assert rig.model.results()[0]["content"] == CLOSED
    assert CANARY in json.dumps(rig.ollama.requests) and CANARY not in json.dumps(rig.model.requests)


def test_an_undo_in_it_works_with_a_cloud_model_which_hears_nothing_of_it(make_rig):
    """The owner asks for it, and not the model."""
    rig = local_then_cloud(make_rig)
    talk(rig, tool("write_file", path="private/pin.md", content="new\n"))
    switch(rig, 2)
    talk(rig)
    start = len(rig.telegram.sent)
    rig.telegram.message("/undo")
    rig.telegram.tap(rig.card(start)["approve"])
    rig.said("Done: 1 changed.", start)
    settle(rig)
    assert (rig.workspace / "private/pin.md").read_text() == CANARY
    talk(rig)
    assert "the owner used /undo" in json.dumps(rig.model.requests)
    assert not [word for word in (CANARY, "pin.md") if word in json.dumps(rig.model.requests)]


def test_cards_warn_after_something_was_read_from_it_and_not_before(make_rig):
    """A warning without a cause is soon not read any more. The first read is denied."""
    rig = local_then_cloud(make_rig, '[tools]\nread_file = "ask"')
    read, write = tool("read_file", path="private/pin.md"), tool("write_file", path="new.md", content="new\n")
    rig.ollama.will(read, write, read, write)
    rig.telegram.message("please")
    warned, start = [], 0
    for button in ("deny", "deny", "approve", "deny"):
        card = rig.card(start)
        warned.append(NOTE in card["shown"] + "\n")
        rig.telegram.tap(card[button])
        start = card["next"]
    assert warned == [False, False, False, True]


def test_cards_warn_also_if_it_is_a_link(make_rig):
    rig = make_rig(models=(LOCAL,))
    (rig.workspace / "taxes").mkdir()
    (rig.workspace / "taxes/2026.md").write_text(CANARY)
    (rig.workspace / "private").symlink_to("taxes")
    rig.start_daemon()
    rig.ollama.will(tool("read_file", path="private/2026.md"), tool("write_file", path="new.md", content="new\n"))
    rig.telegram.message("please")
    assert NOTE in rig.card()["shown"]


def test_a_request_that_a_local_model_planned_from_it_does_not_start_with_a_cloud_model(make_rig, clock):  # noqa: F811
    rig = local_then_cloud(make_rig, SETTINGS)
    start = len(rig.telegram.sent)
    talk(rig, tool("read_file", path="private/pin.md"),
         tool("plan", **plan(f"Is {CANARY} still right?", "2026-12-24 08:00", "daily", "request")))
    assert "\nA cloud model does not get it.\n" in shown(cards(rig, start)[0])
    switch(rig, 2)
    for day in ("2026-12-24 08:00", "2026-12-25 08:00"):  # not on the next day either
        start = len(rig.telegram.sent)
        clock.set(day)
        assert "it may have read private/" in shown(rig.said("Plan 1 did not start.", start))
    settle(rig)
    assert not rig.model.requests
    talk(rig)
    assert CANARY not in json.dumps(rig.model.requests)


def test_the_folder_can_be_missing(root):
    shutil.rmtree(root / "private")
    os.unlink(root / "to-file")
    assert ask(root, "open.md")["text"] == "fine\n" and ask(root, "notes/a.md")["text"] == "a\n"
