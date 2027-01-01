# Feeds and posts

What the [README](../README.md#feeds-and-posts) leaves out.

With `bridge_url` in `config.toml`, the agent gets two more tools: `read_feed` and `send_post`. Doudou passes both on to a program on the same computer, the bridge. It has the sign-ins that some sites need, so Doudou itself never holds them. `bridge_url` takes no address of another computer.

The bridge isn't in this repository yet. What this page says about it is how mine works.

## Who gets what

| | Goes to |
|---|---|
| What the agent looks up | Reddit, or Algolia if Reddit can't be read; for X, X itself, FxTwitter or Algolia; for Hacker News, that site or Algolia |
| A post, after your tap | the site it's for |
| What comes back | the model you talk to, so also its company if that's a cloud model |

The model writes the query. It can hold words from your conversation and your files, and Doudou can't tell if it does.

`/log` has each query and each post. `/sent` doesn't, except as a part of the conversation, because it lists what went to a model.

The bridge keeps answers for a while, with the query, in a file of its own. It also keeps the pictures and the text of each post you approve, until you delete them yourself. `/delete` and `/export` don't reach any of that.

## When it asks

With `read_feed = "log"`, a query goes out without a card, except:

- **It's long.** A query with more than 120 characters waits for your tap, and the name of the source counts too. The addresses of up to four posts on X, Reddit or Hacker News don't, but a title at the end of one does.
- **The model is local.** Then each query waits, because nothing else in that conversation goes further than Telegram. Only the plain list of sources comes without a card.
- **It's the 26th.** For one message of yours, the agent can read 25 times without a tap. In a planned request no card comes after that: further reads don't run, and Doudou says at the end how many.

The card says which of the three it is. In a planned request, a long query doesn't wait for you. It doesn't run, and the model is told to use fewer words. A local model does wait there, once for each query, so don't let one read feeds while you're asleep.

A short query can still carry something from a file, and 25 short ones can carry more. If you don't want that, set `"ask"` or send `/tools read_feed ask`.

A post always waits, whatever the settings say. You get the pictures first, then a card with the text. If the bridge would send other pictures than those, it refuses.

## What the phone shows

Above the answer stands what the agent asked for:

```
Asked through the bridge: x "claude code tips" (14,210 characters) /log_12
```

Doudou writes this line. The words in quotes are the model's. After 80 characters, or before an address that doesn't fit, it only says how many more there are. It says how much came back, not what that was or if it was all of a post. `/log_12` has all of it. After five reads it just counts the rest.

## What can go wrong

- **A post can try to mislead the model.** What comes back is marked as text from the web, and later cards in that conversation remind you of it.
- **A site can object.** Reading or posting through a program can be against its rules, and it can limit or close the account. Look at the rules first, and don't use an account that you can't lose.
- **A long read costs money.** With a cloud model, all that comes back is paid for as tokens. Doudou sets no limit. My bridge cuts one thread at about 100,000 characters, but one read can bring several.

Tests: [`tests/test_bridge.py`](../tests/test_bridge.py), with a stand-in for the bridge.
