"""The owner's Telegram chat: a small Bot API client, and messages that are never cut without a word."""
import html
import json
import re
import secrets
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

MESSAGE_UNITS, CAPTION_UNITS = 4096, 1024  # Bot API limits, counted here in UTF-16 units
PAUSES = 2, 10, 60  # seconds before each further try to send something
# Python calls these printable, but Telegram drops the opening three and the others are blank on a screen.
UNSEEN = re.compile("[\u030a\u0333\u033f\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\uffa0\ufe00-\ufe0f"
                    "\U00013441\U00013442\U00016fe4\U0001d159\U000e0100-\U000e01ef]|<(?=U\\+)")  # and a fake <U+...>
GAP = re.compile(" {40,}")  # enough to push the rest of a line off a small screen


class TelegramError(Exception):
    def __init__(self, code, description):
        super().__init__(f"Telegram error {code}: {description}")
        self.code = code


def units(text):
    return len(text.encode("utf-16-le")) // 2


def visible(text):
    """Spell out characters that a phone would hide or reorder, and those that Telegram drops or changes."""
    text = UNSEEN.sub(lambda found: f"<U+{ord(found[0]):04X}>", text)
    text = "".join(c if c == "\n" or c.isprintable() else f"<U+{ord(c):04X}>" for c in text)
    return GAP.sub(lambda found: f"<U+0020 x {len(found[0])}>", text)


def marked(text):
    """Give each line of a quoted text a mark, so that none can pass for a line of the message around it."""
    return "\n".join(f"| {line}" for line in text.split("\n"))


class Phone:
    def __init__(self, token, chat, api="https://api.telegram.org"):
        self.url, self.chat = f"{api}/bot{token}/", chat
        self.line = ThreadPoolExecutor(1)  # everything goes out in order, and nobody but `send` waits for it

    def call(self, method, params, file=None, timeout=30):
        kind = "application/json"
        body = json.dumps(params).encode()
        if file is not None:
            line = f"--{secrets.token_hex(16)}"
            kind = f"multipart/form-data; boundary={line[2:]}"
            fields = "".join(f'{line}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n'
                             f"{value if isinstance(value, str) else json.dumps(value)}\r\n"
                             for key, value in params.items())
            head = (f'{fields}{line}\r\nContent-Disposition: form-data; name="document"; filename="message.txt"\r\n'
                    "Content-Type: text/plain; charset=utf-8\r\n\r\n")
            body = head.encode() + file.encode() + f"\r\n{line}--\r\n".encode()
        request = urllib.request.Request(self.url + method, body, {"Content-Type": kind})
        for last in (False, True):
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    return json.load(response)["result"]
            except urllib.error.HTTPError as error:
                try:
                    answer = dict(json.load(error))
                except Exception:  # an error page of something in between
                    answer = {}
                wait = answer.get("parameters", {}).get("retry_after")
                if wait and not last:
                    time.sleep(wait)
                    continue
                raise TelegramError(error.code, answer.get("description", "no description")) from None
            except urllib.error.URLError as error:  # no connection; the reason does not hold the address with the token
                raise TelegramError(0, error.reason) from None
            except Exception as error:  # a timeout, half an answer, or one that is not from Telegram
                raise TelegramError(0, type(error).__name__) from None

    def updates(self, offset, wait=50):
        return self.call("getUpdates", {"offset": offset, "timeout": wait,
                                        "allowed_updates": ["message", "callback_query"]}, timeout=wait + 20)

    def send(self, *args, **options):
        """Send a message, and return its number or raise the error."""
        return self.line.submit(self._send, *args, **options).result()

    def _send(self, text, block="", buttons=None):
        """Send `text`, then `block` in fixed width. If it does not fit in one message, send it all as a file."""
        params = {"chat_id": self.chat}
        if buttons:
            params["reply_markup"] = {"inline_keyboard": [
                [{"text": label, "callback_data": data} for label, data in buttons]]}
        if units(f"{text}\n{block}") <= MESSAGE_UNITS:
            block = block and f"\n<pre>{html.escape(block)}</pre>"
            return self.call("sendMessage", params | {
                "text": html.escape(text) + block, "parse_mode": "HTML",
                "link_preview_options": {"is_disabled": True}})["message_id"]
        note = "Too long for one message. The full text is in this file."
        caption = f"{text}\n{note}" if units(f"{text}\n{note}") <= CAPTION_UNITS else note
        return self.call("sendDocument", params | {"caption": caption}, file=f"{text}\n{block}")["message_id"]

    def tell(self, *args, **options):
        """Send a message that nothing waits for, so that /stop is heard while Telegram asks for a pause."""
        self.line.submit(self._try, self._send, *args, **options)

    def remove_buttons(self, message):
        self.line.submit(self._try, self.call, "editMessageReplyMarkup", {"chat_id": self.chat, "message_id": message})

    def answer_tap(self, tap, text):
        self.line.submit(self._try, self.call, "answerCallbackQuery", {"callback_query_id": tap, "text": text})

    @staticmethod
    def _try(call, *args, **options):
        """Try again if Telegram could not be reached or has a problem of its own. If just the answer was lost, the
        message comes twice. That does less harm than a reminder that never comes."""
        for pause in (*PAUSES, None):
            try:
                return call(*args, **options)
            except Exception as error:  # say so in the daemon's output and go on
                known = isinstance(error, TelegramError)
                print(f"daemon: {error if known else type(error).__name__}", file=sys.stderr, flush=True)
                if pause is None or not known or 400 <= error.code < 429:  # it would refuse the same message again
                    return
            time.sleep(pause)
