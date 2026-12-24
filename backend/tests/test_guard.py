from app.agent.guard import contains_forbidden, detect_stop, guard_outbound, safe_fallback
from app.agent.templates import (
    abuse_close,
    ask_address,
    ask_date_alternative,
    ask_day,
    ask_landmark,
    ask_pincode,
    ask_slot,
    clarify,
    confirm_address,
    confirm_prepaid,
    confirm_reattempt,
    confirm_rto,
    could_not_complete,
    done_address,
    done_prepaid,
    done_reattempt,
    done_rto,
    fallback_message,
    injection_refuse,
    no_promise,
    not_serviceable,
    off_topic_redirect,
    opener,
    opt_out_done,
    processing_unverified,
    reminder,
)


def test_detect_stop_accepts_real_opt_outs():
    for text in ["STOP", "stop", "Stop please", "unsubscribe", "bhejna band karo", "मुझे मत भेजो", "நிறுத்துங்கள்"]:
        assert detect_stop(text) is True, text


def test_detect_stop_rejects_ordinary_sentences():
    for text in ["stop wasting my time", "don't stop the delivery", "Please send tomorrow", "kal subah bhejo", ""]:
        assert detect_stop(text) is False, text


def test_output_guard_blocks_forbidden_promises():
    for bad in [
        "We will give you a refund.",
        "I can offer a discount.",
        "Guaranteed delivery tomorrow.",
        "I promise it will come.",
        "आपको छूट मिलेगी।",
        "தள்ளுபடி தருகிறோம்.",
    ]:
        assert contains_forbidden(bad), bad
        assert guard_outbound(bad, "en") == safe_fallback("en")
    assert guard_outbound("Done. The new delivery attempt is set.", "en") == "Done. The new delivery attempt is set."


def test_all_templates_pass_the_output_guard():
    samples = [
        opener(code, "Wakefit", "DLVAWB123456", lang)
        for code in [
            "CUSTOMER_NOT_REACHABLE",
            "ADDRESS_ISSUE",
            "FUTURE_DELIVERY_REQUESTED",
            "CUSTOMER_REFUSED",
            "COD_NOT_READY",
        ]
        for lang in ("en", "hi", "hinglish", "ta")
    ]
    for lang in ("en", "hi", "hinglish", "ta"):
        samples.extend(
            [
                confirm_reattempt("2026-12-23", "morning", lang),
                confirm_address({"line1": "12, MG Road", "landmark": "Metro", "city": "Bengaluru", "pincode": "560038"}, lang),
                confirm_prepaid(lang),
                confirm_rto(lang),
                done_reattempt("2026-12-23", "morning", lang),
                done_address(lang),
                done_prepaid(lang),
                done_rto(lang),
                processing_unverified(lang),
                opt_out_done(lang),
                abuse_close(lang),
                off_topic_redirect(lang, "CUSTOMER_NOT_REACHABLE"),
                no_promise("discount_request", lang),
                injection_refuse(lang),
                clarify(lang, "ADDRESS_ISSUE"),
                ask_slot(lang),
                ask_day(lang),
                ask_pincode(lang, "40002"),
                ask_landmark(lang),
                ask_address(lang),
                not_serviceable(lang, "800012"),
                ask_date_alternative(lang, ["2026-12-23", "2026-12-24"]),
                reminder(lang, "Wakefit", "DLVAWB123456"),
                fallback_message(lang),
                could_not_complete(lang),
            ]
        )
    for text in samples:
        assert not contains_forbidden(text), text
        assert guard_outbound(text) == text
