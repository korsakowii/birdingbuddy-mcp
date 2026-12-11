"""Deterministic species name canonicalization (v3.12).

Normalizes user-entered Chinese common names, English common names,
scientific names, and supported aliases into a canonical English common
name before wishlist/search/species matching/intent extraction.

No LLM, web search, embeddings, or fuzzy guessing. Ambiguous and unknown
inputs stay explicit.
"""

import functools
import re
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Sequence, Tuple

from . import telemetry

from .common_name_normalization import (
    common_name_token_variants,
    normalize_common_name_token,
)
from .species_aliases import (
    AMBIGUOUS_CHINESE_ALIASES,
    AUDITED_CHINESE_ALIASES,
    BROAD_GROUP_ALIASES,
    SPECIES_ALIASES,
    audited_chinese_alias_code,
    archived_species_codes,
    common_name_for_species_code,
    normalize_alias_key,
)
from .species_identity import (
    LIFE_LIST_NO_IDENTIFIED_ENTRIES,
    LIFE_LIST_UNCERTAIN_PREFIX,
    effective_report_as,
    english_alias_codes_for_canonical_name,
    english_alias_for_input,
    expand_species_code,
    expand_life_list_tokens,
    historical_split_identity,
    historical_split_slash_parents,
    identity_resolution_metadata,
    is_unresolved_split,
    life_list_composite,
    uncertain_life_list_tokens,
)
from .group_resolution import is_group_query, resolve_group
from .taxonomy import (
    AMBIGUOUS,
    AMBIGUOUS_MESSAGE,
    RESOLVED,
    TaxonomyIndex,
    UNRESOLVED,
    UNRESOLVED_MESSAGE,
    resolve_exact_term,
    resolve_localized_term,
    resolve_term,
)

MATCH_EXACT_ALIAS = "exact_alias"
MATCH_SCIENTIFIC = "scientific"
MATCH_ENGLISH = "english"
MATCH_UNKNOWN = "unknown"
MATCH_AMBIGUOUS = "ambiguous"

CONFIDENCE_HIGH = "high"
CONFIDENCE_LOW = "low"

UNKNOWN_LIMITATION = (
    "Could not map this name to a canonical English species name."
)
AMBIGUOUS_LIMITATION = (
    "This name matches more than one species; use a more specific name."
)


def normalize_species_input(raw: str) -> str:
    """Trim and normalize spacing; lowercase Latin script only."""
    return normalize_alias_key(raw)


def canonicalize_species_name(
    raw: str,
    taxonomy_index: Optional[TaxonomyIndex] = None,
    alias_index: Optional[Dict[str, str]] = None,
    resolve_taxonomy_term: Callable[
        [str, Optional[TaxonomyIndex]], Dict[str, Any]
    ] = resolve_term,
) -> Dict[str, Any]:
    """Resolve user species input to a canonical English common name.

    Returns a dict with:
    - canonical_common_name
    - matched_alias
    - match_type: exact_alias | scientific | english | unknown | ambiguous
    - confidence
    - limitation
    - input (trimmed original)
    """
    original = (raw or "").strip()
    normalized = normalize_species_input(raw)
    aliases = SPECIES_ALIASES if alias_index is None else alias_index

    if not normalized:
        return _result(
            original=original,
            canonical_common_name=None,
            matched_alias=None,
            match_type=MATCH_UNKNOWN,
            confidence=CONFIDENCE_LOW,
            limitation=UNKNOWN_LIMITATION,
        )

    split_code = historical_split_identity(original)
    if split_code and not is_unresolved_split(split_code) and taxonomy_index is not None:
        record = taxonomy_index.record(split_code)
        if record.get("category") == "species":
            return _result(
                original=original,
                canonical_common_name=record.get("common_name"),
                matched_alias=original,
                match_type=MATCH_EXACT_ALIAS,
                confidence=CONFIDENCE_HIGH,
                limitation=None,
            )

    if is_group_query(original) and resolve_group(original, taxonomy_index):
        return _result(
            original=original, canonical_common_name=None, matched_alias=None,
            match_type="group", confidence=CONFIDENCE_HIGH, limitation=None,
        )

    localized = (
        resolve_localized_term(original, taxonomy_index)
        if normalized not in BROAD_GROUP_ALIASES else None
    )
    if localized is not None:
        if localized["status"] == AMBIGUOUS:
            return _ambiguous(original, limitation=AMBIGUOUS_LIMITATION,
                              candidates=localized.get("matched_names") or [])
        return _result(
            original=original, canonical_common_name=localized["common_name"],
            matched_alias=original, match_type=MATCH_EXACT_ALIAS,
            confidence=CONFIDENCE_HIGH, limitation=None,
        )

    if normalized in BROAD_GROUP_ALIASES:
        return _ambiguous(
            original,
            limitation=AMBIGUOUS_LIMITATION,
            candidates=[],
        )

    if normalized in AMBIGUOUS_CHINESE_ALIASES:
        return _ambiguous(
            original,
            limitation=AMBIGUOUS_LIMITATION,
            candidates=[],
        )

    if normalized in aliases:
        canonical = aliases[normalized]
        if taxonomy_index is not None and alias_index is None and normalized in AUDITED_CHINESE_ALIASES:
            code = audited_chinese_alias_code(original, taxonomy_index)
            canonical = taxonomy_index.record(code).get("common_name") if code else None
        return _result(
            original=original,
            canonical_common_name=canonical,
            matched_alias=original,
            match_type=MATCH_EXACT_ALIAS if canonical else MATCH_UNKNOWN,
            confidence=CONFIDENCE_HIGH if canonical else CONFIDENCE_LOW,
            limitation=None if canonical else UNKNOWN_LIMITATION,
        )

    if taxonomy_index is None:
        return _result(
            original=original,
            canonical_common_name=None,
            matched_alias=None,
            match_type=MATCH_UNKNOWN,
            confidence=CONFIDENCE_LOW,
            limitation=UNKNOWN_LIMITATION,
        )

    tax = resolve_taxonomy_term(original, taxonomy_index)
    status = tax.get("status")

    if status == RESOLVED:
        common_name = tax.get("common_name")
        match_type = _taxonomy_match_type(normalized, taxonomy_index)
        return _result(
            original=original,
            canonical_common_name=common_name,
            matched_alias=None,
            match_type=match_type,
            confidence=CONFIDENCE_HIGH,
            limitation=None,
        )

    if status == AMBIGUOUS:
        candidates = list(tax.get("matched_names") or [])
        return _ambiguous(
            original,
            limitation=tax.get("note") or AMBIGUOUS_LIMITATION,
            candidates=candidates,
        )

    alias_record = _taxonomy_record_for_english_alias(normalized, taxonomy_index)
    if alias_record:
        return _result(
            original=original,
            canonical_common_name=alias_record.get("common_name"),
            matched_alias=original,
            match_type=MATCH_EXACT_ALIAS,
            confidence=CONFIDENCE_HIGH,
            limitation=None,
        )

    return _result(
        original=original,
        canonical_common_name=None,
        matched_alias=None,
        match_type=MATCH_UNKNOWN,
        confidence=CONFIDENCE_LOW,
        limitation=tax.get("note") or UNKNOWN_LIMITATION,
    )


def _taxonomy_match_type(normalized: str, index: TaxonomyIndex) -> str:
    if normalized in index.by_scientific:
        return MATCH_SCIENTIFIC
    return MATCH_ENGLISH


def _taxonomy_record_for_english_alias(
    normalized: str,
    taxonomy_index: Optional[TaxonomyIndex],
) -> Dict[str, str]:
    with telemetry.report_phase_span("taxonomy_alias_matching"):
        if taxonomy_index is None:
            return {}
        alias = english_alias_for_input(normalized)
        if not alias:
            return {}

        alias_code = (alias.get("species_code") or "").strip().lower()
        if not alias_code:
            return {}

        target_codes: List[str] = []
        report_code = (alias.get("report_species_code") or "").strip().lower()
        if report_code and report_code in expand_species_code(alias_code):
            target_codes.append(report_code)
        target_codes.append(alias_code)

        for code in target_codes:
            record = taxonomy_index.record(code)
            if record:
                return record
        return {}


def _result(
    *,
    original: str,
    canonical_common_name: Optional[str],
    matched_alias: Optional[str],
    match_type: str,
    confidence: str,
    limitation: Optional[str],
) -> Dict[str, Any]:
    return {
        "input": original,
        "canonical_common_name": canonical_common_name,
        "matched_alias": matched_alias,
        "match_type": match_type,
        "confidence": confidence,
        "limitation": limitation,
    }


def _ambiguous(
    original: str,
    *,
    limitation: str,
    candidates: List[str],
) -> Dict[str, Any]:
    payload = _result(
        original=original,
        canonical_common_name=None,
        matched_alias=None,
        match_type=MATCH_AMBIGUOUS,
        confidence=CONFIDENCE_LOW,
        limitation=limitation,
    )
    if candidates:
        payload["ambiguous_candidates"] = candidates
    return payload


def normalize_matching_token(value: str) -> str:
    """Normalize a species token for whole-word matching (scoring/lifelist)."""
    return normalize_common_name_token(value)


def is_usable_canonicalization(result: Dict[str, Any]) -> bool:
    """True when canonicalization yields a name safe for taxonomy resolution."""
    return bool(
        result.get("canonical_common_name")
        and result.get("confidence") == CONFIDENCE_HIGH
        and result.get("match_type")
        not in (MATCH_UNKNOWN, MATCH_AMBIGUOUS)
    )


def observation_match_term(
    raw_term: str,
    canonical: Dict[str, Any],
) -> str:
    """Effective wishlist term for observation whole-word matching.

    High-confidence canonical names are used for matching; ambiguous or unknown
    inputs keep the original term so broad-group discovery (e.g. ``puffin``)
    continues to work without silently picking one species.
    """
    if is_usable_canonicalization(canonical):
        return canonical["canonical_common_name"]
    return raw_term


def attach_canonicalization_metadata(
    raw_term: str,
    resolution: Dict[str, Any],
    canonical: Dict[str, Any],
    taxonomy_index: Optional[TaxonomyIndex] = None,
) -> Dict[str, Any]:
    """Merge canonicalization metadata into a taxonomy resolution dict."""
    merged = dict(resolution)
    identity = identity_resolution_metadata(merged, taxonomy_index)
    if identity:
        merged.update(identity)
    merged["canonicalization"] = canonical
    merged["original_input"] = raw_term
    matching_term = observation_match_term(raw_term, canonical)
    identity_name = (identity.get("identity_common_name") or "").strip()
    species_code = (merged.get("species_code") or "").strip().lower()
    identity_code = (identity.get("identity_species_code") or "").strip().lower()
    if identity_name and identity_code and identity_code != species_code:
        matching_term = identity_name
    merged["matching_term"] = matching_term
    return merged


def resolve_wishlist_term_with_canonicalization(
    raw_term: str,
    taxonomy_index: Optional[TaxonomyIndex],
) -> Dict[str, Any]:
    """Canonicalize user input, then resolve via taxonomy when appropriate."""
    cleaned = (raw_term or "").strip()
    resolution = resolve_group(cleaned, taxonomy_index)
    if resolution is not None:
        canonical = _result(
            original=cleaned, canonical_common_name=None, matched_alias=None,
            match_type="group", confidence=CONFIDENCE_HIGH, limitation=None,
        )
        return attach_canonicalization_metadata(
            cleaned, resolution, canonical, taxonomy_index
        )

    exact = resolve_exact_term(cleaned, taxonomy_index)
    localized = (
        resolve_localized_term(cleaned, taxonomy_index)
        if exact is None and normalize_alias_key(cleaned) not in BROAD_GROUP_ALIASES
        else None
    )
    if exact is not None or localized is not None:
        resolution = exact if exact is not None else localized
        assert resolution is not None
        if resolution["status"] == AMBIGUOUS:
            canonical = _ambiguous(
                cleaned, limitation=AMBIGUOUS_LIMITATION,
                candidates=resolution.get("matched_names") or [],
            )
        else:
            match_type = (
                MATCH_EXACT_ALIAS if localized is not None
                else _taxonomy_match_type(normalize_species_input(cleaned), taxonomy_index)
            )
            canonical = _result(
                original=cleaned, canonical_common_name=resolution.get("common_name"),
                matched_alias=cleaned if localized is not None else None,
                match_type=match_type, confidence=CONFIDENCE_HIGH, limitation=None,
            )
        return attach_canonicalization_metadata(cleaned, resolution, canonical, taxonomy_index)

    canonical = canonicalize_species_name(cleaned, taxonomy_index)
    if canonical.get("match_type") == MATCH_AMBIGUOUS:
        tax_resolution = resolve_term(cleaned, taxonomy_index)
        if tax_resolution.get("status") == AMBIGUOUS:
            resolution = tax_resolution
        else:
            resolution = tax_resolution
            if tax_resolution.get("status") != RESOLVED:
                resolution = {**tax_resolution, "status": AMBIGUOUS}
                resolution["canonicalization_note"] = (
                    canonical.get("limitation") or AMBIGUOUS_LIMITATION
                )
        candidates = canonical.get("ambiguous_candidates")
        if candidates and not resolution.get("matched_names"):
            resolution["matched_names"] = list(candidates)
        return attach_canonicalization_metadata(
            cleaned, resolution, canonical, taxonomy_index
        )

    if is_usable_canonicalization(canonical):
        code = audited_chinese_alias_code(cleaned, taxonomy_index)
        resolution = resolve_term(code or canonical["canonical_common_name"], taxonomy_index)
    else:
        resolution = resolve_term(cleaned, taxonomy_index)

    return attach_canonicalization_metadata(
        cleaned, resolution, canonical, taxonomy_index
    )


_PARENTHETICAL_RE = re.compile(r"\([^)]*\)")
_COMPOUND_NAME_RE = re.compile(
    r"^([A-Z][A-Za-z']+)[-/]([A-Z][A-Za-z']+)(\s+.+)$"
)
# A leading list marker from a pasted personal life list -- numbered
# ("1. ", "1) "), bulleted ("* ", "• "), or a markdown checkbox
# ("[x] ", "[ ] "). A bare "-" is already folded to a space by
# common_name_normalization's separator table, so it is not repeated here.
_LEADING_LIST_MARKER_RE = re.compile(
    r"^\s*(?:\d+[.)]|[*•▪◦‣]|\[[ xX]\])\s+"
)


def _taxonomy_unresolved() -> Dict[str, Any]:
    return {
        "status": UNRESOLVED,
        "species_code": None,
        "common_name": None,
        "scientific_name": None,
        "note": UNRESOLVED_MESSAGE,
    }


def _taxonomy_resolved(record: Dict[str, str]) -> Dict[str, Any]:
    return {
        "status": RESOLVED,
        "species_code": record.get("species_code"),
        "common_name": record.get("common_name"),
        "scientific_name": record.get("scientific_name"),
        "note": None,
    }


class _LifeListTaxonomyResolver:
    """Batch taxonomy resolver for one life-list token build.

    ``resolve_term`` scans every common-name taxonomy entry for whole-word
    contains matches after exact lookups miss. Large life lists generate many
    synthetic lookup terms, so scan those misses as a batch while preserving the
    exact ``resolve_term`` result shape.
    """

    def __init__(self, taxonomy_index: Optional[TaxonomyIndex]) -> None:
        self.taxonomy_index = taxonomy_index
        self._cache: Dict[str, Dict[str, Any]] = {}

    def prime(self, terms: Sequence[str]) -> None:
        if self.taxonomy_index is None:
            return

        pending: Dict[str, str] = {}
        for term in terms:
            norm = normalize_matching_token(term)
            if not norm or norm in self._cache:
                continue
            exact = self._resolve_exact(term, norm)
            if exact is not None:
                self._cache[norm] = exact
            else:
                pending[norm] = " %s " % norm

        if pending:
            self._resolve_contains_batch(pending)

    def resolve(
        self, term: str, taxonomy_index: Optional[TaxonomyIndex] = None
    ) -> Dict[str, Any]:
        index = taxonomy_index if taxonomy_index is not None else self.taxonomy_index
        if index is None:
            return _taxonomy_unresolved()
        if index is not self.taxonomy_index:
            return resolve_term(term, index)

        norm = normalize_matching_token(term)
        if not norm:
            return _taxonomy_unresolved()
        cached = self._cache.get(norm)
        if cached is not None:
            return dict(cached)

        exact = self._resolve_exact(term, norm)
        if exact is not None:
            self._cache[norm] = exact
            return dict(exact)

        self._resolve_contains_batch({norm: " %s " % norm})
        return dict(self._cache.get(norm) or _taxonomy_unresolved())

    def _resolve_exact(self, term: str, norm: str) -> Optional[Dict[str, Any]]:
        index = self.taxonomy_index
        if index is None:
            return _taxonomy_unresolved()

        cleaned = (term or "").strip()
        code_hit = index.record(cleaned)
        if code_hit:
            return _taxonomy_resolved(code_hit)
        if norm in index.by_common:
            return _taxonomy_resolved(index.record(index.by_common[norm]))
        if norm in index.by_scientific:
            return _taxonomy_resolved(index.record(index.by_scientific[norm]))
        return None

    def _resolve_contains_batch(self, pending: Dict[str, str]) -> None:
        index = self.taxonomy_index
        if index is None:
            return

        matched_codes_by_norm = {norm: set() for norm in pending}

        from collections import defaultdict
        if getattr(index, "_by_word", None) is None:
            index._by_word = defaultdict(list)
            for norm_common, code in getattr(index, "_common_entries", []):
                for word in norm_common.split():
                    index._by_word[word].append((norm_common, code))

        for norm, padded in pending.items():
            words = norm.split()
            if not words:
                continue
            candidates = min((index._by_word.get(word, ()) for word in words), key=len)
            if not candidates:
                continue
            for norm_common, code in candidates:
                padded_common = " %s " % norm_common
                if padded in padded_common:
                    matched_codes_by_norm[norm].add(code)

        for norm, matched_codes in matched_codes_by_norm.items():
            if len(matched_codes) == 1:
                code = next(iter(matched_codes))
                self._cache[norm] = _taxonomy_resolved(index.record(code))
            elif len(matched_codes) > 1:
                sorted_codes = sorted(matched_codes)
                matched_names = [
                    index.record(code).get("common_name") or code
                    for code in sorted_codes
                ]
                self._cache[norm] = {
                    "status": AMBIGUOUS,
                    "species_code": None,
                    "common_name": None,
                    "scientific_name": None,
                    "note": AMBIGUOUS_MESSAGE,
                    "matched_codes": sorted_codes,
                    "matched_names": matched_names,
                }
            else:
                self._cache[norm] = _taxonomy_unresolved()


def _ebird_life_list_sp_suffix_common_name(raw: str) -> Optional[str]:
    """Map eBird life-list ``{group} sp.`` exports to a species common name.

    Example: ``lanternbird sp.`` -> ``Lanternbird`` when the base name has at
    least two words. Single-word bases such as ``jaeger sp.`` are ignored so
    spuh-style entries do not collapse to broad groups.
    """
    normalized = normalize_matching_token(raw)
    if not normalized.endswith(" sp"):
        return None
    base_words = normalized[:-3].strip().split()
    if len(base_words) < 2:
        return None
    return " ".join(word.capitalize() for word in base_words)


@functools.lru_cache(maxsize=10240)
def _life_list_lookup_terms(raw: str) -> List[str]:
    terms: List[str] = []

    def add(term: str) -> None:
        cleaned = (term or "").strip()
        if cleaned and cleaned not in terms:
            terms.append(cleaned)

    add(raw)
    without_list_marker = _LEADING_LIST_MARKER_RE.sub("", raw or "", count=1)
    add(without_list_marker)
    without_parenthetical = _PARENTHETICAL_RE.sub(" ", raw or "")
    add(without_parenthetical)
    without_parenthetical_or_marker = _LEADING_LIST_MARKER_RE.sub(
        "", without_parenthetical, count=1
    )
    add(without_parenthetical_or_marker)
    sp_suffix_common_name = _ebird_life_list_sp_suffix_common_name(raw)
    if sp_suffix_common_name:
        add(sp_suffix_common_name)

    for candidate in (raw, without_list_marker, without_parenthetical):
        normalized_words = normalize_matching_token(candidate).split()
        if len(normalized_words) >= 3:
            add(" ".join([normalized_words[-1]] + normalized_words[:-1]).title())

        compound = _COMPOUND_NAME_RE.match((candidate or "").strip())
        if compound:
            first, second, suffix = compound.groups()
            add("%s%s" % (first, suffix))
            add("%s%s" % (second, suffix))
            if not second.endswith(("'", "'s", "s")):
                add("%s's%s" % (second, suffix))

        if "/" not in candidate:
            continue
        for part in candidate.split("/"):
            normalized = normalize_matching_token(part)
            if len(normalized.split()) >= 2:
                add(part)

    return terms


def _primary_species_code_for_life_list_input(
    raw: str,
    canonical: Dict[str, Any],
    taxonomy_index: Optional[TaxonomyIndex],
    resolve_taxonomy_term: Callable[
        [str, Optional[TaxonomyIndex]], Dict[str, Any]
    ],
) -> Optional[str]:
    if taxonomy_index is None:
        return None
    lookup_term = (
        canonical["canonical_common_name"]
        if is_usable_canonicalization(canonical)
        else raw
    )
    resolution = resolve_taxonomy_term(lookup_term, taxonomy_index)
    if resolution.get("status") == RESOLVED and resolution.get("species_code"):
        return str(resolution["species_code"]).lower()
    return None


def _taxonomy_codes_for_life_list_term(
    term: str,
    taxonomy_index: Optional[TaxonomyIndex],
    resolve_taxonomy_term: Callable[
        [str, Optional[TaxonomyIndex]], Dict[str, Any]
    ],
) -> set:
    if taxonomy_index is None:
        return set()
    resolution = resolve_taxonomy_term(term, taxonomy_index)
    codes = set()
    if resolution.get("status") == RESOLVED and resolution.get("species_code"):
        code = str(resolution["species_code"]).lower()
        codes.add(code)
        record = taxonomy_index.record(code)
        report_as = effective_report_as(code, record.get("report_as") or "")
        if report_as:
            codes.add(report_as)
    for code in resolution.get("matched_codes") or []:
        if code:
            codes.add(str(code).lower())
            record = taxonomy_index.record(str(code))
            report_as = effective_report_as(str(code).lower(), record.get("report_as") or "")
            if report_as:
                codes.add(report_as)
    return codes


def _allowed_life_list_token_codes(primary_codes: set) -> set:
    allowed = set()
    for code in primary_codes:
        allowed.add(code)
        allowed.update(expand_species_code(code))
    return allowed


def _english_alias_compatible_with_life_list_primary(
    alias_record: Dict[str, str],
    primary_code: Optional[str],
    *,
    raw: str,
    canonical: Dict[str, Any],
    taxonomy_index: Optional[TaxonomyIndex],
    resolve_taxonomy_term: Callable[
        [str, Optional[TaxonomyIndex]], Dict[str, Any]
    ],
) -> bool:
    alias_code = (alias_record.get("species_code") or "").strip().lower()
    if not alias_code:
        return False
    if primary_code:
        if alias_code == primary_code:
            return True
        alias_family = expand_species_code(alias_code)
        primary_family = expand_species_code(primary_code)
        return alias_code in primary_family or primary_code in alias_family

    if canonical.get("match_type") == MATCH_AMBIGUOUS and taxonomy_index is not None:
        resolution = resolve_taxonomy_term(raw, taxonomy_index)
        matched_codes = {
            str(code).lower()
            for code in (resolution.get("matched_codes") or [])
            if code
        }
        if matched_codes:
            allowed = _allowed_life_list_token_codes(matched_codes)
            return alias_code in allowed

    return canonical.get("match_type") in {MATCH_UNKNOWN, None}


def _collect_life_list_entry_codes(
    raw: str,
    taxonomy_index: Optional[TaxonomyIndex],
    canonical: Dict[str, Any],
    resolve_taxonomy_term: Callable[
        [str, Optional[TaxonomyIndex]], Dict[str, Any]
    ],
) -> set:
    codes = set()
    normalized = normalize_matching_token(raw)
    if normalized and " " not in normalized:
        codes.add(normalized.lower())
    primary_code = _primary_species_code_for_life_list_input(
        raw, canonical, taxonomy_index, resolve_taxonomy_term
    )
    alias = english_alias_for_input(normalized) if normalized else None
    if alias and _english_alias_compatible_with_life_list_primary(
        alias,
        primary_code,
        raw=raw,
        canonical=canonical,
        taxonomy_index=taxonomy_index,
        resolve_taxonomy_term=resolve_taxonomy_term,
    ):
        if alias.get("species_code"):
            codes.add(str(alias["species_code"]).lower())
        canonical_name = (alias.get("canonical_common_name") or "").strip()
        if canonical_name:
            codes.update(
                _taxonomy_codes_for_life_list_term(
                    canonical_name, taxonomy_index, resolve_taxonomy_term
                )
            )
    codes.update(
        _taxonomy_codes_for_life_list_term(
            raw, taxonomy_index, resolve_taxonomy_term
        )
    )
    # Taxonomy-independent fallback: a canonical species name (e.g.
    # "Amber Lanternbird") often has no alias key of its own, so seed its
    # code family from artifact records that name it as their canonical
    # species. This keeps Seen/New matching correct when the live eBird
    # taxonomy index is unavailable.
    codes.update(english_alias_codes_for_canonical_name(normalized))
    if taxonomy_index is None:
        documented = archived_species_codes(raw)
        if len(documented) == 1:
            codes.update(documented)
    canonical_name = canonical.get("canonical_common_name")
    if canonical.get("confidence") == CONFIDENCE_HIGH and canonical_name:
        codes.update(
            _taxonomy_codes_for_life_list_term(
                str(canonical_name), taxonomy_index, resolve_taxonomy_term
            )
        )
    return codes


def _life_list_codes_for_slash_label(label: str, index: Optional[TaxonomyIndex]) -> set:
    """Look up shorthand components without granting observations to any of them."""
    if index is None:
        return set()
    compound = _COMPOUND_NAME_RE.fullmatch(label)
    parts = label.split("/")
    if compound is not None:
        first, second, suffix = compound.groups()
        parts = [first + suffix, second + suffix]
    # A scientific shorthand may elide the second genus.
    if len(parts) == 2 and len(parts[0].strip().split()) == 2 and len(parts[1].strip().split()) == 1:
        parts[1] = parts[0].strip().split()[0] + " " + parts[1].strip()
    result = set()
    for part in parts:
        resolved = resolve_exact_term(part, index) or {}
        code = resolved.get("species_code")
        if not code:
            return set()
        reporting_code = effective_report_as(code, index.record(code).get("report_as") or "") or code
        if index.record(reporting_code).get("category") not in {"species", ""}:
            return set()
        result.add(reporting_code)
    return result


def build_life_list_tokens(
    life_list: Sequence[str],
    taxonomy_index: Optional[TaxonomyIndex] = None,
) -> Tuple[FrozenSet[str], Dict[str, Dict[str, Any]]]:
    """Expand life-list inputs with canonical and taxonomy forms for matching."""
    with telemetry.report_phase_span("life_list_token_building"):
        tokens: set = set()
        metadata: Dict[str, Dict[str, Any]] = {}
        has_identified_entry = False
        cleaned_entries = [(raw or "").strip() for raw in life_list]
        cleaned_entries = [entry for entry in cleaned_entries if entry]
        lookup_terms_by_entry = {
            entry: _life_list_lookup_terms(entry) for entry in cleaned_entries
        }
        resolver = _LifeListTaxonomyResolver(taxonomy_index)
        resolver.prime(
            [
                lookup_term
                for lookup_terms in lookup_terms_by_entry.values()
                for lookup_term in lookup_terms
            ]
        )

        for cleaned in cleaned_entries:
            lookup_terms = lookup_terms_by_entry[cleaned]
            canonical = canonicalize_species_name(
                cleaned,
                taxonomy_index,
                resolve_taxonomy_term=resolver.resolve,
            )
            metadata[cleaned] = canonical
            whole_label = _LEADING_LIST_MARKER_RE.sub("", cleaned, count=1)
            split_code = historical_split_identity(whole_label)
            split_codes = {split_code} if split_code else set()
            name_label = _PARENTHETICAL_RE.sub(" ", whole_label)
            if not split_codes and "/" in name_label:
                split_codes = historical_split_slash_parents(whole_label)
                if not split_codes:
                    split_codes = historical_split_slash_parents(name_label)
            elif not split_codes:
                split_code = next(
                    (code for term in lookup_terms if (code := historical_split_identity(term))),
                    None,
                ) or historical_split_identity(canonical.get("canonical_common_name") or "")
                if split_code:
                    split_codes.add(split_code)

            if split_codes:
                # Cross-version scientific names and derived lookup forms
                # must not seed a definite child for a composite entry.
                tokens.update(split_codes)
                has_identified_entry = True
                if any(is_unresolved_split(code) for code in split_codes):
                    metadata[cleaned] = _ambiguous(
                        cleaned, limitation=AMBIGUOUS_LIMITATION, candidates=[]
                    )
                continue
            composite = life_list_composite(whole_label, taxonomy_index)
            if composite is None and whole_label != name_label:
                composite = life_list_composite(name_label, taxonomy_index)
            if composite is not None:
                _, candidates = composite
                tokens.update(uncertain_life_list_tokens(candidates))
                metadata[cleaned] = _ambiguous(
                    cleaned, limitation=AMBIGUOUS_LIMITATION, candidates=[]
                )
                continue
            if "/" in name_label:
                archived_alias = english_alias_for_input(normalize_matching_token(name_label)) or {}
                code = archived_alias.get("species_code", "")
                if archived_alias.get("source") == "historical_life_list_export":
                    record = taxonomy_index.record(code) if taxonomy_index is not None else {}
                    if taxonomy_index is None or (
                        record.get("category") == "species"
                        and record.get("scientific_name") == archived_alias.get("scientific_name")
                    ):
                        tokens.update(expand_life_list_tokens(set(), {code}))
                        has_identified_entry = True
                        continue
            group = resolve_group(cleaned, taxonomy_index)
            if group:
                tokens.update(uncertain_life_list_tokens(group.get("matched_codes") or ()))
                continue
            localized = resolve_localized_term(whole_label, taxonomy_index)
            if localized is None and name_label != whole_label:
                localized = resolve_localized_term(name_label.strip(), taxonomy_index)
            if localized is not None:
                if localized["status"] == RESOLVED:
                    has_identified_entry = True
                    tokens.update(expand_life_list_tokens(
                        set(), {localized["species_code"]}
                    ))
                else:
                    tokens.update(uncertain_life_list_tokens(localized.get("matched_codes") or ()))
                continue
            if canonical.get("match_type") == MATCH_AMBIGUOUS:
                tokens.update(uncertain_life_list_tokens(
                    (resolve_exact_term(whole_label, taxonomy_index) or {}).get("matched_codes") or ()
                ))
                continue
            if "/" in name_label:
                codes = _life_list_codes_for_slash_label(name_label.strip(), taxonomy_index)
                if len(codes) == 1:
                    # Both independently resolved subspecies can report as the
                    # same species under the active taxonomy.
                    tokens.update(expand_life_list_tokens(set(), codes))
                    has_identified_entry = True
                else:
                    tokens.update(uncertain_life_list_tokens(codes))
                continue
            entry_codes = set()

            for lookup_term in lookup_terms:
                lookup_canonical = (
                    canonical
                    if lookup_term == cleaned
                    else canonicalize_species_name(
                        lookup_term,
                        taxonomy_index,
                        resolve_taxonomy_term=resolver.resolve,
                    )
                )

                tokens.update(common_name_token_variants(lookup_term))
                norm_raw = normalize_matching_token(lookup_term)

                alias = english_alias_for_input(norm_raw)
                primary_code = _primary_species_code_for_life_list_input(
                    lookup_term, lookup_canonical, taxonomy_index, resolver.resolve
                )
                if alias and _english_alias_compatible_with_life_list_primary(
                    alias,
                    primary_code,
                    raw=lookup_term,
                    canonical=lookup_canonical,
                    taxonomy_index=taxonomy_index,
                    resolve_taxonomy_term=resolver.resolve,
                ):
                    alias_code = (alias.get("species_code") or "").strip().lower()
                    if alias_code:
                        tokens.add(alias_code)
                    alias_name = (alias.get("canonical_common_name") or "").strip()
                    if alias_name:
                        tokens.update(common_name_token_variants(alias_name))

                if is_usable_canonicalization(lookup_canonical):
                    name = lookup_canonical["canonical_common_name"]
                    tokens.update(common_name_token_variants(name))

                entry_codes.update(
                    _collect_life_list_entry_codes(
                        lookup_term,
                        taxonomy_index,
                        lookup_canonical,
                        resolver.resolve,
                    )
                )
                if taxonomy_index is not None:
                    taxonomy_lookup_term = (
                        lookup_canonical["canonical_common_name"]
                        if is_usable_canonicalization(lookup_canonical)
                        else lookup_term
                    )
                    tax = resolver.resolve(taxonomy_lookup_term, taxonomy_index)
                    if tax.get("status") == RESOLVED:
                        for field in (
                            tax.get("species_code"),
                            tax.get("common_name"),
                            tax.get("scientific_name"),
                        ):
                            tokens.update(common_name_token_variants(field or ""))
                    for code in tax.get("matched_codes") or []:
                        if code:
                            entry_codes.add(str(code).lower())

            # Expansion only depends on this entry's codes. Copying the entire
            # accumulated token set here makes large lists quadratic.
            expanded = expand_life_list_tokens(set(), entry_codes)
            tokens.update(expanded)
            has_known_code = any(
                (taxonomy_index is not None and taxonomy_index.record(code))
                or common_name_for_species_code(code)
                for code in expanded
            )
            has_identified_entry |= has_known_code or is_usable_canonicalization(canonical)

        # Preserve exact matches to legacy entries while refusing to infer
        # absence from a list that contains no usable taxonomic evidence.
        if tokens and not has_identified_entry and not any(
            token.startswith(LIFE_LIST_UNCERTAIN_PREFIX) for token in tokens
        ):
            tokens.add(LIFE_LIST_NO_IDENTIFIED_ENTRIES)

        return frozenset(tokens), metadata


def wishlist_observation_match_terms(
    wishlist: Sequence[str],
    resolutions: Optional[Dict[str, dict]] = None,
    taxonomy_index: Optional[TaxonomyIndex] = None,
) -> List[str]:
    """Return effective match terms, expanding recognized groups to members."""
    resolutions = resolutions or {}
    terms: List[str] = []
    for raw in wishlist:
        cleaned = (raw or "").strip()
        if not cleaned:
            continue
        resolution = resolutions.get(cleaned, {})
        if resolution.get("target_kind") == "group":
            terms.extend(resolution.get("matched_names") or [])
            continue
        if resolution.get("matching_term"):
            terms.append(resolution["matching_term"])
            continue
        canonical = resolution.get("canonicalization")
        if canonical is None:
            canonical = canonicalize_species_name(cleaned, taxonomy_index)
        terms.append(observation_match_term(cleaned, canonical))
    return terms


def canonicalize_intent_target_species(
    species_list: Sequence[str],
    taxonomy_index: Optional[TaxonomyIndex] = None,
) -> Tuple[List[str], List[Dict[str, Any]]]:
    """Canonicalize parsed intent target species; preserve unresolved originals."""
    canonical_names: List[str] = []
    metadata: List[Dict[str, Any]] = []
    for raw in species_list:
        cleaned = (raw or "").strip()
        if not cleaned:
            continue
        canonical = canonicalize_species_name(cleaned, taxonomy_index)
        metadata.append(canonical)
        if is_usable_canonicalization(canonical):
            canonical_names.append(canonical["canonical_common_name"])
        else:
            canonical_names.append(cleaned)
    return canonical_names, metadata
