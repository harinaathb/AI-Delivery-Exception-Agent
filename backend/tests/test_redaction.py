import logging

from app.logging import JsonFormatter, RedactingFilter
from app.redaction import (
    mask_address_line,
    mask_email,
    mask_name,
    mask_phone,
    mask_text,
    phone_hash,
    redact_value,
)


def test_mask_phone_keeps_last_two_digits():
    assert mask_phone("+919876543210") == "**********10"
    assert mask_phone("9876543210") == "********10"
    assert mask_phone(None) == ""


def test_mask_name_and_email():
    assert mask_name("Asha Rao") == "A*** R***"
    assert mask_email("asha.rao@example.com") == "a***@example.com"
    assert mask_email("not-an-email") == ""


def test_mask_address_hides_numbers():
    masked = mask_address_line("Flat 42, 4th Cross, Indiranagar")
    assert "42" not in masked
    assert "Indiranagar" in masked


def test_mask_text_phone_email_key_and_bearer():
    text = "Call +91 98765 43210 or mail asha@example.com, key tms_abcdef1234567890, Authorization: Bearer abc.def"
    masked = mask_text(text)
    assert "98765" not in masked
    assert "asha@example.com" not in masked
    assert "tms_abcdef1234567890" not in masked
    assert "abc.def" not in masked
    assert "10" in masked


def test_redact_value_masks_secret_keys():
    payload = {
        "api_key": "tms_supersecret12345",
        "authorization": "Bearer xyz",
        "password": "hunter2",
        "customer_phone": "+919876543210",
        "customer_name": "Asha Rao",
        "pincode": "560038",
        "awb": "DLV0001",
        "nested": {"line1": "Flat 42, 4th Cross"},
    }
    out = redact_value(payload)
    assert out["api_key"] == "[REDACTED]"
    assert out["authorization"] == "[REDACTED]"
    assert out["password"] == "[REDACTED]"
    assert "98765" not in out["customer_phone"]
    assert "Asha" not in out["customer_name"]
    assert out["pincode"] == "560***"
    assert out["awb"] == "DLV0001"
    assert "42" not in out["nested"]["line1"]


def test_phone_hash_is_keyed_and_stable():
    a = phone_hash("+91 98765 43210", "pepper-1")
    b = phone_hash("9876543210", "pepper-1")
    c = phone_hash("9876543210", "pepper-2")
    assert a == b
    assert a != c
    assert "98765" not in a


def test_logging_filter_and_formatter_redact():
    record = logging.LogRecord(
        "test", logging.INFO, __file__, 1, "calling with key tms_abcdef1234567890 for %s", ("+919876543210",), None
    )
    record.api_key = "tms_abcdef1234567890"
    record.customer_phone = "+919876543210"
    RedactingFilter().filter(record)
    line = JsonFormatter().format(record)
    assert "tms_abcdef1234567890" not in line
    assert "9876543210" not in line
    assert "[REDACTED]" in line
