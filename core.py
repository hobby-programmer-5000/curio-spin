"""CurioSpin core logic: normalization, similarity, reel arrangement (spreading similar keywords apart)
and file parsing.

Independent of the GUI so it can be tested on its own. Standard library only - no models, no packages.
"""

import csv
import io
import random
import re
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------

_BROKEN = re.compile("[\ud800-\udfff]")  # half of a surrogate pair: cannot be saved as UTF-8
_ZERO_WIDTH = re.compile("[​-‏⁠﻿]")
_WS = re.compile(r"\s+")
_APOSTROPHE = re.compile(r"(?<=\w)'(?=\w)")
_SEPARATORS = re.compile(r"[\s\-_/\\.,;:|·・()\[\]{}<>\"'`~!?@#$%^&*+=]+")


_JOINERS = re.compile("[\u200c\u200d]")  # part of joined emoji and of Persian and Indic words


def clean(s):
    """Display form: Unicode NFKC, collapsed whitespace, surrounding quotes removed."""
    s = _ZERO_WIDTH.sub(lambda m: m[0] if _JOINERS.match(m[0]) else "", _BROKEN.sub("", str(s)))
    s = unicodedata.normalize("NFKC", s)
    s = _WS.sub(" ", s).strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        inner = _APOSTROPHE.sub("", s[1:-1])
        i = inner.find(s[0])
        # none inside, or pairs of them and the first one opens a word (not in 'Tis the season for 'joy')
        if i < 0 or inner.count(s[0]) % 2 == 0 and re.match(r"\s\S", inner[max(i - 1, 0):i] + inner[i + 1:i + 2]):
            s = s[1:-1].strip()
    return s


def search_form(s):
    """For the search box: ignores the same differences as key(), but keeps surrounding quotes."""
    s = unicodedata.normalize("NFKC", _ZERO_WIDTH.sub("", s))
    return _WS.sub(" ", s).strip().casefold()


def key(s):
    """Duplicate-check key (ignores case, extra spaces, full-width forms and zero-width characters)."""
    return clean(_JOINERS.sub("", str(s))).casefold()


def dedupe(words):
    seen, out = set(), []
    for w in words:
        w = clean(w)
        k = key(w)
        if k and k not in seen:
            seen.add(k)
            out.append(w)
    return out


# ---------------------------------------------------------------------------
# Similarity (character n-grams + Hangul jamo n-grams + tokens + containment/prefix/suffix)
# ---------------------------------------------------------------------------


def to_jamo(s):
    """Decompose Hangul syllables into initial/medial/final jamo (pure Unicode arithmetic)."""
    out = []
    for ch in s:
        c = ord(ch)
        if 0xAC00 <= c <= 0xD7A3:
            c -= 0xAC00
            out.append(chr(0x1100 + c // 588))
            out.append(chr(0x1161 + (c % 588) // 28))
            if c % 28:
                out.append(chr(0x11A7 + c % 28))
        else:
            out.append(ch)
    return "".join(out)


def _ngrams(s, n):
    s = "^" + s + "$"
    if len(s) <= n:
        return frozenset((s,))
    return frozenset(s[i:i + n] for i in range(len(s) - n + 1))


@dataclass(frozen=True)
class Features:
    compact: str
    grams: frozenset
    jamo: frozenset
    tokens: frozenset


# Korean particles stripped from the end of a token. Endings that are easily confused with the
# last syllable of a noun (은/는/이/가/로 ...) are deliberately left out.
_PARTICLES = ("에서의", "와의", "과의", "에서", "의", "와", "과")
_STOP_TOKENS = {"그리고", "및", "대", "the", "of", "and", "a", "an", "in", "on", "for", "to"}


def _token(tok):
    for p in _PARTICLES:
        if tok.endswith(p) and len(tok) - len(p) >= 2:
            return tok[:-len(p)]
    return tok


def features(s):
    k = key(s)
    parts = [p for p in _SEPARATORS.split(k) if p]
    compact = "".join(parts)
    tokens = frozenset(tok for tok in (_token(p) for p in parts) if tok not in _STOP_TOKENS)
    return Features(compact, _ngrams(compact, 2), _ngrams(to_jamo(compact), 3), tokens)


def _significant(tok):
    return not tok.isdigit() and len(tok) >= (4 if tok.isascii() else 2)


def _dice(a, b):
    if not a or not b:
        return 0.0
    return 2.0 * len(a & b) / (len(a) + len(b))


def _common_prefix(a, b):
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def similarity_f(fa, fb):
    """Similarity between two Features, 0..1."""
    a, b = fa.compact, fb.compact
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    shared = fa.tokens & fb.tokens
    union = fa.tokens | fb.tokens
    tok = len(shared) / len(union) if union else 0.0
    score = 0.45 * _dice(fa.grams, fb.grams) + 0.35 * _dice(fa.jamo, fb.jamo) + 0.20 * tok

    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    # a meaningful shared word ("Mozart's Requiem" / "Wolfgang Amadeus Mozart")
    sig = [s for s in shared if _significant(s)]
    if sig:
        score = max(score, 0.45 + 0.35 * min(1.0, max(map(len, sig)) / len(short)))
    if len(short) >= 2 and short in long_:  # "apple" in "appletree"
        score = max(score, 0.55 + 0.45 * len(short) / len(long_))
    pre = _common_prefix(a, b)  # "dogfood" / "dogtoys"
    if pre >= 2:
        score = max(score, 0.75 * pre / len(short))
    suf = _common_prefix(a[::-1], b[::-1])  # "dogfood" / "catfood"
    if suf >= 2:
        score = max(score, 0.6 * suf / len(short))
    return min(1.0, score)


def similarity(a, b):
    return similarity_f(features(a), features(b))


# ---------------------------------------------------------------------------
# Reel arrangement: random, but similar keywords are kept apart
# ---------------------------------------------------------------------------

# weight of a keyword pair that is d slots apart on the reel (the range visible at the same time)
NEIGHBOR_WEIGHTS = (1.0, 0.5, 0.25)
# same group (a field/category column in the CSV): add this share of the remaining similarity headroom
GROUP_SIM = 0.35


class _SimCache:
    def __init__(self, items, groups=None):
        self.f = [features(x) for x in items]
        self.g = [groups.get(x) for x in items] if groups else None
        self.c = {}

    def __call__(self, i, j):
        if i == j:
            return 1.0
        k = (i, j) if i < j else (j, i)
        v = self.c.get(k)
        if v is None:
            v = similarity_f(self.f[i], self.f[j])
            if self.g and self.g[i] and self.g[i] == self.g[j]:
                v += (1.0 - v) * GROUP_SIM
            self.c[k] = v
        return v


def arrange(items, rng=None, time_budget=0.35, weights=NEIGHBOR_WEIGHTS, groups=None):
    """Order keywords randomly around a circular reel while keeping nearby slots dissimilar.

    groups: {keyword: group name}. When given, keywords of the same group also count as similar.

    1) Randomized greedy construction: sample some remaining keywords and pick, at random, one of
       those whose similarity to the last few placed keywords is (near) the lowest.
    2) Local improvement: swap two random slots and keep the swap if the local cost does not go up.
       Repeats within the time budget.
    """
    items = list(items)
    n = len(items)
    rng = rng or random.Random()
    if n <= 3:
        rng.shuffle(items)
        return items

    deadline = time.perf_counter() + time_budget
    sim = _SimCache(items, groups)
    w_count = max(1, min(len(weights), (n - 1) // 2))
    w = weights[:w_count]

    # 1) randomized greedy construction
    remaining = list(range(n))
    rng.shuffle(remaining)
    order = [remaining.pop()]
    pool = max(4, min(48, 60000 // n))
    while remaining:
        if time.perf_counter() > deadline:
            pool = 3  # over budget: finish almost purely at random
        m = len(remaining)
        cand = rng.sample(range(m), pool) if m > pool else range(m)
        scored = []
        for p in cand:
            c = remaining[p]
            s = 0.0
            for d in range(min(w_count, len(order))):
                s += w[d] * sim(c, order[-1 - d])
            scored.append((s, p))
        best = min(s for s, _ in scored)
        p = rng.choice([p for s, p in scored if s <= best + 0.04])
        remaining[p], remaining[-1] = remaining[-1], remaining[p]
        order.append(remaining.pop())

    # 2) swap-based local improvement (circular)
    def local_cost(positions):
        pairs = set()
        for i in positions:
            for d in range(1, w_count + 1):
                pairs.add((i, d))
                pairs.add(((i - d) % n, d))
        return sum(w[d - 1] * sim(order[x], order[(x + d) % n]) for x, d in pairs)

    max_iters = 40 * n
    improve_deadline = time.perf_counter() + time_budget
    it = 0
    while it < max_iters:
        if not it & 63 and time.perf_counter() > improve_deadline:
            break
        it += 1
        i, j = rng.randrange(n), rng.randrange(n)
        if i == j:
            continue
        before = local_cost((i, j))
        order[i], order[j] = order[j], order[i]
        if local_cost((i, j)) > before:
            order[i], order[j] = order[j], order[i]

    return [items[i] for i in order]


def neighbor_cost(order, weights=NEIGHBOR_WEIGHTS, groups=None):
    """Quality metric: weighted mean similarity of neighboring pairs on the circular reel (lower is better)."""
    n = len(order)
    if n < 2:
        return 0.0
    sim = _SimCache(order, groups)
    w_count = max(1, min(len(weights), (n - 1) // 2))
    total = wsum = 0.0
    for i in range(n):
        for d in range(1, w_count + 1):
            total += weights[d - 1] * sim(i, (i + d) % n)
            wsum += weights[d - 1]
    return total / wsum


# ---------------------------------------------------------------------------
# File parsing
# ---------------------------------------------------------------------------


def decode_bytes(data):
    """Decode trying BOM, UTF-8, CP949 (Korean Excel CSV), then Windows-1252. Returns (text, encoding)."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="ignore"), "UTF-16"  # ignore a cut-off last character
    for enc, label in (("utf-8-sig", "UTF-8"), ("cp949", "CP949"), ("cp1252", "Windows-1252")):
        if label == "CP949" and not re.search(rb"[\xa1-\xfe]{2}", data):
            continue  # Korean text has such pairs; "’s", "Ål" or "’œ" alone only look like rare syllables
        try:
            return data.decode(enc), label
        except UnicodeDecodeError:
            pass
    return data.decode("latin-1"), "Latin-1"


def read_file_text(path):
    with open(path, "rb") as fh:
        return decode_bytes(fh.read())


def split_manual(text, split_commas=True):
    """Manual input: split on newlines (and commas/tabs)."""
    out = []
    for line in text.splitlines():
        parts = re.split(r"[,\t]", line) if split_commas else line.split("\t")
        out.extend(p for p in (clean(x) for x in parts) if p)
    return dedupe(out)


def parse_txt(text):
    """TXT: one keyword per line, '#' lines are comments. A single-line file is also split on commas."""
    lines = [ln for ln in text.splitlines() if clean(ln) and not clean(ln).startswith("#")]
    return split_manual("\n".join(lines), split_commas=len(lines) <= 1)


def _csv_rows(text, d):
    """csv.reader rows, also for quoted cells after a space (1, "Paris, Texas").
    Quotes around a part of the cell only count when they hold a delimiter (1, "Paris, Texas" (film))."""
    e = re.escape(d)
    whole = rf'"[^"]*(?:""[^"]*)*" *(?:{e}|[\r\n]|$)'
    part = rf'"(?:[^"\r\n{e}]|"")*{e}(?:[^"\r\n]|"")*"(?!")'
    text = re.sub(rf"(^|[\r\n]|{e}) +(?={whole}|{part})", r"\1", text)
    return csv.reader(io.StringIO(text, newline=None), delimiter=d)


def detect_delimiter(text):
    """The delimiter that splits the largest share of rows into the same number (2 or more) of cells.
    On a tie the comma wins, unless the commas look like part of the text ("Dvorak, Antonin", "1,50")."""
    sample = text[:20000]
    if len(text) > len(sample):
        sample = sample[:max(sample.rfind("\n"), sample.rfind("\r")) + 1] or sample
    best, best_share = None, 0.0
    commas_in_text = not re.search(r",(?! )(?<!\d,(?=\d))", sample)
    for d in ";\t|," if commas_in_text else ",;\t|":
        try:
            widths = [len(r) for r in _csv_rows(sample, d) if r]
        except csv.Error:
            continue
        width, count = Counter(widths).most_common(1)[0] if widths else (0, 0)
        if width >= 2 and count / len(widths) > best_share:
            best, best_share = d, count / len(widths)
    if best:
        return best
    # without quoted cells (also of several lines) and other quoted parts of a line
    plain = re.sub(r'(?:^|(?<=[\r\n,;\t|])) *"[^"]*(?:""[^"]*)*" *(?=[\r\n,;\t|]|$)|"[^"\n]*"', "", sample)
    counts = {d: plain.count(d) for d in ",;\t|"}  # no clear table: the most frequent character outside quotes
    best = max(counts, key=counts.get)
    return best if counts[best] else ","


def read_csv_rows(text, delimiter=None):
    """CSV text to a list of rows. delimiter=None means auto-detect."""
    if delimiter is None:
        delimiter = detect_delimiter(text)
    rows = []
    for r in _csv_rows(text, delimiter):
        r = [clean(c) for c in r]
        while r and not r[-1]:
            r.pop()
        rows.append(r)
    while rows and not rows[-1]:
        rows.pop()
    return rows, delimiter


_NUM = re.compile(r"^[+-]?((\d{1,3}(,\d{3})+|\d+)(\.\d+)?|(\d{1,3}(\.\d{3})+|\d+),\d+)(E[+-]\d+)?%?$", re.I)  # 1,234.5 or 1.234,5
_DATE = re.compile(
    r"^(\d{2,4}\s?[-./년]\s?\d{1,2}\s?[-./월]\s?\d{1,2}\s?일?\.?"
    r"|\d{1,2}\s?[-./]\s?\d{1,2}\s?[-./]\s?\d{4}"
    r"|\d{1,2}(?P<sep>[-/])\d{1,2}(?P=sep)\d{2}|[1-9]\.(?:0?[1-9]|1[0-2])\.\d{2})?((?<=\d)T|\s*)"  # 1/5/26, 5-1-26, 5.1.26
    r"((오전|오후|[AP]M)?\s*\d{1,2}:\d{2}(:\d{2}([.,]\d+)?)?\s*([AP]M)?\s*(?(1)(Z|[+-]\d{2}:?\d{2})?))?$", re.I
)
_TIME = r"(오전|오후|[AP]M)?\s*\d{1,2}:\d{2}(:\d{2})?\s*([AP]M)?"
_TIME_RANGE = re.compile(rf"^{_TIME}\s*[-–~]\s*{_TIME}$", re.I)
_MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec|january|february|march|april|june|july|august" \
         r"|september|october|november|december)"
# 5-Jan-26, Jan 5, 2026, 2026-01, 2026년 1월
_MONTH_DATE = re.compile(rf"^(\d{{1,2}}[- ]{_MONTH}[- ](\d{{2}}|\d{{4}})|{_MONTH}\.? \d{{1,2}},? \d{{4}}"
                         r"|\d{4}[-/](0[1-9]|1[0-2])|\d{4}년 ?\d{1,2}월)$", re.I)
_URL = re.compile(r"^(https?://|www\.)\S+$|^[\w.+-]+@[\w-]+\.[\w.]+$", re.I)


def cell_kind(v):
    v = v.strip()
    if not v:
        return "empty"
    if _NUM.match(v):
        return "num"
    if _DATE.match(v) or _MONTH_DATE.match(v):
        return "date"
    if _URL.match(v):
        return "url"
    return "text"


def _is_word(v):
    """Whether a cell looks like a keyword or a name when judging a column. A time range ("10:00-12:00") is text,
    so a list of them can be imported, but next to other columns it is no keyword, like a date."""
    return cell_kind(v) == "text" and not _TIME_RANGE.match(v.strip())


# Header name hints: names of keyword columns / names of columns unrelated to keywords.
KEYWORD_HINTS = {
    "키워드", "keyword", "keywords", "단어", "word", "words", "태그", "tag", "tags", "검색어",
    "query", "term", "terms", "용어", "주제", "topic", "topics", "항목", "item", "items", "이름",
    "name", "제목", "title", "후보", "candidate", "메뉴", "menu", "표현", "phrase", "문구",
}
OTHER_HINTS = {
    "번호", "no", "id", "#", "순번", "순서", "index", "idx", "날짜", "일자", "date", "시간", "time",
    "비고", "메모", "memo", "note", "notes", "설명", "description", "desc", "비율", "점수", "score",
    "count", "개수", "수량", "횟수", "검색량", "조회수", "volume", "url", "링크", "link", "분류",
    "카테고리", "category", "구분", "type", "rank", "순위", "등록일", "작성자", "author", "가격",
    "price", "금액", "합계", "total", "상태", "status", "출처", "source",
}
# Names of columns holding a keyword's field/category (used as groups to avoid clustering)
GROUP_HINTS = {
    "분야", "분류", "카테고리", "category", "구분", "type", "field", "장르", "genre", "group", "그룹",
    "유형", "class", "대분류", "중분류", "소분류",
}
OTHER_HINTS |= GROUP_HINTS


def _header_key(cell):
    k = "".join(p for p in _SEPARATORS.split(key(cell)) if p) or key(cell)
    for suffix in ("name", "이름", "명"):  # "category name" is a category
        if k.endswith(suffix) and k[:-len(suffix)] in KEYWORD_HINTS | OTHER_HINTS:
            return k[:-len(suffix)]
    return k


# "sub" only before a category: a subtitle or subtopic is no title or topic
_JOINED = re.compile(r"(?<![a-z])(song|book|movie|film|album|game|post|page|video|blog|search|main|sub(?=categor|genre)|hash)"
                     r"(?=(title|topic|tag|term|keyword|category|categorie|genre|name)s?(?![a-z]))", re.I)


def _header_words(cell):
    """Words of a header name, without a closing remark ("Topic (EN)") and numbers."""
    s = re.sub(r"\s*\([^()]*\)$", "", clean(cell))
    s = re.sub(r"(?<=[a-z])(?=[A-Z])|\d+", " ", s)  # createdDate, Topic1
    s = _JOINED.sub(r"\1 ", s)  # songtitle, hashtags
    hints = KEYWORD_HINTS | OTHER_HINTS
    words = []
    for w in _SEPARATORS.split(s.casefold()):
        one = w[:-3] + "y" if w.endswith("ies") else w[:-1] if w.endswith("s") else w  # Titles, Categories
        if w:
            words.append(one if one in hints and w not in hints else w)
    return words


# closing remarks of column names: "title_en", "title_zh_cn", "제목 영문" / "category code", "분류코드"
_MARK = r"(?!(?:id|no)(?![a-z]))[a-z]{2}"  # any language, but not "topic_id" or "item_no"
_LANGUAGE = re.compile(rf"([\s_-]+(ko|kr|kor|en|eng|ja|jp|zh|cn)|_{_MARK}([_-]{_MARK})?|[\s_-]*(영문|국문|한글))$", re.I)
_CODE = re.compile(r"([\s_-]+(code|key|value)|[\s_-]*(코드|값))$", re.I)


def is_header_cell(cell, alone):
    """is_header_name(), also for a name with a closing remark. Without an underscore the remark only counts next to
    other cells, and a code or value only after a keyword or category name ("No-code" and "Time value" are keywords)."""
    if is_header_name(cell):
        return True
    if alone and "_" not in cell:
        return False
    if is_header_name(_LANGUAGE.sub("", cell)):
        return True
    name = _CODE.sub("", cell)
    return is_header_name(name) and ("_" in cell or not set(_header_words(name)[-1:]) & (OTHER_HINTS - GROUP_HINTS))


def is_header_name(cell):
    """Stricter than hint_class(): whether the cell is a column name, not a keyword that contains a hint ("Time travel")."""
    if not hint_class(cell):
        return False
    hints = KEYWORD_HINTS | OTHER_HINTS
    words = _header_words(cell)
    k = "".join(words)
    return (_header_key(cell) in hints or "키워드" in k or "keyword" in k
            or sum(w in hints for w in words) >= 2
            or (len(words) <= 3 and any(k.endswith(h) for h in hints if len(h) >= 2 and not h.isascii()))
            or (len(words) <= 3 and len(words[-1]) > 3 and words[-1] in hints))


# a name or tag of something: "main category name", "price tags", "카테고리태그"
_NAME_OF = re.compile(r"(\S+?) ?(name|이름|tags?|태그)$")


def _is_group_name(cell):
    """Whether a header is "Group Name", "Class Name" or "그룹명": the keywords (bands) or their field (school classes)."""
    cell = _LANGUAGE.sub("", cell)
    return _header_key(cell) in ("group", "그룹", "class") and bool(re.search(r"(name|이름|명)[\W_]*$", key(cell)))


def hint_class(cell):
    """Whether a header name looks like a keyword column ('kw'), one only if there is no better column ('maybe'),
    an unrelated column ('other'), or unknown (None)."""
    cell = _LANGUAGE.sub("", cell)  # "category_name_en"
    k = _header_key(cell)
    if not k:
        return None
    if k in KEYWORD_HINTS:
        return "kw"
    if k in OTHER_HINTS:
        return "maybe" if _is_group_name(cell) else "other"
    words = _header_words(cell)
    m = _NAME_OF.search(" ".join(words))
    if m:
        of = {h for h in OTHER_HINTS if m[1] == h or not h.isascii() and m[1].endswith(h)}
        if of:  # tags and names of categories are no keywords, but a "boy group name" can be one
            return "other" if m[2] not in ("name", "이름") or of & (GROUP_HINTS - {"group", "그룹", "class"}) else "maybe"
        if m[1] in ("hash", "해시"):
            return "maybe"
    # in Korean compound nouns the head word comes last, so the hint ending last wins (English hints: whole words only)
    best = None
    k = "".join(words)
    ends = {w: len("".join(words[:i + 1])) for i, w in enumerate(words)}
    for hints, cls in ((KEYWORD_HINTS, "kw"), (OTHER_HINTS, "other")):
        for h in hints:
            if len(h) < 2:
                continue
            pos = ends.get(h, 0) - len(h) if h.isascii() else k.rfind(h)
            if pos >= 0:
                cand = (pos + len(h), len(h), cls)
                if best is None or cand[:2] > best[:2]:
                    best = cand
    return best[2] if best else None


@dataclass
class ColumnInfo:
    index: int
    header: str
    kinds: Counter = field(default_factory=Counter)
    avg_len: float = 0.0
    distinct: int = 0
    words: int = 0  # text cells without time ranges

    @property
    def filled(self):
        return sum(v for k, v in self.kinds.items() if k != "empty")

    @property
    def text_ratio(self):
        return self.words / self.filled if self.filled else 0.0

    def dominant_kind(self):
        """'num' / 'date' / 'url' / 'text', or 'empty' for a column with no values."""
        if not self.filled:
            return "empty"
        return max(((k, v) for k, v in self.kinds.items() if k != "empty"), key=lambda kv: kv[1])[0]


@dataclass
class Layout:
    skip_top: int
    has_header: bool
    selected: list
    columns: list
    group_col: int = None


def column_letter(i):
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def analyze_columns(rows, skip_top, has_header):
    ncols = max((len(r) for r in rows), default=0)
    head = rows[skip_top] if has_header and skip_top < len(rows) else []
    body = rows[skip_top + (1 if has_header else 0):][:1000]
    cols = []
    for ci in range(ncols):
        info = ColumnInfo(ci, head[ci] if ci < len(head) else "")
        lens, values = [], set()
        for r in body:
            v = r[ci] if ci < len(r) else ""
            info.kinds[cell_kind(v)] += 1
            info.words += _is_word(v)
            if v:
                lens.append(len(v))
                values.add(key(v))
        info.avg_len = sum(lens) / len(lens) if lens else 0.0
        info.distinct = len(values)
        cols.append(info)
    return cols


def auto_select(columns, has_header):
    usable = [c for c in columns if c.filled and c.text_ratio >= 0.6 and c.avg_len <= 40]
    if has_header:
        for cls in ("kw", "maybe"):
            named = [c.index for c in columns if hint_class(c.header) == cls and not _is_group_name(c.header)]
            if named:
                return named
        # a "class name" is the field if another column has more different values, or as many and comes first ("Student")
        def rank(c):
            return c.distinct, -c.index

        others = [c for c in columns if c.filled and c.text_ratio >= 0.6 and hint_class(c.header) is None]  # long texts too
        group = max((c for c in usable if _is_group_name(c.header)), key=rank, default=None)
        if group and all(rank(group) > rank(c) for c in others):
            return [group.index]
        usable = [c for c in usable if hint_class(c.header) is None]
    sel = [c.index for c in usable]
    if not sel and columns:
        best = max(columns, key=lambda c: (c.words, c.kinds["text"], -c.index))  # time ranges only without other text
        sel = [best.index]
    return sel


def detect_layout(rows):
    """Guess the title rows to skip, whether there is a header, and the keyword columns."""
    filled_rows = [r for r in rows if any(r)]
    if not filled_rows:
        return Layout(0, False, [], [])
    body_width = Counter(len(r) for r in filled_rows).most_common(1)[0][0]

    names = next((r for r in rows[:10] if sum(1 for c in r if c) >= 2), [])
    if names and all(is_header_cell(c, alone=False) for c in names if c):
        body_width = max(body_width, 2)

    # skip blank rows and (in multi-column CSVs) single-cell title rows at the top
    skip = 0
    for r in rows[:10]:
        n_filled = sum(1 for c in r if c)
        if n_filled == 0 or (body_width >= 2 and n_filled == 1 and len(r) < body_width):
            skip += 1
        else:
            break
    if skip >= len(rows):
        skip = 0

    first = rows[skip]
    body = [r for r in rows[skip + 1:] if any(r)][:300]
    names = [c for c in first if c]
    has_header = any(is_header_cell(c, alone=len(names) == 1) for c in names)
    if not has_header and body:
        # a text cell on top of a column that is mostly numbers/dates/links is a header
        for ci, c in enumerate(first):
            if not _is_word(c):
                continue
            words = [_is_word(r[ci]) for r in body if ci < len(r) and r[ci]]
            if words and words.count(False) / len(words) >= 0.8:
                has_header = True
                break

    columns = analyze_columns(rows, skip, has_header)
    selected = auto_select(columns, has_header)
    group = detect_group_column(columns, selected, has_header)
    named = has_header and any(hint_class(c.header) in ("kw", "maybe") for c in columns if c.index in selected)
    if group is None and len(selected) > 1 and not named:
        # the keyword columns were only guessed: one with repeated values is the field
        group = detect_group_column([c for c in columns if c.index in selected], [], has_header)
        selected = [i for i in selected if i != group]
    return Layout(skip, has_header, selected, columns, group)


def detect_group_column(columns, selected, has_header):
    """Guess the field/category column: a category-like header name, or short text values that repeat."""
    best = None
    for c in columns:
        if c.index in selected or c.filled < 4 or c.distinct < 2:
            continue
        hinted = has_header and _header_key(c.header) in GROUP_HINTS and c.text_ratio >= 0.5
        repetitive = c.text_ratio >= 0.8 and c.avg_len <= 20 and c.distinct <= c.filled // 3
        if hinted or repetitive:
            rank = (hinted, -c.distinct)
            if best is None or rank > best[0]:
                best = (rank, c.index)
    return best[1] if best else None


def extract_entries(rows, skip_top, has_header, columns, drop_numeric=True,
                    drop_header_repeats=True, exclude=(), group_col=None):
    """Extract (keyword, group) pairs from the chosen columns, in row order, without duplicates.
    The group is '' when there is no group column."""
    excl = {key(x) for x in exclude if key(x)}
    header_keys = set()
    if has_header and skip_top < len(rows):
        head = rows[skip_top]
        header_keys = {key(head[c]) for c in columns if c < len(head) and head[c]}
    out, seen = [], set()
    for r in rows[skip_top + (1 if has_header else 0):]:
        group = clean(r[group_col]) if group_col is not None and group_col < len(r) else ""
        for c in columns:
            if c >= len(r):
                continue
            v = clean(r[c])
            k = key(v)
            if not k or k in seen or k in excl:
                continue
            if drop_header_repeats and k in header_keys:
                continue
            if drop_numeric and cell_kind(v) in ("num", "date"):
                continue
            seen.add(k)
            out.append((v, group))
    return out


def extract_keywords(rows, skip_top, has_header, columns, drop_numeric=True,
                     drop_header_repeats=True, exclude=()):
    return [k for k, _ in extract_entries(rows, skip_top, has_header, columns, drop_numeric,
                                          drop_header_repeats, exclude)]
