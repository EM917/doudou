# Web search

What the [README](../README.md#web-search) leaves out.

## What is sent

The agent writes a question. Doudou sends it to the Claude model you are talking to, or to the one in `search_model`, in a request of its own. That request holds the question, today's date and a fixed instruction. It has none of the agent's other tools, no file and nothing else of your conversation. But the model writes the question, so words from your files can be in it. Anthropic runs the search. The answer comes back with the search terms, the pages that were opened and the pages it cites.

A conversation with a local model has no web search, because the question would go to Anthropic.

The line "Sent to" above an answer names files and commands, not search questions. `/sent` has them. [Another line](../README.md#transparency) can name numbers in the answer that are in nothing the model read. It's a rough check.

## When it asks

- With `web_search = "log"` in `config.toml`, a plain question is searched without asking you. With `"ask"`, every question waits for your tap.
- When in doubt about a web address, Doudou asks: `node.js` looks like one too. But it doesn't know every way to write one.
- For one message of yours, the agent can search ten questions without a tap. Each one after that asks.
- In a planned request there is no card after the ten, because you may be asleep: further questions aren't searched. Doudou tells you at the end, and `/log` has them. Among the ten, one that seems to hold a web address still waits for your tap, and with `"ask"` each one does.
- The card shows the whole question. After you tap Approve, Anthropic can also open pages for it.
- Without your tap no page is opened. The answer comes from what the search engine returns.

## What it costs

One question can lead to at most five searches and five pages. Anthropic charges [$10 per 1000 searches](https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-search-tool), plus the tokens. The text of the results counts as tokens, and that's most of the cost: one planned report of mine asked ten questions, which became 36 searches. By the price list that was about $2.20 with `claude-opus-5-6`, and only $0.36 of it for the searches themselves.

To spend less, name a cheaper Claude model in `config.toml`, above `[tools]`:

```toml
search_model = "claude-haiku-5-5"
```

It gets the questions and nothing else. The model you talk to still writes the questions and the answer. For the same number of tokens, that report would have cost about $0.40 to look up. I haven't measured that, and a smaller model can misread a page more easily, so check a few of its answers. `/model` and the card of a search name the model that does it.

## What can go wrong

- **A page can be wrong, or try to mislead the model.** What it says is marked as text from the web. Every later card in that conversation reminds you that such text was read.
- **A planted text can steer the next question.** Text in a file or on a page can try to get the content of your files into it. With `"log"`, the words of a plain question are at Anthropic and the search engine before you see them. If you don't want that, set `"ask"` in `config.toml` or send `/tools web_search ask`, and read the whole question before you approve it.
- **A planted text can steer a reply.** It can try to put the content of a file into a link. No card asks about that, so look at the address before you tap it.

## Who else sees it

The search engine may see the search terms. If you approved the question, the servers of the pages get requests, and what you approved can reach them. These requests come from Anthropic and not from your machine.

## How to check it

After a search, find its request with `/sent`. From your files and your conversation, it holds the question and nothing else.

`/log` shows the search terms, the pages that were opened and the pages the answer cites, but not every result of the search. If you stop a search or the connection breaks, that report can be missing. If a search ended early, the log gives the reason and not the half answer. The replies themselves are in `replies.json` after an `/export`.

Tests: [`tests/test_search.py`](../tests/test_search.py).
