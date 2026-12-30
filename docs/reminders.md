# Reminders and planned requests

What the [README](../README.md#reminders-and-a-morning-report) leaves out.

## Two kinds

**A reminder** is a text that the bot sends you at a set time. No model runs for it. With `plan = "log"` in `config.toml` it's set without asking, and the phone shows at once what was set and for when.

**A request** goes to the model you've chosen by that time, as if you had sent it, in a new conversation. The card shows the time, the repeat and the whole text. You approve it once, and it can start many times. Each time, one line on the phone says that it starts and with which model. `/plans` shows its text.

Both run once, daily, from Monday to Friday, or weekly. For a morning report, say: "Every weekday at 8:00, read today.md and tell me what is open and what else I planned for today." The answer is recorded like every finished reply, so an `/export` has it later too.

There can be 50 plans at most, with 2000 characters each at most.

## Cards at that time

A planned request doesn't get around any card. If it wants to change a file or run a command, it asks, every time. If you don't answer in time, that counts as a no. The card with what a command changed waits for an hour.

With `web_search = "log"`, it can search ten questions without a tap, like a message of yours. After that no card comes: further ones aren't searched, and the bot says at the end how many. If you answer one of its cards in words, that counts as a new message: ten more, and then each one asks. A question that seems to hold a web address waits for your tap, so tell it to leave addresses out. Feeds have [rules of their own](bridge.md#when-it-asks): 25 reads, no long queries, and with a local model a tap for each one.

With `read_file = "first"`, a planned request also waits for your tap when it needs a file that this company hasn't had, or that a command, `/undo` or a local model has changed since. Without the tap it goes on without that file. So let the model read the files once, on the day you plan the request, and use fixed file names. The model is told to read them when it plans, but I haven't seen yet if a real one does.

## See them, remove them, stop them

- `/plans` lists them, and `/plans off 3` removes number 3. They're kept in `data/plans.json`.
- `/tools plan off` stops new ones, and nothing that is planned runs while it's off.

## When one is late, lost or comes twice

- The clock of the computer has to be right. If the computer was off or asleep, a plan that was missed comes once when Doudou is back, with the time it was due. A daily one that was missed five times also comes once.
- A request waits while another task runs or a card waits. A reminder doesn't.
- In rare cases a reminder is lost or comes twice. It's lost if Doudou stops just as it sends it, or if Telegram has a problem and three more tries over about a minute fail too. It comes twice if it did arrive and just Telegram's answer got lost. A request can also be lost if Doudou stops just as it starts it, but it doesn't start twice.
- When the clocks change, a daily 8:00 stays 8:00 in the `timezone` from your `config.toml`.

## What the model gets

- With each message of yours, the model gets the date, the time and the name of your time zone. If the message waited because the computer slept, it also gets the time at which you sent it.
- A request that a local model planned doesn't go to a cloud model, because the local one may have read `private/`. If you've switched to a cloud model by then, the phone shows you the text, and you can send it yourself. The other way round, a local model does run a request that a cloud model planned.
- If you had chosen a local model that is no longer in `config.toml`, no cloud model takes its place. Doudou doesn't start, and says what to do.
- With a planned request, the model gets your other plans for that day too. A cloud model doesn't get the texts of those that a local model set.

A request costs what a message costs, each time.

## What can go wrong

Text planted in a file or on a page can talk the model into a misleading reminder. So a reminder names the model that set it, and its text is marked as a quote.

Tests: [`tests/test_plans.py`](../tests/test_plans.py).
