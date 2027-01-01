"""Stand-ins for the two outside services, Telegram and the model API, as real HTTP servers on localhost."""
import email
import html
import itertools
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

OWNER, STRANGER = 1001, 2002


class Server:
    def __init__(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                fake.answer_get(self)

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                fake.answer(self, body)

            def reply(self, code, body, kind="application/json"):
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.changed = threading.Condition()
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, args=(0.02,), daemon=True).start()

    def answer_get(self, handler):
        handler.reply(404, b"not found", "text/plain")

    def close(self):
        self.http.shutdown()
        self.http.server_close()


def cleaned(text):
    """What Telegram does to a message (clean_input_string and fix_formatted_text in its library TDLib):
    some characters are dropped, tabs become spaces and blank space at the end is cut."""
    text = re.sub("[\r\u2028-\u202e\u030a\u0333\u033f]", "", text).replace("\t", " ")
    return re.sub(r"\s+(</pre>)?$", r"\1", text)


# Some of the endings that make a link of a bare name (is_common_tld in TDLib)
ENDINGS = set("ai app cc com data dev in inc java map md mk ml mm mov net org pid pl pm properties ps pub py rs sh so tf "
              "zip".split())
ADDRESS = re.compile(r"""((?:https?|ftp)://|[\w.+-]+@)?([\w~-]*\.[\w.~-]*)(?::\d+)?
                         ([/?\#][^\s<>"\xab\xbb\u2000-\u200b\u200e\u200f\u2016-\u206f]*)?""", re.VERBOSE)


def links(text):
    """What Telegram makes a link in a message (match_urls and merge_entities in TDLib): a full web address, a mail
    address, and any name with such an ending. It makes none of what touches fixed width."""
    plain, fixed = "", []
    for part in re.split("(<(?:pre|code)>.*?</(?:pre|code)>)", re.sub("</?blockquote>", "", text), flags=re.DOTALL):
        inside = html.unescape(re.sub("</?(?:pre|code)>", "", part))
        if inside and part.startswith(("<pre>", "<code>")):
            fixed.append((len(plain), len(plain) + len(inside)))
        plain += inside
    found = []
    for address in ADDRESS.finditer(plain):
        whole, host = address[0].rstrip(".:;,('?!`"), address[2].rstrip(".")
        ending = host.rpartition(".")[2].lower()
        if ("://" in (address[1] or "") or ending in ENDINGS) and not any(
                address.start() < end and start < address.start() + len(whole) for start, end in fixed):
            found.append(whole)
    return found


class FakeTelegram(Server):
    def __init__(self):
        self.updates, self.sent, self.failing, self.files, self.closed = [], [], {}, {}, False
        self.numbers = itertools.count(1)  # of messages; both sides together, as in a real chat with a bot
        self.hold = None  # how many seconds the latest request for updates was ready to wait
        self.confirmed = 0  # a request for update 5 confirms those before it, and they are not sent again
        super().__init__()

    def answer_get(self, handler):
        if "/file/bot" in handler.path:
            rel = handler.path.split("/file/", 1)[1].partition("/")[2]
            for path, raw in self.files.values():
                if path == rel:
                    return handler.reply(200, raw, "application/octet-stream")
        handler.reply(404, b'{"ok": false, "description": "file not found"}')

    def answer(self, handler, body):
        method = handler.path.rsplit("/", 1)[1]
        kind = handler.headers["Content-Type"]
        if kind.startswith("multipart/"):
            message = email.message_from_bytes(b"Content-Type: " + kind.encode() + b"\r\n\r\n" + body)
            parts, photos = {}, []
            for part in message.get_payload():
                name = part.get_param("name", header="content-disposition")
                raw = part.get_payload(decode=True)
                if part.get_content_type().startswith("image/"):
                    photos.append(raw)
                else:
                    parts[name] = raw.decode()
            document = parts.pop("document", None)
            params = {key: json.loads(value) if key in ("reply_markup", "media") else value
                      for key, value in parts.items()}
        else:
            params, document, photos = json.loads(body), None, []
        with self.changed:
            if method == "getUpdates":
                if self.closed:
                    return handler.reply(401, b'{"ok": false, "description": "Unauthorized"}')
                self.confirmed, self.hold = max(self.confirmed, params["offset"]), params["timeout"]
                fresh = lambda: [u for u in self.updates if u["update_id"] >= self.confirmed]
                self.changed.wait_for(lambda: fresh() or self.closed, timeout=min(0.2, params["timeout"]))
                return handler.reply(200, json.dumps({"ok": True, "result": fresh()}).encode())
            if self.failing.get(method):
                code, extra = self.failing[method].pop(0)
                return handler.reply(code, json.dumps({"ok": False, "description": "test", **extra}).encode())
            if method == "getFile":
                item = self.files.get(params["file_id"])
                if not item:
                    return handler.reply(400, b'{"ok": false, "description": "bad file_id"}')
                path, raw = item
                return handler.reply(200, json.dumps({
                    "ok": True, "result": {"file_id": params["file_id"], "file_path": path, "file_size": len(raw)},
                }).encode())
            if "text" in params:
                params["text"] = cleaned(params["text"])
            if params.get("parse_mode"):  # names in fixed width go in a list, so that a test can read the text as it is
                key = "caption" if "caption" in params else "text"
                params["names"] = [html.unescape(name) for name in re.findall("<code>(.*?)</code>", params[key])]
                params["links"] = links(params[key])
                params[key] = re.sub("</?code>", "", params[key])
            number = next(self.numbers)
            self.sent.append({"method": method, "document": document, "photos": photos, "number": number, **params})
            self.changed.notify_all()
            result = [{"message_id": number}] if method == "sendMediaGroup" else {"message_id": number}
            handler.reply(200, json.dumps({"ok": True, "result": result}).encode())

    def push(self, **update):
        with self.changed:
            self.updates.append({"update_id": len(self.updates) + 1, **update})
            self.changed.notify_all()

    def message(self, text, sender=OWNER, chat=None, **more):
        self.push(message={"message_id": next(self.numbers), "from": {"id": sender}, "chat": {"id": chat or sender},
                           "text": text, **more})

    def upload_photo(self, raw, caption="", sender=OWNER, media_group_id=None):
        fid = f"pic-{len(self.files) + 1}"
        self.files[fid] = (f"photos/{fid}.jpg", raw)
        msg = {"message_id": next(self.numbers), "from": {"id": sender}, "chat": {"id": sender},
               "photo": [{"file_id": "thumb-ignored", "file_size": 10}, {"file_id": fid, "file_size": len(raw)}]}
        if caption:
            msg["caption"] = caption
        if media_group_id:
            msg["media_group_id"] = media_group_id
        self.push(message=msg)

    def upload_document(self, raw, file_name="file.pdf", caption="", sender=OWNER, reported_size=None):
        fid = f"doc-{len(self.files) + 1}"
        self.files[fid] = (f"documents/{fid}_{file_name}", raw)
        msg = {"message_id": next(self.numbers), "from": {"id": sender}, "chat": {"id": sender},
               "document": {"file_id": fid, "file_name": file_name,
                            "file_size": len(raw) if reported_size is None else reported_size}}
        if caption:
            msg["caption"] = caption
        self.push(message=msg)

    def tap(self, data, sender=OWNER):
        self.push(callback_query={"id": "tap", "from": {"id": sender}, "data": data})

    def wait(self, test, after=0, seconds=15):
        """Return the earliest thing the bot sent, from index `after`, that passes `test`."""
        find = lambda: next((item for item in self.sent[after:] if test(item)), None)
        with self.changed:
            found = self.changed.wait_for(find, timeout=seconds)
            assert found, f"not sent within {seconds} s; sent so far: {self.sent[after:]}"
            return found


def timeless(messages):
    """The messages, without the line that tells the model the time. Each one from the owner has to start with it."""
    owners = [message for message in messages if isinstance(message["content"], str)]
    line = re.compile(r"\[[A-Z][a-z]+day, \d{4}-\d\d-\d\d \d\d:\d\d, [\w/]+\]\n")
    assert owners and all(line.match(message["content"]) for message in owners), owners
    return [{**message, "content": line.sub("", message["content"], count=1)} if message in owners else message
            for message in messages]


def text(content):
    return {"type": "text", "text": content}


def thinking(signature):
    return {"type": "thinking", "thinking": "", "signature": signature}


def tool(name, /, **args):
    """A call by the model. A command works on the whole workspace if the test names no folder."""
    return {"type": "tool_use", "name": name, "input": {"folder": "."} | args if name == "run_command" else args}


def lookup(name, result, /, **args):
    """What a server tool leaves in a reply: the call and its result. Both have the same number."""
    number, caller = f"srvtoolu_{time.monotonic_ns()}", {"type": "direct"}
    return ({"type": "server_tool_use", "id": number, "name": name, "input": args, "caller": caller},
            {"type": f"{name}_tool_result", "tool_use_id": number, "content": result, "caller": caller})


def cited(content, *citations):
    return {"type": "text", "text": content, "citations": list(citations)}


class FakeModel(Server):
    """Plays a list of replies. A reply is what stream() takes, or a function that answers the request itself.
    Stands in for Ollama too: `details` is what its /api/show says about a model."""

    def __init__(self):
        self.replies, self.requests, self.headers, self.details = [], [], [], {}
        super().__init__()

    def will(self, *blocks, stop=None, usage=None):
        stop = stop or ("tool_use" if blocks[-1]["type"] == "tool_use" else "end_turn")
        self.replies.append((blocks, stop, usage))

    def will_fail(self, code, kind, message="test"):
        body = json.dumps({"type": "error", "error": {"type": kind, "message": message}}).encode()
        self.replies.append(lambda handler: handler.reply(code, body))

    def answer(self, handler, body):
        if handler.path == "/api/show":
            return handler.reply(200, json.dumps(self.details).encode())
        with self.changed:
            self.headers.append(str(handler.headers))
            self.requests.append(json.loads(body))
            self.changed.notify_all()
            reply = self.replies.pop(0) if self.replies else ((text("ok"),), "end_turn")
        if callable(reply):
            return reply(handler)
        handler.reply(200, stream(*reply), "text/event-stream")

    def wait_for_requests(self, count, seconds=15):
        with self.changed:
            assert self.changed.wait_for(lambda: len(self.requests) >= count, timeout=seconds)

    def results(self):
        """The tool results in the latest request."""
        return [block for block in self.requests[-1]["messages"][-1]["content"] if block["type"] == "tool_result"]


def stream(blocks, stop, final=None):
    """The server-sent events of one Messages API reply. `final` has the token counts at its end."""
    usage = {"input_tokens": 1, "output_tokens": 1}
    events = [{"type": "message_start", "message": {
        "id": "msg_test", "type": "message", "role": "assistant", "model": "test", "content": [],
        "stop_reason": None, "stop_sequence": None, "usage": usage}}]
    for index, block in enumerate(blocks):
        more = [{"type": "citations_delta", "citation": citation} for citation in block.get("citations", ())]
        if block["type"] == "text":
            start, delta = {"type": "text", "text": ""}, {"type": "text_delta", "text": block["text"]}
        elif block["type"] == "thinking":
            start = {"type": "thinking", "thinking": "", "signature": ""}
            delta = {"type": "signature_delta", "signature": block["signature"]}
        elif block["type"].endswith("_tool_result"):  # comes in one piece
            start, delta = block, None
        else:
            start = {"id": f"toolu_{time.monotonic_ns()}_{index}", **block, "input": {}}
            start.pop("raw", None)
            raw = block.get("raw", json.dumps(block["input"]))
            delta = {"type": "input_json_delta", "partial_json": raw}
        events += [{"type": "content_block_start", "index": index, "content_block": start},
                   *({"type": "content_block_delta", "index": index, "delta": part} for part in [delta, *more] if part),
                   {"type": "content_block_stop", "index": index}]
    if stop:
        events += [{"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
                    "usage": final or usage}, {"type": "message_stop"}]
    return "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events).encode()
