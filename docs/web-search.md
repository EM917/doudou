# Web search

What the [README](../README.md#web-search) leaves out.

## What is sent

The agent writes a question. Doudou sends it to the Claude model you are talking to, in a request of its own. That request holds the question, today's date and a fixed instruction, and none of the agent's other tools. Anthropic runs the search. The answer comes back with the search terms, the sources and the pages that were opened.

A conversation with a local model has no web search, because the question would go to Anthropic.

## When it asks

- With `web_search = "log"` in `config.toml`, a plain question is searched without asking you. With `"ask"`, every question waits for your tap.
- When in doubt about a web address, Doudou asks: `node.js` looks like one too. But it does not know every way to write one.
- For one message of yours, the agent can search ten questions without a tap. Each one after that asks.
- The card shows the whole question. After you tap Approve, Anthropic can also open pages for it.
- The answer to a question that you did not approve comes from what the search engine returns.

## What it costs

One question can lead to at most five searches and five pages. Anthropic charges [$10 per 1000 searches](https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-search-tool), plus the tokens.

## What can go wrong

- **A page can be wrong, or try to mislead the model.** What it says is marked as text from the web. Every later card in that conversation reminds you that such text was read.
- **A planted text can steer the next question.** Text in a file or on a page can try to get the content of your files into it. With `"log"`, the words of a plain question are at Anthropic and the search engine before you see them. If you do not want that, set `"ask"` in `config.toml` or send `/tools web_search ask`, and read the whole question before you approve it.
- **A planted text can steer a reply.** It can try to put the content of a file into a link. No card asks about that, so look at the address before you tap it.

## Who else sees it

The search engine may see the search terms. If you approved the question, the servers of the pages get requests, and what you approved can reach them. These requests come from Anthropic and not from your machine.

## How to check it

After a search, find its request with `/sent`. From your files and your conversation, it holds the question and nothing else.

`/log` shows the search terms and the pages that Anthropic reports. If you stop a search or the connection breaks, that report can be missing. If a search ended early, the log gives the reason and not the half answer. The replies themselves are in `replies.json` after an `/export`.

Tests: [`tests/test_search.py`](../tests/test_search.py).
