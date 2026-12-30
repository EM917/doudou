"""Deterministic provenance receipts and source-grounding checks for outside feeds and web searches."""
import re

URL_RE = re.compile(r"https?://[^\s<>)\]]+")
POST_URL_RE = re.compile(r"https?://(?:www\.|old\.)?(?:x|twitter|reddit)\.com/(?:r/)?([A-Za-z0-9_.-]{1,30})/")
OPINION_SPLIT_RE = re.compile(r"\n+\s*(?:豆豆说|豆豆点评|Doudou(?:'s)? note|点评|我的看法)\s*[:：]", re.IGNORECASE)
APPROX_PREFIX_RE = re.compile(r"(?:约|大概|大约|近|超|不到|about|around|roughly|nearly|over|~)\s*$", re.IGNORECASE)
ROUND_BINARY = frozenset({128, 256, 300, 365, 400, 403, 404, 429, 500, 502, 503, 512, 1024, 2048, 4096, 8192})

PCT_RE = re.compile(r"(?<![A-Za-z0-9.])(\d{1,4}(?:\.\d+)?)%")
KILO_RE = re.compile(r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)\s*[kK](?![A-Za-z0-9])")
DEC_RE = re.compile(r"(?<![A-Za-z0-9.])(\d+\.\d+)(?![.\d%kKmM])")
WAN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*万")
INT_RE = re.compile(r"(?<![A-Za-z0-9./_@#-])(\d{1,3}(?:,\d{3})+|\d{3,7})(?![,\d.%])")
QUOTE_RE = re.compile(r'"([A-Za-z0-9][^"\n]{13,120}[A-Za-z0-9.?])"')


def _strip_bridge_envelope(result_text):
    """Extract the raw body lines from a formatted bridge or web_search tool result."""
    lines = []
    for line in (result_text or "").splitlines():
        if line.startswith("| "):
            lines.append(line[2:])
        elif line == "|":
            lines.append("")
    return "\n".join(lines) if lines else (result_text or "")


def _size_label(chars):
    return f"{chars / 1000:.1f}k chars" if chars >= 1000 else f"{chars} chars"


def describe_feed_call(call_id, source, query, ok, result_text):
    """Build one compact, unforgeable receipt item for a `read_feed` execution."""
    src = " ".join((source or "feed").split())
    q = " ".join((query or "").split())
    if not ok:
        return f"{src} (failed) /log_{call_id}"
    body = _strip_bridge_envelope(result_text)
    chars = len(body)
    urls = URL_RE.findall(q)
    is_full = (
        bool(urls)
        or any(tag in body for tag in ("[X Full Thread / Post]", "[X Cached Post", "[Reddit thread]", "[Hacker News Thread"))
    )
    mode = "sources" if src in ("list", "help") else ("full" if is_full else "list")
    if len(urls) > 1:
        target = f"{len(urls)} {src} posts"
    elif len(urls) == 1:
        m = POST_URL_RE.search(urls[0])
        target = f"{src}/{m.group(1)}" if m else f"{src} post"
    elif q:
        short_q = q if len(q) <= 22 else q[:21] + "…"
        target = f'{src} "{short_q}"'
    else:
        target = src
    return f"{target} ({_size_label(chars)}, {mode}) /log_{call_id}"


def format_turn_reads(feed_events):
    """Format an unforgeable receipt line for `read_feed` calls executed in a turn."""
    if not feed_events:
        return []
    shown = [describe_feed_call(*ev) for ev in feed_events[:5]]
    if len(feed_events) > 5:
        shown.append(f"+{len(feed_events) - 5} more /log_{feed_events[-1][0]}")
    return ["Read via bridge: " + ", ".join(shown)]


def _extract_corpus_numbers(corpus):
    """Collect floats and ints appearing in source texts (handling comma separators, k/M suffixes, and Chinese 万)."""
    cleaned = re.sub(r"(\d),(\d{3})(?!\d)", r"\1\2", corpus)
    cleaned = re.sub(r"(\d),(\d{3})(?!\d)", r"\1\2", cleaned)
    nums = []
    for m in re.finditer(r"\d+(?:\.\d+)?", cleaned):
        try:
            nums.append(float(m.group(0)))
        except ValueError:
            pass
    for m in WAN_RE.finditer(cleaned):
        try:
            nums.append(float(m.group(1)) * 10_000.0)
        except ValueError:
            pass
    for m in KILO_RE.finditer(cleaned):
        try:
            nums.append(float(m.group(1)) * 1_000.0)
        except ValueError:
            pass
    for m in re.finditer(r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)\s*[mM](?![A-Za-z0-9])", cleaned):
        try:
            nums.append(float(m.group(1)) * 1_000_000.0)
        except ValueError:
            pass
    return cleaned, nums


def find_ungrounded_claims(answer_text, corpus_texts):
    """Return up to 4 quantitative claims or verbatim quotes in `answer_text` missing from `corpus_texts`."""
    if not answer_text or not corpus_texts:
        return []
    factual = OPINION_SPLIT_RE.split(answer_text, maxsplit=1)[0]
    factual = URL_RE.sub(" ", factual)
    factual = re.sub(r"/(?:log|sent|undo)_\d+", " ", factual)

    raw_corpus = "\n".join(t for t in corpus_texts if t)
    if not raw_corpus.strip():
        return []
    cleaned_corpus, corpus_nums = _extract_corpus_numbers(raw_corpus)
    norm_corpus = " ".join(raw_corpus.lower().split())

    flagged = []

    def add_flag(token):
        if token not in flagged and len(flagged) < 4:
            flagged.append(token)

    # 1. Percentages (allow normal integer rounding like 239.8% -> 240% while catching decimal fabrications like 88.7%)
    for m in PCT_RE.finditer(factual):
        raw_num = m.group(1)
        val = float(raw_num)
        if val in (0.0, 50.0, 100.0):
            continue
        prefix = factual[max(0, m.start() - 12):m.start()]
        is_approx = bool(APPROX_PREFIX_RE.search(prefix))
        pct_tol = (0.5 if is_approx else 0.11) if "." in raw_num else (2.0 if is_approx else 0.6)
        ratio_tol = pct_tol / 100.0
        ratios = (round(val / 100.0, 4), round(1.0 + val / 100.0, 4), round(abs(1.0 - val / 100.0), 4))
        if not (any(abs(cn - val) <= pct_tol for cn in corpus_nums)
                or any(any(abs(cn - r) <= ratio_tol for cn in corpus_nums) for r in ratios)):
            add_flag(f"{raw_num}%")

    # 2. Chinese 万 and k/K quantities (e.g. "1.4 万" or "14.2k" matching 14,005 bookmarks)
    scaled_spans = []
    for regex, scale, min_tol, rel_tol in ((WAN_RE, 10_000.0, 1500.0, 0.12), (KILO_RE, 1_000.0, 150.0, 0.08)):
        for m in regex.finditer(factual):
            scaled_spans.append((m.start(), m.end()))
            base = float(m.group(1))
            target = base * scale
            tol = max(min_tol, target * rel_tol)
            if not (any(abs(cn - target) <= tol for cn in corpus_nums)
                    or any(abs(cn - base) <= 0.05 for cn in corpus_nums)):
                add_flag(m.group(0).strip())

    # 3. Explicit decimals (e.g. "0.65", "0.47"; skip date-like multipliers and scaled spans)
    for m in DEC_RE.finditer(factual):
        if any(s <= m.start() < e for s, e in scaled_spans):
            continue
        tok = m.group(1)
        val = float(tok)
        if val in (1.5, 2.0, 2.5, 3.0, 10.0):
            continue
        prefix = factual[max(0, m.start() - 12):m.start()]
        is_approx = bool(APPROX_PREFIX_RE.search(prefix))
        decimals = len(tok.split(".")[1])
        dec_tol = (0.15 if is_approx else 0.06) if decimals == 1 else (0.05 if is_approx else 0.011)
        if not (any(abs(cn - val) <= dec_tol for cn in corpus_nums)
                or any(abs(cn - round(val * 100.0, 2)) <= dec_tol * 100.0 for cn in corpus_nums)):
            add_flag(tok)

    # 4. Specific 3+ digit integers (e.g. "1,864", "136", "750"; skip years, round hundreds, powers of two)
    for m in INT_RE.finditer(factual):
        raw_tok = m.group(1)
        val = int(raw_tok.replace(",", ""))
        if 1900 <= val <= 2100 or val % 100 == 0 or val in ROUND_BINARY:
            continue
        prefix = factual[max(0, m.start() - 12):m.start()]
        is_approx = bool(APPROX_PREFIX_RE.search(prefix))
        tol = max(5.0, val * 0.06) if is_approx else 3.0
        if not any(abs(cn - val) <= tol for cn in corpus_nums):
            add_flag(raw_tok)

    # 5. Verbatim English/Latin anchor quotes (>= 3 words, >= 15 chars)
    for m in QUOTE_RE.finditer(factual):
        phrase = m.group(1).strip()
        words = re.findall(r"[A-Za-z]{2,}", phrase)
        if len(words) < 3:
            continue
        norm_phrase = " ".join(phrase.lower().split())
        if norm_phrase not in norm_corpus:
            add_flag(f'"{phrase}"')

    return flagged
