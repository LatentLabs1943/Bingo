"""Bounded, server-side Links.et lookups. Wallet policy remains in receipts.py."""
import json
import re
import ssl
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener
import uuid

from . import receipts

BASE_URL = "https://links.et"
LOOKUP_BUDGET_SECONDS = 30
SOCKET_TIMEOUT_SECONDS = 8
FIELDS = {"reference": "receiptNo", "status": "transactionStatus", "payer_name": "payerName",
          "payer_phone": "payerTelebirrNo", "receiver_name": "creditedPartyName",
          "receiver_phone": "creditedPartyAccountNo", "date": "paymentDate", "amount": "settledAmount"}


def _failure(detail):
    return receipts.ReceiptError("lookup_unavailable", detail)


def _request(opener, path, key, deadline, *, body=None, idempotency_key=None):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _failure("links_timeout")
    headers = {"Accept": "application/json", "Content-Type": "application/json", "x-api-key": key}
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    request = Request(BASE_URL + path, headers=headers,
                      data=json.dumps(body).encode() if body is not None else None)
    try:
        try:
            response = opener.open(request, timeout=min(SOCKET_TIMEOUT_SECONDS, remaining))
        except HTTPError as error:
            response = error
        with response:
            status = response.code
            if response.headers.get_content_type() != "application/json":
                raise _failure("links_invalid_response")
            size = response.headers.get("Content-Length")
            if size and (not size.isdigit() or int(size) > receipts.MAX_BYTES):
                raise _failure("links_invalid_response")
            raw = bytearray()
            while True:
                if time.monotonic() >= deadline:
                    raise _failure("links_timeout")
                chunk = response.read1(8192)
                if not chunk:
                    break
                raw.extend(chunk)
                if len(raw) > receipts.MAX_BYTES:
                    raise _failure("links_invalid_response")
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise _failure("links_invalid_response")
            return status, data
    except receipts.ReceiptError:
        raise
    except HTTPError as error:
        raise _failure("links_http_" + str(error.code)) from None
    except URLError as error:
        cause = error.reason
        detail = ("links_certificate_verification" if isinstance(cause, ssl.SSLCertVerificationError) else
                  "links_timeout" if isinstance(cause, TimeoutError) else "links_network_connection")
        raise _failure(detail) from None
    except TimeoutError:
        raise _failure("links_timeout") from None
    except (OSError, ValueError, TypeError):
        raise _failure("links_invalid_response") from None


def normalize(data, reference):
    raw = data.get("receipt")
    if (data.get("ok") is not True or data.get("providerKey") != "telebirr" or data.get("httpStatus") != 200
            or data.get("resolvedUrl") != receipts.receipt_url(reference) or not isinstance(raw, dict)
            or raw.get("source") != "telebirr-html"):
        raise receipts.ReceiptError("invalid_bank_response", "links_invalid_response")
    result = {}
    for field, source in FIELDS.items():
        value = raw.get(source, "")
        if field in ("payer_name", "payer_phone") and value is None:
            value = ""
        if not isinstance(value, str) or len(value) > 512 or (not value.strip() and field not in ("payer_name", "payer_phone")):
            raise receipts.ReceiptError("incomplete_bank_response", "links_invalid_response")
        result[field] = value.strip()
    if result["reference"].upper() != reference:
        raise receipts.ReceiptError("reference_mismatch")
    # Never substitute totalPaidAmount: it includes the payer's fee and VAT.
    receipts.settled_amount(result)
    result.update(provider="links.et", cached=data.get("cached") is True)
    return result


def fetch_receipt(reference, api_key):
    receipts.receipt_url(reference)  # Validate before sending credentials or creating a request.
    key = api_key.strip()
    if not key.startswith("vk_live_") or any(c.isspace() for c in key) or len(key) > 512:
        raise _failure("links_not_configured")
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context()), receipts._NoRedirect())
    deadline = time.monotonic() + LOOKUP_BUDGET_SECONDS
    status, data = _request(opener, "/api/verify", key, deadline,
                            body={"reference": reference, "waitMs": 3000}, idempotency_key=str(uuid.uuid4()))
    remote_id = None
    while status == 202:
        candidate = data.get("requestId", "")
        if not isinstance(candidate, str) or not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", candidate):
            raise _failure("links_invalid_response")
        if remote_id is not None and remote_id != candidate:
            raise _failure("links_invalid_response")
        remote_id = candidate
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _failure("links_timeout")
        time.sleep(min(1.5, remaining))
        # Build the fixed-host URL ourselves; never follow a response-supplied URL with the API key.
        status, data = _request(opener, "/api/verify/" + remote_id, key, deadline)
    if status != 200 or data.get("ok") is not True:
        error = data.get("error")
        code = error.get("code") if isinstance(error, dict) else None
        if status == 401:
            detail = "links_authentication"
        elif status == 429:
            detail = "links_quota_exceeded" if code == "quota_exceeded" else "links_rate_limited"
        elif status == 400 and code in ("invalid_json", "invalid_request"):
            detail = "links_invalid_request"
        else:
            detail = "links_upstream_unavailable"
        raise _failure(detail)
    return normalize(data, reference)
