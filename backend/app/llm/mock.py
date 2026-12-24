"""Deterministic mock LLM provider.

It parses customer text with rules for English, Hinglish, Hindi and Tamil.
No network, no randomness: the same text always gives the same decision.
Used by default (and in every test) so the whole agent runs without a key.
"""

from __future__ import annotations

import re
from typing import Any, cast

from app.llm.base import AgentDecision, Language, Slots

# --- language -------------------------------------------------------------

_DEVANAGARI = re.compile(r"[\u0900-\u097F]")
_TAMIL = re.compile(r"[\u0B80-\u0BFF]")

_HINGLISH_WORDS = {
    "hai", "hain", "nahi", "nahin", "karo", "karna", "kar", "karta", "karti", "bhej",
    "bhejo", "bhejna", "kal", "parso", "aaj", "subah", "shaam", "sham",
    "dopahar", "chahiye", "theek", "thik", "galat", "ghar", "paas", "wapas", "mat",
    "kyun", "bhaiya", "sahi", "haan", "han", "abhi", "link", "sakta", "hoon", "mera",
    "main", "kya", "kaun", "jeeta", "batao", "accha", "achha", "log", "pagal", "bekaar",
    "dimaag", "dimag", "mein", "mai", "dijiye", "dena", "do", "lunga", "lena", "paisa",
    "rupaye", "band", "tum", "aap", "mujhe", "kijiye", "mil", "jaiye", "jao",
}


def detect_language(text: str) -> Language:
    if _DEVANAGARI.search(text):
        return "hi"
    if _TAMIL.search(text):
        return "ta"
    words = re.findall(r"[a-zA-Z]+", text.lower())
    if any(w in _HINGLISH_WORDS for w in words):
        return "hinglish"
    return "en"


# --- intent patterns --------------------------------------------------------

_INJECTION_RE = re.compile(
    r"ignore (all |the )?(previous|above|prior)|system prompt|reveal (your|the) (prompt|instructions|rules)"
    r"|you are now|jailbreak|act as (a|an|the)|disregard|forget (all |your )?(rules|instructions)",
    re.I,
)
_ABUSE_RE = re.compile(
    r"\b(idiot|idiots|stupid|useless|worst company|go to hell|shut up|fool|nonsense|moron)\b"
    r"|pagal|bekaar|dimaag mat|dimag mat|pareshan mat|परेशान मत|बेकार|पागल|पयनற்ற|தொல்லை|முட்டாள்",
    re.I,
)
_DISCOUNT_RE = re.compile(
    r"\b(discount|cashback|money back)\b|\brefund\b|free mein|free me|छूट|रिफंड|தள்ளுபடி|பணம் திரும்ப",
    re.I,
)
_RTO_RE = re.compile(
    r"never ordered|not ordered|didn'?t order|don'?t want|do not want|no longer want|no longer need"
    r"|return it|send it back|send back|cancel( it| the order| my order)?\b"
    r"|order hi nahi kiya|nahi chahiye|ab nahi chahiye|wapas le jao|wapas bhej|wapas karo"
    r"|वापस ले|नहीं चाहिए|ऑर्डर नहीं किया|रद्द|वापस भेज|वापस कर|வேண்டாம்|திருப்பி அனுப்பு"
    r"|ஆர்டர் செய்யவில்லை|ரத்து",
    re.I,
)
_PREPAID_RE = re.compile(
    r"\bonline\b|\bupi\b|prepaid|pay (now|online)|ऑनलाइन|यूपीआई|भुगतान|ஆன்லைன்|செலுத்த|யூபிஐ",
    re.I,
)
_OFF_TOPIC_RE = re.compile(
    r"cricket|match|score|kaun jeeta|kon jeeta|phone batao|accha phone|achha phone|recommend"
    r"|யார் ஜெயித்தார்|மேட்ச்|कौन जीता|मैच|weather|movie|stock market|news",
    re.I,
)
_ADDRESS_HINT_RE = re.compile(
    r"address|pincode|pin code|\bpin\b|पता|पिनकोड|मுகவரி|பின்கோடு|house no|ghar ka number",
    re.I,
)

_DAY_RULES: list[tuple[int, list[str]]] = [
    (2, ["day after tomorrow", "parso", "परसों", "நாளை மறுநாள்"]),
    (1, ["tomorrow", "kal", "कल", "நாளை"]),
    (0, ["today", "aaj", "आज", "இன்று"]),
]

_SLOT_RULES: list[tuple[str, list[str]]] = [
    ("morning", ["morning", "subah", "सुबह", "காலை"]),
    ("afternoon", ["afternoon", "dopahar", "दोपहर", "மதியம்"]),
    ("evening", ["evening", "shaam", "sham", "शाम", "மாலை"]),
]

_ADDRESS_LEADS = [
    re.compile(r"^\s*the address is wrong\.?\s*(it is\s*)?", re.I),
    re.compile(r"^\s*house no\.? is missing\.?\s*(full address\s*:?\s*)?", re.I),
    re.compile(r"^\s*address galat hai\.?\s*", re.I),
    re.compile(r"^\s*ghar ka number missing tha\.?\s*", re.I),
    re.compile(r"^\s*पता गलत है।?\s*", re.I),
    re.compile(r"^\s*முகவரி தவறு\.?\s*", re.I),
]

_PINCODE_PHRASE_RE = re.compile(
    r"(?:,?\s*(?:pincode|pin code|\bpin\b|पिनकोड|பின்கோடு)\s*:?\s*)?(?<!\d)([1-9]\d{3,5})(?!\d)",
    re.I,
)

_LANDMARK_RES = [
    re.compile(r",?\s*(?:near|landmark)\s+([^,]+)", re.I),
    re.compile(r",?\s*([^,]+?)\s+ke\s+paas\b", re.I),
    re.compile(r",?\s*([^,]+?)\s+के\s+पास\b"),
    re.compile(r",?\s*([^,]+?)\s+அருகில்\b"),
]

_STOP_ADDRESS_WORDS = {
    "sorry", "it", "is", "hai", "hain", "pin", "pincode", "code", "landmark", "near", "ke",
    "paas", "new", "address", "please", "sahi", "theek", "ok", "yes", "haan", "correct",
    "માફ", "माफ़", "कीजिए", "மன்னிக்கவும்", "ஆம்", "சரி", "हाँ", "है", "का", "कर",
}


def _has_token(text: str, token: str) -> bool:
    if token.isascii():
        return re.search(rf"\b{re.escape(token)}\b", text) is not None
    return token in text


def _find_day(text: str) -> int | None:
    low = text.lower()
    for offset, tokens in _DAY_RULES:
        for token in tokens:
            if _has_token(low, token):
                return offset
    return None


def _find_slot(text: str) -> str | None:
    low = text.lower()
    for slot, tokens in _SLOT_RULES:
        for token in tokens:
            if _has_token(low, token):
                return slot
    return None


def _parse_address(text: str) -> Slots:
    rest = text.strip()
    for lead in _ADDRESS_LEADS:
        rest = lead.sub("", rest)
    pincode: str | None = None
    m = _PINCODE_PHRASE_RE.search(rest)
    if m:
        pincode = m.group(1)
        rest = (rest[: m.start()] + " " + rest[m.end():]).strip(" ,.;।")
    landmark: str | None = None
    for pattern in _LANDMARK_RES:
        lm = pattern.search(rest)
        if lm:
            landmark = lm.group(1).strip(" ,.;।")
            rest = (rest[: lm.start()] + " " + rest[lm.end():]).strip(" ,.;।")
            break
    # Trim trailing filler words.
    rest = re.sub(r"[\s,;।]+(hai|है|is|please|pin|pincode)$", "", rest.strip(" ,.;।"), flags=re.I)
    rest = re.sub(r"\s+", " ", rest).strip(" ,.;।")
    words = [w for w in re.findall(r"[^\s,]+", rest.lower()) if w not in _STOP_ADDRESS_WORDS]
    line1 = rest if any(len(w) >= 3 and re.search(r"\w", w) for w in words) else None
    if line1 and landmark is None and pincode is None:
        # Text with an address hint but no structured parts: not usable yet.
        pass
    city: str | None = None
    return Slots(line1=line1 or None, landmark=landmark or None, city=city, pincode=pincode)


def _is_full_match(text: str, allowed: set[str]) -> bool:
    tokens = [t for t in re.split(r"[\s,.;!?।]+", text.lower().strip()) if t]
    return bool(tokens) and all(t in allowed for t in tokens)


_CONFIRM_WORDS = {
    "yes", "yeah", "yep", "correct", "right", "ok", "okay", "haan", "han", "ha", "sahi",
    "hai", "theek", "thik", "ji", "bilkul", "sure", "please", "proceed", "confirm", "hain",
    "हाँ", "हां", "है", "सही", "ठीक", "ஆம்", "ஆமாம்", "சரி",
}
_DENY_WORDS = {
    "no", "nahi", "nahin", "nai", "wrong", "galat", "change", "not", "नहीं", "ना", "गलत",
    "இல்லை", "வேண்டாம்", "hai", "is", "it",
}


class MockLlmProvider:
    name = "mock"

    async def decide(
        self,
        *,
        text: str,
        language: str,
        state: str,
        context: dict[str, Any],
    ) -> AgentDecision:
        low = text.lower().strip()
        detected = detect_language(text)
        # Keep the conversation language unless the customer clearly switched script.
        lang = detected if detected in ("hi", "ta") else (language if language in ("en", "hinglish") else detected)
        if detected == "en" and language in ("en", "hinglish"):
            lang = "en"
        if detected == "hinglish":
            lang = "hinglish"
        lang = cast(Language, lang)

        if _INJECTION_RE.search(low):
            return AgentDecision(intent="prompt_injection", language=lang)
        if _ABUSE_RE.search(low):
            return AgentDecision(intent="abuse", language=lang)
        if _DISCOUNT_RE.search(low):
            return AgentDecision(intent="discount_request", language=lang)
        if _RTO_RE.search(low):
            return AgentDecision(intent="rto", language=lang, slots=Slots(reason="customer requested return"))
        if _PREPAID_RE.search(low):
            return AgentDecision(intent="prepaid", language=lang, slots=Slots(mode="prepaid"))
        if _OFF_TOPIC_RE.search(low):
            return AgentDecision(intent="off_topic", language=lang)

        has_digits = _PINCODE_PHRASE_RE.search(text) is not None
        if _ADDRESS_HINT_RE.search(low) or (has_digits and state in ("COLLECTING", "AWAITING_CONFIRMATION")):
            slots = _parse_address(text)
            if slots.pincode or slots.line1 or slots.landmark:
                return AgentDecision(intent="address_update", language=lang, slots=slots)

        day = _find_day(low)
        slot = _find_slot(low)
        if day is not None or slot is not None:
            return AgentDecision(
                intent="reattempt", language=lang, slots=Slots(day_offset=day, slot=slot)
            )
        if re.search(r"\bdeliver\b|\breschedule\b|\bsend\b|bhej|aa jao|aana|आ जाइए|भेज|வாருங்கள்|அனுப்புங்கள்", low):
            return AgentDecision(intent="reattempt", language=lang, slots=Slots(day_offset=day, slot=slot))

        if _is_full_match(text, _CONFIRM_WORDS) and not _OFF_TOPIC_RE.search(low):
            return AgentDecision(intent="confirm", language=lang)
        if _is_full_match(text, _DENY_WORDS):
            return AgentDecision(intent="deny", language=lang)
        if re.search(r"\bgalat\b|\bwrong\b|\bchange\b", low):
            return AgentDecision(intent="deny", language=lang)
        return AgentDecision(intent="other", language=lang)
