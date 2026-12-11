"""eBird taxonomy-based species code resolution for wishlist terms.

The general recent endpoint is deduped to ~one record per species, so a valid
target bird may simply be absent from it. To still attempt species-specific
enrichment, we resolve a wishlist term to an eBird species code independently
via /ref/taxonomy/ebird. Matching stays conservative: exact first, an
unambiguous whole-word contains match second, and otherwise an explicit
ambiguous / unresolved status. Broad single-token group terms ("owl", "hawk")
match many species and resolve to ambiguous. We never guess between species.
"""

from collections import defaultdict
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set

from .common_name_normalization import normalize_common_name_token

RESOLVED = "resolved"
AMBIGUOUS = "ambiguous"
UNRESOLVED = "unresolved"
LOCALIZED_TAXONOMY_FILE_ENV = "BIRDINGBUDDY_LOCALIZED_TAXONOMY_FILE"
LOCALIZED_TAXONOMY_SOURCE = "versioned-localized-artifact"
LOCALIZED_TAXONOMY_RELEASE = "eBird v2026"

AMBIGUOUS_MESSAGE = (
    "Wishlist term is ambiguous; please use a more specific species name."
)
UNRESOLVED_MESSAGE = "Could not resolve this wishlist term to an eBird species."


def _normalize(value: str) -> str:
    return normalize_common_name_token(value)


class TaxonomyIndex:
    """Lookup structures built once from the raw taxonomy payload."""

    def __init__(self) -> None:
        self.by_code: Dict[str, Dict[str, str]] = {}
        self.by_common: Dict[str, str] = {}
        self.by_scientific: Dict[str, str] = {}
        self._exact_codes: Dict[str, Set[str]] = defaultdict(set)
        self.taxonomy_release: Optional[str] = None
        self._duplicate_code = False
        self._localized_by_code: Dict[str, List[Dict[str, str]]] = {}
        self._localized_codes: Dict[str, Set[str]] = defaultdict(set)
        self.report_as: Dict[str, str] = {}
        self._explicit_slash_codes: Dict[str, List[str]] = {}
        self._verified_slash_children: Optional[Dict[str, List[str]]] = None
        self._common_entries: List[tuple] = []  # (normalized_common, code)
        self._by_word: Optional[Dict[str, List[tuple]]] = None
        self._contains_cache: Dict[str, Set[str]] = {}
        self._group_name_search = None

    def add(
        self,
        species_code: str,
        common_name: str,
        scientific_name: str,
        report_as: str = "",
        category: str = "",
        com_name_codes: Optional[Sequence[str]] = None,
        family_sci_name: str = "",
        concept_id: str = "",
    ) -> None:
        if not species_code:
            return
        self._group_name_search = None
        self._verified_slash_children = None
        self.taxonomy_release = None
        self._localized_by_code.clear()
        self._localized_codes.clear()
        normalized_code = species_code.lower()
        if normalized_code in self.by_code:
            self._duplicate_code = True
        normalized_report_as = (report_as or "").strip().lower()
        self.by_code[normalized_code] = {
            "species_code": species_code,
            "common_name": common_name,
            "scientific_name": scientific_name,
            "report_as": normalized_report_as,
            "concept_id": concept_id,
            "category": (category or "").strip().lower(),
            "family_sci_name": (family_sci_name or "").strip(),
            "com_name_codes": [
                str(code).strip().lower()
                for code in (com_name_codes or [])
                if str(code).strip()
            ],
        }
        if normalized_report_as:
            self.report_as[normalized_code] = normalized_report_as
        self._explicit_slash_codes.pop(normalized_code, None)
        if self.by_code[normalized_code]["category"] == "slash":
            # Some legacy sources supply actual species identifiers here.
            # Uppercase common-name mnemonics are not identifiers.
            self._explicit_slash_codes[normalized_code] = [
                value for raw_code in com_name_codes or []
                if (value := str(raw_code).strip()) and value == value.lower()
            ]
        norm_common = _normalize(common_name)
        norm_sci = _normalize(scientific_name)
        if norm_common:
            self.by_common.setdefault(norm_common, species_code)
            self._exact_codes[norm_common].add(normalized_code)
            self._common_entries.append((norm_common, species_code))
        if norm_sci:
            self.by_scientific.setdefault(norm_sci, species_code)
            self._exact_codes[norm_sci].add(normalized_code)

    def record(self, species_code: str) -> Dict[str, str]:
        return self.by_code.get(species_code.lower(), {})

    @property
    def slash_children(self) -> Dict[str, List[str]]:
        if self._verified_slash_children is None:
            species_by_name = defaultdict(set)
            for code, row in self.by_code.items():
                if _is_named_species(row):
                    species_by_name[tuple(row["scientific_name"].casefold().split())].add(code)
            verified = {}
            for parent, explicit_codes in self._explicit_slash_codes.items():
                scientific_name = self.by_code[parent]["scientific_name"]
                names = _slash_binomials(scientific_name)
                if names:
                    children = {
                        next(iter(matches)) for name in names
                        if len(matches := species_by_name.get(name, ())) == 1
                    }
                elif "/" not in scientific_name:
                    children = {
                        code for code in explicit_codes if _is_named_species(self.record(code))
                    }
                else:
                    children = set()
                if children:
                    verified[parent] = sorted(children)
            self._verified_slash_children = verified
        return self._verified_slash_children

    def identity_snapshot_sha256(self) -> str:
        """Digest the actual loaded identity rows in a stable order."""
        rows = [self.by_code[code] for code in sorted(self.by_code)]
        return sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def _load_localized_names(self, artifact: Mapping[str, Any]) -> None:
        if (
            self._duplicate_code
            or not self.taxonomy_release
            or artifact.get("taxonomy_release") != self.taxonomy_release
            or artifact.get("snapshot_sha256") != self.identity_snapshot_sha256()
        ):
            return
        labels = artifact.get("labels")
        if not isinstance(labels, list):
            return
        verified = set()
        for row in labels:
            if not isinstance(row, dict):
                continue
            keys = ("species_code", "concept_id", "locale", "name", "source")
            values = tuple(row.get(key) for key in keys)
            if not all(isinstance(value, str) and value.strip() for value in values):
                continue
            code, concept, locale, name, source = (value.strip() for value in values)
            code = code.lower()
            if self.record(code).get("concept_id") == concept and _normalize(name):
                verified.add((code, locale, name, source))
        for code, locale, name, source in sorted(verified):
            self._localized_by_code.setdefault(code, []).append(
                {"name": name, "locale": locale, "source": source}
            )
            self._localized_codes[_normalize(name)].add(code)

    def localized_names(self, species_code: str) -> List[Dict[str, str]]:
        return [dict(label) for label in self._localized_by_code.get(species_code, ())]


def _is_named_species(row: Mapping[str, Any]) -> bool:
    return row.get("category") == "species" and bool(row.get("common_name"))


def _slash_binomials(scientific_name: str) -> List[tuple]:
    """Expand full or genus-elided binomials, without guessing at informal taxa."""
    parts = [part.casefold().split() for part in scientific_name.split("/")]
    if len(parts) < 2 or len(parts[0]) != 2:
        return []
    genus = parts[0][0]
    names = []
    for part in parts:
        if len(part) == 2:
            genus = part[0]
        elif len(part) == 1:
            part = [genus, part[0]]
        else:
            return []
        if any(not word.isalpha() for word in part):
            return []
        names.append(tuple(part))
    return names


def build_taxonomy_index(
    raw_taxonomy: Iterable[dict],
    *,
    taxonomy_release: Optional[str] = None,
    localized_artifact: Optional[Mapping[str, Any]] = None,
) -> TaxonomyIndex:
    """Build one lookup snapshot; supply a release only for verified inputs."""
    index = TaxonomyIndex()
    for item in raw_taxonomy:
        if not isinstance(item, dict):
            continue
        index.add(
            item.get("speciesCode") or "",
            item.get("comName") or "",
            item.get("sciName") or "",
            item.get("reportAs") or "",
            item.get("category") or "",
            item.get("comNameCodes") or [],
            item.get("familySciName") or "",
            item.get("concept_id") or "",
        )
    index.taxonomy_release = taxonomy_release
    if localized_artifact:
        index._load_localized_names(localized_artifact)
    return index


class LocalizedTaxonomyUnavailable(ValueError):
    """The configured taxonomy could not be loaded with its versioned labels."""


def configured_taxonomy_index() -> Optional[TaxonomyIndex]:
    """Use the same opt-in snapshot for every consumer in this process."""
    artifact_path = os.environ.get(LOCALIZED_TAXONOMY_FILE_ENV)
    if not artifact_path:
        return None
    try:
        return _load_localized_taxonomy(Path(artifact_path))
    except (OSError, ValueError, TypeError, AttributeError, RecursionError) as exc:
        raise LocalizedTaxonomyUnavailable(
            "The configured taxonomy artifact could not be loaded."
        ) from exc


@lru_cache(maxsize=1)
def _load_localized_taxonomy(path: Path) -> TaxonomyIndex:
    with path.open(encoding="utf-8") as artifact_file:
        artifact = json.load(artifact_file)
    if not isinstance(artifact, dict) or artifact.get("schema_version") != 1:
        raise ValueError("Unsupported localized taxonomy artifact.")
    release = artifact.get("taxonomy_release")
    taxonomy = artifact.get("taxonomy")
    if release != LOCALIZED_TAXONOMY_RELEASE or not isinstance(taxonomy, list):
        raise ValueError("The localized taxonomy artifact lacks a versioned snapshot.")
    index = build_taxonomy_index(taxonomy, taxonomy_release=release, localized_artifact=artifact)
    if not index._localized_by_code:
        raise ValueError("The localized taxonomy artifact has no labels bound to its snapshot.")
    return index


def expand_slash_region_codes(
    regional_codes: Optional[Dict[str, bool]],
    index: Optional[TaxonomyIndex],
) -> Optional[Dict[str, Optional[bool]]]:
    """Record possible child taxa without claiming an individual regional record."""
    if regional_codes is None or index is None:
        return regional_codes
    expanded: Dict[str, Optional[bool]] = dict(regional_codes)
    for code in list(regional_codes):
        for child in index.slash_children.get(str(code).lower(), []):
            expanded.setdefault(child, None)
    return expanded


def resolve_term(term: str, index: Optional[TaxonomyIndex]) -> Dict[str, Optional[str]]:
    """Resolve a single wishlist term to an eBird species code.

    Returns a dict with status (resolved/ambiguous/unresolved), species_code,
    common_name, scientific_name, and a human note for non-resolved cases.
    """
    cleaned = (term or "").strip()
    norm = _normalize(cleaned)
    if not norm or index is None:
        return {
            "status": UNRESOLVED,
            "species_code": None,
            "common_name": None,
            "scientific_name": None,
            "note": UNRESOLVED_MESSAGE,
        }

    exact = resolve_exact_term(cleaned, index)
    if exact is not None:
        slash_taxon = exact.get("slash_taxon")
        if slash_taxon and _normalize(slash_taxon["common_name"]).split()[-1:] == [norm]:
            # A word such as "eider" also denotes the broader common-name group.
            broad = {
                code.lower() for code in _whole_word_common_matches(norm, index)
                if _is_named_species(index.record(code))
            }
            candidates = broad | set(exact["matched_codes"])
            if len(candidates) > len(exact["matched_codes"]):
                return _ambiguous_matches(candidates, index)
        return exact

    # 4. Unambiguous WHOLE-WORD contains match against common names.
    # Space-pad both sides so a short/broad token only matches a full word, not
    # a substring inside another word. This keeps "owl" from matching
    # "yellowlegs". Broad group terms ("owl", "hawk", "gull")
    # now match many species and fall through to the ambiguous branch.
    if index is not None and hasattr(index, "_contains_cache") and norm in index._contains_cache:
        matched_codes = index._contains_cache[norm]
    else:
        matched_codes = _whole_word_common_matches(norm, index)
        if index is not None and hasattr(index, "_contains_cache"):
            index._contains_cache[norm] = matched_codes
    matched_codes = _expand_slash_matches(matched_codes, index)
    if len(matched_codes) == 1:
        return _resolved(index.record(next(iter(matched_codes))))
    if len(matched_codes) > 1:
        return _ambiguous_matches(matched_codes, index)

    return {
        "status": UNRESOLVED,
        "species_code": None,
        "common_name": None,
        "scientific_name": None,
        "note": UNRESOLVED_MESSAGE,
    }


def resolve_exact_term(term: str, index: Optional[TaxonomyIndex]) -> Optional[dict]:
    if index is None:
        return None
    cleaned = (term or "").strip()
    norm = _normalize(cleaned)
    record = index.record(cleaned)
    if record:
        if _is_slash_record(record):
            return _slash_resolution(record, index)
        return _resolved(record)
    return _resolve_exact_codes(index._exact_codes.get(norm), index)


def _resolve_exact_codes(codes: Optional[Set[str]], index: TaxonomyIndex) -> Optional[dict]:
    if not codes:
        return None
    if len(codes) > 1:
        candidates = {
            code for code in _expand_slash_matches(codes, index)
            if index.record(code) and not _is_slash_record(index.record(code))
        }
        return _ambiguous_matches(candidates, index)
    record = index.record(next(iter(codes)))
    if _is_slash_record(record):
        code = record["species_code"].lower()
        children = set(index.slash_children.get(code, ()))
        if len(children.intersection(index._explicit_slash_codes[code])) >= 2:
            return _slash_resolution(record, index)
        return _resolved(record)
    return _resolved(record)


def resolve_localized_term(term: str, index: Optional[TaxonomyIndex]) -> Optional[dict]:
    if index is None:
        return None
    return _resolve_exact_codes(index._localized_codes.get(_normalize(term)), index)


def _resolved(record: Dict[str, str]) -> Dict[str, Optional[str]]:
    return {
        "status": RESOLVED,
        "species_code": record.get("species_code"),
        "common_name": record.get("common_name"),
        "scientific_name": record.get("scientific_name"),
        "note": None,
    }


def _expand_slash_matches(codes: Set[str], index: TaxonomyIndex) -> Set[str]:
    expanded: Set[str] = set()
    for code in codes:
        normalized = str(code).lower()
        children = index.slash_children.get(normalized)
        if children:
            expanded.update(children)
        else:
            expanded.add(normalized)
    return expanded


def _is_slash_record(record: Dict[str, str]) -> bool:
    return str(record.get("category") or "").strip().lower() == "slash"


def _whole_word_common_matches(norm: str, index: TaxonomyIndex) -> Set[str]:
    words = norm.split()
    if not words or index is None:
        return set()

    if getattr(index, "_by_word", None) is None:
        index._by_word = defaultdict(list)
        for norm_common, code in index._common_entries:
            for word in norm_common.split():
                index._by_word[word].append((norm_common, code))

    min_word = min(
        words,
        key=lambda w: len(index._by_word[w]) if w in index._by_word else 999999
    )
    candidates = index._by_word.get(min_word)
    if not candidates:
        return set()

    padded = " %s " % norm
    return {
        code
        for norm_common, code in candidates
        if padded in " %s " % norm_common
    }


def _ambiguous_matches(
    matched_codes: Set[str], index: TaxonomyIndex
) -> Dict[str, Optional[str]]:
    sorted_codes = sorted(matched_codes)
    matched_names = [index.record(c).get("common_name") or c for c in sorted_codes]
    return {
        "status": AMBIGUOUS,
        "species_code": None,
        "common_name": None,
        "scientific_name": None,
        "note": AMBIGUOUS_MESSAGE,
        "matched_codes": sorted_codes,
        "matched_names": matched_names,
    }


def _slash_resolution(record: Dict[str, str], index: TaxonomyIndex) -> Dict[str, Any]:
    code = record["species_code"].lower()
    children = set(index.slash_children.get(code, []))
    resolution = _ambiguous_matches(children, index)
    resolution["slash_taxon"] = {
        "species_code": code,
        "common_name": record["common_name"],
        "scientific_name": record["scientific_name"],
    }
    expected = max(2, len(_slash_binomials(record["scientific_name"])))
    if len(children) < expected:
        resolution["note"] = "The complete species candidates for this slash taxon are unavailable."
    return resolution
