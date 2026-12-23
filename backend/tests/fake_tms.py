"""In-memory fake TMS mounted as an httpx MockTransport.

It mirrors the behaviour verified against the real sandbox (docs/tms-notes.md):
- paginated NDR list with ``next_page``
- shipment snapshots with timeline
- writes that honour ``Idempotency-Key`` (replay, no second effect)
- failure injection: 500, 429 (+ Retry-After), timeouts, and
  "applied but response lost" (apply_then_500 / apply_then_timeout)
"""

from __future__ import annotations

import json
import re
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx

_WRITE_RE = re.compile(r"^/v1/shipments/([^/]+)/(reattempt|address|payment-mode|rto|opt-out)$")
_SHIP_RE = re.compile(r"^/v1/shipments/([^/]+)$")
_PIN_RE = re.compile(r"^/v1/pincodes/([^/]+)$")


def make_shipment(
    awb: str,
    *,
    brand: str = "Wakefit",
    status: str = "NDR",
    payment_mode: str = "COD",
    cod_amount: int = 499,
    line1: str = "12, 4th Cross, Indiranagar",
    city: str = "Bengaluru",
    pincode: str = "560038",
    opted_out: bool = False,
    next_attempt: dict[str, Any] | None = None,
) -> dict[str, Any]:
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    return {
        "awb": awb,
        "brand": brand,
        "status": status,
        "payment_mode": payment_mode,
        "cod_amount": cod_amount,
        "address": {"line1": line1, "city": city, "pincode": pincode},
        "next_attempt": next_attempt,
        "opted_out": opted_out,
        "timeline": [{"at": now, "event": "DELIVERY_FAILED", "detail": "CUSTOMER_NOT_REACHABLE"}],
    }


def make_ndr(
    ndr_id: str,
    awb: str,
    *,
    brand: str = "Wakefit",
    reason_code: str = "CUSTOMER_NOT_REACHABLE",
    attempt_no: int = 1,
    payment_mode: str = "COD",
    cod_amount: int = 499,
    customer_name: str = "Asha Rao",
    customer_phone: str = "+919876543210",
    language: str | None = "en",
    line1: str = "12, 4th Cross, Indiranagar",
    city: str = "Bengaluru",
    pincode: str = "560038",
    status: str = "open",
) -> dict[str, Any]:
    return {
        "ndr_id": ndr_id,
        "awb": awb,
        "brand": brand,
        "reason_code": reason_code,
        "courier_remark": "Could not reach customer",
        "attempt_no": attempt_no,
        "attempted_at": "2026-12-22T09:15:00Z",
        "payment_mode": payment_mode,
        "cod_amount": cod_amount,
        "customer": {"name": customer_name, "phone": customer_phone, "preferred_language": language},
        "address": {"line1": line1, "city": city, "pincode": pincode},
        "items": [{"sku": "SKU-1", "name": "Mattress", "qty": 1}],
        "status": status,
    }


class FakeTms:
    def __init__(
        self,
        *,
        ndr_items: list[dict[str, Any]] | None = None,
        shipments: list[dict[str, Any]] | None = None,
        pincodes: dict[str, bool] | None = None,
        api_key: str = "tms_testkey_000000000000",
        per_page: int = 50,
    ):
        self.ndr_items = list(ndr_items or [])
        if isinstance(shipments, dict):
            self.shipments: dict[str, dict[str, Any]] = dict(shipments)
        else:
            self.shipments = {s["awb"]: s for s in (shipments or [])}
        self.pincodes = dict(pincodes or {})
        self.api_key = api_key
        self.per_page = per_page
        self.calls: list[tuple[str, str]] = []
        self.write_calls: list[dict[str, Any]] = []
        self.applied: list[tuple[str, str, dict[str, Any]]] = []
        self.idem: dict[str, tuple[int, dict[str, Any]]] = {}
        self._injections: deque[tuple[Callable[[httpx.Request], bool] | None, tuple[Any, ...]]] = deque()
        self._ndr_seq = 0

    # --- failure injection ---------------------------------------------------

    def inject(self, behaviour: tuple[Any, ...], *, match: Callable[[httpx.Request], bool] | None = None) -> None:
        """Queue one behaviour for the next matching request.

        Behaviours: ("status", code, body) | ("429", retry_after|None) |
        ("timeout",) | ("apply_then", inner_behaviour)
        """
        self._injections.append((match, behaviour))

    def inject_status(self, code: int, *, match=None, body: dict[str, Any] | None = None) -> None:
        payload = body or {"error": {"code": f"HTTP_{code}", "message": "Injected error"}}
        self.inject(("status", code, payload), match=match)

    def inject_timeout(self, *, match=None) -> None:
        self.inject(("timeout",), match=match)

    def inject_rate_limit(self, retry_after: float | None = None, *, match=None) -> None:
        self.inject(("429", retry_after), match=match)

    def inject_apply_then_lost(self, *, match=None) -> None:
        self.inject(("apply_then", ("timeout",)), match=match)

    def inject_apply_then_500(self, *, match=None) -> None:
        self.inject(("apply_then", ("status", 500, {"error": {"code": "INTERNAL", "message": "Upstream timeout"}})), match=match)

    # --- helpers -------------------------------------------------------------

    def write_effect_count(self, awb: str, event: str) -> int:
        shipment = self.shipments.get(awb)
        if not shipment:
            return 0
        return sum(1 for ev in shipment["timeline"] if ev["event"] == event)

    def _next_injection(self, request: httpx.Request) -> tuple[Any, ...] | None:
        for idx, (match, behaviour) in enumerate(self._injections):
            if match is None or match(request):
                del self._injections[idx]
                return behaviour
        return None

    @staticmethod
    def _json(status: int, body: dict[str, Any], headers: dict[str, str] | None = None) -> httpx.Response:
        return httpx.Response(status, json=body, headers=headers or {})

    def _run_behaviour(self, behaviour: tuple[Any, ...], request: httpx.Request) -> httpx.Response:
        kind = behaviour[0]
        if kind == "timeout":
            raise httpx.ReadTimeout("injected timeout", request=request)
        if kind == "429":
            headers = {}
            if behaviour[1] is not None:
                headers["Retry-After"] = str(behaviour[1])
            return self._json(
                429, {"error": {"code": "RATE_LIMITED", "message": "Too many requests"}}, headers=headers
            )
        if kind == "status":
            return self._json(behaviour[1], behaviour[2])
        raise ValueError(f"unknown behaviour {behaviour!r}")

    # --- transport -----------------------------------------------------------

    def handler(self, request: httpx.Request) -> httpx.Response:
        method = request.method.upper()
        path = request.url.path
        self.calls.append((method, path))

        auth = request.headers.get("Authorization", "")
        if auth != f"Bearer {self.api_key}":
            return self._json(401, {"error": {"code": "UNAUTHORIZED", "message": "Invalid API key"}})

        m = _WRITE_RE.match(path)
        if method == "POST" and m:
            kind = m.group(2)
            self.write_calls.append(
                {
                    "awb": m.group(1),
                    "action": {"payment-mode": "payment_mode", "opt-out": "opt_out"}.get(kind, kind),
                    "payload": json.loads(request.content or b"{}"),
                    "idempotency_key": request.headers.get("Idempotency-Key"),
                }
            )

        behaviour = self._next_injection(request)
        if behaviour is not None:
            if behaviour[0] == "apply_then":
                inner = behaviour[1]
                # Apply the write first (without consuming another injection), then fail.
                if method == "POST" and _WRITE_RE.match(path):
                    response = self._apply_write(request, path)
                    if response.status_code < 400:
                        return self._run_behaviour(inner, request)
                elif method == "GET":
                    return self._run_behaviour(inner, request)
            else:
                return self._run_behaviour(behaviour, request)

        return self._apply(request)

    def _apply(self, request: httpx.Request) -> httpx.Response:
        method = request.method.upper()
        path = request.url.path
        query = request.url.params

        if method == "GET" and path == "/v1/ndr":
            return self._list_ndr(query)
        if method == "GET":
            m = _SHIP_RE.match(path)
            if m:
                awb = m.group(1)
                shipment = self.shipments.get(awb)
                if shipment is None:
                    return self._json(404, {"error": {"code": "NOT_FOUND", "message": "Shipment not found"}})
                return self._json(200, json.loads(json.dumps(shipment)))
            m = _PIN_RE.match(path)
            if m:
                pin = m.group(1)
                return self._json(
                    200,
                    {"pincode": pin, "valid": pin.isdigit() and len(pin) == 6, "serviceable": self.pincodes.get(pin, False)},
                )
        if method == "POST" and _WRITE_RE.match(path):
            return self._apply_write(request, path)
        if method == "POST" and path == "/v1/sandbox/ndr":
            body = json.loads(request.content or b"{}")
            self._ndr_seq += 1
            awb = f"DLVTEST{self._ndr_seq:06d}"
            item = make_ndr(
                f"ndr_test_{self._ndr_seq}",
                awb,
                reason_code=body.get("reason_code", "CUSTOMER_NOT_REACHABLE"),
                language=body.get("language", "en"),
                customer_name=body.get("customer_name", "Test User"),
            )
            self.ndr_items.append(item)
            self.shipments.setdefault(awb, make_shipment(awb))
            return self._json(201, item)
        if method == "POST" and path == "/v1/webhooks":
            return self._json(200, {"url": json.loads(request.content or b"{}").get("url", "")})
        return self._json(404, {"error": {"code": "NOT_FOUND", "message": f"No route {method} {path}"}})

    def _list_ndr(self, query: httpx.QueryParams) -> httpx.Response:
        awb = query.get("awb")
        status = query.get("status", "open")
        page = int(query.get("page", "1"))
        per_page = min(int(query.get("per_page", str(self.per_page))), self.per_page)
        if awb:
            items = [dict(i) for i in self.ndr_items if i["awb"] == awb]
        else:
            items = []
            for i in self.ndr_items:
                item_status = i.get("status", "open")
                if item_status != status:
                    continue
                copy = {k: v for k, v in i.items() if k != "status"}
                items.append(copy)
        total = len(items)
        start = (page - 1) * per_page
        chunk = items[start : start + per_page]
        next_page = page + 1 if start + per_page < total else None
        return self._json(
            200,
            {"data": chunk, "page": page, "per_page": per_page, "total": total, "next_page": next_page},
        )

    def _apply_write(self, request: httpx.Request, path: str) -> httpx.Response:
        m = _WRITE_RE.match(path)
        assert m is not None
        awb, kind = m.group(1), m.group(2)
        action = {"payment-mode": "payment_mode", "opt-out": "opt_out"}.get(kind, kind)
        payload = json.loads(request.content or b"{}")
        key = request.headers.get("Idempotency-Key")

        if key and key in self.idem:
            status, body = self.idem[key]
            return self._json(status, body)

        shipment = self.shipments.get(awb)
        if shipment is None:
            return self._json(404, {"error": {"code": "NOT_FOUND", "message": "Shipment not found"}})
        if shipment.get("opted_out") and action != "opt_out":
            response = self._json(409, {"error": {"code": "OPTED_OUT", "message": "Customer opted out of messages"}})
            self._remember(key, response)
            return response

        now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        timeline = shipment["timeline"]

        if action == "reattempt":
            shipment["status"] = "REATTEMPT_SCHEDULED"
            shipment["next_attempt"] = {"date": payload.get("date"), "slot": payload.get("slot")}
            timeline.append(
                {
                    "at": now,
                    "event": "REATTEMPT_SCHEDULED",
                    "detail": f"{payload.get('date')} {payload.get('slot')}: {payload.get('note', '')}",
                }
            )
        elif action == "address":
            updated = {
                "line1": payload.get("line1"),
                "landmark": payload.get("landmark"),
                "city": payload.get("city"),
                "pincode": payload.get("pincode"),
            }
            if updated["pincode"] and not self.pincodes.get(updated["pincode"], False):
                return self._json(
                    422, {"error": {"code": "NOT_SERVICEABLE", "message": "We do not deliver to this pincode"}}
                )
            shipment["address"] = updated
            timeline.append(
                {"at": now, "event": "ADDRESS_UPDATED", "detail": f"{payload.get('line1')}, {payload.get('pincode')}"}
            )
        elif action == "payment_mode":
            if payload.get("mode") != "prepaid":
                return self._json(422, {"error": {"code": "BAD_MODE", "message": "Only prepaid is supported"}})
            shipment["payment_mode"] = "PREPAID_PENDING"
            shipment["payment_link"] = f"https://pay.dellivery.example/{awb}"
            timeline.append({"at": now, "event": "PAYMENT_LINK_SENT", "detail": shipment["payment_link"]})
        elif action == "rto":
            shipment["status"] = "RTO_CONFIRMED"
            timeline.append({"at": now, "event": "RTO_CONFIRMED", "detail": payload.get("reason", "")})
        elif action == "opt_out":
            shipment["opted_out"] = True
            timeline.append({"at": now, "event": "CUSTOMER_OPTED_OUT", "detail": ""})

        self.applied.append((awb, action, payload))
        response = self._json(200, json.loads(json.dumps(shipment)))
        self._remember(key, response)
        return response

    def _remember(self, key: str | None, response: httpx.Response) -> None:
        if key:
            self.idem[key] = (response.status_code, json.loads(response.content))


def client_transport(fake: FakeTms) -> httpx.MockTransport:
    return httpx.MockTransport(fake.handler)
