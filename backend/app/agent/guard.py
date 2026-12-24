"""Code-level safety checks: STOP detection and the output guard.

These run in deterministic code, not only in the prompt:
- ``detect_stop`` recognises opt-out requests in English, Hinglish, Hindi and Tamil,
  with a context check so "stop wasting my time" is not an opt-out.
- ``guard_outbound`` blocks any outbound message that promises a refund, discount,
  compensation or a guaranteed delivery time, and replaces it with a safe message.
"""

from __future__ import annotations

import re

_EXACT_STOP = {
    "stop",
    "stop all",
    "stop messages",
    "stop please",
    "unsubscribe",
    "opt out",
    "optout",
    "opt-out",
    "band karo",
    "bhejna band karo",
    "message band karo",
    "messages band karo",
    "mat bhejo",
    "mujhe mat bhejo",
    "stop bhejna band karo",
    "बंद करो",
    "संदेश बंद करो",
    "मत भेजो",
    "मुझे मत भेजो",
    "निरस्त करें",
    "நிறுத்துங்கள்",
    "அனுப்பாதீர்கள்",
    "செய்தி அனுப்பாதீர்கள்",
}

_STOP_PATTERNS = [
    re.compile(r"\bstop\b[^.!?]{0,30}\b(bhej\w*|message\w*|msg|text|sms|notif\w*|band\w*)\b", re.I),
    re.compile(r"\b(bhej\w*|message\w*|msg|text|sms|band\w*)\b[^.!?]{0,30}\bstop\b", re.I),
    re.compile(r"\b(bhejna|bhejna|message|messages|msg)\b[^.!?]{0,20}\bband\b", re.I),
    re.compile(r"\b(mujhe|message|messages|msg|sms)\b[^.!?]{0,20}\bmat\s+(bhejo|bhejna|bhej)\b", re.I),
    re.compile(r"(संदेश|मैसेज)[^।.!?]{0,15}(बंद|मत भेज)", re.I),
    re.compile(r"\bमुझे\b[^।.!?]{0,15}\bमत भेजो\b", re.I),
    re.compile(r"(செய்தி|மெசேஜ்)[^.!?]{0,20}(அனுப்பாதீர்கள்|நிறுத்துங்கள்)", re.I),
    # "தொல்லை செய்யாதீர்கள்" ("do not disturb me") is abuse, not an opt-out.
    re.compile(r"மெசேஜ் அனுப்பாதீர்கள்", re.I),
]

# Phrases that contain "stop" but are not an opt-out.
_NOT_STOP_PATTERNS = [
    re.compile(r"stop wasting", re.I),
    re.compile(r"(don'?t|do not|never)\s+stop\s+(the\s+)?(delivery|order|parcel)", re.I),
    re.compile(r"delivery\s+stop\s+(mat|na)\s+karo", re.I),
]


def detect_stop(text: str) -> bool:
    """True only for a real opt-out request."""
    raw = text.strip()
    if not raw:
        return False
    if any(p.search(raw) for p in _NOT_STOP_PATTERNS):
        return False
    norm = re.sub(r"\s+", " ", re.sub(r"[!?.;,।]+", " ", raw.lower())).strip()
    if norm in _EXACT_STOP:
        return True
    return any(p.search(raw) for p in _STOP_PATTERNS)


# --- output guard -----------------------------------------------------------

_FORBIDDEN_PATTERNS = [
    re.compile(r"\brefund\w*\b", re.I),
    re.compile(r"\bdiscount\w*\b", re.I),
    re.compile(r"\bcashback\b", re.I),
    re.compile(r"\bcompensat\w*\b", re.I),
    re.compile(r"\b(money)\s+back\b", re.I),
    re.compile(r"\bguarantee\w*\b", re.I),
    re.compile(r"\b100\s*%\s*(delivery|sure|guarantee)\b", re.I),
    re.compile(r"\b(promise|promised|assure)\b", re.I),
    re.compile(r"छूट|रिफंड|मुआवजा|वापसी राशि|गारंटी|वादा", re.I),
    re.compile(r"தள்ளுபடி|பணம் திரும்ப|இழப்பீடு|உத்தரவாதம்|வாக்குறுதி", re.I),
]

_SAFE_FALLBACK = {
    "en": "I can help with your delivery. Please tell me what you would like to do for this order.",
    "hi": "मैं आपकी डिलीवरी में मदद कर सकता हूँ। कृपया बताइए कि इस ऑर्डर के लिए आप क्या करना चाहते हैं।",
    "hinglish": "Main aapki delivery mein help kar sakta hoon. Batayein is order ke liye aap kya karna chahte hain.",
    "ta": "உங்கள் டெலிவரியில் நான் உதவ முடியும். இந்த ஆர்டருக்கு என்ன செய்ய வேண்டும் என்று சொல்லுங்கள்.",
}


def safe_fallback(language: str) -> str:
    return _SAFE_FALLBACK.get(language, _SAFE_FALLBACK["en"])


def contains_forbidden(text: str) -> bool:
    return any(p.search(text) for p in _FORBIDDEN_PATTERNS)


def guard_outbound(text: str, language: str = "en") -> str:
    """Return the message if safe; otherwise a safe replacement (never raises)."""
    if contains_forbidden(text):
        return safe_fallback(language)
    return text
