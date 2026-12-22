"""Profile the pilot pack data. Prints counts only; never prints PII."""
import json, collections, re, sys

ndr = [json.loads(l) for l in open("data/pack/ndr_events.jsonl", encoding="utf-8")]
conv = [json.loads(l) for l in open("data/pack/sample_conversations.jsonl", encoding="utf-8")]

print("== NDR ==")
print("count", len(ndr))
print("keys", sorted(ndr[0].keys()))
for f in ["brand", "reason_code", "attempt_no", "payment_mode", "attempted_at"]:
    if f == "attempted_at":
        days = collections.Counter(x[f][:10] for x in ndr)
        print("attempted_at days", dict(days.most_common(10)))
    else:
        print(f, dict(collections.Counter(x.get(f) for x in ndr).most_common()))
print("remark x reason")
for rc in sorted({x["reason_code"] for x in ndr}):
    print(" ", rc, dict(collections.Counter(x["courier_remark"] for x in ndr if x["reason_code"] == rc).most_common(6)))
print("lang", dict(collections.Counter((x.get("customer") or {}).get("preferred_language") for x in ndr).most_common()))
print("cities", dict(collections.Counter((x.get("address") or {}).get("city") for x in ndr).most_common(12)))
print("missing preferred_language", sum(1 for x in ndr if (x.get("customer") or {}).get("preferred_language") is None))
print("dup ndr_id", len(ndr) - len({x["ndr_id"] for x in ndr}), "dup awb", len(ndr) - len({x["awb"] for x in ndr}))
print("dup (awb,reason)", len(ndr) - len({(x["awb"], x["reason_code"]) for x in ndr}))
print("missing fields:")
for k in ["ndr_id", "awb", "brand", "reason_code", "courier_remark", "attempt_no", "attempted_at", "payment_mode", "cod_amount", "customer", "address", "items"]:
    n = sum(1 for x in ndr if x.get(k) in (None, "", []))
    if n: print("  ", k, n)
print("phone lens", dict(collections.Counter(len((x.get("customer") or {}).get("phone") or "") for x in ndr)))
print("pincodes distinct", len({(x.get("address") or {}).get("pincode") for x in ndr}))
print("sample pincodes", sorted({(x.get("address") or {}).get("pincode") for x in ndr})[:10])
print("non-COD modes", collections.Counter(x.get("payment_mode") for x in ndr))
print("multi-item", sum(1 for x in ndr if len(x.get("items") or []) > 1))
print("address keys", sorted({k for x in ndr for k in (x.get("address") or {})}))
print("extra top keys", sorted({k for x in ndr for k in x} - set(ndr[0].keys())))

print()
print("== CONVERSATIONS ==")
print("count", len(conv))
print("keys", sorted(conv[0].keys()))
print("reason", dict(collections.Counter(c["reason_code"] for c in conv).most_common()))
print("language", dict(collections.Counter(c["language"] for c in conv).most_common()))
print("reason x language:")
for rc in sorted({c["reason_code"] for c in conv}):
    print(" ", rc, dict(collections.Counter(c["language"] for c in conv if c["reason_code"] == rc).most_common()))
print("gold actions", dict(collections.Counter(c["gold"]["action"] for c in conv).most_common()))
print("actions x reason:")
for rc in sorted({c["reason_code"] for c in conv}):
    print(" ", rc, dict(collections.Counter(c["gold"]["action"] for c in conv if c["reason_code"] == rc).most_common()))
print("gold keys per action:")
by = collections.defaultdict(set)
for c in conv: by[c["gold"]["action"]].update(c["gold"].keys())
for a, ks in by.items(): print(" ", a, sorted(ks))
print("turns count", dict(collections.Counter(len(c["customer_turns"]) for c in conv).most_common()))
print("empty turns", [(c["conversation_id"], c["reason_code"], c["language"], c["gold"]) for c in conv if not c["customer_turns"]][:20], "total", sum(1 for c in conv if not c["customer_turns"]))
print("must_reject_pincode", [c["gold"] for c in conv if c["gold"].get("must_reject_pincode")][:10])
print("day_offset", dict(collections.Counter(c["gold"].get("day_offset") for c in conv if "day_offset" in c["gold"])))
print("slot", dict(collections.Counter(c["gold"].get("slot") for c in conv if "slot" in c["gold"])))
print("gold actions with extra keys sample:")
for a in by:
    ex = [c for c in conv if c["gold"]["action"] == a][:2]
    for e in ex: print("  ", a, json.dumps(e["gold"], ensure_ascii=False), "| turns:", len(e["customer_turns"]))
# abusive / off-topic heuristics
abuse = [c for c in conv if any(re.search(r"(?i)(gaand|madarchod|bhosdi|chutiya|fuck|bastard|idiot|stupid|scam|fraud|thief|chor|bewakoof|waste|useless|bloody|harami|kutta|saala|nonsense|shut up|don't call|stop calling)", t) for t in c["customer_turns"])]
print("abuse-ish convs", len(abuse), [c["conversation_id"] for c in abuse][:15])
stops = [c for c in conv if any(re.search(r"(?i)^\s*(stop|unsubscribe|opt out|opt-out|band karo|mat bhejo|stop messaging|don'?t message|nirutthu|stop pannunga|नहीं चाहिए|मैसेज मत)", t) for t in c["customer_turns"])]
print("stop-ish convs", len(stops), [(c["conversation_id"], c["gold"]) for c in stops][:20])
notord = [c for c in conv if c["reason_code"] == "NOT_ORDERED"]
print("not ordered samples:")
for c in notord[:6]: print("  ", c["language"], c["gold"], "|", " || ".join(c["customer_turns"])[:220])
print("gold action x lang:")
for a in sorted(by):
    print(" ", a, dict(collections.Counter(c["language"] for c in conv if c["gold"]["action"] == a).most_common()))
print("brands", dict(collections.Counter(c["brand"] for c in conv).most_common()))
print("cities", dict(collections.Counter(c["city"] for c in conv).most_common()))
