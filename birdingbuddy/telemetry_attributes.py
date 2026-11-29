"""Privacy-safe span attribute derivation for report telemetry (#661 slice).

Pure and dependency-free (no OpenTelemetry import) so it can be unit-tested in
isolation. Emits ONLY the allowlisted ``app.*`` keys — all values are curated
catalog slugs or pre-bucketed counts. Raw wishlist/life-list entries, species
names, coordinates, and any user-entered text are never returned.

Bucket boundaries mirror the product analytics taxonomy in
``docs/product/product-analytics-foundation.md`` (``wishlist-count-*``,
``life-list-count-*``, ``report-hotspots-*``, ``report-species-*``) so backend
traces segment identically to the frontend events.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

_RESOLVED_STATUS = "resolved"

# The application request id is the ONE correlation handle between a stored
# AuditEvent and its OTel root span (#1415). It is deliberately the only
# high-cardinality attribute on the root span, and it stays safe because it
# carries no user content: ``api_audit.new_request_id()`` returns a uuid4.
#
# The shape is enforced here rather than trusted, so that a future caller
# cannot smuggle destination text, an email, or an error string into a span
# by passing it as ``request_id``. Anything that is not an opaque
# uuid-shaped token is dropped silently -- a missing correlation id is a
# lost drilldown; a leaked one is a privacy incident.
_REQUEST_ID_RE = re.compile(r"^[0-9a-fA-F-]{8,64}$")
REQUEST_ID_ATTRIBUTE = "app.request_id"


def safe_request_id(value) -> Optional[str]:
    """Return ``value`` only if it is an opaque request-id token."""
    if value is None:
        return None
    text = str(value).strip()
    if not text or not _REQUEST_ID_RE.fullmatch(text):
        return None
    return text


def _nonempty_count(items) -> int:
    return len([item for item in (items or []) if str(item).strip()])


def wishlist_bucket(count: int) -> str:
    if count <= 0:
        return "0"
    if count <= 3:
        return "1-3"
    return "4-plus"


def life_list_bucket(count: int) -> str:
    if count <= 0:
        return "0"
    if count <= 100:
        return "1-100"
    if count <= 500:
        return "101-500"
    return "500-plus"


def hotspot_bucket(count: int) -> str:
    if count <= 0:
        return "0"
    if count <= 3:
        return "1-3"
    if count <= 8:
        return "4-8"
    return "9-plus"


def species_bucket(count: int) -> str:
    if count <= 0:
        return "0"
    if count <= 5:
        return "1-5"
    if count <= 15:
        return "6-15"
    return "16-plus"


def richness_store_count_bucket(count: int) -> str:
    if count <= 0:
        return "0"
    if count == 1:
        return "1"
    if count <= 4:
        return "2-4"
    if count <= 8:
        return "5-8"
    if count <= 16:
        return "9-16"
    if count <= 32:
        return "17-32"
    if count <= 64:
        return "33-64"
    return "65-plus"


def richness_snapshot_bytes_bucket(count: int) -> str:
    if count <= 0:
        return "0"
    if count <= 256 * 1024:
        return "lte-256kb"
    if count <= 512 * 1024:
        return "256-512kb"
    if count <= 1024 * 1024:
        return "512kb-1mb"
    if count <= 2 * 1024 * 1024:
        return "1-2mb"
    return "2mb-plus"


def result_count_bucket(value: Any) -> str:
    """Return a safe result-count bucket for upstream payloads.

    The exact eBird row count can vary widely and is not needed on spans; a
    coarse bucket is enough to distinguish empty, small, normal, and very large
    responses without adding high-cardinality attributes.
    """
    if value is None:
        return "unknown"
    try:
        count = len(value)
    except TypeError:
        count = 1
    if count <= 0:
        return "0"
    if count <= 10:
        return "1-10"
    if count <= 100:
        return "11-100"
    if count <= 1000:
        return "101-1000"
    return "1000-plus"


def duration_bucket(duration_ms: Optional[float]) -> str:
    if duration_ms is None:
        return "unknown"
    if duration_ms < 1000:
        return "lt-1s"
    if duration_ms < 3000:
        return "1-3s"
    if duration_ms < 10000:
        return "3-10s"
    return "10s-plus"


def http_status_class(status_code: Optional[int]) -> str:
    if status_code is None:
        return "unknown"
    try:
        status = int(status_code)
    except (TypeError, ValueError):
        return "unknown"
    if 100 <= status <= 599:
        return "%dxx" % (status // 100)
    return "other"


_EBIRD_SOURCE_VALUES = frozenset({"cache", "stale-cache", "ebird-live", "failed"})
_EBIRD_CACHE_OUTCOMES = frozenset({
    "miss",
    "fresh_hit",
    "stale_hit",
    "write_success",
    "cached_fallback",
    "stale_fallback",
})
_EBIRD_TIMEOUT_RETRY_OUTCOMES = frozenset({
    "not_retried",
    "success",
    "timeout",
    "http_error",
    "parse_error",
    "write_error",
    "error",
    "no_api_key",
})
_EBIRD_ENDPOINT_CLASSES = frozenset({
    "data/obs/geo/recent",
    "data/obs/geo/recent/notable",
    "data/obs/geo/recent/{species}",
    "data/obs/{region}/recent",
    "data/obs/{region}/recent/{species}",
    "product/spplist/{region}",
    "ref/hotspot/geo",
    "ref/hotspot/{region}",
    "ref/taxonomy/ebird",
    "other",
})


def safe_ebird_endpoint_class(endpoint_class: Optional[str]) -> str:
    if endpoint_class in _EBIRD_ENDPOINT_CLASSES:
        return str(endpoint_class)
    return "other"


def ebird_client_phase_attributes(
    *,
    endpoint_class: str,
    source: Optional[str] = None,
    cache_outcome: Optional[str] = None,
    http_status: Optional[int] = None,
    timeout_retry_outcome: Optional[str] = None,
    result_payload: Any = None,
) -> Dict[str, Any]:
    """Return privacy-safe eBird client child-span attributes.

    Endpoint class is caller-derived and must already be low-cardinality. This
    helper keeps every other value constrained to stable enums or buckets.
    """
    attrs: Dict[str, Any] = {
        "app.ebird.endpoint_class": safe_ebird_endpoint_class(endpoint_class),
    }
    if source in _EBIRD_SOURCE_VALUES:
        attrs["app.ebird.source"] = source
    if cache_outcome in _EBIRD_CACHE_OUTCOMES:
        attrs["app.ebird.cache.outcome"] = cache_outcome
    if http_status is not None:
        attrs["app.ebird.http_status_class"] = http_status_class(http_status)
    if timeout_retry_outcome in _EBIRD_TIMEOUT_RETRY_OUTCOMES:
        attrs["app.ebird.timeout_retry.outcome"] = timeout_retry_outcome
    if result_payload is not None:
        attrs["app.ebird.result_count.bucket"] = result_count_bucket(result_payload)
    return attrs


def wishlist_enrichment_phase_attributes(
    *,
    wishlist,
    resolutions=None,
    enrichment=None,
) -> Dict[str, Any]:
    """Return safe aggregate child-span attributes for wishlist enrichment.

    Only counts and booleans are emitted. Raw wishlist text, species names,
    coordinates, endpoint details, headers, and exception text are never
    copied into the attributes.
    """
    wishlist_count = _nonempty_count(wishlist)
    resolved_count = 0
    for resolution in (resolutions or {}).values():
        if (
            isinstance(resolution, dict)
            and resolution.get("status") == _RESOLVED_STATUS
            and resolution.get("species_code")
        ):
            resolved_count += 1

    attrs: Dict[str, Any] = {
        "app.report.wishlist.count": wishlist_count,
        "app.report.wishlist.matched_count": resolved_count,
        "app.report.wishlist.unmatched_count": max(
            wishlist_count - resolved_count, 0
        ),
        "app.report.candidate.count": len(enrichment or {}),
    }

    if enrichment:
        sources = [
            payload.get("source")
            for payload in enrichment.values()
            if isinstance(payload, dict)
        ]
        if sources:
            attrs["app.report.cache.hit"] = any(source == "cache" for source in sources)

    return attrs


def _destination_slug(destination) -> Optional[str]:
    # ``id`` is the stable, human-readable catalog slug (e.g. "seward").
    return getattr(destination, "id", None) if destination is not None else None


def _region_slug(destination) -> Optional[str]:
    # Human-readable region slug (e.g. "alaska") — never the internal eBird
    # ``region_code`` (e.g. "US-AK").
    if destination is None:
        return None
    parent = getattr(destination, "parent_region_id", None)
    if parent:
        return parent
    if getattr(destination, "is_region", False):
        return getattr(destination, "id", None)
    return None


def report_span_attributes(
    *,
    request,
    destination=None,
    ctx=None,
    report=None,
    outcome: str,
    error_type: Optional[str] = None,
    duration_ms: Optional[float] = None,
    request_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Return only allowlisted, privacy-safe ``app.*`` span attributes.

    ``None`` values are omitted so callers can set attributes directly (OTel
    rejects ``None``). No raw user input is ever included.
    """
    dest = destination or (getattr(ctx, "destination", None) if ctx else None)

    hotspots = getattr(report, "hotspots_analyzed", None)
    if hotspots is None:
        hotspots = len(getattr(ctx, "hotspots", []) or []) if ctx is not None else 0

    seasonality = getattr(report, "seasonality_by_species", None)
    species = len(seasonality) if seasonality is not None else 0

    wishlist_count = _nonempty_count(getattr(request, "wishlist", []))
    life_list_count = _nonempty_count(getattr(request, "lifeList", []))

    attrs: Dict[str, Any] = {
        "app.report.success": outcome == "success",
        "app.report.duration_bucket": duration_bucket(duration_ms),
        "app.wishlist.bucket": wishlist_bucket(wishlist_count),
        "app.life_list.bucket": life_list_bucket(life_list_count),
        "app.hotspot.bucket": hotspot_bucket(int(hotspots or 0)),
        "app.species.bucket": species_bucket(int(species or 0)),
    }

    # Root-span only: the same id the AuditEvent stores, so one trace can be
    # found from one audit row and vice versa. Omitted (not emitted as an
    # empty string) when absent, because OTel rejects None and an empty
    # attribute would look like a real-but-blank correlation id.
    correlation_id = safe_request_id(request_id)
    if correlation_id:
        attrs[REQUEST_ID_ATTRIBUTE] = correlation_id

    destination_slug = _destination_slug(dest)
    if destination_slug:
        attrs["app.destination"] = destination_slug
    region_slug = _region_slug(dest)
    if region_slug:
        attrs["app.region"] = region_slug
    if outcome != "success" and error_type:
        attrs["app.report.error_type"] = error_type

    return attrs
