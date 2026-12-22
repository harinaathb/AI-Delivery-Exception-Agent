"""Probe the TMS sandbox and print response shapes. Never prints the API key."""
import json, os, sys, time, urllib.request, urllib.error

BASE = os.environ.get("TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net")
KEY = os.environ.get("TMS_API_KEY") or ""
if not KEY:
    print("TMS_API_KEY not set"); sys.exit(1)

def call(method, path, body=None, headers=None, tries=4):
    h = {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"}
    h.update(headers or {})
    data = json.dumps(body).encode() if body is not None else None
    for i in range(tries):
        req = urllib.request.Request(BASE + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                txt = r.read().decode()
                try: js = json.loads(txt)
                except Exception: js = txt[:300]
                return r.status, dict(r.headers), js
        except urllib.error.HTTPError as e:
            txt = e.read().decode()
            try: js = json.loads(txt)
            except Exception: js = txt[:300]
            ra = e.headers.get("Retry-After")
            print(f"  [{method} {path}] HTTP {e.code} Retry-After={ra} body={str(js)[:200]}")
            if e.code >= 500 or e.code == 429:
                time.sleep(float(ra or (1.5 ** i)))
                continue
            return e.code, dict(e.headers), js
    return None, {}, None

def show(tag, res, cut=1800):
    st, hd, js = res
    print(f"\n### {tag} -> status={st}")
    if st is None: return
    interesting = {k: v for k, v in hd.items() if k.lower() in ("retry-after", "x-ratelimit-remaining", "x-request-id", "ratelimit-remaining", "x-ratelimit-limit")}
    if interesting: print("headers:", interesting)
    s = json.dumps(js, ensure_ascii=False)
    print(s[:cut])

st, hd, page = call("GET", "/v1/ndr?status=open&page=1&per_page=3")
print("### GET /v1/ndr?status=open&page=1&per_page=3 ->", st)
print("top keys:", sorted(page.keys()) if isinstance(page, dict) else type(page))
print("pagination fields:", {k: v for k, v in page.items() if k not in ("data", "items", "events", "results", "ndr_events")} if isinstance(page, dict) else None)
items = None
if isinstance(page, dict):
    for k in ("data", "items", "events", "results", "ndr_events"):
        if isinstance(page.get(k), list): items = page[k]; print("list key:", k, "len", len(items)); break
if items:
    print("item keys:", sorted(items[0].keys()))
    print("item sample:", json.dumps(items[0], ensure_ascii=False)[:1500])
    awb = items[0]["awb"]
else:
    awb = None

res = call("GET", f"/v1/ndr?awb={awb}&status=open") if awb else None
if res: show(f"GET /v1/ndr?awb={awb}", res, 1200)
show(f"GET /v1/shipments/{awb}", call("GET", f"/v1/shipments/{awb}"), 2200)
show("GET /v1/pincodes/560038", call("GET", "/v1/pincodes/560038"), 600)
show("GET /v1/pincodes/999999", call("GET", "/v1/pincodes/999999"), 600)
show("GET /v1/pincodes/110001", call("GET", "/v1/pincodes/110001"), 600)
show("GET /v1/pincodes/600001", call("GET", "/v1/pincodes/600001"), 600)

# create a fresh NDR to test writes on
st, hd, fresh = call("POST", "/v1/sandbox/ndr", {"reason_code": "ADDRESS_ISSUE", "language": "hi", "customer_name": "Test Kumar"})
show("POST /v1/sandbox/ndr", (st, hd, fresh), 1500)
fawb = fresh.get("awb") if isinstance(fresh, dict) else None
if fawb:
    show(f"GET /v1/shipments/{fawb} (fresh)", call("GET", f"/v1/shipments/{fawb}"), 2200)
    # idempotent reattempt: same key twice
    body = {"date": "2026-12-24", "slot": "morning", "note": "probe"}
    k1 = f"probe-reattempt-{fawb}-1"
    show("POST reattempt key1 (1st)", call("POST", f"/v1/shipments/{fawb}/reattempt", body, {"Idempotency-Key": k1}), 800)
    show("POST reattempt key1 (2nd, same key)", call("POST", f"/v1/shipments/{fawb}/reattempt", body, {"Idempotency-Key": k1}), 800)
    k2 = f"probe-reattempt-{fawb}-2"
    show("POST reattempt key2 (different key, same body)", call("POST", f"/v1/shipments/{fawb}/reattempt", body, {"Idempotency-Key": k2}), 800)
    show("POST reattempt no key", call("POST", f"/v1/shipments/{fawb}/reattempt", {"date": "2026-12-25", "slot": "evening", "note": "nokey"}, None), 800)
    show("POST reattempt Sunday", call("POST", f"/v1/shipments/{fawb}/reattempt", {"date": "2026-12-27", "slot": "morning", "note": "sunday"}, {"Idempotency-Key": f"probe-sun-{fawb}"}), 800)
    show("POST reattempt past", call("POST", f"/v1/shipments/{fawb}/reattempt", {"date": "2026-12-01", "slot": "morning", "note": "past"}, {"Idempotency-Key": f"probe-past-{fawb}"}), 800)
    show("POST reattempt +5 days", call("POST", f"/v1/shipments/{fawb}/reattempt", {"date": "2026-12-30", "slot": "morning", "note": "far"}, {"Idempotency-Key": f"probe-far-{fawb}"}), 800)
    show("GET shipment after writes", call("GET", f"/v1/shipments/{fawb}"), 2500)
    show("POST address bad pincode", call("POST", f"/v1/shipments/{fawb}/address", {"line1": "12 Test Lane", "landmark": "Temple", "city": "Delhi", "pincode": "999999"}, {"Idempotency-Key": f"probe-addr-bad-{fawb}"}), 800)
    show("POST address ok", call("POST", f"/v1/shipments/{fawb}/address", {"line1": "12 Test Lane", "landmark": "Temple", "city": "Delhi", "pincode": "110001"}, {"Idempotency-Key": f"probe-addr-ok-{fawb}"}), 800)
    show("POST address ok same key again", call("POST", f"/v1/shipments/{fawb}/address", {"line1": "12 Test Lane", "landmark": "Temple", "city": "Delhi", "pincode": "110001"}, {"Idempotency-Key": f"probe-addr-ok-{fawb}"}), 800)
    show("GET shipment after address", call("GET", f"/v1/shipments/{fawb}"), 2500)

# test webhook registration (use a harmless example URL)
show("POST /v1/webhooks", call("POST", "/v1/webhooks", {"url": "https://example.com/hooks/tms"}), 500)
# payment-mode + rto + opt-out on the fresh awb
if fawb:
    show("POST payment-mode", call("POST", f"/v1/shipments/{fawb}/payment-mode", {"mode": "prepaid"}, {"Idempotency-Key": f"probe-pay-{fawb}"}), 700)
    show("POST payment-mode again same key", call("POST", f"/v1/shipments/{fawb}/payment-mode", {"mode": "prepaid"}, {"Idempotency-Key": f"probe-pay-{fawb}"}), 700)
    show("POST rto", call("POST", f"/v1/shipments/{fawb}/rto", {"reason": "customer refused"}, {"Idempotency-Key": f"probe-rto-{fawb}"}), 700)
    show("POST opt-out", call("POST", f"/v1/shipments/{fawb}/opt-out", {}, {"Idempotency-Key": f"probe-opt-{fawb}"}), 700)
    show("GET shipment final", call("GET", f"/v1/shipments/{fawb}"), 3000)
    show("GET ndr?awb after", call("GET", f"/v1/ndr?awb={fawb}"), 1200)
    show("POST reattempt on closed shipment", call("POST", f"/v1/shipments/{fawb}/reattempt", {"date": "2026-12-24", "slot": "morning", "note": "after close"}, {"Idempotency-Key": f"probe-closed-{fawb}"}), 800)
