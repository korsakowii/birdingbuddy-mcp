"""Loopback gateway for one fictional birding destination."""

import json
import secrets
from contextlib import contextmanager
from datetime import date
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Any

from birdingbuddy.species_canonicalization import (
    build_life_list_tokens,
    canonicalize_species_name,
)
from birdingbuddy.species_identity import species_matches_life_list

DEMO_DESTINATION = "Lantern Marsh"
_DEMO_HOTSPOT = "Lantern Marsh Lookout"
_DEMO_SPECIES = (("synamb", "琥灯翎"), ("synmos", "苔灯翎"))
_LOOPBACK_HOST = "127.0.0.1"
_OPPORTUNITIES_PATH = "/demo/opportunities"
_MAX_BODY_BYTES = 48 * 1024
_MAX_RESPONSE_BYTES = 1024 * 1024
_TIMEOUT_SECONDS = 5
_MAX_DESTINATION_LENGTH = 120
_MAX_LIFE_LIST_SIZE = 1000
_MAX_SPECIES_LENGTH = 100


def _error(code: str, message: str, *, retryable: bool = False) -> dict[str, Any]:
    return {
        "ok": False,
        "data": None,
        "error": {"code": code, "message": message, "retryable": retryable, "details": {}},
    }


def fetch_demo_opportunities(
    port: int,
    token: str,
    destination: str,
    requested_date: str,
    life_list: list[str] | None,
    life_list_filter: str,
) -> dict[str, Any]:
    """Validate the tool inputs and query the gateway started by this demo."""
    destination = destination.strip()
    if not 1 <= len(destination) <= _MAX_DESTINATION_LENGTH:
        return _error("invalid_input", "Provide a supported destination name.")
    try:
        canonical_date = date.fromisoformat(requested_date).isoformat()
    except ValueError:
        canonical_date = None
    if canonical_date != requested_date:
        return _error("invalid_input", "Date must be YYYY-MM-DD.")
    if life_list is not None and (
        len(life_list) > _MAX_LIFE_LIST_SIZE
        or any(not 1 <= len(term.strip()) <= _MAX_SPECIES_LENGTH for term in life_list)
    ):
        return _error(
            "invalid_input",
            f"Provide at most {_MAX_LIFE_LIST_SIZE} non-empty Life List species, "
            f"each at most {_MAX_SPECIES_LENGTH} characters.",
        )
    if life_list_filter != "all" and not life_list:
        return _error("invalid_input", "Provide a Life List to filter New or Seen birds.")

    body = json.dumps(
        {
            "destination": destination,
            "date": requested_date,
            "life_list": [" ".join(term.split()) for term in life_list or []],
            "life_list_filter": life_list_filter,
        }
    ).encode()
    if len(body) > _MAX_BODY_BYTES:
        return _error("invalid_input", "Life List request is too large; provide fewer species.")

    # HTTPConnection uses the fixed loopback address directly, with no proxy
    # environment settings, redirects or retries.
    connection = HTTPConnection(_LOOPBACK_HOST, port, timeout=_TIMEOUT_SECONDS)
    try:
        connection.request(
            "POST",
            _OPPORTUNITIES_PATH,
            body=body,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
        response = connection.getresponse()
        if response.status != 200:
            return _error("provider_unavailable", "The demo gateway is unavailable.", retryable=True)
        content = response.read(_MAX_RESPONSE_BYTES + 1)
        if len(content) > _MAX_RESPONSE_BYTES:
            return _error("provider_unavailable", "The demo response is too large.")
        payload = json.loads(content)
        if not isinstance(payload, dict):
            return _error("provider_unavailable", "The demo response is invalid.")
        return payload
    except TimeoutError:
        return _error("provider_timeout", "The demo gateway timed out.", retryable=True)
    except (OSError, HTTPException, ValueError):
        return _error("provider_unavailable", "The demo request failed.", retryable=True)
    finally:
        connection.close()


def _recent_species(life_list, life_filter):
    tokens, _ = build_life_list_tokens(life_list)
    results = []
    for code, alias in _DEMO_SPECIES:
        name = canonicalize_species_name(alias)["canonical_common_name"]
        seen = species_matches_life_list(code, name, "", tokens)
        if (life_filter == "new_only" and seen) or (life_filter == "seen_only" and not seen):
            continue
        row = {"species_code": code, "common_name": name, "evidence_basis": "synthetic"}
        if life_list:
            row["life_list_status"] = "Seen before" if seen else "New for you"
        results.append(row)
    return results


@contextmanager
def fake_gateway():
    """Serve synthetic responses and yield the ephemeral port and demo token."""
    token = secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            # The gateway runs beside an MCP stdio transport.
            pass

        def reply(self, status, payload):
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            if self.path != _OPPORTUNITIES_PATH:
                self.reply(404, {})
                return
            if not secrets.compare_digest(
                self.headers.get("Authorization", "").encode(), f"Bearer {token}".encode()
            ):
                self.reply(401, {})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= _MAX_BODY_BYTES:
                    raise ValueError("invalid body size")
                query = json.loads(self.rfile.read(length))
            except (ValueError, UnicodeError):
                self.reply(400, {})
                return
            if not isinstance(query, dict) or query.get("destination") != DEMO_DESTINATION:
                self.reply(
                    200,
                    {
                        "ok": False,
                        "data": None,
                        "error": {
                            "code": "place_not_found",
                            "message": "The demo serves only Lantern Marsh.",
                        },
                    },
                )
                return
            species = _recent_species(
                query.get("life_list") or [],
                query.get("life_list_filter", "all"),
            )
            recommendations = []
            if species:
                recommendations.append(
                    {
                        "hotspot_id": "synthetic-lookout",
                        "name": _DEMO_HOTSPOT,
                        "provenance": ["synthetic"],
                        "recent_species": species,
                        "explanation": {
                            "primary_reasons": [
                                f"Synthetic record of {row['common_name']}" for row in species
                            ],
                        },
                    }
                )
            data = {
                "goal": "balanced",
                "recent_days": 7,
                "recommendations": recommendations,
                "limitations": ["Fictional place and evidence for local testing."],
            }
            if not recommendations:
                data["unavailable_message"] = "No synthetic species match your Life List filter."
            self.reply(200, {"ok": True, "data": data, "error": None})

    with ThreadingHTTPServer((_LOOPBACK_HOST, 0), Handler) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        worker.start()
        try:
            yield server.server_port, token
        finally:
            server.shutdown()
            worker.join()
