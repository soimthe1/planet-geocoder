"""Optional query understanding via a local LLM.

**This is not the spelling corrector.** Spelling correction is handled by
`fuzzy.py`, against the index's own vocabulary, in about a millisecond. That
belongs there and not here for three reasons:

  * A language model corrects toward what is common in its training data, not
    toward what is in your index. Ask it to fix "Musafah" and it may well
    produce a real-sounding place that this database has never heard of.
  * It cannot be held to the guarantee that matters: that a returned
    coordinate corresponds to a feature that actually exists in the loaded
    extract.
  * Geocoding is expected to answer in milliseconds. Even a small model on
    local hardware adds hundreds.

What a model is genuinely good at is the thing trigrams cannot do: turning
loose human phrasing into structured components. "the big hospital near
Corniche in the capital" is not a spelling problem; it is a parsing problem.

So the contract here is deliberately narrow:

  1. It runs only after both the exact and the fuzzy passes have returned
     nothing, and only when explicitly enabled.
  2. Its output is a *query*, never a result. Whatever it produces is fed back
     through the normal search path.
  3. Anything it returns that does not match a real feature is discarded.
  4. It has a hard timeout and every failure is silent: the geocoder degrades
     to its deterministic behaviour rather than to an error.

The model is the `rewrite` profile under `ai:` in config/config.yaml, called
through ai_providers.py (provider ollama or openai; any OpenAI-compatible server
works: vLLM, llama.cpp, TGI). It ships with `enabled: false`. Nothing is
bundled: shipping model weights inside this image would multiply its size for a
feature that is off by default, and you almost certainly already run inference
somewhere on that network.
"""

from __future__ import annotations

import json
import logging
import re

from . import ai_providers, runtime

log = logging.getLogger("geocoder.llm")

PROFILE = "rewrite"
MAX_QUERY_CHARS = 300

SYSTEM_PROMPT = """You rewrite messy location queries into search terms for an \
OpenStreetMap gazetteer. You do not answer questions and you never invent place \
names, coordinates, or administrative details.

Return only a JSON object, no prose and no code fences:
{"name": "...", "city": "...", "country": "...", "alternatives": ["..."]}

Rules:
- "name" is the most specific place, landmark or street mentioned. Required.
- "city" and "country" only if the input states them. Otherwise use null.
- "alternatives" holds up to three other spellings or transliterations of the
  same place, including the other script if the input mixes Arabic and Latin.
  Use [] when you have none.
- Preserve the language of the input. Do not translate Arabic to English.
- If the input names no place at all, return {"name": null}."""

_FENCE = re.compile(r"^```(?:json)?|```$", re.MULTILINE)


def configured() -> bool:
    runtime.refresh()          # console changes take effect without a restart
    return ai_providers.enabled(PROFILE)


def model() -> str | None:
    return (ai_providers.profile(PROFILE)["model"] or None) if configured() else None


def interpret(query: str) -> dict | None:
    """Parse a free-form query into components. Returns None on any failure."""
    if not configured() or not query:
        return None
    query = query.strip()[:MAX_QUERY_CHARS]

    try:
        content = ai_providers.chat(
            [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": query},
            ],
            PROFILE,
            temperature=0,
            max_tokens=200,
        )
    except Exception as exc:  # noqa: BLE001
        # A missing, slow or misbehaving model must never turn into a failed geocode.
        log.warning("llm call failed, falling back to deterministic search: %s", exc)
        return None

    cleaned = _FENCE.sub("", content).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end == -1:
        return None
    try:
        parsed = json.loads(cleaned[start:end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None

    name = parsed.get("name")
    if not isinstance(name, str) or not name.strip():
        return None

    alternatives = parsed.get("alternatives")
    if not isinstance(alternatives, list):
        alternatives = []

    return {
        "name": name.strip()[:MAX_QUERY_CHARS],
        "city": parsed["city"].strip()[:120]
        if isinstance(parsed.get("city"), str) and parsed["city"].strip() else None,
        "country": parsed["country"].strip()[:120]
        if isinstance(parsed.get("country"), str) and parsed["country"].strip() else None,
        "alternatives": [
            a.strip()[:MAX_QUERY_CHARS] for a in alternatives
            if isinstance(a, str) and a.strip()
        ][:3],
    }


def candidate_queries(query: str) -> list[str]:
    """Queries to retry against the index, most promising first.

    Every one of these still has to match a real feature. The model widens the
    set of things we look for; it never decides what we found.
    """
    parsed = interpret(query)
    if not parsed:
        return []

    attempts: list[str] = []
    parts = [parsed["name"], parsed.get("city"), parsed.get("country")]
    combined = ", ".join(p for p in parts if p)
    if combined:
        attempts.append(combined)
    if parsed["name"] != combined:
        attempts.append(parsed["name"])
    attempts.extend(parsed["alternatives"])

    seen: set[str] = set()
    unique = []
    for attempt in attempts:
        key = attempt.casefold()
        if key not in seen:
            seen.add(key)
            unique.append(attempt)
    return unique
