"""What Doudou says above an answer about the feeds that were read, and about numbers and quotes in the answer that are
not in what the model read. No model has a part in either, but the words of a query are the model's own."""
import re

from doudou.bridge import SOURCES
from doudou.changes import quote
from doudou.phone import visible

QUERY = 80  # characters of a query that the line shows; the address of a post fits
FLAGS = 4  # numbers and quotes that one line names

LIKE_QUOTES = re.compile("[\u00a8\u02ba\u02dd\u02ee\u05f4\u201c-\u201f\u2033\u2034\u2036\u2037\u2057\u275d\u275e"
                         "\u301d-\u301f\u3003\uff02\U0001f676-\U0001f678]|''+")
URL_RE = re.compile(r"https?://[^\s<>)\]\u3000-\u9fff\uff00-\uffef]+")  # Chinese goes on right behind an address
LINK_RE = re.compile(r"/(?:log|sent|undo)_\d+")
SERIAL_RE = re.compile(r"(?<![A-Za-z0-9])(?=[A-Za-z]*\d)(?=\d*[A-Za-z])[A-Za-z0-9]{16,}")  # its digits say nothing
# The model's own view: a comment on one item up to the next empty line, any other to the end.
OPINION_RE = re.compile(r"""(?:\A|\n)[^\w\n]{0,8}(?:\d{1,2}[.、)][^\w\n]{0,3})?
    (?:((?:豆豆)?点评)|豆豆说|我的看法|My\ take|Doudou(?:'s)?\ note)(?:[^\w\n]{0,4}[:：]|[】\]])
    (?(1).*?(?=\n[^\S\n]*\n|\Z)|.*)""", re.IGNORECASE | re.VERBOSE | re.DOTALL)
INDEX_RE = re.compile(r"(?:标普|标准普尔|S&P|日经|Nikkei|纳斯达克|纳指|Nasdaq|沪深|CSI|罗素|Russell|富时|FTSE)\s?"
                      r"(?:100|225|300|500|1000|2000)(?!\d|[.,]\d|%)", re.IGNORECASE)  # a name, and no number
QUOTE_RE = re.compile(r'"([A-Za-z0-9][^"\n\u3000-\u9fff\uff00-\uffef]{13,120}[A-Za-z0-9.,!?])"')

SCALES = {"万亿": 1e12, "亿": 1e8, "億": 1e8, "千万": 1e7, "百万": 1e6, "万": 1e4, "萬": 1e4, "千": 1e3, "w": 1e4,
          "thousand": 1e3, "k": 1e3, "million": 1e6, "mn": 1e6, "m": 1e6, "billion": 1e9, "bn": 1e9, "b": 1e9,
          "trillion": 1e12, "tn": 1e12, "t": 1e12}
WIDE = str.maketrans("０１２３４５６７８９．％", "0123456789.%")
UNIT = (r"%|percent\b|万亿|千万|百万|亿|億|万|萬|千(?![米克瓦])|"
        r"(?:thousand|million|mn|m|billion|bn|b(?!站)|trillion|tn|t|k|w)(?![A-Za-z0-9])")
# A whole number with all its commas and decimals: a piece of one, like 393.40 of 7,393.40, is in no source.
NUMBER = rf"""(\d{{1,3}}(?:,\d{{3}}){{1,6}}(?:\.\d{{1,9}})?|\d{{1,20}}(?:\.\d{{1,9}})?)(?!\d|\.\d|,\d{{3}}(?!\d))
    (?:[^\S\n]?([多余]|\+(?!\d)))?(?:(?:[^\S\n]|-(?=[a-z]{{3}}))?({UNIT}))?(?:[^\S\n]?([多余]|\+(?!\d)))?"""
IN_SOURCE = re.compile(rf"(?<!\d){NUMBER}", re.IGNORECASE | re.VERBOSE)
# In an answer it is not a part of a name or a version either, like GPT-5.6, v2 or 2.8.1.
IN_ANSWER = re.compile(rf"(?<![A-Za-z0-9_.@\#])(?<![A-Za-z]-)(?<![A-Za-z0-9]/)(?<!\d,){NUMBER}",
                       re.IGNORECASE | re.VERBOSE)
ID_RE = re.compile(r"(?<=[A-Za-z]-)(\d{1,2})-(\d{1,2})(?![\d-])")  # claude-opus-5-6 is Opus 5.6
RANGE_RE = re.compile(rf"(?<![\d.,-])(\d[\d,]{{0,20}}(?:\.\d{{1,9}})?)[^\S\n]?(?:[-–—~～到至]|to\b)[^\S\n]?[$¥€£]?"
                      rf"(\d[\d,]{{0,20}}(?:\.\d{{1,9}})?)([^\S\n]?(?:{UNIT}))", re.IGNORECASE)
# What stands around a number that is not meant to be exact.
MORE_RE = re.compile(r"(?:超过?|突破|破|不止|至少|逾|over|above|more than|at least|>)\s?[$¥€£]?\Z", re.IGNORECASE)
LESS_RE = re.compile(r"(?:近|不到|不足|nearly|almost|under|below|less than|<)\s?[$¥€£]?\Z", re.IGNORECASE)
ABOUT_RE = re.compile(r"(?:约|大概|近|差不多|about|around|roughly|approximately|nearly|almost|~|≈)\s?[$¥€£]?\Z",
                      re.IGNORECASE)
ABOUT_END_RE = re.compile(r"\s?\w?(?:左右|上下|or so\b)")


def plain(words):
    """Words of a model for a line of Doudou. No sign in them can pass for the end of the quote that they stand in."""
    return visible(LIKE_QUOTES.sub("'", words))


def in_quotes(words):
    return quote(plain(words))


def describe_feed_call(call, source, query, ok, size):
    """One read_feed call: what was asked for, how much came back, and its number in the log. Not what came back,
    because only its amount is certain."""
    name = source if source in SOURCES else "a source that Doudou does not know"
    asked = plain(query)  # first, because a hidden character takes more room then
    short = asked[:QUERY]
    if len(asked) > QUERY:  # without half an address at the end, because that would be a link to something else
        short = re.sub(r"[!-~]*[./][!-~]*\Z", "", short)
    more = f" and {len(asked) - len(short)} more characters" if len(asked) > len(short) else ""
    words = f" {quote(short + '...' * bool(more))}{more}" if query else ""
    return f"{name}{words} ({f'{size:,} characters' if ok else 'failed'}) /log_{call}"


def format_turn_reads(reads):
    """The line for all read_feed calls since the last such line."""
    if not reads:
        return []
    more = [f"{len(reads) - 5} more, up to /log_{reads[-1][0]}"] if len(reads) > 5 else []
    return ["Asked through the bridge: " + ", ".join([describe_feed_call(*read) for read in reads[:5]] + more)]


def _numbers(pattern, text):
    """Each number: how it is written, its unit, its value, the least and the most that it can stand for."""
    for found in pattern.finditer(text):
        digits, unit = found[1].replace(",", ""), (found[3] or "").lower()
        whole, scale = "." not in digits, SCALES.get(unit, 1)
        value, step = float(digits) * scale, scale * (1 if whole else 10 ** -len(digits.split(".")[1]))
        round_step = step * 10 ** (len(digits) - len(digits.rstrip("0"))) if whole else step
        low = high = step / 2
        if value >= 1000:
            high = step  # 7,393 can stand for 7,393.90
            if whole:  # and 1,900 for 1,864
                low, high = (max(off, min(round_step / 2, 0.03 * value)) for off in (low, high))
        before, behind = text[max(0, found.start() - 14):found.start()], text[found.end():found.end() + 8]
        if ABOUT_RE.search(before) or ABOUT_END_RE.match(behind):
            low, high = max(low, 0.06 * value), max(high, 0.06 * value)
        if found[2] or found[4] or MORE_RE.search(before):  # 300+ is anything up to 400
            high = max(high, round_step)
        if LESS_RE.search(before):
            low = max(low, round_step)
        yield " ".join(found[0].split()), unit, value, value - low * 1.0001, value + high * 1.0001


def _known(texts):
    """The values that a number in an answer can come from."""
    known = set()
    ends = " ".join(f"{found[1]}{found[3]} {found[2]}{found[3]}" for found in RANGE_RE.finditer(texts))
    names = " ".join(f"{found[1]}.{found[2]}" for found in ID_RE.finditer(texts))
    for _, unit, value, *_ in _numbers(IN_SOURCE, f"{SERIAL_RE.sub(' ', texts)}\n{ends}\n{names}"):
        known.add(value)
        if len(unit) == 1 and unit.isascii() and unit in SCALES:  # 500 m can be metres
            known.add(value / SCALES[unit])
        if 0 < value < 1 and not unit:  # 0.65 is 65%
            known.add(value * 100)
    return known


def _words(text):
    """Only the words, because a quote can differ in line breaks, capitals, curly signs and marks around a word."""
    return " " + " ".join(re.findall(r"[^\W_]+", text.lower())) + " "


def find_ungrounded_claims(answer, corpus):
    """Up to FLAGS numbers and English quotes of an answer that are not in the texts the conversation has read. It
    leaves out what would be guesswork: whole numbers under 100, years, and what the model marks as its own view. The
    result can stand in a line of Doudou as it is."""
    texts = URL_RE.sub(" ", "\n".join(text for text in corpus if text)).translate(WIDE)
    if not answer or not texts.strip():
        return []
    facts = INDEX_RE.sub(" ", LINK_RE.sub(" ", URL_RE.sub(" ", OPINION_RE.sub("\n", answer)))).translate(WIDE)
    facts = RANGE_RE.sub(r"\1\3 – \2\3", facts)  # 200-250 亿 begins with 200 亿
    known, flagged = _known(texts), []
    for written, unit, value, least, most in _numbers(IN_ANSWER, facts):
        if not unit and "." not in written and (value < 100 or 1900 <= value <= 2100 and "," not in written):
            continue
        if unit in ("%", "percent") and value in (0, 50, 100):  # often said for none, half and all
            continue
        bare = value / SCALES[unit] if len(unit) == 1 and unit.isascii() and unit in SCALES else value  # 300 metres
        if not any(least <= other <= most or other == bare for other in known):
            flagged.append(written)
    flat = _words(texts)
    for found in QUOTE_RE.finditer(facts):
        parts = [_words(part) for part in re.split(r"\.{3}|…", found[1])]
        if len(re.findall(r"[A-Za-z]{2,}", found[1])) > 2 and not all(part in flat for part in parts if part.strip()):
            flagged.append(f'"{plain(found[1])[:160]}"')
    return list(dict.fromkeys(flagged))[:FLAGS]
