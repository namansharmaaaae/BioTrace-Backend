"""AI identification client — the contract for Member 3.

Member 3 selects the tree-identification API. This backend does NOT pick one;
it talks to whatever Member 3 provides, configured purely by env vars:

    AI_API_URL      full endpoint URL (empty = mock mode)
    AI_API_KEY      sent as  Authorization: Bearer <key>  (if set)
    AI_API_TIMEOUT  seconds (default 20)

Contract Member 3's endpoint (or a thin adapter in front of the chosen API)
must follow:
  Request : POST multipart/form-data
              image  = the uploaded photo file
              organ  = leaf | flower | fruit | bark | whole
  Response: JSON object, e.g.
              {"species_name": "Neem", "scientific_name": "Azadirachta indica",
               "confidence": 0.87}
            confidence may be 0-1 or 0-100 (normalised here). Aliases
            accepted: common_name for species_name, score for confidence.

NOTE for Member 3: Pl@ntNet (discussed, not decided) does NOT match this
contract — its request fields and response shape differ, and it takes its
key in the URL query string. It needs a small adapter in front of it; do not
just point AI_API_URL at Pl@ntNet.

Modes:
  live  — AI_API_URL set and the call succeeded.
  mock  — AI_API_URL not set. Returns NO species and 0 confidence, clearly
          labelled, so the full upload -> verify -> map flow demos without a
          key. It never invents a confident identification.
  error — AI_API_URL set but the call failed/timed out/returned nonsense.
          The observation is still saved as pending for a human reviewer;
          nothing crashes.

Security: exception strings and request URLs are NEVER stored, returned or
logged — they can contain the API key (e.g. ?api-key=...). Error raw data is
only {error type, status_code, organ}. Live raw responses are sanitised of
anything that looks like a credential before storage/return.
"""
import logging
import math
import re

import httpx

logger = logging.getLogger(__name__)

_SENSITIVE_KEY = re.compile(r"(api[-_]?key|token|secret|password|authorization|credential)", re.I)
_KEY_IN_URL = re.compile(r"([?&](?:api[-_]?key|key|token|access_token)=)[^&\s\"']+", re.I)


def _normalise_confidence(value) -> float | None:
    try:
        conf = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(conf):  # NaN/Infinity must never become 100%
        return None
    if conf > 1:  # 0-100 scale
        conf = conf / 100.0
    return max(0.0, min(1.0, conf))


def _clean_name(value, max_length: int) -> str | None:
    """Accept only a non-empty string that fits the DB column."""
    if not isinstance(value, str):
        return None
    return value.strip()[:max_length] or None


def _sanitise(value, secret: str):
    """Recursively strip anything credential-shaped from an AI response."""
    if isinstance(value, dict):
        return {
            k: ("[redacted]" if _SENSITIVE_KEY.search(str(k)) else _sanitise(v, secret))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_sanitise(v, secret) for v in value]
    if isinstance(value, str):
        if secret:
            value = value.replace(secret, "[redacted]")
        return _KEY_IN_URL.sub(r"\1[redacted]", value)
    if isinstance(value, float) and not math.isfinite(value):
        return None  # NaN/Infinity are invalid JSON and PostgreSQL rejects them
    return value


def identify_image(settings, image_bytes: bytes, filename: str, content_type: str,
                   organ: str, transport=None) -> dict:
    """Return {species_name, scientific_name, confidence, ai_mode, message, raw}.

    `transport` is only for tests (httpx.MockTransport).
    """
    if not settings.ai_api_url:
        return {
            "species_name": None,
            "scientific_name": None,
            "confidence": 0.0,
            "ai_mode": "mock",
            "message": "Mock AI mode: no AI API configured yet (Member 3). "
                       "A reviewer must identify this tree manually.",
            "raw": {"mock": True, "organ": organ},
        }
    headers = {}
    if settings.ai_api_key:
        headers["Authorization"] = f"Bearer {settings.ai_api_key}"
    try:
        # trust_env=False: never route the API key through ambient proxy env vars.
        with httpx.Client(transport=transport, timeout=settings.ai_api_timeout,
                          trust_env=False) as client:
            resp = client.post(
                settings.ai_api_url,
                files={"image": (filename, image_bytes,
                                 content_type or "application/octet-stream")},
                data={"organ": organ},
                headers=headers,
            )
        resp.raise_for_status()
        # parse_constant: NaN/Infinity in the body become None, not floats.
        data = resp.json(parse_constant=lambda _c: None)
        if not isinstance(data, dict):
            raise ValueError("AI API did not return a JSON object")
    except Exception as exc:  # timeout, network, non-JSON, HTTP error, bad shape
        response = getattr(exc, "response", None)
        error = {
            "error": type(exc).__name__,
            "status_code": response.status_code if response is not None else None,
            "organ": organ,
        }
        # Never log str(exc): it can contain the request URL with the API key.
        logger.warning("AI API call failed: %s", error)
        return {
            "species_name": None,
            "scientific_name": None,
            "confidence": None,
            "ai_mode": "error",
            "message": "The AI service could not identify this image. "
                       "Saved for manual review; you can retry identification later.",
            "raw": error,
        }
    return {
        "species_name": _clean_name(
            data.get("species_name") or data.get("common_name"), 200
        ),
        "scientific_name": _clean_name(data.get("scientific_name"), 200),
        "confidence": _normalise_confidence(data.get("confidence", data.get("score"))),
        "ai_mode": "live",
        "message": None,
        "raw": _sanitise(data, settings.ai_api_key),
    }
