"""Curated and generated species alias dictionaries for canonicalization.

Maps Chinese common names, English aliases, and other supported labels to
canonical English common names. Chinese aliases are generated from eBird
taxonomy locales (``zh_SIM`` + ``zh``) via ``scripts/generate_chinese_taxonomy.py``.
Supplemental Wikidata zh-hans/zh-hant aliases for eBird-unmapped species are
loaded from ``scripts/enrich_chinese_taxonomy_wikidata.py`` output and never
override eBird aliases.
"""

import json
import os
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from typing import Dict, Mapping, Optional, Set, Tuple

from ._species_compatibility import LIFE_LIST_ALIASES
from .common_name_normalization import normalize_common_name_token
from .species_identity import taxonomy_data_path

_CHINESE_ALIAS_AUDIT_ENV = "BIRDINGBUDDY_CHINESE_ALIAS_AUDIT_FILE"
# This legacy API label pointed at Jungle Nightjar. Indian Nightjar is a
# different species. A verified active-snapshot label can still resolve it.
_WITHDRAWN_EBIRD_ALIASES = {"印度夜鹰"}
# Existing public names for the nightjar regression contract. The official
# eBird names and the IVPP species list corroborate the first two. Wikimedia
# records the established alternate Common Nighthawk label under Chordeiles minor.
# https://ivpp.cas.cn/sourcedb/zw/rck/yszj/200908/P020130115432722823136.pdf#page=14
# https://commons.wikimedia.org/wiki/Category:Chordeiles_minor
_VERIFIED_NIGHTJAR_ALIASES = {
    "北美小夜鹰": ("compoo", "Phalaenoptilus nuttallii"),
    "小灰眉夜鹰": ("lesnig", "Chordeiles acutipennis"),
    "普通美洲夜鹰": ("comnig", "Chordeiles minor"),
}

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

@lru_cache(maxsize=4)
def _wikidata_coverage(path: Path) -> dict:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _audited_chinese_aliases(path: Path) -> Tuple[Dict[str, dict], Set[str]]:
    if not path.exists():
        return {}, set()
    raw = path.read_bytes()
    payload = json.loads(raw)
    entries = payload.get("alias_entries") or {}
    names = sorted(entries)
    external = os.environ.get(_CHINESE_ALIAS_AUDIT_ENV)
    if external:
        try:
            metadata = _wikidata_coverage(Path(external))
        except (OSError, ValueError):
            return {}, set()
    else:
        coverage = _wikidata_coverage(path.parent / "chinese_wikidata_coverage_delta.json")
        metadata = coverage.get("identity_audit") or {}
    if isinstance(metadata, dict) and metadata.get("schema_version") == 1:
        if external and metadata.get("taxonomy_release") != "eBird v2026":
            return {}, set()
        sources = metadata.get("sources")
        audit = sources.get(path.name) if isinstance(sources, dict) else None
        if not isinstance(audit, dict):
            return {}, set()
        if sha256(raw).hexdigest() != audit.get("sha256"):
            return {}, set()
        accepted = audit.get("accepted_sorted_positions") or []
        uncertain = audit.get("ambiguous_sorted_positions") or []
        documented_renames = audit.get("documented_renames") or {}
    elif (
        not external
        and path.name == "chinese_species_mapping.json"
        and payload.get("provenance", {}).get("source") == "eBird API v2 ref/taxonomy/ebird"
    ):
        # The existing direct eBird API labels remain usable only when the
        # active identity agrees. Uncorroborated Wikidata labels stay unknown.
        accepted = [offset for offset, name in enumerate(names) if name not in _WITHDRAWN_EBIRD_ALIASES]
        uncertain = []
        documented_renames = {}
    elif not external and path.name == "chinese_wikidata_supplement.json":
        accepted, uncertain, documented_renames = [], [], {}
    else:
        return {}, set()
    if not isinstance(accepted, list) or not isinstance(uncertain, list) or not isinstance(documented_renames, dict):
        return {}, set()
    if any(type(position) is not int or not 0 <= position < len(names)
           for position in (*accepted, *uncertain)):
        return {}, set()
    archived_scientific = {
        row["species_code"]: row["scientific_name"]
        for row in payload.get("species_index") or []
    }
    if path.name == "chinese_wikidata_supplement.json":
        accepted = sorted(set(accepted) | {
            offset for offset, name in enumerate(names)
            if (code := entries[name].get("species_code"))
            and _VERIFIED_NIGHTJAR_ALIASES.get(name) == (code, archived_scientific.get(code))
        })
    candidates = {}
    for position in accepted:
        name = names[position]
        entry = entries[name]
        code = entry.get("species_code")
        if _is_cjk(name) and code in archived_scientific:
            candidates[normalize_alias_key(name)] = {
                **entry,
                "scientific_names": {archived_scientific[code], documented_renames.get(code)} - {None},
            }
    ambiguous = {
        normalize_alias_key(names[position])
        for position in uncertain
    }
    return candidates, ambiguous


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


def _load_wikidata_ambiguous_aliases(path: Optional[Path] = None) -> Set[str]:
    if path is None:
        path = taxonomy_data_path("chinese_wikidata_coverage_delta.json")
    payload = _wikidata_coverage(path)
    ambiguous = payload.get("ambiguous_aliases") or []
    keys = {
        normalize_alias_key(entry.get("alias") or "")
        for entry in ambiguous
        if isinstance(entry, dict)
    }
    return {key for key in keys if key}


_AUDITED_EBIRD, _AUDITED_EBIRD_AMBIGUOUS = _audited_chinese_aliases(chinese_taxonomy_mapping_path())
_AUDITED_WIKIDATA, _AUDITED_WIKIDATA_AMBIGUOUS = _audited_chinese_aliases(chinese_wikidata_supplement_path())
AUDITED_CHINESE_ALIASES = {**_AUDITED_WIKIDATA, **_AUDITED_EBIRD}


def audited_chinese_alias_code(term: str, index) -> Optional[str]:
    """Require the active record to agree with the corroborated archive row."""
    alias = AUDITED_CHINESE_ALIASES.get(normalize_alias_key(term))
    if alias is None or index is None:
        return None
    code = alias["species_code"]
    active = index.record(code)
    if (
        active.get("category") in {"", "species"}
        and active.get("scientific_name") in alias["scientific_names"]
    ):
        return code
    return None


def build_species_alias_index(
    manual_entries: Optional[Mapping[str, str]] = None,
    generated_aliases: Optional[Mapping[str, str]] = None,
    wikidata_aliases: Optional[Mapping[str, str]] = None,
) -> Dict[str, str]:
    """Build a normalized alias lookup table from manual and generated entries."""
    source = _MANUAL_ALIAS_ENTRIES if manual_entries is None else manual_entries
    generated = (
        {name: row["canonical_common_name"] for name, row in _AUDITED_EBIRD.items()}
        if generated_aliases is None
        else generated_aliases
    )
    supplemental = (
        {name: row["canonical_common_name"] for name, row in _AUDITED_WIKIDATA.items()}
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
    keys.update(_AUDITED_EBIRD_AMBIGUOUS)
    keys.update(_AUDITED_WIKIDATA_AMBIGUOUS)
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


@lru_cache(maxsize=1)
def _archived_species_codes() -> Dict[str, Set[str]]:
    """Known species names for explicitly pasted lists without a live index."""
    path = chinese_taxonomy_mapping_path()
    if not path.exists():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    names: Dict[str, Set[str]] = {}
    for row in payload.get("species_index") or []:
        for name in (row["canonical_common_name"], row.get("scientific_name")):
            if name:
                key = normalize_common_name_token(name)
                names.setdefault(key, set()).add(row["species_code"])
    return names


def archived_species_codes(name: str) -> Set[str]:
    return _archived_species_codes().get(normalize_common_name_token(name), set())
