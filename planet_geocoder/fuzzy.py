"""Spelling correction against the index's own vocabulary.

The rule that makes this safe: a misspelled token is only ever corrected to a
token that actually appears in the loaded data. "cornishe" can become
"corniche" because Corniche Road is in the index; it can never become a
plausible-sounding name that is not there. Candidate generation is a trigram
lookup, then candidates are re-scored with a bounded Damerau-Levenshtein
distance and the token's document frequency.

Cost is roughly a millisecond per unknown token, and it only runs when the
exact-match path has already come up short.
"""

from __future__ import annotations

import re
import threading

# Tokens shorter than this are never corrected: at two characters almost
# everything is within edit distance one of everything else.
MIN_CORRECT_LENGTH = 3

# Maximum edit distance permitted, by token length.
def max_distance(length: int) -> int:
    if length < MIN_CORRECT_LENGTH:
        return 0
    if length <= 6:
        return 1
    if length <= 10:
        return 2
    return 3


# A token this common is assumed to be spelled correctly even if the user
# meant something else; correcting "road" is never helpful.
COMMON_DF = 200

CANDIDATE_POOL = 120
PREFIX_POOL = 4000
MAX_ALTERNATIVES = 4

_DIGITS = re.compile(r"^\d+$")


def damerau_levenshtein(a: str, b: str, limit: int) -> int:
    """Optimal string alignment distance, abandoning early past `limit`.

    Returns limit + 1 when the true distance exceeds the limit, which is all
    the caller needs to reject a candidate.
    """
    la, lb = len(a), len(b)
    if abs(la - lb) > limit:
        return limit + 1
    if a == b:
        return 0
    if la > lb:
        a, b, la, lb = b, a, lb, la

    previous = list(range(la + 1))
    before_previous = [0] * (la + 1)

    for j in range(1, lb + 1):
        current = [j] + [0] * la
        row_min = j
        lo = max(1, j - limit)
        hi = min(la, j + limit)
        for i in range(1, la + 1):
            if i < lo or i > hi:
                current[i] = limit + 1
                continue
            cost = 0 if a[i - 1] == b[j - 1] else 1
            value = min(
                current[i - 1] + 1,        # insertion
                previous[i] + 1,           # deletion
                previous[i - 1] + cost,    # substitution
            )
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                value = min(value, before_previous[i - 2] + 1)   # transposition
            current[i] = value
            if value < row_min:
                row_min = value
        if row_min > limit:
            return limit + 1
        before_previous, previous = previous, current

    return previous[la]


def trigrams(token: str) -> list[str]:
    return [token[i:i + 3] for i in range(len(token) - 2)]


class SpellCorrector:
    """Corrects query tokens against the vocabulary stored in the database."""

    def __init__(self, db, cache_size: int = 8192):
        self.db = db
        self._cache: dict[str, list[str]] = {}
        self._cache_size = cache_size
        self._lock = threading.Lock()
        self.available = self._detect()

    def _detect(self) -> bool:
        try:
            row = self.db.query(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='vocab'"
            )
            if not row:
                return False
            return self.db.query("SELECT 1 FROM vocab LIMIT 1") != []
        except Exception:
            return False

    def known(self, token: str) -> int:
        """Document frequency of a token, or 0 if it is not in the vocabulary."""
        rows = self.db.query("SELECT df FROM vocab WHERE token=?", (token,))
        return rows[0]["df"] if rows else 0

    def _trigram_pool(self, token: str) -> list:
        grams = [g for g in trigrams(token) if '"' not in g]
        if not grams:
            return []
        expression = " OR ".join(f'"{g}"' for g in grams)
        try:
            return self.db.query(
                """
                SELECT v.token AS token, v.df AS df
                FROM vocab_trg
                JOIN vocab v ON v.id = vocab_trg.rowid
                WHERE vocab_trg MATCH ?
                ORDER BY bm25(vocab_trg)
                LIMIT ?
                """,
                (expression, CANDIDATE_POOL),
            )
        except Exception:
            return []

    def _prefix_pool(self, token: str, limit: int) -> list:
        """Fallback for typos that share no trigram with the correct spelling.

        Transpositions in short words are the common case: "tahrri" and "tahrir"
        have no trigram in common at all, so trigram lookup alone would miss a
        single-character error.
        """
        head = token[:2] if len(token) >= 4 else token[:1]
        try:
            return self.db.query(
                """
                SELECT token, df FROM vocab
                WHERE token >= ? AND token < ?
                  AND length(token) BETWEEN ? AND ?
                LIMIT ?
                """,
                (head, head[:-1] + chr(ord(head[-1]) + 1),
                 max(1, len(token) - limit), len(token) + limit, PREFIX_POOL),
            )
        except Exception:
            return []

    def candidates(self, token: str) -> list[str]:
        """Vocabulary tokens within the allowed edit distance, best first."""
        if not self.available:
            return []
        if len(token) < MIN_CORRECT_LENGTH or _DIGITS.match(token):
            return []

        cached = self._cache.get(token)
        if cached is not None:
            return cached

        limit = max_distance(len(token))
        pool = list(self._trigram_pool(token))
        pool.extend(self._prefix_pool(token, limit))

        scored = []
        seen_tokens: set[str] = set()
        for row in pool:
            candidate = row["token"]
            if candidate == token or candidate in seen_tokens:
                continue
            seen_tokens.add(candidate)
            distance = damerau_levenshtein(token, candidate, limit)
            if distance > limit:
                continue
            # Closer wins; among equals, the more common token wins; a shared
            # first letter breaks the remaining ties, since typos rarely land
            # on the first character.
            frequency_bonus = min(row["df"], 100_000) / 100_000.0
            prefix_bonus = 0.5 if candidate[:1] == token[:1] else 0.0
            scored.append((distance - frequency_bonus - prefix_bonus, candidate))

        scored.sort()
        result = [candidate for _, candidate in scored[:MAX_ALTERNATIVES]]

        with self._lock:
            if len(self._cache) >= self._cache_size:
                self._cache.clear()
            self._cache[token] = result
        return result

    def expand(self, tokens: list[str]) -> tuple[list[list[str]], dict[str, str]]:
        """Return per-token alternatives and a map of what was corrected.

        A token already in the vocabulary is kept as-is. Rare tokens still get
        alternatives, because a one-off typo can coincidentally exist somewhere
        in a planet-scale index.
        """
        if not self.available:
            return [[t] for t in tokens], {}

        expanded: list[list[str]] = []
        corrections: dict[str, str] = {}
        for token in tokens:
            df = self.known(token)
            if df >= COMMON_DF:
                expanded.append([token])
                continue
            alternatives = self.candidates(token)
            if not alternatives:
                expanded.append([token])
                continue
            if df == 0:
                corrections[token] = alternatives[0]
                expanded.append(alternatives)
            else:
                expanded.append([token, *alternatives[:2]])
        return expanded, corrections
