# Commands, Keep and /undo

What the [README](../README.md#user-control) leaves out.

## How a command runs

1. The model asks for a command and names one folder that it needs. The first card shows the command, the folder and what isn't in the copy.
2. After your Approve, the runner copies that folder to a place in memory, and the shell runs the command there. The shell has a container of its own, with no network, no secrets and none of your real files.
3. When the command ends, everything that it started ends too. The runner compares the copy with what it was before.
4. If nothing changed, you're done. The phone gives the exit code, and `/log_3` shows what the command printed.
5. If something changed, the second card lists all of it, with Discard and Keep. The copy is emptied in any case. Keep brings in exactly what is on the list.

A command is stopped after two minutes. What it had changed by then is on the second card, which says that it can be half done. If a command finds a way to hold on for longer, Doudou gives out no other one until it's gone. `docker compose restart shell` ends it.

On the first card, with a cloud model, you also read: "It can print any file in that copy. What it prints, and the names of links it makes, goes to api.anthropic.com." That happens before the second card, so Discard doesn't take it back.

## What the second card shows

- One line for each file or folder that is deleted, changed, new or moved. Below it is the diff of a text, or all of a new one.
- A deleted file whose content is also somewhere else has "still in" and that name. If those words are missing, the command's folder has no other copy of it.
- What isn't text can't be shown. The card has the name, the size and, for new content, the beginning of its SHA-256, a fingerprint.
- A `!` marks what is likely to run later or to be read without being asked for: a file that can run, a script that begins with `#!`, a name that begins with a dot, `ABOUT.md`, and a text that was replaced by something that can't be shown. It's a hint, not a check.
- If a list is too long for one message, all of it comes ahead as a file. The card with the buttons follows, with as many lines as there is room for.
- If the card can't be sent, nothing is kept.

You keep all of it or nothing. If you want a part, discard it and say what should be different.

## What isn't in the copy, and what can't be kept

- `private/` is never in the copy, also not with a local model.
- Links, `.git`, pipes, files that Doudou can't open and names of more than 255 bytes (about 85 Chinese characters) aren't in the copy either. The first card names them. `.DS_Store`, a note of the Mac's Finder, is left out without a word.
- A command can't change `.git`, write into `private/` or write over a file that was not in its copy. Then nothing of its work can be kept, and it says why.
- Links that a command makes are named on the card and left out. So are new permissions of a folder that was there before.
- A file whose content changed gets a new date, and loses the tags that Finder gave it. One that moved keeps both, if the disk allows it.
- A file that was read-only can be changed or deleted after your yes. Its line then says "was read-only".
- The old and new contents of one set of changes can be 30 MB. Over that, nothing can be kept. Moved files and deleted duplicates don't count.

[Limits](../README.md#limits) says how large the copy can be, and how to make more room.

## All of it or none

While a change comes in, the old files wait in a folder in your workspace. Its name begins with `.doudou-`. When all is in place, it's deleted.

- If something goes wrong on the way, such as a full disk, Doudou puts the old files back and says so.
- If Doudou or the computer stops in the middle, the next start or your next message puts them back, as far as the disk has kept them. Until that's done, no file is read or changed, and `/delete` erases nothing, because the records are needed for it.
- If a file can't go back to its place, because you have put another one there, it stays in that folder and the phone names the folder. Nothing else goes on until you have moved your own file away, or taken what you need from that folder and deleted it.
- If you save a file while a change to that same file comes in, Doudou notices in nearly all cases and takes the change back. There's a gap of an instant between its last look and the move, and a version that is saved right there can be lost.

A folder in the workspace that is a mount of its own can be read, but not changed.

## /undo

`/undo` takes back the latest change, and `/undo 12` that of call 12. Both show a card first. For what a command changed, the number of the command works, and so does the number of its Keep card.

The files have to be as that change left them. If you or a later call changed one, `/undo` names it and does nothing. So undo the later change before the older one. You can undo an undo.

On a disk that keeps no permissions, such as one formatted with exFAT, `/undo` of a new file is refused. The file stays, and you can delete it yourself.

It works at every tool setting, because you ask for it yourself, and it can reach files in `private/` that a local model changed.

## Why it can take a while

The container of the shell leaves after each command, and Docker starts a clean one, so nothing in `/tmp` or in memory waits for the next command. On a busy computer that can take minutes, and Doudou waits five at most. After ten seconds the phone says that the command isn't done yet. `/stop` ends it, and nothing of it is kept.
