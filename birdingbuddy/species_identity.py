"""Shared species identity expansion and life-list matching (v3.12)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from birdingbuddy._species_compatibility import (
    ADDITIONAL_SPLIT_CANDIDATES,
    EQUIVALENT_CODE_GROUPS,
    HISTORICAL_ENGLISH_ALIASES,
    HISTORICAL_SPECIES_SPLITS,
    LIFE_LIST_COMPOSITE_FALLBACKS,
    SPLIT_DESCENDANTS,
    PRODUCTION_REGRESSION_SAMPLES as PRODUCTION_REGRESSION_SAMPLES,
)
from birdingbuddy.common_name_normalization import (
    common_name_token_variants,
    normalize_common_name_token,
)
from birdingbuddy.taxonomy import TaxonomyIndex, resolve_exact_term, resolve_term

_DEFAULT_TAXONOMY_DIR = Path(__file__).resolve().parents[1] / "data" / "taxonomy"

def taxonomy_data_path(filename: str) -> Path:
    """Resolve local taxonomy artifacts using the process startup configuration."""
    override = os.environ.get("BIRDINGBUDDY_TAXONOMY_DIR")
    directory = Path(override) if override else _DEFAULT_TAXONOMY_DIR
    return directory / filename


def normalize_matching_token(value: str) -> str:
    return normalize_common_name_token(value)


@lru_cache(maxsize=1)
def _load_artifact() -> Dict[str, Any]:
    path = taxonomy_data_path("species_identity_expansion.json")
    if not path.exists():
        return {"report_as": {}, "slash_expansion": {}, "english_aliases": {}}
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _split_identities() -> Dict[str, str]:
    """Map documented split names and codes to a parent or one exact child."""
    terms = {}
    for parent, aliases in HISTORICAL_SPECIES_SPLITS.items():
        terms.update({normalize_matching_token(term): parent for term in aliases | {parent}})
        for child, names in SPLIT_DESCENDANTS.get(parent, {}).items():
            terms.update({normalize_matching_token(term): child for term in names | {child}})
    return terms


def historical_split_identity(value: str) -> Optional[str]:
    return _split_identities().get(normalize_matching_token(value))


def _slash_spellings(value: str) -> Set[FrozenSet[str]]:
    """Expand shared leading or trailing words in a slash label."""
    parts = [normalize_matching_token(part).split() for part in value.split("/")]
    if len(parts) < 2 or not all(parts):
        return set()
    longest = max(parts, key=len)
    return {
        frozenset(" ".join(part) for part in parts),
        frozenset(" ".join(longest[:len(longest) - len(part)] + part) for part in parts),
        frozenset(" ".join(part + longest[len(part):]) for part in parts),
    }


@lru_cache(maxsize=1)
def _split_slash_spellings() -> Dict[FrozenSet[str], FrozenSet[str]]:
    parents: Dict[FrozenSet[str], Set[str]] = {}
    for parent, aliases in HISTORICAL_SPECIES_SPLITS.items():
        for alias in aliases:
            for spelling in _slash_spellings(alias):
                parents.setdefault(spelling, set()).add(parent)
    return {spelling: frozenset(codes) for spelling, codes in parents.items()}


def historical_split_slash_parents(value: str) -> Set[str]:
    """Keep documented slash candidates uncertain, independent of label order."""
    spellings = _slash_spellings(value)
    registered = _split_slash_spellings()
    whole_entry = {code for spelling in spellings for code in registered.get(spelling, ())}
    if whole_entry:
        return whole_entry

    # An unsupported composite can still contain a known split taxon. Its
    # mention is insufficient to establish a definite observation.
    mentioned = {
        historical_split_identity(term) for spelling in spellings for term in spelling
    }
    return {
        parent for parent in HISTORICAL_SPECIES_SPLITS
        if parent in mentioned or mentioned.intersection(SPLIT_DESCENDANTS.get(parent, {}))
    }


def is_unresolved_split(code: Optional[str]) -> bool:
    return code in HISTORICAL_SPECIES_SPLITS


def effective_report_as(code: str, report_as: str) -> str:
    """Apply the split's current identity even with a pre-split taxonomy."""
    split_code = historical_split_identity(code)
    if split_code:
        return split_code if code != split_code else ""
    return "" if is_unresolved_split(report_as) else report_as


@lru_cache(maxsize=1)
def _report_as_map() -> Dict[str, str]:
    raw = _load_artifact().get("report_as") or {}
    return {str(k).lower(): str(v).lower() for k, v in raw.items()}


@lru_cache(maxsize=1)
def _slash_expansion() -> Dict[str, FrozenSet[str]]:
    raw = _load_artifact().get("slash_expansion") or {}
    result: Dict[str, FrozenSet[str]] = {}
    for key, values in raw.items():
        if not isinstance(values, (list, tuple, set)):
            continue
        result[str(key).lower()] = frozenset(str(v).lower() for v in values if v)
    return result


@lru_cache(maxsize=1)
def _slash_parent_map() -> Dict[str, FrozenSet[str]]:
    result: Dict[str, Set[str]] = {}
    for parent, children in _slash_expansion().items():
        for child in children:
            if child and child != parent:
                result.setdefault(child, set()).add(parent)
    return {code: frozenset(values) for code, values in result.items()}


@lru_cache(maxsize=1)
def _english_alias_index() -> Dict[str, Dict[str, str]]:
    entries = dict(_load_artifact().get("english_aliases") or {})
    entries.update(HISTORICAL_ENGLISH_ALIASES)
    return {
        normalize_matching_token(str(alias)): dict(record)
        for alias, record in entries.items()
        if isinstance(record, dict) and normalize_matching_token(str(alias))
    }


@lru_cache(maxsize=1)
def _english_canonical_name_code_index() -> Dict[str, FrozenSet[str]]:
    """Map normalized artifact ``canonical_common_name`` -> species codes.

    Built entirely from the committed species-identity artifact, so it works
    without the live eBird taxonomy index. It lets a canonical life-list name
    seed its species code even when no alias
    keys that exact name, by reversing the alias records that already point at
    that canonical species.
    """
    index: Dict[str, Set[str]] = {}
    for record in (_load_artifact().get("english_aliases") or {}).values():
        if not isinstance(record, dict):
            continue
        code = (record.get("species_code") or "").strip().lower()
        key = normalize_matching_token(str(record.get("canonical_common_name") or ""))
        if code and key:
            index.setdefault(key, set()).add(code)
    return {name: frozenset(codes) for name, codes in index.items()}


def english_alias_codes_for_canonical_name(normalized_name: str) -> FrozenSet[str]:
    """Species codes whose artifact canonical common name matches this input.

    Taxonomy-independent: sourced only from the committed identity artifact so
    a canonical life-list name can seed its code family in the no-taxonomy
    fallback. Returns an empty set when the name is not a known canonical name.
    """
    if not normalized_name:
        return frozenset()
    return _english_canonical_name_code_index().get(normalized_name, frozenset())


@lru_cache(maxsize=1)
def _manual_equivalent_codes() -> Dict[str, FrozenSet[str]]:
    result: Dict[str, Set[str]] = {}
    for group in EQUIVALENT_CODE_GROUPS:
        normalized = {code.strip().lower() for code in group if code}
        for code in normalized:
            result.setdefault(code, set()).update(normalized - {code})
    return {code: frozenset(values) for code, values in result.items()}


def expand_species_code(code: str, *, include_slash: bool = True) -> FrozenSet[str]:
    norm = (code or "").strip().lower()
    if not norm:
        return frozenset()
    expanded: Set[str] = set()
    pending: List[str] = [norm]
    while pending:
        current = pending.pop()
        if not current or current in expanded:
            continue
        expanded.add(current)
        # Slash links are useful elsewhere, but cannot connect a documented
        # split parent to a child or let a broader slash connect two children.
        report_as = effective_report_as(current, _report_as_map().get(current, ""))
        if report_as and report_as not in expanded:
            pending.append(report_as)
        if include_slash and not historical_split_identity(current):
            for related in _slash_expansion().get(current, frozenset()) | _slash_parent_map().get(current, frozenset()):
                if related not in expanded and not historical_split_identity(related):
                    pending.append(related)
        for related in _manual_equivalent_codes().get(current, ()):
            if related not in expanded:
                pending.append(related)
    return frozenset(expanded)


def _allowed_token_codes(primary_codes: Set[str]) -> Set[str]:
    allowed: Set[str] = set()
    for code in primary_codes:
        allowed.add(code)
        allowed.update(expand_species_code(code))
    return allowed


def _english_alias_compatible_with_primary(
    alias_record: Mapping[str, Any],
    primary_code: Optional[str],
    *,
    raw: Optional[str] = None,
    canonical: Optional[Mapping[str, Any]] = None,
    taxonomy_index: Optional[TaxonomyIndex] = None,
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

    if (
        canonical
        and canonical.get("match_type") == "ambiguous"
        and taxonomy_index is not None
        and raw
    ):
        resolution = resolve_term(raw, taxonomy_index)
        matched_codes = {
            str(code).lower() for code in (resolution.get("matched_codes") or []) if code
        }
        if matched_codes:
            allowed = _allowed_token_codes(matched_codes)
            return alias_code in allowed

    return primary_code is None and (
        canonical is None or canonical.get("match_type") in {"unknown", None}
    )


def _primary_species_code_for_input(
    raw: str,
    canonical: Mapping[str, Any],
    taxonomy_index: Optional[TaxonomyIndex],
) -> Optional[str]:
    if taxonomy_index is None:
        return None
    from birdingbuddy.species_canonicalization import is_usable_canonicalization

    lookup_term = (
        canonical["canonical_common_name"]
        if is_usable_canonicalization(canonical)
        else raw
    )
    resolution = resolve_term(lookup_term, taxonomy_index)
    if resolution.get("status") == "resolved" and resolution.get("species_code"):
        return str(resolution["species_code"]).lower()
    return None


def english_alias_for_input(normalized_input: str) -> Optional[Dict[str, str]]:
    if not normalized_input:
        return None
    hit = _english_alias_index().get(normalized_input)
    if hit:
        return hit
    if "(" in normalized_input or ")" in normalized_input:
        flattened = normalize_matching_token(
            normalized_input.replace("(", " ").replace(")", " ")
        )
        if flattened and flattened != normalized_input:
            return _english_alias_index().get(flattened)
    return None


def _looks_like_species_code(token: str) -> bool:
    cleaned = (token or "").strip().lower()
    return (
        bool(cleaned)
        and " " not in cleaned
        and len(cleaned) <= 8
        and cleaned.isascii()
        and cleaned.isalnum()
    )


def _taxonomy_codes_for_term(term: str, taxonomy_index: Optional[TaxonomyIndex]) -> Set[str]:
    if taxonomy_index is None:
        return set()
    resolution = resolve_term(term, taxonomy_index)
    codes: Set[str] = set()
    if resolution.get("status") == "resolved" and resolution.get("species_code"):
        code = str(resolution["species_code"]).lower()
        codes.add(code)
        record = taxonomy_index.record(code)
        report_as = effective_report_as(code, record.get("report_as") or "")
        if report_as:
            codes.add(report_as)
    for code in resolution.get("matched_codes") or []:
        if code:
            normalized_code = str(code).lower()
            codes.add(normalized_code)
            record = taxonomy_index.record(normalized_code)
            report_as = effective_report_as(normalized_code, record.get("report_as") or "")
            if report_as:
                codes.add(report_as)
    return codes


def collect_life_list_entry_codes(
    raw: str,
    taxonomy_index: Optional[TaxonomyIndex],
    canonical: Mapping[str, Any],
) -> Set[str]:
    codes: Set[str] = set()
    normalized = normalize_matching_token(raw)
    if normalized and " " not in normalized:
        codes.add(normalized.lower())
    primary_code = _primary_species_code_for_input(raw, canonical, taxonomy_index)
    alias = english_alias_for_input(normalized) if normalized else None
    if alias and _english_alias_compatible_with_primary(
        alias,
        primary_code,
        raw=raw,
        canonical=canonical,
        taxonomy_index=taxonomy_index,
    ):
        if alias.get("species_code"):
            codes.add(str(alias["species_code"]).lower())
        canonical_name = (alias.get("canonical_common_name") or "").strip()
        if canonical_name:
            codes.update(_taxonomy_codes_for_term(canonical_name, taxonomy_index))
    codes.update(_taxonomy_codes_for_term(raw, taxonomy_index))
    canonical_name = canonical.get("canonical_common_name")
    if canonical.get("confidence") == "high" and canonical_name:
        codes.update(_taxonomy_codes_for_term(str(canonical_name), taxonomy_index))
    return codes


def expand_life_list_tokens(tokens: Set[str], entry_codes: Set[str]) -> Set[str]:
    expanded = set(tokens)
    for code in entry_codes:
        for related in expand_species_code(code, include_slash=False):
            expanded.add(related)
    return expanded


LIFE_LIST_UNCERTAIN_PREFIX = "uncertain:"
LIFE_LIST_NO_IDENTIFIED_ENTRIES = "life-list:no-identified-entries"
NON_SPECIES_LIFE_LIST_CATEGORIES = {"slash", "spuh", "hybrid", "domestic"}


def uncertain_life_list_tokens(candidates: Iterable[str]) -> Set[str]:
    return {LIFE_LIST_UNCERTAIN_PREFIX + code for code in candidates}


def life_list_composite(
    term: str, taxonomy_index: Optional[TaxonomyIndex]
) -> Optional[Tuple[str, Iterable[str]]]:
    """Find the whole reportable taxon before considering any derived names."""
    if taxonomy_index is not None:
        record = taxonomy_index.record(term.strip())
        if record and record.get("category") not in NON_SPECIES_LIFE_LIST_CATEGORIES:
            return None
        exact = resolve_exact_term(term, taxonomy_index) or {}
        code = (exact.get("slash_taxon") or exact).get("species_code")
        if code and taxonomy_index.record(code).get("category") in NON_SPECIES_LIFE_LIST_CATEGORIES:
            return code, taxonomy_index.slash_children.get(code, ())
        if exact:
            return None
    normalized = normalize_matching_token(term)
    for code, (names, children) in LIFE_LIST_COMPOSITE_FALLBACKS.items():
        if normalized == code or any(normalized == normalize_matching_token(name) for name in names):
            return code, children
    if normalized in _slash_expansion() and not _manual_equivalent_codes().get(normalized):
        children = (
            child for child in _slash_expansion()[normalized]
            if taxonomy_index is not None
            and taxonomy_index.record(child).get("category") == "species"
        )
        return normalized, children
    return None


def life_list_match(
    species_code: str,
    common_name: str,
    scientific_name: str,
    life_tokens: Set[str],
    taxonomy_index: Optional[TaxonomyIndex] = None,
) -> Optional[bool]:
    """Return Seen or New only when the supplied identity evidence supports it."""
    if not life_tokens:
        return None
    code = (species_code or "").strip().lower()
    terms = (code,) if code else (common_name, scientific_name)
    if any(life_list_composite(term, taxonomy_index) for term in terms if term):
        return None
    split_code = historical_split_identity(code)
    if not code:
        split_code = historical_split_identity(common_name) or historical_split_identity(scientific_name)
    elif not split_code:
        split_code = historical_split_identity(_report_as_map().get(code, ""))
        if is_unresolved_split(split_code):
            split_code = None
    if is_unresolved_split(split_code):
        return None
    if split_code:
        seen = (code and code in life_tokens) or split_code in life_tokens
    else:
        seen = _matches_unsplit_species(species_code, common_name, scientific_name, life_tokens)
    if seen:
        return True
    candidate = split_code or code
    if not candidate:
        from birdingbuddy.species_aliases import archived_species_codes

        if taxonomy_index is not None:
            exact = resolve_exact_term(common_name, taxonomy_index)
            if exact is None:
                exact = resolve_exact_term(scientific_name, taxonomy_index)
            candidate = (exact or {}).get("species_code") or ""
        if not candidate:
            codes = archived_species_codes(common_name) | archived_species_codes(scientific_name)
            if len(codes) != 1:
                return None
            candidate = next(iter(codes))
    if LIFE_LIST_NO_IDENTIFIED_ENTRIES in life_tokens or any(
        LIFE_LIST_UNCERTAIN_PREFIX + related in life_tokens
        for related in expand_species_code(candidate, include_slash=False)
    ):
        return None
    if any(
        parent in life_tokens and candidate in descendants
        for parents in (SPLIT_DESCENDANTS, ADDITIONAL_SPLIT_CANDIDATES)
        for parent, descendants in parents.items()
    ):
        return None
    return False


def species_matches_life_list(
    species_code: str,
    common_name: str,
    scientific_name: str,
    life_tokens: Set[str],
) -> bool:
    return life_list_match(species_code, common_name, scientific_name, life_tokens) is True


def _matches_unsplit_species(
    species_code: str, common_name: str, scientific_name: str, life_tokens: Set[str],
) -> bool:
    if not life_tokens:
        return False
    candidates = [species_code, common_name, scientific_name]
    if any(
        token in life_tokens
        for value in candidates
        if value
        for token in common_name_token_variants(value)
    ):
        return True
    code = (species_code or "").strip().lower()
    if not code:
        return False
    if code in life_tokens:
        return True
    return any(
        related in life_tokens
        for related in expand_species_code(code, include_slash=False)
    )


def audit_alias_entries(
    taxonomy_index: TaxonomyIndex,
    samples: Optional[Sequence[Tuple[str, str, str]]] = None,
) -> Dict[str, Any]:
    from birdingbuddy.species_canonicalization import build_life_list_tokens

    samples = samples or []
    issues: list = []
    seen_new_mismatches = 0
    for life_input, report_name, report_code in samples:
        tokens, _ = build_life_list_tokens([life_input], taxonomy_index)
        if species_matches_life_list(report_code, report_name, "", set(tokens)):
            continue
        seen_new_mismatches += 1
        issues.append(
            {
                "class": "seen_new_mismatch",
                "life_list_input": life_input,
                "report_common_name": report_name,
                "report_species_code": report_code,
                "life_tokens_sample": sorted(tokens)[:12],
            }
        )
    return {
        "english_alias_count": len(_english_alias_index()),
        "report_as_count": len(_report_as_map()),
        "slash_expansion_count": len(_slash_expansion()),
        "sample_count": len(samples),
        "seen_new_mismatch_count": seen_new_mismatches,
        "issues": issues,
    }


def _resolve_report_target_code(code: str) -> str:
    norm = (code or "").strip().lower()
    if not norm:
        return ""
    return effective_report_as(norm, _report_as_map().get(norm, "")) or norm


def identity_resolution_metadata(
    resolution: Mapping[str, Any],
    taxonomy_index: Optional[TaxonomyIndex],
) -> Dict[str, str]:
    """Return reportable identity metadata for a resolved taxonomy result."""
    if resolution.get("status") != "resolved":
        return {}
    code = (resolution.get("species_code") or "").strip().lower()
    if not code:
        return {}
    identity_code = _resolve_report_target_code(code)
    record = taxonomy_index.record(identity_code) if taxonomy_index is not None else {}
    if historical_split_identity(code) and not record:
        # Keep a legacy subspecies code and its names together when the
        # installed taxonomy cannot describe the current species target.
        identity_code = code
    return {
        "identity_species_code": identity_code,
        "identity_common_name": (
            record.get("common_name")
            or resolution.get("common_name")
            or identity_code
        ),
        "identity_scientific_name": (
            record.get("scientific_name")
            or resolution.get("scientific_name")
            or ""
        ),
    }


def _collect_alias_audit_cases(taxonomy_index: TaxonomyIndex) -> List[Dict[str, str]]:
    from birdingbuddy.species_aliases import SPECIES_ALIASES
    from birdingbuddy.species_canonicalization import (
        canonicalize_species_name,
        is_usable_canonicalization,
        resolve_wishlist_term_with_canonicalization,
    )

    cases: List[Dict[str, str]] = []
    seen: Set[Tuple[str, str, str]] = set()

    def _add(alias: str, report_code: str, report_name: str, source: str) -> None:
        cleaned_alias = (alias or "").strip()
        target = _resolve_report_target_code(report_code)
        if not cleaned_alias or not target:
            return
        record = taxonomy_index.record(target)
        if not record:
            return
        name = report_name or record.get("common_name") or ""
        key = (cleaned_alias, target, name)
        if key in seen:
            return
        seen.add(key)
        cases.append(
            {
                "alias": cleaned_alias,
                "report_species_code": target,
                "report_common_name": name,
                "source": source,
            }
        )

    for alias, record in _english_alias_index().items():
        if isinstance(record, dict) and record.get("species_code"):
            canonical = canonicalize_species_name(alias, taxonomy_index)
            primary_code = _primary_species_code_for_input(alias, canonical, taxonomy_index)
            artifact_code = str(record["species_code"])
            if not _english_alias_compatible_with_primary(
                record,
                primary_code,
                raw=alias,
                canonical=canonical,
                taxonomy_index=taxonomy_index,
            ):
                if canonical.get("match_type") == "ambiguous":
                    continue
                _add(
                    alias,
                    primary_code or artifact_code,
                    str(canonical.get("canonical_common_name") or record.get("canonical_common_name") or ""),
                    "english_alias:primary_resolution",
                )
            else:
                _add(
                    alias,
                    artifact_code,
                    str(record.get("canonical_common_name") or ""),
                    "english_alias:%s" % record.get("source", "expansion"),
                )

    for alias, canonical_name in SPECIES_ALIASES.items():
        canonical = canonicalize_species_name(alias, taxonomy_index)
        if not is_usable_canonicalization(canonical):
            continue
        resolution = resolve_wishlist_term_with_canonicalization(alias, taxonomy_index)
        code = resolution.get("species_code")
        if code:
            _add(alias, str(code), str(resolution.get("common_name") or canonical_name), "species_alias")

    for code, record in taxonomy_index.by_code.items():
        _add(code, code, record.get("common_name") or "", "taxonomy_code")
        _add(record.get("common_name") or "", code, record.get("common_name") or "", "taxonomy_common")
        _add(
            record.get("scientific_name") or "",
            code,
            record.get("common_name") or "",
            "taxonomy_scientific",
        )

    for life_input, report_name, report_code in PRODUCTION_REGRESSION_SAMPLES:
        _add(life_input, report_code, report_name, "production_regression")

    return cases


def _primary_resolution_codes(
    alias: str,
    taxonomy_index: TaxonomyIndex,
    canonical: Mapping[str, Any],
    wishlist: Mapping[str, Any],
) -> Set[str]:
    from birdingbuddy.species_canonicalization import is_usable_canonicalization

    codes: Set[str] = set()
    wish_code = (wishlist.get("species_code") or "").strip().lower()
    if wish_code:
        codes.add(wish_code)
    for code in wishlist.get("matched_codes") or []:
        if code:
            codes.add(str(code).lower())

    if is_usable_canonicalization(canonical):
        resolved = resolve_term(str(canonical["canonical_common_name"]), taxonomy_index)
    else:
        resolved = resolve_term(alias, taxonomy_index)
    if resolved.get("species_code"):
        codes.add(str(resolved["species_code"]).lower())
    for code in resolved.get("matched_codes") or []:
        if code:
            codes.add(str(code).lower())
    return codes


def _audit_path_consistency(
    alias: str,
    taxonomy_index: TaxonomyIndex,
) -> Optional[Dict[str, Any]]:
    from birdingbuddy.species_canonicalization import (
        build_life_list_tokens,
        canonicalize_intent_target_species,
        canonicalize_species_name,
        is_usable_canonicalization,
        resolve_wishlist_term_with_canonicalization,
    )

    canonical = canonicalize_species_name(alias, taxonomy_index)
    wishlist = resolve_wishlist_term_with_canonicalization(alias, taxonomy_index)
    intent_names, _ = canonicalize_intent_target_species([alias], taxonomy_index)
    tokens, _ = build_life_list_tokens([alias], taxonomy_index)

    primary_codes = _primary_resolution_codes(alias, taxonomy_index, canonical, wishlist)
    if not primary_codes:
        return None

    wish_code = (wishlist.get("species_code") or "").strip().lower() or None
    if is_usable_canonicalization(canonical):
        canonical_resolution = resolve_term(str(canonical["canonical_common_name"]), taxonomy_index)
    else:
        canonical_resolution = resolve_term(alias, taxonomy_index)
    canonical_code = (canonical_resolution.get("species_code") or "").strip().lower() or None
    if wish_code and canonical_code and wish_code != canonical_code:
        return {
            "class": "path_code_divergence",
            "alias": alias,
            "reason": "wishlist_vs_canonical",
            "canonical_match_type": canonical.get("match_type"),
            "wishlist_species_code": wishlist.get("species_code"),
            "canonical_species_code": canonical_resolution.get("species_code"),
            "intent_canonical_name": intent_names[0] if intent_names else None,
        }

    token_codes = {
        token.lower() for token in tokens if _looks_like_species_code(token)
    }
    known_codes = set(taxonomy_index.by_code.keys())
    stray_codes = sorted((token_codes & known_codes) - _allowed_token_codes(primary_codes))
    if not stray_codes:
        return None

    return {
        "class": "path_code_divergence",
        "alias": alias,
        "reason": "life_list_token_outside_primary_family",
        "canonical_match_type": canonical.get("match_type"),
        "wishlist_species_code": wishlist.get("species_code"),
        "intent_canonical_name": intent_names[0] if intent_names else None,
        "primary_codes": sorted(primary_codes)[:12],
        "stray_codes": stray_codes[:12],
    }


def run_full_catalog_audit(
    taxonomy_index: TaxonomyIndex,
    *,
    include_path_consistency: bool = True,
    max_issues: int = 200,
) -> Dict[str, Any]:
    from birdingbuddy.species_aliases import (
        AMBIGUOUS_CHINESE_ALIASES,
        BROAD_GROUP_ALIASES,
        SPECIES_ALIASES,
    )
    from birdingbuddy.species_canonicalization import (
        build_life_list_tokens,
        canonicalize_species_name,
    )

    cases = _collect_alias_audit_cases(taxonomy_index)
    issues: List[Dict[str, Any]] = []
    seen_new_mismatches = 0
    path_divergence_count = 0
    ambiguous_reported = 0
    unknown_reported = 0

    for case in cases:
        alias = case["alias"]
        report_code = case["report_species_code"]
        report_name = case["report_common_name"]
        tokens, metadata = build_life_list_tokens([alias], taxonomy_index)
        match = life_list_match(report_code, report_name, "", set(tokens))
        expected_uncertainty = match is None and (
            is_unresolved_split(report_code)
            or metadata.get(alias, {}).get("match_type") == "ambiguous"
        )
        if match is not True and not expected_uncertainty:
            seen_new_mismatches += 1
            if len(issues) < max_issues:
                issues.append(
                    {
                        "class": "seen_new_mismatch",
                        "alias": alias,
                        "report_species_code": report_code,
                        "report_common_name": report_name,
                        "source": case["source"],
                        "life_tokens_sample": sorted(tokens)[:12],
                    }
                )

        if include_path_consistency and len(issues) < max_issues:
            path_issue = _audit_path_consistency(alias, taxonomy_index)
            if path_issue:
                path_divergence_count += 1
                issues.append(path_issue)

    for alias in sorted(AMBIGUOUS_CHINESE_ALIASES | BROAD_GROUP_ALIASES):
        canonical = canonicalize_species_name(alias, taxonomy_index)
        if canonical.get("match_type") != "ambiguous":
            ambiguous_reported += 1
            if len(issues) < max_issues:
                issues.append(
                    {
                        "class": "ambiguous_not_explicit",
                        "alias": alias,
                        "match_type": canonical.get("match_type"),
                    }
                )

    # Report unresolved high-value manual aliases (latin only) that stay unknown.
    for alias in sorted(SPECIES_ALIASES):
        if any("\u4e00" <= char <= "\u9fff" for char in alias):
            continue
        canonical = canonicalize_species_name(alias, taxonomy_index)
        if canonical.get("match_type") == "unknown":
            unknown_reported += 1

    issue_counts: Dict[str, int] = {}
    for issue in issues:
        issue_class = str(issue.get("class") or "unknown")
        issue_counts[issue_class] = issue_counts.get(issue_class, 0) + 1

    return {
        "denominator": {
            "alias_audit_cases": len(cases),
            "species_alias_count": len(SPECIES_ALIASES),
            "english_alias_count": len(_english_alias_index()),
            "taxonomy_species_count": len(taxonomy_index.by_code),
            "production_regression_samples": len(PRODUCTION_REGRESSION_SAMPLES),
        },
        "issue_counts": issue_counts,
        "seen_new_mismatch_count": seen_new_mismatches,
        "path_divergence_count": path_divergence_count,
        "ambiguous_not_explicit_count": ambiguous_reported,
        "unknown_latin_alias_count": unknown_reported,
        "issues": issues,
        "merge_gate": {
            "seen_new_mismatch_count": seen_new_mismatches,
            "path_divergence_count": path_divergence_count,
            "path_consistency_included": include_path_consistency,
            "passes": seen_new_mismatches == 0
            and (not include_path_consistency or path_divergence_count == 0),
        },
    }


def render_audit_summary(report: Mapping[str, Any]) -> str:
    denom = report.get("denominator") or {}
    merge_gate = report.get("merge_gate") or {}
    lines = [
        "Species identity full-catalog audit",
        "alias_audit_cases=%s seen_new_mismatch_count=%s path_divergence_count=%s passes=%s"
        % (
            denom.get("alias_audit_cases"),
            merge_gate.get("seen_new_mismatch_count", report.get("seen_new_mismatch_count")),
            report.get("path_divergence_count"),
            merge_gate.get("passes"),
        ),
    ]
    issue_counts = report.get("issue_counts") or {}
    if issue_counts:
        lines.append(
            "issue_classes: %s"
            % ", ".join("%s=%s" % item for item in sorted(issue_counts.items()))
        )
    affected = report.get("issues") or []
    if affected:
        lines.append("affected_examples:")
        for issue in affected[:20]:
            lines.append(
                "  - %s: %s"
                % (issue.get("class"), issue.get("alias") or issue.get("life_list_input"))
            )
    return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class SpeciesIdentityAuditSummary:
    english_alias_count: int
    report_as_count: int
    slash_expansion_count: int
    sample_count: int
    seen_new_mismatch_count: int
    issues: Tuple[Dict[str, Any], ...]


def summarize_audit(payload: Mapping[str, Any]) -> SpeciesIdentityAuditSummary:
    return SpeciesIdentityAuditSummary(
        english_alias_count=int(payload.get("english_alias_count") or 0),
        report_as_count=int(payload.get("report_as_count") or 0),
        slash_expansion_count=int(payload.get("slash_expansion_count") or 0),
        sample_count=int(payload.get("sample_count") or 0),
        seen_new_mismatch_count=int(payload.get("seen_new_mismatch_count") or 0),
        issues=tuple(payload.get("issues") or []),
    )
