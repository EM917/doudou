# Reminders and planned requests

What the [README](../README.md#reminders-and-a-morning-report) leaves out.

## Two kinds

**A reminder** is a text that the bot sends you at a set time. No model runs for it. With `plan = "log"` in `config.toml` it is set without asking, and the phone shows at once what was set and for when.

**A request** goes to the model you have chosen by that time, as if you had sent it, in a new conversation. The card shows the time, the repeat and the whole text. You approve it once, and it can start many times. If you do not answer the cards that it sends you then, they count as denied.

Both run once, daily, from Monday to Friday, or weekly. For a morning report, say: "Every weekday at 8:00, read today.md and tell me what is open and what else I planned for today." The answer is recorded like every finished reply, so an `/export` has it later too.

There can be 50 plans at most, with 2000 characters each at most.

## See them, remove them, stop them

- `/plans` lists them, and `/plans off 3` removes number 3. They are kept in `data/plans.json`.
- `/tools plan off` stops new ones, and nothing that is planned runs while it is off.

## When one is late, lost or comes twice

- The clock of the computer has to be right. If the computer was off or asleep, a plan that was missed comes once when Doudou is back, with the time it was due. A daily one that was missed five times also comes once.
- A request waits while another task runs.
- In rare cases a reminder is lost or comes twice: lost if Doudou stops just as it sends it, or if Telegram has a problem and three more tries over about a minute fail too; twice if it did arrive and just Telegram's answer got lost. A request can also be lost if Doudou stops just as it starts it, but it does not start twice.
- When the clocks change, a daily 8:00 stays 8:00 in the `timezone` from your `config.toml`.

## What the model gets

- With each message of yours, the model gets the date, the time and the name of your time zone. If the message waited because the computer slept, it also gets the time at which you sent it.
- The text of a planned request can go to a cloud model, also when a local model wrote it. But if you had chosen a local model that is no longer in `config.toml`, no cloud model takes its place: Doudou does not start, and says what to do.
- With a planned request, the model gets your other plans for that day too. If it is a cloud model, it does not get the texts of those that a local model set.

A request costs what a message costs, each time.

## What can go wrong

Text planted in a file or on a page can talk the model into a misleading reminder. So a reminder names the model that set it, and its text is marked as a quote.

Tests: [`tests/test_plans.py`](../tests/test_plans.py).
