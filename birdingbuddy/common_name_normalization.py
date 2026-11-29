"""Conservative common-name normalization for species matching."""

from __future__ import annotations

import functools
import re
import unicodedata
from typing import FrozenSet

_PARENTHETICAL_RE = re.compile(r"\([^)]*\)")
_APOSTROPHES = "'\u2018\u2019\u02bc"
_SEPARATORS = "-\u2010\u2011\u2012\u2013\u2014/.,;:_"

_APOSTROPHES_TRANSLATE = {ord(ch): "" for ch in _APOSTROPHES}
_SEPARATORS_TRANSLATE = {ord(ch): " " for ch in _SEPARATORS}

# Regional colour-spelling synonyms. eBird never distinguishes two species by
# gray/grey spelling alone, so folding the standalone colour word is safe: it
# is applied symmetrically to both life-list entries and reported species, so a
# "Grey" entry matches a "Gray" report (and vice versa) without collapsing any
# distinct species.
_SPELLING_SYNONYMS = {"grey": "gray", "gray": "grey"}


@functools.lru_cache(maxsize=10240)
def normalize_common_name_token(value: str) -> str:
    """Normalize a species common-name token for exact matching.

    This intentionally does not do fuzzy or substring matching. It only folds
    common punctuation and spacing variants that are not meaningful species
    identity boundaries in eBird common names.
    """
    cleaned = unicodedata.normalize("NFKC", value or "").strip().lower()
    if not cleaned:
        return ""
    cleaned = cleaned.translate(_APOSTROPHES_TRANSLATE)
    cleaned = cleaned.translate(_SEPARATORS_TRANSLATE)
    return " ".join(cleaned.split())


def _spelling_synonym_variant(normalized: str) -> str:
    """Return ``normalized`` with standalone colour-spelling words folded.

    Returns an empty string when no colour-spelling word is present so callers
    can skip adding a duplicate variant.
    """
    if not normalized:
        return ""
    words = normalized.split()
    if not any(word in _SPELLING_SYNONYMS for word in words):
        return ""
    return " ".join(_SPELLING_SYNONYMS.get(word, word) for word in words)


def common_name_token_variants(value: str) -> FrozenSet[str]:
    """Return safe exact-match variants for common-name matching."""
    variants = {normalize_common_name_token(value)}
    without_parenthetical = _PARENTHETICAL_RE.sub(" ", value or "")
    variants.add(normalize_common_name_token(without_parenthetical))
    for normalized in list(variants):
        folded = _spelling_synonym_variant(normalized)
        if folded:
            variants.add(folded)
    return frozenset(token for token in variants if token)
