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
FILE_BYTES = 50 << 20  # the largest file that a bot may send
INBOX_BYTES = 15 << 20  # the largest PDF or text file that Doudou downloads from the phone
IMAGE_BYTES = 3_750_000  # 3.75 MB raw -> 5.0 MB base64, Anthropic's per-image limit on the Messages API
PAUSES = 2, 10, 60  # seconds before each further try to send something
# Python calls these printable, but Telegram drops the opening three and the others are blank on a screen.
UNSEEN = re.compile("[\u030a\u0333\u033f\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\uffa0\ufe00-\ufe0f"
                    "\U00013441\U00013442\U00016fe4\U0001d159\U000e0100-\U000e01ef]|<(?=U\\+)")  # and a fake <U+...>
# Telegram refuses a message that has nothing but these, because a phone would show it as empty.
BLANK = re.compile("[\\s\0-\x1f\u030a\u0333\u033f\u180e\u200b-\u200f\u202a-\u202e\u2800\ufeff\ufffc\U000e0000-\U000e007f]*")
GAP = re.compile(" {40,}")  # enough to push the rest of a line off a small screen
# Telegram makes a link of today.md, because a web address can end in .md too, and that link leads to a stranger's site.
# These are the usual endings of files that do so.
ENDING = r"\.(?:cc|data|inc|java|map|md|mk|ml|mm|mov|pid|pl|pm|properties|ps|pub|py|rs|sh|tf|zip)"
HAN = "[\u3005-\u3007\u3040-\u30ff\u3400-\u9fff]"  # Chinese and Japanese put no space ahead of a name
PART = "[\\w\u0300-\u036f./~-]"
REST = r"""[^\s<>"\xab\xbb\u2000-\u200b\u200e\u200f\u2016-\u206f]*"""  # how far Telegram takes a web address
FILE_NAME = re.compile(rf"""
    (?:(?:https?|ftp)://[\w:@~-]*|(?<!{PART})www\.[A-Z0-9-]+)  # what is clearly a web address stays a link
        \.[\w.:@~-]*(?:[/?\#]{REST})?
    |(?<![A-Z0-9_.+-])[A-Z0-9_.+-]++@[A-Z0-9_.-]+  # and so does a mail address
    |(?P<name>(?<=")[^":@\n]*{ENDING}(?=")  # in quotes: all of it, also with spaces
        |(?<![A-Z])[A-Z]++://{REST}{ENDING}(?![A-Z0-9_-])  # any other address, like one on this computer
        |(?:(?<!{PART})|(?<={HAN})(?=[A-Za-z0-9]))(?:{HAN}(?![A-Za-z0-9])|(?!{HAN}){PART})*
            {ENDING}(?![A-Za-z0-9_-]|\.[A-Za-z0-9_]))
    """, re.VERBOSE | re.IGNORECASE)


class TelegramError(Exception):
    def __init__(self, code, description):
        super().__init__(f"Telegram error {code}: {description}")
        self.code = code


class TooLarge(Exception):
    """Telegram would never take this card, so it was not made."""


def units(text):
    return len(text.encode("utf-16-le")) // 2


def visible(text):
    """Spell out characters that a phone would hide or reorder, and those that Telegram drops or changes."""
    text = UNSEEN.sub(lambda found: f"<U+{ord(found[0]):04X}>", text)
    text = "".join(c if c == "\n" or c.isprintable() else f"<U+{ord(c):04X}>" for c in text)
    return GAP.sub(lambda found: f"<U+0020 x {len(found[0])}>", text)


def escaped(text):
    """Text as HTML for Telegram, with the names of files in fixed width, where it makes no links."""
    parts, at = [], 0
    for found in FILE_NAME.finditer(text):
        if name := found["name"]:
            parts += html.escape(text[at:found.start()]), f"<code>{html.escape(name)}</code>"
            at = found.end()
    return "".join([*parts, html.escape(text[at:])])


def marked(text):
    """Give each line of a quoted text a mark, so that none can pass for a line of the message around it."""
    return "| " + text.replace("\n", "\n| ")


def size_on_card(text):
    """How many bytes a text has once it is visible and marked. It is looked at in pieces, because visible() takes up
    to 70 times as much memory as a text has bytes."""
    piece = 1 << 20
    return 2 * text.count("\n") + sum(len(visible(text[at:at + piece]).encode()) for at in range(0, len(text), piece))


def fitted(lines, room):
    """As many of these lines as there is room for, marked, and how many are missing."""
    kept = []
    for line in lines:
        room -= units(line) + 3
        if room < 60:
            return marked("\n".join([*kept, f"(and {len(lines) - len(kept)} more, only in the file)"]))
        kept.append(line)
    return marked("\n".join(kept))


class Phone:
    def __init__(self, token, chat, api="https://api.telegram.org"):
        self.url, self.file_url, self.chat = f"{api}/bot{token}/", f"{api}/file/bot{token}/", chat
        self.line = ThreadPoolExecutor(1)  # everything goes out in order, and nobody but `send` waits for it

    def call(self, method, params, file=None, name="message.txt", timeout=30, files=()):
        kind = "application/json"
        body = json.dumps(params).encode()
        if file is not None:
            files = (("document", name, "text/plain; charset=utf-8", file.encode()),)
        if files:
            line = f"--{secrets.token_hex(16)}"
            kind = f"multipart/form-data; boundary={line[2:]}"
            chunks = [f'{line}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n'
                      f"{value if isinstance(value, str) else json.dumps(value)}\r\n".encode()
                      for key, value in params.items()]
            for field_name, filename, media_type, raw in files:
                head = (f'{line}\r\nContent-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
                        f"Content-Type: {media_type}\r\n\r\n").encode()
                chunks.append(head + raw + b"\r\n")
            chunks.append(f"{line}--\r\n".encode())
            body = b"".join(chunks)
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

    def download(self, file_id):
        """Download a photo or document that the owner sent to the chat, bounded to INBOX_BYTES, with one retry on
        transient TLS or 5xx drops."""
        info = self.call("getFile", {"file_id": file_id})
        path = (info.get("file_path") or "").lstrip("/")
        if (info.get("file_size") or 0) > INBOX_BYTES:
            raise TooLarge
        if not path or ".." in path.split("/"):
            raise TelegramError(0, "invalid file path")
        file_url = self.file_url + path
        for pause in (*PAUSES[:1], None):
            try:
                with urllib.request.urlopen(file_url, timeout=30) as response:
                    raw = response.read(INBOX_BYTES + 1)
                break
            except urllib.error.HTTPError as error:
                if pause is not None and (error.code == 429 or error.code >= 500):
                    time.sleep(pause)
                    continue
                raise TelegramError(error.code, "file download failed") from None
            except urllib.error.URLError as error:
                if pause is not None:
                    time.sleep(pause)
                    continue
                raise TelegramError(0, error.reason) from None
            except Exception as error:
                if pause is not None:
                    time.sleep(pause)
                    continue
                raise TelegramError(0, type(error).__name__) from None
        if len(raw) > INBOX_BYTES:
            raise TooLarge
        return raw

    def send(self, *args, **options):
        """Send a message and return its number, or raise if Telegram does not take it."""
        if (number := self.tell(*args, **options).result()) is None:
            raise TelegramError(0, "a card could not be sent")
        return number

    def send_photos(self, images, caption=""):
        """Send preview images ahead of a card, or raise if Telegram does not take them."""
        def upload():
            note = {"caption": escaped(caption), "parse_mode": "HTML"} if caption else {}
            if len(images) == 1:
                kind = "image/jpeg" if images[0].startswith(b"\xff\xd8\xff") else "image/png"
                ext = "jpg" if kind == "image/jpeg" else "png"
                return self.call("sendPhoto", {"chat_id": self.chat, **note},
                                 files=(("photo", f"preview-1.{ext}", kind, images[0]),), timeout=60)
            media, files = [], []
            for index, raw in enumerate(images):
                kind = "image/jpeg" if raw.startswith(b"\xff\xd8\xff") else "image/png"
                ext = "jpg" if kind == "image/jpeg" else "png"
                media.append({"type": "photo", "media": f"attach://p{index}", **(note if index == 0 else {})})
                files.append((f"p{index}", f"preview-{index + 1}.{ext}", kind, raw))
            return self.call("sendMediaGroup", {"chat_id": self.chat, "media": media}, files=tuple(files), timeout=60)

        if self.line.submit(self._try, upload).result() is None:
            raise TelegramError(0, "the preview images could not be sent")

    def _send(self, text, block="", buttons=None, short=(), quote="", answer=False):
        """Send `text`, then `block` in fixed width. If it does not fit in one message, send it all as a file. Buttons
        never hang on a file: they come after it, on a message with `text` and the lines of `short` that fit.
        For `quote` and `answer` see that function."""
        whole = quote or text  # if there are both, they fit
        if units(f"{whole}\n{block}") > MESSAGE_UNITS:
            note = "Too long for one message. The full text is in this file."
            head = whole if units(f"{whole}\n{note}") <= CAPTION_UNITS else whole.split("\n")[0][:CAPTION_UNITS // 4]
            top = f"<blockquote>{escaped(head)}</blockquote>" if quote else escaped(head)
            about = {"caption": f"{top}\n{note}", "parse_mode": "HTML"}
            if answer:  # with its own beginning on top, it could pass for the file of a card
                about = {"caption": "The answer is too long for one message. It is in this file."}
            number = self.call("sendDocument", {"chat_id": self.chat, **about}, file=f"{whole}\n{block}",
                               name="answer.txt" if answer else "message.txt")["message_id"]
            if not buttons:
                return number
            text = f"{text}\nThe full text is in the file above. Read it before you tap."
            block = f"{fitted(short, MESSAGE_UNITS - units(text))}\n(end)" if short else ""
        params = {"chat_id": self.chat, "parse_mode": "HTML", "link_preview_options": {"is_disabled": True},
                  "text": (quote and f"<blockquote>{escaped(quote)}</blockquote>\n") + escaped(text)
                  + (block and f"\n<pre>{html.escape(block)}</pre>")}
        if buttons:
            params["reply_markup"] = {"inline_keyboard": [
                [{"text": label, "callback_data": data} for label, data in buttons]]}
        return self.call("sendMessage", params)["message_id"]

    def tell(self, *args, **options):
        """Send a message that nothing waits for, so that /stop is heard while Telegram asks for a pause."""
        return self.line.submit(self._try, self._send, *args, **options)  # its result is None if that failed

    def answer(self, words, quote):
        """Send the words of a model, and above them what Doudou says itself. That stands in a quote block, and no words
        can make one. Return whether what Doudou says has arrived."""
        if quote and words and units(f"{quote}\n{words}") > MESSAGE_UNITS:
            told = self.tell("", quote=quote)  # on its own, or each further try to send the file would repeat it
            self.tell(words, answer=True)
            return bool(told.result())
        return bool(self.tell(words, quote=quote, answer=bool(words)).result())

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
