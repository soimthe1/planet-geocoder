"""Text normalisation.

The exact same function must run at index time and at query time, otherwise
tokens will not match. Keep this module dependency-free and stable: changing it
requires a database rebuild.
"""

from __future__ import annotations

import re
import unicodedata

NORMALIZER_VERSION = "2"

# Arabic letter folding: collapse the orthographic variants users type
# inconsistently, so "الإسكندرية" and "الاسكندرية" produce the same token.
_ARABIC_FOLD = str.maketrans(
    {
        "\u0622": "\u0627",  # alef madda      -> alef
        "\u0623": "\u0627",  # alef hamza above-> alef
        "\u0625": "\u0627",  # alef hamza below-> alef
        "\u0671": "\u0627",  # alef wasla      -> alef
        "\u0649": "\u064a",  # alef maksura    -> yeh
        "\u0629": "\u0647",  # teh marbuta     -> heh
        "\u0624": "\u0648",  # waw hamza       -> waw
        "\u0626": "\u064a",  # yeh hamza       -> yeh
        "\u0640": "",        # tatweel         -> drop
        "\u06cc": "\u064a",  # farsi yeh       -> yeh
        "\u06a9": "\u0643",  # keheh           -> kaf
    }
)

# Harakat / tashkeel.
_ARABIC_DIACRITICS = re.compile(r"[\u064b-\u065f\u0670\u06d6-\u06ed]")

# Latin punctuation that should become a word break rather than vanish.
_SEPARATORS = re.compile(r"[^\w\u0600-\u06ff]+", re.UNICODE)

# Common street-type abbreviations. Expanded on both sides so "St" matches
# "Street" and vice versa.
_ABBREVIATIONS = {
    "st": "street",
    "str": "street",
    "rd": "road",
    "ave": "avenue",
    "av": "avenue",
    "blvd": "boulevard",
    "hwy": "highway",
    "dr": "drive",
    "ln": "lane",
    "sq": "square",
    "bldg": "building",
    "apt": "apartment",
    "fl": "floor",
    "n": "north",
    "s": "south",
    "e": "east",
    "w": "west",
    "ne": "northeast",
    "nw": "northwest",
    "se": "southeast",
    "sw": "southwest",
    "mt": "mount",
    "ft": "fort",
    "intl": "international",
    "jct": "junction",
    "shk": "sheikh",
    "sh": "sheikh",
}


def normalize(text: str | None) -> str:
    """Fold a string into the canonical token form used by the FTS index."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text).casefold()
    s = _ARABIC_DIACRITICS.sub("", s)
    s = s.translate(_ARABIC_FOLD)
    s = _SEPARATORS.sub(" ", s)
    tokens = [_ABBREVIATIONS.get(t, t) for t in s.split() if t]
    return " ".join(tokens)


def tokens(text: str | None) -> list[str]:
    n = normalize(text)
    return n.split() if n else []


_HOUSENUMBER = re.compile(r"^\s*(\d+[a-z]?(?:[-/]\d+[a-z]?)?)\s+(?=\D)", re.IGNORECASE)


def split_housenumber(query: str) -> tuple[str | None, str]:
    """Pull a leading house number off a free-form query.

    "12 Al Tahrir Street" -> ("12", "Al Tahrir Street")
    Returns (None, query) when no leading number is present.
    """
    m = _HOUSENUMBER.match(query)
    if not m:
        return None, query
    return m.group(1), query[m.end():]


# --- cross-script matching ----------------------------------------------------
#
# Arabic and Latin names for the same place are both indexed, so a query in
# either script already matches a feature carrying both. The hard case is a
# feature tagged in only one script: "شبرا" must still find a feature named
# only "Shubra", and "Shubra" must find one named only "شبرا".
#
# Transliteration alone does not bridge it, because Arabic omits short vowels:
# شبرا romanises to "shbra" while the Latin tag is "Shubra". So both scripts
# are mapped into one small consonant alphabet instead, and vowels are dropped
# on both sides. That collapses "Shubra", "Shoubra", "Shobra" and شبرا onto
# a single key, which also absorbs most of the romanisation variance that makes
# Arabic name data hard to search.
#
# The key is deliberately lossy. It is a recall device used as a last resort,
# and results it produces are re-ranked and marked, never trusted blindly.

_ARABIC_RANGE = re.compile(r"[\u0600-\u06ff]")

# One symbol per consonant class. Letters that romanise inconsistently share a
# symbol: ظ is written "dh" or "z" depending on who typed it, so both land on
# "d". "c" stands for the sh/ch sound.
_ARABIC_SKELETON = {
    "\u0627": "", "\u0623": "", "\u0625": "", "\u0622": "", "\u0621": "",
    "\u0671": "", "\u0639": "", "\u0648": "", "\u064a": "", "\u0649": "",
    "\u06cc": "",
    "\u0628": "b", "\u067e": "b",
    "\u062a": "t", "\u062b": "t", "\u0637": "t",
    "\u062c": "j", "\u0686": "j",
    "\u062d": "h", "\u0647": "h", "\u0629": "h",
    "\u062e": "k", "\u0642": "k", "\u0643": "k", "\u06a9": "k", "\u06af": "g",
    "\u062f": "d", "\u0630": "d", "\u0636": "d", "\u0638": "d",
    "\u0631": "r", "\u0632": "z",
    "\u0633": "s", "\u0635": "s",
    "\u0634": "c",
    "\u0641": "f", "\u0644": "l", "\u0645": "m", "\u0646": "n",
    "\u063a": "g",
}

# Latin digraphs map to upper-case placeholders so their output is not caught
# again by the single-letter pass below: "corniche" must become "krnc", not
# "krnk" via ch -> c -> k.
_LATIN_DIGRAPHS = (
    ("sh", "C"), ("ch", "C"), ("kh", "K"), ("gh", "G"), ("th", "T"),
    ("dh", "D"), ("ph", "F"), ("ck", "K"), ("qu", "K"),
)
_LATIN_SINGLES = str.maketrans({
    "a": "", "e": "", "i": "", "o": "", "u": "", "w": "", "y": "",
    "q": "k", "c": "k", "x": "ks", "v": "f", "p": "b",
})

# Generic words carrying no distinguishing information, in both scripts.
_SKELETON_STOPWORDS = {
    "al", "el", "ar", "as", "ash", "an", "the", "of", "abu", "abou", "umm",
    "bin", "ibn", "street", "st", "road", "avenue", "boulevard", "highway",
    "lane", "drive", "square", "sharia", "shari", "tariq", "madinat",
    "mintaqat", "jazirat", "wadi",
}

# The Arabic definite article, written attached to the following word.
_AL_PREFIX = "\u0627\u0644"


def has_arabic(text: str | None) -> bool:
    return bool(text) and bool(_ARABIC_RANGE.search(text))


def _skeleton_token(token: str) -> str:
    if has_arabic(token):
        if token.startswith(_AL_PREFIX) and len(token) > 3:
            token = token[2:]
        letters = "".join(_ARABIC_SKELETON.get(ch, "") for ch in token)
    else:
        letters = token
        for digraph, symbol in _LATIN_DIGRAPHS:
            letters = letters.replace(digraph, symbol)
        letters = letters.translate(_LATIN_SINGLES).lower()

    # Doubled consonants are a romanisation choice, not information:
    # "Mokattam" and "Mokatam" must agree.
    collapsed = []
    for char in letters:
        if not collapsed or collapsed[-1] != char:
            collapsed.append(char)

    # A trailing h is the ة / final-a ambiguity ("Fatima" vs "Fatimah").
    while len(collapsed) > 2 and collapsed[-1] == "h":
        collapsed.pop()

    return "".join(collapsed)


def skeleton(text: str | None) -> str:
    """Script-independent consonant key.

    "Shubra" and "شبرا" both reduce to "cbr".
    Returns an empty string when nothing distinctive survives.
    """
    if not text:
        return ""
    keys = []
    for token in normalize(text).split():
        if token in _SKELETON_STOPWORDS or token.isdigit():
            continue
        key = _skeleton_token(token)
        if len(key) >= 2 and key not in _SKELETON_STOPWORDS:
            keys.append(key)
    return " ".join(keys)
