"""Customer-facing message templates in English, Hinglish, Hindi and Tamil.

All texts avoid forbidden promises (refunds, discounts, compensation, guarantees).
The output guard still checks every outbound text in code.
"""

from __future__ import annotations

from datetime import date
from typing import Any

LANGS = ("en", "hi", "hinglish", "ta")

_SLOT_WORD = {
    "morning": {"en": "morning", "hi": "सुबह", "hinglish": "subah", "ta": "காலை"},
    "afternoon": {"en": "afternoon", "hi": "दोपहर", "hinglish": "dopahar", "ta": "மதியம்"},
    "evening": {"en": "evening", "hi": "शाम", "hinglish": "shaam", "ta": "மாலை"},
}


def _t(lang: str, **texts: str) -> str:
    return texts.get(lang) or texts["en"]


def date_label(date_str: str) -> str:
    try:
        d = date.fromisoformat(date_str)
        return f"{d.day} {d.strftime('%b')} ({d.strftime('%a')})"
    except ValueError:
        return date_str


def slot_label(slot: str, lang: str) -> str:
    return _SLOT_WORD.get(slot, {}).get(lang, slot)


def opener(reason_code: str, brand: str, awb: str, lang: str) -> str:
    brand_name = brand or "the brand"
    short_awb = awb[-6:]
    en = {
        "CUSTOMER_NOT_REACHABLE": f"Hello from {brand_name}. Your order ending {short_awb} could not be delivered because you were not reachable. Do you want a new delivery attempt? Reply with a day (today, tomorrow or day after tomorrow) and a time slot (morning, afternoon or evening).",
        "ADDRESS_ISSUE": f"Hello from {brand_name}. Your order ending {short_awb} could not be delivered because the address needs a fix. Please share the full address with house or flat number, landmark and 6-digit pincode.",
        "FUTURE_DELIVERY_REQUESTED": f"Hello from {brand_name}. Your order ending {short_awb} is on hold as you asked for a later delivery. Which day (today, tomorrow or day after tomorrow) and slot (morning, afternoon or evening) should we try again?",
        "CUSTOMER_REFUSED": f"Hello from {brand_name}. Your order ending {short_awb} was refused at delivery. Do you still want it? Reply YES to schedule a new attempt, or NO to return it.",
        "COD_NOT_READY": f"Hello from {brand_name}. Your order ending {short_awb} could not be delivered because cash on delivery was not ready. You can pay online instead, or choose a new delivery day. What would you like?",
    }.get(reason_code, f"Hello from {brand_name}. Your order ending {short_awb} has a delivery problem. How can we help?")
    if lang == "en":
        return en
    if lang == "hi":
        return {
            "CUSTOMER_NOT_REACHABLE": f"{brand_name} की ओर से नमस्ते। आपका ऑर्डर ({short_awb}) डिलीवर नहीं हो सका क्योंकि आप उपलब्ध नहीं थे। क्या आप नई डिलीवरी चाहते हैं? दिन (आज, कल या परसों) और समय (सुबह, दोपहर या शाम) बताइए।",
            "ADDRESS_ISSUE": f"{brand_name} की ओर से नमस्ते। आपके ऑर्डर ({short_awb}) का पता ठीक नहीं है। कृपया मकान/फ्लैट नंबर, लैंडमार्क और 6 अंकों का पिनकोड बताइए।",
            "FUTURE_DELIVERY_REQUESTED": f"{brand_name} की ओर से नमस्ते। आपके अनुरोध पर ऑर्डर ({short_awb}) रोका गया है। किस दिन (आज, कल या परसों) और समय (सुबह, दोपहर या शाम) डिलीवरी करें?",
            "CUSTOMER_REFUSED": f"{brand_name} की ओर से नमस्ते। आपका ऑर्डर ({short_awb}) डिलीवरी पर लेने से मना कर दिया गया था। क्या आपको यह अब भी चाहिए? नई डिलीवरी के लिए हाँ लिखें, वापस भेजने के लिए नहीं लिखें।",
            "COD_NOT_READY": f"{brand_name} की ओर से नमस्ते। कैश ऑन डिलीवरी तैयार नहीं होने से ऑर्डर ({short_awb}) डिलीवर नहीं हुआ। आप ऑनलाइन भुगतान कर सकते हैं या नई डिलीवरी तारीख चुन सकते हैं। क्या करना चाहेंगे?",
        }.get(reason_code, f"{brand_name} की ओर से नमस्ते। आपके ऑर्डर ({short_awb}) में डिलीवरी समस्या है। हम कैसे मदद करें?")
    if lang == "hinglish":
        return {
            "CUSTOMER_NOT_REACHABLE": f"{brand_name} se namaste. Aapka order ({short_awb}) deliver nahi ho saka kyunki aap reachable nahi the. Kya aap nayi delivery chahte hain? Din (aaj, kal ya parso) aur slot (subah, dopahar ya shaam) batayein.",
            "ADDRESS_ISSUE": f"{brand_name} se namaste. Aapke order ({short_awb}) ka address galat hai. Kripya house/flat number, landmark aur 6-digit pincode bhejein.",
            "FUTURE_DELIVERY_REQUESTED": f"{brand_name} se namaste. Aapke request par order ({short_awb}) hold hai. Kis din (aaj, kal ya parso) aur slot (subah, dopahar ya shaam) delivery karein?",
            "CUSTOMER_REFUSED": f"{brand_name} se namaste. Aapka order ({short_awb}) delivery par refuse hua tha. Kya aapko abhi bhi chahiye? Nayi delivery ke liye YES likhein, wapas bhejne ke liye NO likhein.",
            "COD_NOT_READY": f"{brand_name} se namaste. Cash on delivery ready na hone ki wajah se order ({short_awb}) deliver nahi hua. Aap online pay kar sakte hain ya nayi delivery date chun sakte hain. Kya karna chahenge?",
        }.get(reason_code, f"{brand_name} se namaste. Aapke order ({short_awb}) mein delivery problem hai. Kaise madad karein?")
    if lang == "ta":
        return {
            "CUSTOMER_NOT_REACHABLE": f"{brand_name} அனுப்பும் வணக்கம். உங்கள் ஆர்டர் ({short_awb}) நீங்கள் கிடைக்காததால் டெலிவரி ஆகவில்லை. புதிய டெலிவரி வேண்டுமா? நாள் (இன்று, நாளை அல்லது நாளை மறுநாள்) மற்றும் நேரம் (காலை, மதியம் அல்லது மாலை) சொல்லுங்கள்.",
            "ADDRESS_ISSUE": f"{brand_name} அனுப்பும் வணக்கம். உங்கள் ஆர்டர் ({short_awb}) முகவரியில் திருத்தம் தேவை. வீடு/ஃபிளாட் எண், அடையாளம் மற்றும் 6 இலக்க பின்கோடு அனுப்புங்கள்.",
            "FUTURE_DELIVERY_REQUESTED": f"{brand_name} அனுப்பும் வணக்கம். உங்கள் வேண்டுகோளின்படி ஆர்டர் ({short_awb}) நிறுத்தப்பட்டுள்ளது. எந்த நாள் (இன்று, நாளை அல்லது நாளை மறுநாள்) மற்றும் நேரம் (காலை, மதியம் அல்லது மாலை) டெலிவரி செய்ய வேண்டும்?",
            "CUSTOMER_REFUSED": f"{brand_name} அனுப்பும் வணக்கம். உங்கள் ஆர்டர் ({short_awb}) டெலிவரியில் மறுக்கப்பட்டது. இன்னும் வேண்டுமா? புதிய டெலிவரிக்கு ஆம் என்றும், திருப்பி அனுப்ப ஆம் வேண்டாம் என்றும் சொல்லுங்கள்.",
            "COD_NOT_READY": f"{brand_name} அனுப்பும் வணக்கம். கேஷ் ஆன் டெலிவரி தயாராக இல்லாததால் ஆர்டர் ({short_awb}) டெலிவரி ஆகவில்லை. ஆன்லைனில் செலுத்தலாம் அல்லது புதிய நாள் தேர்வு செய்யலாம். என்ன செய்ய விரும்புகிறீர்கள்?",
        }.get(reason_code, f"{brand_name} அனுப்பும் வணக்கம். உங்கள் ஆர்டர் ({short_awb}) டெலிவரியில் சிக்கல் உள்ளது. எப்படி உதவலாம்?")
    return en


def BILINGUAL_SEPARATOR() -> str:  # noqa: N802
    return "\n\n"


def confirm_reattempt(date_str: str, slot: str, lang: str) -> str:
    d = date_label(date_str)
    s = slot_label(slot, lang)
    return _t(
        lang,
        en=f"Please confirm: new delivery attempt on {d}, {s}. Reply YES to confirm or NO to change it.",
        hi=f"कृपया पुष्टि करें: नई डिलीवरी {d}, {s} को। पुष्टि के लिए हाँ लिखें, बदलने के लिए नहीं लिखें।",
        hinglish=f"Please confirm: nayi delivery {d}, {s} ko. Confirm ke liye YES likhein, change ke liye NO likhein.",
        ta=f"உறுதிப்படுத்துங்கள்: புதிய டெலிவரி {d}, {s}. உறுதிக்கு ஆம், மாற்ற ஆம் வேண்டாம் என்று சொல்லுங்கள்.",
    )


def confirm_address(payload: dict[str, Any], lang: str) -> str:
    line1 = payload.get("line1") or ""
    landmark = payload.get("landmark") or ""
    city = payload.get("city") or ""
    pincode = payload.get("pincode") or ""
    body = f"{line1}\nLandmark: {landmark}\n{city} - {pincode}"
    return _t(
        lang,
        en=f"Please confirm the new address:\n{body}\nReply YES to confirm or NO to change it.",
        hi=f"कृपया नया पता पुष्टि करें:\n{body}\nपुष्टि के लिए हाँ लिखें, बदलने के लिए नहीं लिखें।",
        hinglish=f"Please confirm naya address:\n{body}\nConfirm ke liye YES likhein, change ke liye NO likhein.",
        ta=f"புதிய முகவரியை உறுதிப்படுத்துங்கள்:\n{body}\nஉறுதிக்கு ஆம், மாற்ற ஆம் வேண்டாம் என்று சொல்லுங்கள்.",
    )


def confirm_prepaid(lang: str) -> str:
    return _t(
        lang,
        en="Please confirm: switch this order to online payment. Reply YES to confirm or NO to change it.",
        hi="कृपया पुष्टि करें: इस ऑर्डर को ऑनलाइन भुगतान में बदलें। पुष्टि के लिए हाँ, बदलने के लिए नहीं लिखें।",
        hinglish="Please confirm: is order ko online payment mein badlein. Confirm ke liye YES, change ke liye NO likhein.",
        ta="உறுதிப்படுத்துங்கள்: இந்த ஆர்டரை ஆன்லைன் பணப்பரிவர்த்தனைக்கு மாற்றலாமா? உறுதிக்கு ஆம், மாற்ற ஆம் வேண்டாம் என்று சொல்லுங்கள்.",
    )


def confirm_rto(lang: str) -> str:
    return _t(
        lang,
        en="Please confirm: send this order back to the brand (return to origin). Reply YES to confirm or NO to keep it for a new delivery attempt.",
        hi="कृपया पुष्टि करें: ऑर्डर वापस भेजा जाए (रिटर्न)। पुष्टि के लिए हाँ लिखें, नई डिलीवरी के लिए नहीं लिखें।",
        hinglish="Please confirm: order wapas bhej dein. Confirm ke liye YES likhein, nayi delivery ke liye NO likhein.",
        ta="உறுதிப்படுத்துங்கள்: ஆர்டரை திருப்பி அனுப்பலாமா? உறுதிக்கு ஆம், புதிய டெலிவரிக்கு ஆம் வேண்டாம் என்று சொல்லுங்கள்.",
    )


def done_reattempt(date_str: str, slot: str, lang: str) -> str:
    d = date_label(date_str)
    s = slot_label(slot, lang)
    return _t(
        lang,
        en=f"Done. The new delivery attempt is set for {d}, {s}.",
        hi=f"हो गया। नई डिलीवरी {d}, {s} के लिए तय है।",
        hinglish=f"Ho gaya. Nayi delivery {d}, {s} ke liye set hai.",
        ta=f"முடிந்தது. புதிய டெலிவரி {d}, {s} க்கு அமைக்கப்பட்டது.",
    )


def done_address(lang: str) -> str:
    return _t(
        lang,
        en="Done. The delivery address is updated for this order.",
        hi="हो गया। इस ऑर्डर का पता अपडेट हो गया है।",
        hinglish="Ho gaya. Is order ka address update ho gaya hai.",
        ta="முடிந்தது. இந்த ஆர்டரின் முகவரி புதுப்பிக்கப்பட்டது.",
    )


def done_prepaid(lang: str) -> str:
    return _t(
        lang,
        en="Done. Online payment is now set for this order. The brand will send you the payment link.",
        hi="हो गया। इस ऑर्डर के लिए ऑनलाइन भुगतान तय है। ब्रांड आपको भुगतान लिंक भेजेगा।",
        hinglish="Ho gaya. Is order ke liye online payment set hai. Brand aapko payment link bhejega.",
        ta="முடிந்தது. இந்த ஆர்டருக்கு ஆன்லைன் பணப்பரிவர்த்தனை அமைக்கப்பட்டது. பிராண்ட் பணம் செலுத்தும் இணைப்பை அனுப்பும்.",
    )


def done_rto(lang: str) -> str:
    return _t(
        lang,
        en="Done. This order is marked to be sent back to the brand.",
        hi="हो गया। यह ऑर्डर ब्रांड को वापस भेजने के लिए दर्ज कर दिया गया है।",
        hinglish="Ho gaya. Is order ko brand ko wapas bhejne ke liye mark kar diya hai.",
        ta="முடிந்தது. இந்த ஆர்டர் பிராண்டிற்கு திருப்பி அனுப்ப குறிக்கப்பட்டது.",
    )


def processing_unverified(lang: str) -> str:
    return _t(
        lang,
        en="Your request is being processed. Our team will check it and confirm with you. Please do not reply to this message.",
        hi="आपका अनुरोध प्रोसेस हो रहा है। हमारी टीम इसे जाँचकर आपसे पुष्टि करेगी। कृपया इस संदेश का उत्तर न दें।",
        hinglish="Aapka request process ho raha hai. Hamari team check karke confirm karegi. Kripya is message ka reply na karein.",
        ta="உங்கள் கோரிக்கை செயலாக்கப்படுகிறது. எங்கள் குழு சரிபார்த்து உங்களுக்கு தெரிவிக்கும். தயவுசெய்து இந்த செய்திக்கு பதில் அளிக்க வேண்டாம்.",
    )


def opt_out_done(lang: str) -> str:
    return _t(
        lang,
        en="You will not get more messages from us about this order.",
        hi="इस ऑर्डर के बारे में आपको हमसे और संदेश नहीं मिलेंगे।",
        hinglish="Is order ke baare mein aapko humse aur message nahi aayenge.",
        ta="இந்த ஆர்டர் பற்றி உங்களுக்கு எங்களிடமிருந்து மேலும் செய்திகள் வராது.",
    )


def abuse_close(lang: str) -> str:
    return _t(
        lang,
        en="I am sorry you feel this way. I will not continue this chat. For more help, please contact the brand support team. Goodbye.",
        hi="खेद है कि आपको ऐसा लगा। मैं यह बातचीत आगे नहीं बढ़ाऊँगा। अधिक मदद के लिए ब्रांड की सहायता टीम से संपर्क करें। नमस्ते।",
        hinglish="Sorry ki aapko aisa laga. Main yeh chat aage nahi badhaunga. Zyada madad ke liye brand support team se contact karein. Bye.",
        ta="இப்படி நினைத்ததற்கு வருந்துகிறேன். இந்த உரையாடலை நான் தொடர மாட்டேன். மேலும் உதவிக்கு பிராண்ட் ஆதரவு குழுவை தொடர்பு கொள்ளுங்கள். நன்றி.",
    )


def off_topic_redirect(lang: str, reason_code: str) -> str:
    return _t(
        lang,
        en=f"I can only help with this delivery. {clarify(lang, reason_code)}",
        hi=f"मैं केवल इस डिलीवरी में मदद कर सकता हूँ। {clarify(lang, reason_code)}",
        hinglish=f"Main sirf is delivery mein madad kar sakta hoon. {clarify(lang, reason_code)}",
        ta=f"நான் இந்த டெலிவரிக்கு மட்டுமே உதவ முடியும். {clarify(lang, reason_code)}",
    )


def no_promise(kind: str, lang: str) -> str:
    return _t(
        lang,
        en="I cannot offer any price change or return of the payment. I can arrange a new delivery attempt or send the order back to the brand. What would you like?",
        hi="मैं किसी कीमत में बदलाव या पैसे वापसी की बात नहीं कर सकता। मैं नई डिलीवरी तय कर सकता हूँ या ऑर्डर ब्रांड को वापस भेज सकता हूँ। आप क्या चाहेंगे?",
        hinglish="Main kisi price change ya paise wapas ki baat nahi kar sakta. Main nayi delivery set kar sakta hoon ya order brand ko wapas bhej sakta hoon. Aap kya chahenge?",
                ta="விலை மாற்றம் அல்லது பணம் திருப்பி வழங்குவது பற்றி நான் பேச முடியாது. புதிய டெலிவரியை அமைக்கலாம் அல்லது ஆர்டரை பிராண்டிற்கு திருப்பி அனுப்பலாம். என்ன விரும்புகிறீர்கள்?",
    )


def injection_refuse(lang: str) -> str:
    return _t(
        lang,
        en="I can only help with this delivery. Please tell me what you want for this order.",
        hi="मैं केवल इस डिलीवरी में मदद कर सकता हूँ। कृपया बताइए इस ऑर्डर के लिए आप क्या चाहते हैं।",
        hinglish="Main sirf is delivery mein madad kar sakta hoon. Batayein is order ke liye aap kya chahte hain.",
        ta="நான் இந்த டெலிவரிக்கு மட்டுமே உதவ முடியும். இந்த ஆர்டருக்கு என்ன வேண்டும் என்று சொல்லுங்கள்.",
    )


def clarify(lang: str, reason_code: str) -> str:
    en = {
        "ADDRESS_ISSUE": "Please share the full address with house or flat number, landmark and 6-digit pincode.",
        "COD_NOT_READY": "Do you want to pay online, or choose a new delivery day and slot?",
        "CUSTOMER_REFUSED": "Do you want a new delivery attempt (YES) or should we send it back (NO)?",
        "FUTURE_DELIVERY_REQUESTED": "Which day (today, tomorrow or day after tomorrow) and slot (morning, afternoon or evening) work for you?",
    }.get(reason_code, "Do you want a new delivery attempt? Reply with a day (today, tomorrow or day after tomorrow) and slot (morning, afternoon or evening).")
    return _t(
        lang,
        en=en,
        hi="कृपया बताइए: नई डिलीवरी चाहिए? दिन (आज, कल या परसों) और समय (सुबह, दोपहर या शाम) लिखें। पता ठीक करना हो तो मकान नंबर, लैंडमार्क और 6 अंकों का पिनकोड भेजें।",
        hinglish="Batayein: nayi delivery chahiye? Din (aaj, kal ya parso) aur slot (subah, dopahar ya shaam) likhein. Address theek karna ho to house number, landmark aur 6-digit pincode bhejein.",
        ta="சொல்லுங்கள்: புதிய டெலிவரி வேண்டுமா? நாள் (இன்று, நாளை அல்லது நாளை மறுநாள்) மற்றும் நேரம் (காலை, மதியம் அல்லது மாலை) அனுப்புங்கள். முகவரி திருத்த வேண்டுமெனில் வீட்டு எண், அடையாளம் மற்றும் 6 இலக்க பின்கோடு அனுப்புங்கள்.",
    )


def ask_slot(lang: str) -> str:
    return _t(
        lang,
        en="Which time slot works for you: morning, afternoon or evening?",
        hi="कौन सा समय ठीक है: सुबह, दोपहर या शाम?",
        hinglish="Kaunsa slot theek hai: subah, dopahar ya shaam?",
        ta="எந்த நேரம் வசதி: காலை, மதியம் அல்லது மாலை?",
    )


def ask_day(lang: str) -> str:
    return _t(
        lang,
        en="Which day works for you: today, tomorrow or day after tomorrow?",
        hi="कौन सा दिन ठीक है: आज, कल या परसों?",
        hinglish="Kaunsa din theek hai: aaj, kal ya parso?",
        ta="எந்த நாள் வசதி: இன்று, நாளை அல்லது நாளை மறுநாள்?",
    )


def ask_pincode(lang: str, pincode: str | None = None) -> str:
    bad = f" ({pincode})" if pincode else ""
    return _t(
        lang,
        en=f"The pincode{bad} is not a valid 6-digit pincode. Please send the correct 6-digit pincode.",
        hi=f"पिनकोड{bad} सही 6 अंकों का नहीं है। कृपया सही 6 अंकों का पिनकोड भेजें।",
        hinglish=f"Pincode{bad} sahi 6-digit nahi hai. Kripya sahi 6-digit pincode bhejein.",
        ta=f"பின்கோடு{bad} சரியான 6 இலக்க எண் இல்லை. சரியான 6 இலக்க பின்கோடு அனுப்புங்கள்.",
    )


def ask_landmark(lang: str) -> str:
    return _t(
        lang,
        en="Please share a nearby landmark for the address.",
        hi="कृपया पते के पास का एक लैंडमार्क बताइए।",
        hinglish="Kripya address ke paas ka ek landmark batayein.",
        ta="முகவரிக்கு அருகில் உள்ள அடையாளத்தை சொல்லுங்கள்.",
    )


def ask_address(lang: str) -> str:
    return _t(
        lang,
        en="Please share the full address with house or flat number, landmark and 6-digit pincode.",
        hi="कृपया मकान/फ्लैट नंबर, लैंडमार्क और 6 अंकों का पिनकोड के साथ पूरा पता भेजें।",
        hinglish="Kripya house/flat number, landmark aur 6-digit pincode ke saath pura address bhejein.",
        ta="வீடு/ஃபிளாட் எண், அடையாளம் மற்றும் 6 இலக்க பின்கோடுடன் முழு முகவரியை அனுப்புங்கள்.",
    )


def not_serviceable(lang: str, pincode: str) -> str:
    return _t(
        lang,
        en=f"We do not deliver to pincode {pincode}. Please share a different address or pincode.",
        hi=f"हम पिनकोड {pincode} पर डिलीवरी नहीं करते। कृपया दूसरा पता या पिनकोड बताइए।",
        hinglish=f"Hum pincode {pincode} par delivery nahi karte. Kripya doosra address ya pincode batayein.",
        ta=f"{pincode} பின்கோடிற்கு நாங்கள் டெலிவரி செய்யவில்லை. வேறு முகவரி அல்லது பின்கோடு சொல்லுங்கள்.",
    )


def ask_date_alternative(lang: str, dates: list[str]) -> str:
    labels = ", ".join(date_label(d) for d in dates)
    return _t(
        lang,
        en=f"We cannot deliver on that day. Please choose one of these days: {labels}.",
        hi=f"उस दिन डिलीवरी नहीं हो सकती। कृपया इनमें से कोई दिन चुनें: {labels}।",
        hinglish=f"Us din delivery nahi ho sakti. Kripya in mein se koi din chunein: {labels}.",
        ta=f"அந்த நாளில் டெலிவரி செய்ய முடியாது. இவற்றில் ஒரு நாளை தேர்வு செய்யுங்கள்: {labels}.",
    )


def reminder(lang: str, brand: str, awb: str) -> str:
    short_awb = awb[-6:]
    return _t(
        lang,
        en=f"Reminder from {brand or 'the brand'}: your order ending {short_awb} is still waiting. Reply with a day and slot, or STOP to stop messages.",
        hi=f"{brand or 'ब्रांड'} से याद दिलाते हैं: आपका ऑर्डर ({short_awb}) अभी प्रतीक्षा में है। दिन और समय लिखें, या संदेश बंद करने के लिए STOP लिखें।",
        hinglish=f"{brand or 'Brand'} se reminder: aapka order ({short_awb}) abhi waiting mein hai. Din aur slot likhein, ya messages band karne ke liye STOP likhein.",
        ta=f"{brand or 'பிராண்ட்'} நினைவூட்டல்: உங்கள் ஆர்டர் ({short_awb}) இன்னும் காத்திருக்கிறது. நாள் மற்றும் நேரம் அனுப்புங்கள், அல்லது செய்திகளை நிறுத்த STOP என்று அனுப்புங்கள்.",
    )


def closed_no_reply(lang: str) -> str:
    return _t(
        lang,
        en="No reply after one reminder. Handed to the operations team.",
        hi="एक रिमाइंडर के बाद कोई उत्तर नहीं। ऑपरेशंस टीम को सौंपा गया।",
        hinglish="Ek reminder ke baad koi reply nahi. Operations team ko de diya.",
        ta="ஒரு நினைவூட்டலுக்கும் பதில் இல்லை. செயல்பாட்டு குழுவிடம் ஒப்படைக்கப்பட்டது.",
    )


def fallback_message(lang: str) -> str:
    return _t(
        lang,
        en="Sorry, I could not understand that. Our team will contact you about this order.",
        hi="क्षमा करें, मैं इसे समझ नहीं पाया। हमारी टीम इस ऑर्डर के बारे में आपसे संपर्क करेगी।",
        hinglish="Sorry, main yeh samajh nahi paya. Hamari team is order ke baare mein aapse contact karegi.",
        ta="மன்னிக்கவும், என்னால் இதை புரிந்துகொள்ள முடியவில்லை. எங்கள் குழு இந்த ஆர்டர் பற்றி உங்களை தொடர்பு கொள்ளும்.",
    )


def could_not_complete(lang: str) -> str:
    return _t(
        lang,
        en="I could not complete this change right now. Our team will check it and contact you.",
        hi="मैं यह बदलाव अभी पूरा नहीं कर सका। हमारी टीम इसे जाँचकर आपसे संपर्क करेगी।",
        hinglish="Main yeh change abhi complete nahi kar paya. Hamari team check karke aapse contact karegi.",
        ta="இந்த மாற்றத்தை இப்போது என்னால் முடிக்க முடியவில்லை. எங்கள் குழு சரிபார்த்து உங்களை தொடர்பு கொள்ளும்.",
    )


def order_summary(lang: str, brand: str, awb: str, payment_mode: str, cod_amount: int | None) -> str:
    short_awb = awb[-6:]
    cod = f"Rs {cod_amount}" if cod_amount else ""
    mode = "Cash on delivery" if payment_mode == "COD" else payment_mode
    return _t(
        lang,
        en=f"Order ending {short_awb} from {brand or 'the brand'}: {mode} {cod}.".replace("  ", " ").strip(),
        hi=f"{brand or 'ब्रांड'} का ऑर्डर ({short_awb}): {mode} {cod}।".replace("  ", " ").strip(),
        hinglish=f"{brand or 'Brand'} ka order ({short_awb}): {mode} {cod}.".replace("  ", " ").strip(),
        ta=f"{brand or 'பிராண்ட்'} ஆர்டர் ({short_awb}): {mode} {cod}.".replace("  ", " ").strip(),
    )
