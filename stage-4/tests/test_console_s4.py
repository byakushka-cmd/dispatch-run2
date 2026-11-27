"""stage-4 Console: cancelled orders, couriers gone offline and two-restaurant orders, in a
real browser (Playwright, Chromium).

stage-4.md, Console:
- "`orders-status` has a sixth option, `cancelled`."
- "A second pickup appears in `courier-{courier_id}-route` as `second_pickup o4`."
- "`summary-cancelled` shows the summary's `cancelled`."

Two kinds of test, as in test_console_s3.py:
- against the service: the elements match what the API returns after a cancel, an offline
  report and a dispatch of a two-restaurant order;
- against a fixed day: the page's reads are answered by the test with a day that holds every
  stage-4 case at once, so each reading the page derives can be checked exactly.

Needs DISPATCH_BROWSER=1 and the `playwright` package with Chromium installed. With
DISPATCH_SHOTS=<folder> it keeps a screenshot of each state at 320, 375 and 1280 px.
"""
import json
import os
from urllib.parse import parse_qs, urlparse

import pytest

from conftest import BASE_URL, C2, U1, expect, key, town_body
# The browser and page fixtures, and the helpers, are stage 3's.
from test_console_s3 import OVERFLOW, browser, courier, open_console, order, page, row_text, \
    text, tid  # noqa: F401  pylint: disable=unused-import

pytestmark = pytest.mark.skipif(os.environ.get("DISPATCH_BROWSER") != "1",
                                reason="set DISPATCH_BROWSER=1")
SHOTS = os.environ.get("DISPATCH_SHOTS")
AT = 27000                                  # the fixed day's clock: 07:30:00
STATUSES = ["", "placed", "dispatched", "picked_up", "delivered", "cancelled"]


def shot(pg, name):
    if SHOTS:
        os.makedirs(SHOTS, exist_ok=True)
        pg.screenshot(path=os.path.join(SHOTS, f"s4-{name}-{pg.width}.png"), full_page=True)


def lines(locator) -> int:
    """How many lines the element's text takes: its text's rects, grouped by line. (The
    element's own rects would say 1 for any block or inline-block box, however its text wraps.)"""
    return locator.evaluate("""e => {
      const tops = [];
      const walk = document.createTreeWalker(e, NodeFilter.SHOW_TEXT);
      for (let t = walk.nextNode(); t; t = walk.nextNode()) {
        const range = document.createRange();
        range.selectNodeContents(t);
        for (const r of range.getClientRects()) if (r.width > 0) tops.push([r.top, r.height]);
      }
      tops.sort((a, b) => a[0] - b[0]);
      let n = 0, last = -Infinity;
      for (const [top, height] of tops) if (top >= last + height / 2) { n += 1; last = top; }
      return n;
    }""")


# ---------- against the service ----------

def test_a_cancelled_order_is_counted_and_listed_as_the_api_says(svc, page):
    expect(svc.reset(town_body()), 204)
    # Booked for much later, so no policy dispatches it before the customer cancels.
    placed = expect(svc.req("POST", "/orders", token=U1["token"], idem=key(), json={
        "restaurant_id": "r1", "dropoff": {"x": 105, "y": 105}, "price": 8400, "at": 0,
        "scheduled_for": 20000}), 201).json()["order"]
    oid = placed["order_id"]
    expect(svc.req("POST", f"/orders/{oid}/cancel", token=U1["token"], idem=key(),
                   json={"at": 60}), 200)
    summary = svc.summary()
    assert summary["cancelled"] == 1, summary
    open_console(page)
    assert text(page, "summary-cancelled") == "1"
    select = tid(page, "orders-status")
    assert select.evaluate("e => [...e.options].map(o => o.value)") == STATUSES
    select.select_option("cancelled")
    # the note names the filter once the filtered read is drawn (networkidle can come first)
    page.wait_for_function("() => document.getElementById('orders-note').textContent.includes('Cancelled')")
    rows = page.locator('[data-testid="orders"] > tr')
    assert rows.count() == 1
    assert text(page, f"order-{oid}-status") == "cancelled"
    assert "Cancelled by the customer" in row_text(page, f"order-{oid}")
    assert page.locator("#alerts > li").count() == 0


def test_an_offline_courier_and_a_second_pickup_match_the_api(svc, page):
    expect(svc.reset(town_body()), 204)
    expect(svc.req("POST", "/couriers/c2/reports", token=C2["token"], idem=key(),
                   json={"event": "offline", "at": 10}), 200)
    answer = expect(svc.req("POST", "/orders", token=U1["token"], idem=key(), json={
        "restaurant_id": "r1", "second_restaurant_id": "r2", "dropoff": {"x": 200, "y": 200},
        "price": 20000, "at": 20}), 201).json()
    oid = answer["order"]["order_id"]
    couriers = {c["courier_id"]: c for c in expect(svc.couriers(), 200).json()["couriers"]}
    assert couriers["c2"]["offline"] is True and couriers["c1"]["offline"] is False
    open_console(page)
    assert "Offline" in row_text(page, "courier-c2")
    assert "Offline" not in row_text(page, "courier-c1")
    assert text(page, "courier-c2-status") == couriers["c2"]["status"]
    for cid, record in couriers.items():
        want = " > ".join(f"{s['action']} {s['order_id']}" for s in record["route"])
        assert text(page, f"courier-{cid}-route") == want
    held = couriers["c1"]["route"]
    if held:        # the policy dispatched the order to the courier still online
        assert f"second_pickup {oid}" in text(page, "courier-c1-route")
    else:
        assert answer["order"]["status"] == "placed"


# ---------- against a fixed day ----------

def two(oid, status, promised_by, **fields):
    return order(oid, status, promised_by, **{"second_restaurant_id": "r2", "ready_at": 26400,
                 "second_ready_at": 26700, "second_picked_up_at": None, **fields})


def online(cid, held=(), status="idle", route=None, offline=False):
    rec = courier(cid, None, held=held, status=status)
    rec["offline"] = offline
    if route is not None:
        rec["route"] = route
    return rec


def stops(*pairs):
    return [{"order_id": o, "action": a} for a, o in pairs]


ORDERS = [
    # booked for later and cancelled before it was due (wide digits: the narrowest row's test)
    order("o-cxl", "cancelled", 30188, cancelled_at=25088, scheduled_for=29288, ready_at=29288),
    # one of its two pickups made; estimated late
    two("o4", "dispatched", AT + 600, courier_id="k-two", dispatched_at=26000,
        picked_up_at=26500, eta=AT + 900),
    # neither pickup made yet
    # (ids as long as a real day's: the narrow-screen checks need them)
    two("o000105", "dispatched", AT + 3000, courier_id="c016", dispatched_at=26900, eta=AT + 2400,
        restaurant_id="r030", second_restaurant_id="r006"),
    # back to `placed` when its courier went offline, due soon
    order("o-back", "placed", AT + 300),
    # kept by the courier who went offline: it had been picked up
    order("o-kept", "picked_up", AT + 1500, courier_id="k-gone", dispatched_at=25000,
          picked_up_at=26000, eta=AT + 600),
    order("o-done", "delivered", 26000, courier_id="k-two", dispatched_at=24000,
          picked_up_at=24500, delivered_at=25500),
]
for _o in ORDERS:
    _o.setdefault("cancelled_at", None)
    for _f in ("second_restaurant_id", "second_ready_at", "second_picked_up_at"):
        _o.setdefault(_f, None)

COURIERS = [
    online("k-gone", held=["o-kept"], status="to_dropoff", offline=True),
    online("k-gone-idle", offline=True),
    online("k-idle"),
    online("c016", held=["o000105"], status="to_pickup",
           route=stops(("pickup", "o000105"), ("second_pickup", "o000105"), ("dropoff", "o000105"))),
    online("k-two", held=["o4"], status="to_pickup",
           route=stops(("second_pickup", "o4"), ("dropoff", "o4"))),
]
SUMMARY = {"at": AT, "accepted": 6, "delivered": 1, "cancelled": 1, "value": 5000,
           "restaurant_total": 3000, "courier_total": 1200, "platform_total": 800}


def serve_fixed_day(pg):
    def answer(route):
        url = urlparse(route.request.url)
        if url.path == "/summary":
            body = SUMMARY
        elif url.path == "/couriers":
            body = {"couriers": COURIERS}
        else:
            status = parse_qs(url.query).get("status", [None])[0]
            rows = [o for o in ORDERS if status in (None, o["status"])]
            body = {"orders": rows, "has_more": False}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    for path in ("/summary", "/couriers", "/orders*"):
        pg.route(f"{BASE_URL}{path}", answer)


def test_the_status_filter_has_a_sixth_option_cancelled(svc, page):
    serve_fixed_day(page)
    open_console(page)
    select = tid(page, "orders-status")
    assert select.evaluate("e => [...e.options].map(o => o.value)") == STATUSES
    shown = " ".join(row_text(page, "order-o-cxl").split())
    assert "Cancelled by the customer" in shown and "cancelled at 06:58:08" in shown, shown
    assert "late" not in shown and "Estimated" not in shown, shown
    assert "none yet" not in shown, shown      # a cancelled order will get no courier
    assert page.locator('[data-testid="order-o-cxl"]').get_attribute("class") == "cancelled"
    select.select_option("cancelled")
    page.wait_for_function("() => document.getElementById('orders-note').textContent.includes('Cancelled')")
    rows = [r.get_attribute("data-testid") for r in page.locator('[data-testid="orders"] > tr').all()]
    assert rows == ["order-o-cxl"]
    assert text(page, "order-o-cxl-status") == "cancelled"
    note = page.locator("#orders-note").inner_text()
    assert note == "The only order with “Cancelled by the customer”, in order of placing.", note
    shot(page, "filter-cancelled")


def test_summary_cancelled_shows_the_count_with_a_readable_form(svc, page):
    serve_fixed_day(page)
    open_console(page)
    assert text(page, "summary-cancelled") == "1"
    tile = page.locator(".kpi").nth(3)
    assert " ".join(tile.inner_text().split()) == "CANCELLED 1 1 order · 17% of accepted"
    size = lambda sel: float(tile.locator(sel).evaluate("e => parseFloat(getComputedStyle(e).fontSize)"))
    assert size(".kpi-main") > size(".kpi-raw")
    # the four stage-2 figures keep their places
    assert " ".join(page.locator(".kpi-raw").nth(2).inner_text().split()).startswith("1 order ·")
    shot(page, "summary")


def test_a_second_pickup_appears_in_the_route_as_second_pickup_o4(svc, page):
    serve_fixed_day(page)
    open_console(page)
    assert text(page, "courier-k-two-route") == "second_pickup o4 > dropoff o4"
    assert text(page, "courier-c016-route") == "pickup o000105 > second_pickup o000105 > dropoff o000105"
    nxt = page.locator('[data-testid="courier-k-two"] .next')
    assert nxt.inner_text() == "Next: second pickup o4 at r2"
    assert page.locator('[data-testid="courier-c016"] .next').inner_text() == "Next: pick up o000105 at r030"
    assert lines(nxt) == 1
    # a narrow screen breaks a route between its stops, never inside one ("second_pickup o000105")
    stops = page.locator('[data-testid="courier-c016-route"] .stop')
    assert stops.all_inner_texts() == ["pickup o000105", "second_pickup o000105", "dropoff o000105"]
    for stop in stops.all():
        assert lines(stop) == 1
    # the order rows say where each two-restaurant order comes from and how far it is
    assert "From r1 and r2" in row_text(page, "order-o4")
    assert "1 of 2 pickups made" in row_text(page, "order-o4")
    assert "Heading to 2 restaurants" in row_text(page, "order-o000105")
    assert text(page, "order-o4-status") == "dispatched"
    for oid in ("o4", "o000105"):
        assert lines(page.locator(f'[data-testid="order-{oid}"] .two')) == 1
        assert lines(page.locator(f'[data-testid="order-{oid}"] .status .pill')) == 1
    for oid in ("o-cxl", "o-done"):     # "cancelled at …", "delivered on time": one phrase
        assert lines(page.locator(f'[data-testid="order-{oid}"] .when small')) == 1
    shot(page, "couriers")


def test_an_offline_courier_is_named_offline_and_can_be_shown_alone(svc, page):
    serve_fixed_day(page)
    open_console(page)
    gone = page.locator('[data-testid="courier-k-gone"] td.shift .pill')
    assert gone.inner_text() == "Offline · finishing 1 order"
    assert lines(gone) == 1
    assert page.locator('[data-testid="courier-k-gone-idle"] td.shift .pill').inner_text() == "Offline"
    assert page.locator('[data-testid="courier-k-idle"] td.shift .pill').inner_text() == "On shift"
    # the exact status stays the API's
    assert text(page, "courier-k-gone-status") == "to_dropoff"
    assert text(page, "courier-k-gone-idle-status") == "idle"
    # in words, a courier who went offline holding nothing is not free to take an order
    assert page.locator('[data-testid="courier-k-gone-idle"] td.status .pill').inner_text() \
        == "Offline for the day"
    assert page.locator('[data-testid="courier-k-idle"] td.status .pill').inner_text() == "Idle"
    assert page.locator('[data-testid="courier-k-gone"] td.status .pill').inner_text() \
        == "Heading to a drop-off"
    assert page.locator("#c-offline").inner_text() == "2"
    assert page.locator("#c-idle").inner_text() == "1"     # an offline courier takes no order

    def visible():
        return [r.get_attribute("data-testid")
                for r in page.locator('[data-testid="couriers"] > *').all() if r.is_visible()]
    page.locator('[data-show="offline"]').click()
    assert visible() == ["courier-k-gone", "courier-k-gone-idle"]
    shot(page, "couriers-offline")
    page.locator('[data-show="idle"]').click()
    assert visible() == ["courier-k-idle"]
    page.locator('[data-show="all"]').click()
    assert len(visible()) == len(COURIERS)


def test_attention_leaves_out_cancelled_orders_and_shows_a_released_one(svc, page):
    serve_fixed_day(page)
    open_console(page)
    items = [" ".join(li.inner_text().split()) for li in page.locator("#alerts > li").all()]
    assert not any("o-cxl" in i for i in items), items
    assert items[0].startswith("Will be late o4 estimated 5 min late"), items
    assert items[1].startswith("Due soon o-back due in 5 min"), items
    assert "no courier yet" in items[1]
    assert "1 of 2 pickups made" in items[0]
    page.locator("#alerts > li summary").first.click()
    facts = " ".join(page.locator("#alerts > li .facts").first.inner_text().split())
    assert "Restaurants r1 and r2" in facts, facts
    assert "Ready 07:20:00 at r1, 07:25:00 at r2" in facts, facts
    shot(page, "attention")


def test_nothing_in_a_stage_4_row_runs_past_its_edge(svc, page):
    serve_fixed_day(page)
    open_console(page)
    assert page.evaluate(OVERFLOW) == []
    for kpi in page.locator(".kpi").all():
        box, inner = kpi.bounding_box(), kpi.locator(".kpi-main").bounding_box()
        assert inner["x"] + inner["width"] <= box["x"] + box["width"] + 1
