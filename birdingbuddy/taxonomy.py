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
from typing import Dict, Iterable, List, Optional, Sequence, Set

from .common_name_normalization import normalize_common_name_token

RESOLVED = "resolved"
AMBIGUOUS = "ambiguous"
UNRESOLVED = "unresolved"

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
        self.report_as: Dict[str, str] = {}
        self.slash_children: Dict[str, List[str]] = {}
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
    ) -> None:
        if not species_code:
            return
        self._group_name_search = None
        normalized_code = species_code.lower()
        normalized_report_as = (report_as or "").strip().lower()
        self.by_code[normalized_code] = {
            "species_code": species_code,
            "common_name": common_name,
            "scientific_name": scientific_name,
            "report_as": normalized_report_as,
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
        if self.by_code[normalized_code]["category"] == "slash":
            children = self.by_code[normalized_code]["com_name_codes"]
            if children:
                self.slash_children[normalized_code] = children
        norm_common = _normalize(common_name)
        norm_sci = _normalize(scientific_name)
        if norm_common:
            self.by_common.setdefault(norm_common, species_code)
            self._common_entries.append((norm_common, species_code))
        if norm_sci:
            self.by_scientific.setdefault(norm_sci, species_code)

    def record(self, species_code: str) -> Dict[str, str]:
        return self.by_code.get(species_code.lower(), {})


def build_taxonomy_index(raw_taxonomy: Iterable[dict]) -> TaxonomyIndex:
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
        )
    return index


def expand_slash_region_codes(
    regional_codes: Optional[Dict[str, bool]],
    index: Optional[TaxonomyIndex],
) -> Optional[Dict[str, bool]]:
    """Treat regional slash parents as evidence that their child taxa occur.

    Some regional species lists include slash groups in place of individual
    rows. The wishlist can surface the identifiable child taxa.
    """
    if regional_codes is None or index is None:
        return regional_codes
    expanded = dict(regional_codes)
    for code in list(regional_codes):
        for child in index.slash_children.get(str(code).lower(), []):
            expanded.setdefault(child, True)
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

    # 1. Exact species code.
    code_hit = index.record(cleaned)
    if code_hit:
        if _is_slash_record(code_hit):
            matched_codes = _whole_word_common_matches(norm, index)
            matched_codes.add(str(code_hit.get("species_code") or "").lower())
            matched_codes = _expand_slash_matches(matched_codes, index)
            return _ambiguous_matches(matched_codes, index)
        return _resolved(code_hit)

    # 2. Exact normalized common name.
    if norm in index.by_common:
        record = index.record(index.by_common[norm])
        slash_resolution = _ambiguous_slash_record(record, index)
        if slash_resolution:
            return slash_resolution
        return _resolved(record)

    # 3. Exact normalized scientific name.
    if norm in index.by_scientific:
        return _resolved(index.record(index.by_scientific[norm]))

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


def _ambiguous_slash_record(
    record: Dict[str, str], index: TaxonomyIndex
) -> Optional[Dict[str, Optional[str]]]:
    code = str(record.get("species_code") or "").lower()
    children = index.slash_children.get(code) or []
    child_records = [index.record(child) for child in children]
    child_records = [item for item in child_records if item]
    if len(child_records) < 2:
        return None
    sorted_records = sorted(
        child_records,
        key=lambda item: (item.get("common_name") or item.get("species_code") or ""),
    )
    return _ambiguous_matches(
        {str(item.get("species_code") or "").lower() for item in sorted_records},
        index,
    )
