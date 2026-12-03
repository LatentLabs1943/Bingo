"""Direct Telebirr receipt reading. Customer messages are identifiers, not proof.

Only a bounded HTTPS response from the fixed official host is treated as bank
evidence. Redirects, proxies and disabling TLS verification are not supported.
"""
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from html.parser import HTMLParser
import re
import ssl
import time
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener

HOST = "transactioninfo.ethiotelecom.et"
MAX_BYTES = 512 * 1024
LOOKUP_TIMEOUT_SECONDS = 12
LOOKUP_BUDGET_SECONDS = 25
EAT = timezone(timedelta(hours=3))


class ReceiptError(ValueError):
    """A fixed reason code, safe to expose without logging bank response data."""
    def __init__(self, reason, detail=None):
        super().__init__(reason)
        self.detail = detail


def phone(value):
    if not isinstance(value, str) or re.search(r"[^0-9+ ()-]", value):
        raise ReceiptError("full_phone_required")
    digits = re.sub(r"\D", "", value)
    if re.fullmatch(r"0[79][0-9]{8}", digits):
        digits = "251" + digits[1:]
    if not re.fullmatch(r"251[79][0-9]{8}", digits):
        raise ReceiptError("full_phone_required")
    return digits


def account_name(value):
    """Keep names exact apart from Unicode composition, casing and whitespace."""
    return " ".join(unicodedata.normalize("NFC", value).split()).casefold() if isinstance(value, str) else ""


def phone_match(displayed, expected, *, suffix_only=False):
    """Match full phones exactly; apply the selected policy to masked phones."""
    expected = phone(expected)
    try:
        return "full_phone" if phone(displayed) == expected else None
    except ReceiptError:
        pass
    if not isinstance(displayed, str) or re.search(r"[^0-9+*xX ()-]", displayed):
        return None
    pattern = re.sub(r"[ ()-]", "", displayed).removeprefix("+").upper().replace("X", "*")
    if re.fullmatch(r"0[79][0-9*]{8}", pattern):
        pattern = "251" + pattern[1:]
    if (not re.fullmatch(r"251[79][0-9*]{8}", pattern) or "*" not in pattern or
            not re.search(r"[0-9]{4}$", pattern)):
        return None
    if suffix_only:
        return "name_and_last_four" if pattern[-4:] == expected[-4:] else None
    return "name_and_mask" if all(char == "*" or char == expected[index] for index, char in enumerate(pattern)) else None


def message_reference(message):
    if not isinstance(message, str) or not 8 <= len(message.strip()) <= 6000:
        raise ReceiptError("invalid_message")
    if re.fullmatch(r"[A-Za-z0-9]{8,24}", message.strip()):
        return message.strip().upper()
    refs = set()
    for url in re.findall(r"https?://[^\s<>\"']+", message):
        try:
            parts = urlsplit(url.rstrip(".,;:)"))
        except ValueError:
            continue
        if parts.hostname == HOST and parts.scheme == "https" and parts.netloc == HOST and not parts.query and not parts.fragment:
            match = re.fullmatch(r"/receipt/([A-Za-z0-9]{8,24})/?", parts.path)
            if match:
                refs.add(match[1].upper())
    for match in re.finditer(r"(?:transaction\s+(?:number|id)|receipt\s+(?:number|no\.?))\s*(?:is|:|#)?\s*([A-Za-z0-9]{8,24})\b", message, re.I):
        refs.add(match[1].upper())
    if len(refs) != 1:
        raise ReceiptError("one_telebirr_reference_required")
    return refs.pop()


def receipt_url(reference):
    if not isinstance(reference, str) or not re.fullmatch(r"[A-Z0-9]{8,24}", reference):
        raise ReceiptError("invalid_reference")
    return f"https://{HOST}/receipt/{reference}"


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch_receipt(reference, *, timeout_seconds=None, budget_seconds=None):
    timeout_seconds = LOOKUP_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
    budget_seconds = LOOKUP_BUDGET_SECONDS if budget_seconds is None else budget_seconds
    if any(type(value) not in (int, float) or not 0 < value <= 120
           for value in (timeout_seconds, budget_seconds)):
        raise ValueError("Receipt timeouts must be between 0 and 120 seconds.")
    deadline = time.monotonic() + budget_seconds
    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ReceiptError("lookup_unavailable", "timeout")
        try:
            return _fetch_receipt_once(reference, min(timeout_seconds, remaining), deadline)
        except ReceiptError as error:
            transient = error.detail in ("timeout", "network_connection", "tls_connection", "http_429", "http_500", "http_502", "http_503", "http_504")
            if attempt or not transient or time.monotonic() >= deadline:
                raise


def _fetch_receipt_once(reference, timeout, deadline):
    request = Request(receipt_url(reference), headers={"Accept": "text/html", "User-Agent": "BingoReceiptCheck/1.0"})
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context()), _NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            if response.status != 200 or response.headers.get_content_type() != "text/html":
                raise ReceiptError("lookup_unavailable")
            size = response.headers.get("Content-Length")
            if size and (not size.isdigit() or int(size) > MAX_BYTES):
                raise ReceiptError("invalid_bank_response")
            data, started = bytearray(), time.monotonic()
            while True:
                if time.monotonic() >= deadline:
                    raise ReceiptError("lookup_unavailable", "timeout")
                chunk = response.read(8192)
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > MAX_BYTES or time.monotonic() - started > 8:
                    raise ReceiptError("invalid_bank_response")
            return parse_receipt(bytes(data).decode("utf-8-sig"))
    except ReceiptError:
        raise
    except HTTPError as error:
        raise ReceiptError("lookup_unavailable", f"http_{error.code}") from None
    except URLError as error:
        cause = error.reason
        detail = ("certificate_verification" if isinstance(cause, ssl.SSLCertVerificationError) else
                  "timeout" if isinstance(cause, TimeoutError) else
                  "tls_connection" if isinstance(cause, ssl.SSLError) else "network_connection")
        raise ReceiptError("lookup_unavailable", detail) from None
    except TimeoutError:
        raise ReceiptError("lookup_unavailable", "timeout") from None
    except ssl.SSLError:
        raise ReceiptError("lookup_unavailable", "tls_connection") from None
    except (OSError, UnicodeError, ValueError):
        raise ReceiptError("lookup_unavailable") from None


class _TableReader(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows, self.row, self.cell = [], None, None
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        if tag == "tr":
            self.row = []
        if tag in ("td", "th") and self.row is not None:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None and not self.skip:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        if tag in ("td", "th") and self.cell is not None:
            self.row.append(" ".join(" ".join(self.cell).split()))
            self.cell = None
        if tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row, self.cell = None, None


def _label(value):
    return re.sub(r"[^a-z]", "", value.lower())


LABELS = {
    "payername": "payer_name", "payertelebirrno": "payer_phone",
    "creditedpartyname": "receiver_name", "creditedpartyaccountno": "receiver_phone",
    "creditedpartytelebirrno": "receiver_phone", "transactionstatus": "status",
    "receiptno": "reference", "receiptnumber": "reference", "invoiceno": "reference", "paymentdate": "date",
    "settledamount": "amount",
}


def parse_receipt(html):
    if not isinstance(html, str) or len(html.encode("utf-8")) > MAX_BYTES:
        raise ReceiptError("invalid_bank_response")
    parser = _TableReader()
    parser.feed(html)
    fields = {}

    def put(label, value):
        key = LABELS.get(_label(label))
        if key:
            if key in fields and fields[key] != value:
                raise ReceiptError("ambiguous_bank_response")
            fields[key] = value

    for index, row in enumerate(parser.rows):
        # Receipt number/date/amount may be a header row over a value row.
        if row and all(_label(cell) in LABELS or _label(cell) in ("servicefee", "servicefeevat", "totalpaidamount") for cell in row):
            if index + 1 < len(parser.rows) and len(parser.rows[index + 1]) == len(row):
                for label, value in zip(row, parser.rows[index + 1]):
                    put(label, value)
        elif len(row) == 2 and _label(row[0]) in LABELS:
            put(*row)
        elif len(row) == 1 and row[0].casefold() in ("completed", "pending", "failed", "cancelled"):
            # The current official page renders status in its own full-width row.
            put("Transaction Status", row[0])
    if not {"reference", "status", "date", "amount", "receiver_phone", "payer_phone"} <= fields.keys():
        raise ReceiptError("incomplete_bank_response")
    return fields


def settled_amount(fields):
    """Read the actual transferred amount, excluding service fees and VAT."""
    value = fields.get("amount", "").replace(",", "").strip()
    match = re.fullmatch(r"(?:ETB\s*([0-9]+(?:\.[0-9]{1,2})?)|([0-9]+(?:\.[0-9]{1,2})?)\s*(?:Birr|ETB))", value, re.I)
    if not match or not 0 < Fraction(match[1] or match[2]) <= 1000000:
        raise ReceiptError("amount_or_currency_mismatch")
    return match[1] or match[2]


def check_receipt(fields, reference, amount, sender_phone, recipient, now):
    """Apply the owner's receiver-name/last-four policy to bank-issued data."""
    if fields.get("reference", "").upper() != reference:
        raise ReceiptError("reference_mismatch")
    if fields.get("status", "").strip().casefold() != "completed":
        raise ReceiptError("payment_not_completed")
    receiver_name = account_name(recipient.get("recipient_name"))
    if not receiver_name:
        raise ReceiptError("receiver_name_required")
    if account_name(fields.get("receiver_name")) != receiver_name:
        raise ReceiptError("recipient_mismatch")
    receiver_match = phone_match(fields.get("receiver_phone"), recipient["recipient_phone"], suffix_only=True)
    if not receiver_match:
        raise ReceiptError("recipient_mismatch")
    sender_match = phone_match(fields.get("payer_phone"), sender_phone, suffix_only=True)
    if not sender_match:
        raise ReceiptError("sender_mismatch")
    sender_name = account_name(fields.get("payer_name"))
    if sender_match == "name_and_last_four" and not sender_name:
        raise ReceiptError("sender_name_required")
    if Fraction(settled_amount(fields)) != Fraction(amount):
        raise ReceiptError("amount_or_currency_mismatch")
    paid = None
    for fmt in ("%d-%m-%Y %H:%M:%S", "%d/%m/%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            paid = datetime.strptime(fields["date"], fmt).replace(tzinfo=EAT).timestamp()
            break
        except ValueError:
            pass
    if paid is None or not now - 86400 <= paid <= now + 300:
        raise ReceiptError("payment_date_outside_window")
    return {"reference": reference, "sender_phone": phone(sender_phone), "receiver_phone": phone(recipient["recipient_phone"]),
            "sender_name": sender_name, "sender_match": sender_match, "receiver_match": receiver_match,
            "amount": str(Fraction(amount)), "paid_at": paid}
