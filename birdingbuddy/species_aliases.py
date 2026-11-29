"""Curated and generated species alias dictionaries for canonicalization.

Maps Chinese common names, English aliases, and other supported labels to
canonical English common names. Chinese aliases are generated from eBird
taxonomy locales (``zh_SIM`` + ``zh``) via ``scripts/generate_chinese_taxonomy.py``.
Supplemental Wikidata zh-hans/zh-hant aliases for eBird-unmapped species are
loaded from ``scripts/enrich_chinese_taxonomy_wikidata.py`` output and never
override eBird aliases.
"""

import json
from pathlib import Path
from typing import Dict, Mapping, Optional, Set

from ._species_compatibility import LIFE_LIST_ALIASES
from .species_identity import taxonomy_data_path

# Hand-maintained Latin-script aliases not covered by taxonomy normalization alone.
_MANUAL_ALIAS_ENTRIES = {
    # Spelling / punctuation alias.
    "long tailed jaeger": "Long-tailed Jaeger",
    **LIFE_LIST_ALIASES,
}

# Broad group aliases that must never resolve to a single species.
_MANUAL_BROAD_GROUP_ALIASES = (
    "puffin",
    "owl",
    "gull",
    "hawk",
    # Chinese broad groups (task regression examples)
    "鸥",
    "猫头鹰",
    "海雀",
)


def _normalize_latin_alias(value: str) -> str:
    return " ".join((value or "").lower().replace("-", " ").split())


def _normalize_cjk_alias(value: str) -> str:
    return " ".join((value or "").strip().split())


def _is_cjk(text: str) -> bool:
    for char in text:
        if "\u4e00" <= char <= "\u9fff":
            return True
    return False


def normalize_alias_key(raw: str) -> str:
    """Normalize a user or dictionary alias key for lookup."""
    cleaned = (raw or "").strip()
    if not cleaned:
        return ""
    if _is_cjk(cleaned):
        return _normalize_cjk_alias(cleaned)
    return _normalize_latin_alias(cleaned)


def chinese_taxonomy_mapping_path() -> Path:
    """Return the configured generated Chinese taxonomy mapping path."""
    return taxonomy_data_path("chinese_species_mapping.json")


def chinese_wikidata_supplement_path() -> Path:
    """Return the configured Wikidata Chinese supplement mapping path."""
    return taxonomy_data_path("chinese_wikidata_supplement.json")

def _load_generated_chinese_aliases(path: Optional[Path] = None) -> Dict[str, str]:
    if path is None:
        path = chinese_taxonomy_mapping_path()
    if not path.exists():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    alias_entries = payload.get("alias_entries") or {}
    aliases: Dict[str, str] = {}
    for normalized_alias, record in alias_entries.items():
        if not isinstance(record, dict):
            continue
        if not _is_cjk(normalized_alias):
            continue
        canonical = (record.get("canonical_common_name") or "").strip()
        if canonical:
            aliases[normalize_alias_key(normalized_alias)] = canonical
    return aliases


def _load_generated_ambiguous_aliases(path: Optional[Path] = None) -> Set[str]:
    if path is None:
        path = chinese_taxonomy_mapping_path()
    coverage_path = path.parent / "chinese_taxonomy_coverage.json"
    if not coverage_path.exists():
        return set()
    payload = json.loads(coverage_path.read_text(encoding="utf-8"))
    ambiguous = payload.get("ambiguous_aliases") or []
    keys = {
        normalize_alias_key(entry.get("alias") or "")
        for entry in ambiguous
        if isinstance(entry, dict)
    }
    return {key for key in keys if key}


def _load_wikidata_supplement_aliases(
    path: Optional[Path] = None,
    *,
    reserved_aliases: Optional[Mapping[str, str]] = None,
) -> Dict[str, str]:
    if path is None:
        path = chinese_wikidata_supplement_path()
    if not path.exists():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    alias_entries = payload.get("alias_entries") or {}
    reserved = reserved_aliases or {}
    aliases: Dict[str, str] = {}
    for normalized_alias, record in alias_entries.items():
        if not isinstance(record, dict):
            continue
        if (record.get("source") or "").strip() != "wikidata":
            continue
        if not _is_cjk(normalized_alias):
            continue
        key = normalize_alias_key(normalized_alias)
        if not key or key in reserved:
            continue
        canonical = (record.get("canonical_common_name") or "").strip()
        if canonical:
            aliases[key] = canonical
    return aliases


def _load_wikidata_ambiguous_aliases(path: Optional[Path] = None) -> Set[str]:
    if path is None:
        path = taxonomy_data_path("chinese_wikidata_coverage_delta.json")
    if not path.exists():
        return set()
    payload = json.loads(path.read_text(encoding="utf-8"))
    ambiguous = payload.get("ambiguous_aliases") or []
    keys = {
        normalize_alias_key(entry.get("alias") or "")
        for entry in ambiguous
        if isinstance(entry, dict)
    }
    return {key for key in keys if key}


def build_species_alias_index(
    manual_entries: Optional[Mapping[str, str]] = None,
    generated_aliases: Optional[Mapping[str, str]] = None,
    wikidata_aliases: Optional[Mapping[str, str]] = None,
) -> Dict[str, str]:
    """Build a normalized alias lookup table from manual and generated entries."""
    source = _MANUAL_ALIAS_ENTRIES if manual_entries is None else manual_entries
    generated = (
        _load_generated_chinese_aliases()
        if generated_aliases is None
        else generated_aliases
    )
    supplemental = (
        _load_wikidata_supplement_aliases(reserved_aliases=generated)
        if wikidata_aliases is None
        else wikidata_aliases
    )
    index: Dict[str, str] = {}
    for alias, canonical in generated.items():
        if canonical:
            index[normalize_alias_key(alias)] = canonical
    for alias, canonical in supplemental.items():
        key = normalize_alias_key(alias)
        if key and key not in index and canonical:
            index[key] = canonical
    for alias, canonical in source.items():
        if canonical is None:
            continue
        key = normalize_alias_key(alias)
        if key:
            index[key] = canonical
    return index


def build_ambiguous_chinese_aliases() -> frozenset:
    """Union eBird- and Wikidata-documented ambiguous Chinese aliases."""
    keys = set()
    keys.update(_load_generated_ambiguous_aliases())
    keys.update(_load_wikidata_ambiguous_aliases())
    return frozenset(keys)


SPECIES_ALIASES = build_species_alias_index()

AMBIGUOUS_CHINESE_ALIASES = build_ambiguous_chinese_aliases()

BROAD_GROUP_ALIASES = frozenset(
    normalize_alias_key(alias) for alias in _MANUAL_BROAD_GROUP_ALIASES
)


def build_species_code_common_names(
    path: Optional[Path] = None,
) -> Dict[str, str]:
    """Map eBird species_code -> canonical English common name.

    Reads the ``species_index`` already shipped in the taxonomy mapping, so
    display names resolve locally with no network call. Non-species eBird taxa
    missing from that species-only index fall back to the generated species
    identity artifact.
    """
    if path is None:
        path = chinese_taxonomy_mapping_path()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        payload = {}
    index: Dict[str, str] = {}
    for entry in payload.get("species_index") or ():
        if not isinstance(entry, dict):
            continue
        code = str(entry.get("species_code") or "").strip().lower()
        name = str(entry.get("canonical_common_name") or "").strip()
        if code and name:
            index.setdefault(code, name)
    try:
        identity_payload = json.loads(
            taxonomy_data_path("species_identity_expansion.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        identity_payload = {}
    for entry in (identity_payload.get("english_aliases") or {}).values():
        if not isinstance(entry, dict):
            continue
        code = str(entry.get("species_code") or "").strip().lower()
        name = str(entry.get("canonical_common_name") or "").strip()
        if code and name:
            index.setdefault(code, name)
    return index


_SPECIES_CODE_COMMON_NAMES: Optional[Dict[str, str]] = None


def common_name_for_species_code(species_code: str) -> Optional[str]:
    """Local display name for a species code, or None when unmapped."""
    global _SPECIES_CODE_COMMON_NAMES
    if _SPECIES_CODE_COMMON_NAMES is None:
        _SPECIES_CODE_COMMON_NAMES = build_species_code_common_names()
    code = str(species_code or "").strip().lower()
    return _SPECIES_CODE_COMMON_NAMES.get(code) if code else None
