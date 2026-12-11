"""Provider-free bird-group resolution over taxonomy and existing name aliases.

Taxonomic membership and name matching are separate query meanings. Groups
produce candidate codes, never an individual bird or a life-list identity.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Optional

from .common_name_normalization import normalize_common_name_token
from .species_aliases import (
    AMBIGUOUS_CHINESE_ALIASES, AUDITED_CHINESE_ALIASES, BROAD_GROUP_ALIASES, SPECIES_ALIASES,
    audited_chinese_alias_code, normalize_alias_key,
)
from .taxonomy import AMBIGUOUS, TaxonomyIndex, resolve_localized_term

# eBird familySciName is the authoritative membership field. Owls span both
# Strigidae and Tytonidae; a single English-name substring cannot model that.
_TAXONOMIC_GROUPS = (
    ("nightjars", "Nightjars", ("Caprimulgidae",),
     ("夜鹰", "夜鷹", "nightjar", "nightjars")),
    ("owls", "Owls", ("Strigidae", "Tytonidae"),
     ("猫头鹰", "貓頭鷹", "owl", "owls")),
    ("woodpeckers", "Woodpeckers", ("Picidae",),
     ("啄木鸟", "啄木鳥", "woodpecker", "woodpeckers")),
    ("herons", "Herons and allies", ("Ardeidae",),
     ("鹭科", "鷺科", "herons", "ardeidae")),
)
_GROUP_BY_ALIAS = {
    normalize_alias_key(alias): (group_id, label, families)
    for group_id, label, families, aliases in _TAXONOMIC_GROUPS
    for alias in (*aliases, *families)
}
_NAME_QUERY = re.compile(
    r"^(?:name\s+contains\s*:?\s*|名字(?:里有|裡有|包含|含有)\s*[:：]?\s*|"
    r"名称包含\s*[:：]?\s*|名稱包含\s*[:：]?\s*)(.+)$",
    re.IGNORECASE,
)


def is_group_query(term: str) -> bool:
    """Recognize explicit groups without loading taxonomy or alias artifacts."""
    return bool(
        normalize_alias_key(term) in _GROUP_BY_ALIAS
        or _NAME_QUERY.match((term or "").strip())
    )


def _species_records(index: Optional[TaxonomyIndex]) -> list[dict]:
    if index is None:
        return []
    return [
        record for record in index.by_code.values()
        if record.get("category") == "species"
    ]


def _exact_species(term: str, index: Optional[TaxonomyIndex]) -> bool:
    if index is None:
        return False
    normalized = normalize_common_name_token(term)
    alias_key = normalize_alias_key(term)
    if resolve_localized_term(term, index) is not None:
        return alias_key not in BROAD_GROUP_ALIASES
    alias = SPECIES_ALIASES.get(alias_key)
    alias_code = (
        audited_chinese_alias_code(term, index)
        if alias_key in AUDITED_CHINESE_ALIASES
        else index.by_common.get(normalize_common_name_token(alias or ""))
    )
    codes = (
        term,
        index.by_common.get(normalized, ""),
        index.by_scientific.get(normalized, ""),
        alias_code,
    )
    return any(
        index.record(code).get("category") in {"", "species"}
        and bool(index.record(code))
        for code in codes if code
    )


def _name_matches(needle: str, name: str) -> bool:
    needle = normalize_common_name_token(needle)
    name = normalize_common_name_token(name)
    if not needle:
        return False
    if any("\u4e00" <= char <= "\u9fff" for char in needle):
        return needle in name
    # English names match complete words/phrases, never owl inside yellowlegs.
    return " %s " % needle in " %s " % name


class _GroupNameSearch:
    """Index public taxonomy/alias names once; never retain user queries."""

    def __init__(self, index: TaxonomyIndex):
        self.records = _species_records(index)
        self.position_by_code = {
            record["species_code"]: pos for pos, record in enumerate(self.records)
        }
        self.names = [
            (normalize_common_name_token(record["common_name"]), record["species_code"])
            for record in self.records
        ]
        for alias, canonical_name in SPECIES_ALIASES.items():
            if resolve_localized_term(alias, index) is not None:
                continue
            code = (audited_chinese_alias_code(alias, index) if alias in AUDITED_CHINESE_ALIASES
                    else index.by_common.get(normalize_common_name_token(canonical_name)))
            if code and index.record(code).get("category") == "species":
                self.names.append((normalize_common_name_token(alias), code))
        for code in self.position_by_code:
            for label in index.localized_names(code):
                self.names.append((normalize_common_name_token(label["name"]), code))
        self.by_word = defaultdict(list)
        for name, code in self.names:
            for word in set(name.split()):
                self.by_word[word].append((name, code))

    def members(self, needle: str) -> list[dict]:
        normalized = normalize_common_name_token(needle)
        if not normalized:
            return []
        if any("\u4e00" <= char <= "\u9fff" for char in normalized):
            codes = {code for name, code in self.names if normalized in name}
        else:
            words = normalized.split()
            candidates = min(
                (self.by_word.get(word, ()) for word in words), key=len
            )
            padded = " %s " % normalized
            codes = {
                code for name, code in candidates if padded in " %s " % name
            }
        positions = sorted(
            self.position_by_code[code] for code in codes if code in self.position_by_code
        )
        return [self.records[pos] for pos in positions]


def _name_members(needle: str, index: TaxonomyIndex) -> list[dict]:
    search = index._group_name_search
    if search is None:
        search = _GroupNameSearch(index)
        index._group_name_search = search
    return search.members(needle)


def resolve_group(
    term: str, index: Optional[TaxonomyIndex]
) -> Optional[dict[str, Any]]:
    """Resolve a registered taxon or explicit name query; exact birds win.

    None means this is not a group query. Empty membership is distinct from
    missing taxonomy metadata and from absence of recent observations.
    """
    cleaned = (term or "").strip()
    query = _NAME_QUERY.match(cleaned)
    if query is None and _exact_species(cleaned, index):
        return None
    definition = _GROUP_BY_ALIAS.get(normalize_alias_key(cleaned))
    inferred_members = None
    if definition is None and query is None:
        if index is None or normalize_alias_key(cleaned) in AMBIGUOUS_CHINESE_ALIASES:
            return None
        inferred_members = _name_members(cleaned, index)
        if len(inferred_members) < 2:
            return None

    records = _species_records(index)
    if definition is not None and query is None:
        group_id, label, families = definition
        available = bool(records) and any(
            record.get("family_sci_name") for record in records
        )
        members = [
            record for record in records
            if record.get("family_sci_name") in families
        ]
        group = {
            "id": group_id, "label": label, "kind": "taxonomic",
            "membership_basis": "ebird_family", "families": list(families),
        }
    else:
        needle = query.group(1).strip() if query else cleaned
        if query and not cleaned.lower().startswith("name"):
            needle = re.sub(r"的[鸟鳥]$", "", needle).strip()
        needle = needle.strip("\"'“”‘’")
        available = index is not None and bool(records)
        members = (
            inferred_members if inferred_members is not None else
            _name_members(needle, index) if available else []
        )
        group = {
            "id": "name_contains", "label": needle, "kind": "name",
            "membership_basis": "common_names_and_existing_aliases",
        }
    members.sort(key=lambda record: record["species_code"])
    group["membership_state"] = "available" if available else "unavailable"
    group["candidate_count"] = len(members)
    return {
        # Preserve the existing candidate-set matching contract internally.
        "status": AMBIGUOUS, "species_code": None, "common_name": None,
        "scientific_name": None, "note": None, "target_kind": "group",
        "group": group,
        "matched_codes": [record["species_code"] for record in members],
        "matched_names": [record["common_name"] for record in members],
    }
