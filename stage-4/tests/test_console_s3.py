"""stage-3 Console: the shift of each courier, delivery estimates, scheduled orders and
"will be late" in the attention list, in a real browser (Playwright, Chromium).

stage-3.md, Console: "`courier-{courier_id}-shift` shows the courier's shift as
`3600-28800`, and is empty for a courier without one."

Two kinds of test:
- against the service: the shift testid matches the courier record the API returns;
- against a fixed day: the page is served by the service, but its reads of /summary,
  /couriers and /orders are answered by the test (Playwright routing) with a day built to
  hold every case at once, so that each reading the page derives can be checked exactly.

Needs DISPATCH_BROWSER=1 and the `playwright` package with Chromium installed. With
DISPATCH_SHOTS=<folder> it keeps a screenshot of each state at 320, 375 and 1280 px.
"""
import json
import os
from urllib.parse import parse_qs, urlparse

import pytest

from conftest import BASE_URL, C1, C2, OPS, expect, town_body

pytestmark = pytest.mark.skipif(os.environ.get("DISPATCH_BROWSER") != "1",
                                reason="set DISPATCH_BROWSER=1")
SHOTS = os.environ.get("DISPATCH_SHOTS")
AT = 27000                                  # the fixed day's clock: 07:30:00


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright  # pylint: disable=import-outside-toplevel
    with sync_playwright() as pw:
        chromium = pw.chromium.launch()
        yield chromium
        chromium.close()


@pytest.fixture(params=[(1280, 800), (375, 812), (320, 640)], ids=["wide", "narrow", "small"])
def page(browser, request):
    width, height = request.param
    context = browser.new_context(viewport={"width": width, "height": height})
    pg = context.new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.width = width
    yield pg
    assert not pg.errors, pg.errors
    context.close()


def shot(pg, name):
    if SHOTS:
        os.makedirs(SHOTS, exist_ok=True)
        pg.screenshot(path=os.path.join(SHOTS, f"s3-{name}-{pg.width}.png"), full_page=True)


def tid(pg, name):
    return pg.locator(f'[data-testid="{name}"]')


def text(pg, name) -> str:
    loc = tid(pg, name)
    assert loc.count() == 1, f"data-testid={name} appears {loc.count()} times"
    return loc.text_content() or ""


def open_console(pg):
    pg.goto(f"{BASE_URL}/console")
    tid(pg, "console-token").fill(OPS)
    tid(pg, "console-open").click()
    pg.wait_for_selector('[data-testid="summary-at"]', state="visible", timeout=5000)
    pg.wait_for_load_state("networkidle")


# ---------- against the service ----------

def test_the_shift_testid_matches_the_courier_record(svc, page):
    body = town_body(couriers=[{**C1, "shift": {"start": 3600, "end": 28800}}, dict(C2)])
    expect(svc.reset(body), 204)
    couriers = {c["courier_id"]: c for c in expect(svc.couriers(), 200).json()["couriers"]}
    assert couriers["c1"]["shift"] == {"start": 3600, "end": 28800}
    assert couriers["c2"]["shift"] is None
    open_console(page)
    assert text(page, "courier-c1-shift") == "3600-28800"
    assert text(page, "courier-c2-shift") == ""


# ---------- against a fixed day ----------

def order(oid, status, promised_by, **fields):
    base = {"order_id": oid, "customer_id": "u1", "restaurant_id": "r1",
            "dropoff": {"x": 1, "y": 1}, "price": 5000, "status": status,
            "placed_at": 20000, "ready_at": 21000, "promised_by": promised_by,
            "courier_id": None, "dispatched_at": None, "picked_up_at": None,
            "delivered_at": None, "scheduled_for": None, "eta": None}
    base.update(fields)
    return base


def courier(cid, shift, held=(), status="idle"):
    return {"courier_id": cid, "location": {"x": 5, "y": 5}, "capacity": 2,
            "order_ids": list(held), "status": status, "shift": shift,
            "route": [{"order_id": o, "action": "dropoff"} for o in held]}


ORDERS = [
    order("o-late", "dispatched", AT - 600, courier_id="k-on", dispatched_at=26000, eta=AT + 300),
    order("o-risk", "picked_up", AT + 1200, courier_id="k-on", dispatched_at=26000,
          picked_up_at=26500, eta=AT + 1500),
    order("o-ontime", "picked_up", AT + 1200, courier_id="k-done", dispatched_at=26000,
          picked_up_at=26500, eta=AT + 900),
    order("o-soon", "placed", AT + 300),
    order("o-booked", "placed", 34000, ready_at=32400, scheduled_for=32400, placed_at=26000),
    order("o-done", "delivered", 26000, courier_id="k-on", dispatched_at=24000,
          picked_up_at=24500, delivered_at=25500),
]
COURIERS = [
    courier("k-allday", None),
    courier("k-on", {"start": 3600, "end": 36000}, held=["o-late", "o-risk"], status="to_dropoff"),
    courier("k-ending", {"start": 3600, "end": AT + 900}),
    courier("k-later", {"start": AT + 1800, "end": 50000}),
    courier("k-much-later", {"start": 43200, "end": 64800}),
    courier("k-done", {"start": 0, "end": 25200}, held=["o-ontime"], status="to_dropoff"),
    courier("k-off", {"start": 0, "end": 25200}),
]
SUMMARY = {"at": AT, "accepted": 6, "delivered": 1, "cancelled": 0, "value": 5000,
           "restaurant_total": 3000, "courier_total": 1200, "platform_total": 800}  # stage 4: cancelled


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


def row_text(pg, testid) -> str:
    return " ".join((tid(pg, testid).inner_text() or "").split())


def test_shift_shows_the_exact_value_and_a_readable_form(svc, page):
    serve_fixed_day(page)
    open_console(page)
    assert text(page, "courier-k-on-shift") == "3600-36000"
    assert text(page, "courier-k-allday-shift") == ""
    words = {
        "k-allday": ("On shift", "All day"),
        "k-on": ("On shift", "01:00–10:00"),
        "k-ending": ("Ends in 15 min", "01:00–07:45"),
        "k-later": ("Starts in 30 min", "08:00–13:53:20"),
        "k-much-later": ("Starts at 12:00", "12:00–18:00"),
        "k-done": ("Off shift · finishing 1 order", "00:00–07:00"),
        "k-off": ("Off shift", "00:00–07:00"),
    }
    for cid, (word, hours) in words.items():
        shown = row_text(page, f"courier-{cid}")
        assert word in shown and hours in shown, (cid, shown)
        # The hours stay on one line, never broken at their dash.
        lines = page.locator(f'[data-testid="courier-{cid}"] td.shift .hours').evaluate(
            "e => e.getClientRects().length")
        assert lines == 1, (cid, lines)
    # The readable hours are larger than the exact value beside them.
    cell = page.locator('[data-testid="courier-k-on"] td.shift')
    size = lambda sel: float(cell.locator(sel).evaluate("e => parseFloat(getComputedStyle(e).fontSize)"))
    assert size(".hours") > size(".raw")
    assert cell.locator(".hours").is_visible() and cell.locator(".raw").is_visible()
    shot(page, "couriers")


def test_the_off_shift_chip_shows_only_couriers_off_shift(svc, page):
    serve_fixed_day(page)
    open_console(page)
    page.locator('[data-show="off"]').click()
    shown = [r.get_attribute("data-testid")
             for r in page.locator('[data-testid="couriers"] > *').all() if r.is_visible()]
    assert shown == ["courier-k-later", "courier-k-much-later", "courier-k-done", "courier-k-off"]
    assert page.locator("#c-off").inner_text() == "4"


def test_attention_puts_late_then_will_be_late_then_due_soon(svc, page):
    serve_fixed_day(page)
    open_console(page)
    items = [" ".join(li.inner_text().split()) for li in page.locator("#alerts > li").all()]
    assert len(items) == 3, items
    assert items[0].startswith("Late o-late late by 10 min"), items[0]
    assert items[1].startswith("Will be late o-risk estimated 5 min late"), items[1]
    assert items[2].startswith("Due soon o-soon due in 5 min"), items[2]
    # each item on its way says when it is estimated to arrive; one not dispatched does not
    assert "estimated delivery 07:35:00" in items[0] and "estimated delivery 07:55:00" in items[1]
    assert "estimated delivery" not in items[2]
    assert page.locator("#n-risk").inner_text() == "1"
    # Neither the booked-for-later order nor the order estimated on time is in the list.
    assert not any("o-booked" in i or "o-ontime" in i for i in items)
    page.locator('.attention [data-kind="risk"]').click()
    only = [" ".join(li.inner_text().split()) for li in page.locator("#alerts > li").all()]
    assert len(only) == 1 and "o-risk" in only[0]
    page.locator("#alerts > li summary").first.click()
    facts = " ".join(page.locator("#alerts > li .facts").first.inner_text().split())
    assert "Estimated delivery 07:55:00 (28500 s)" in facts, facts
    shot(page, "attention")


def test_orders_show_the_estimate_and_the_booked_time(svc, page):
    serve_fixed_day(page)
    open_console(page)
    assert "Estimated 07:55:00 · 5 min late" in row_text(page, "order-o-risk")
    assert "Estimated 07:45:00 · on time" in row_text(page, "order-o-ontime")
    booked = row_text(page, "order-o-booked")
    assert "Booked for 09:00" in booked and "Estimated" not in booked
    assert "Estimated" not in row_text(page, "order-o-done")
    assert text(page, "order-o-booked-status") == "placed"
    shot(page, "orders")


OVERFLOW = """() => {
  // Every element inside an order or courier row must end inside the row, inside the page
  // and inside every ancestor that clips its overflow; return those that do not.
  const bad = [];
  for (const row of document.querySelectorAll('[data-testid="orders"] > tr, [data-testid="couriers"] > tr')) {
    if (row.hidden) continue;
    let edge = Math.min(row.getBoundingClientRect().right, document.documentElement.clientWidth);
    for (let a = row.parentElement; a; a = a.parentElement) {
      if (getComputedStyle(a).overflowX !== "visible") edge = Math.min(edge, a.getBoundingClientRect().right);
    }
    for (const e of row.querySelectorAll("*")) {
      const r = e.getBoundingClientRect();
      if (r.width && r.right > edge + 1) bad.push(`${row.dataset.testid}: ${e.className || e.tagName} ${Math.round(r.right)} > ${Math.round(edge)}`);
    }
  }
  return bad;
}"""


def test_nothing_in_a_row_runs_past_its_edge(svc, page):
    serve_fixed_day(page)
    open_console(page)
    assert page.evaluate(OVERFLOW) == []


def test_a_courier_id_stays_on_one_line_and_one_order_is_singular(svc, page):
    serve_fixed_day(page)
    open_console(page)
    for row in ("o-late", "o-risk", "o-ontime"):
        lines = tid(page, f"order-{row}-courier").evaluate("e => e.getClientRects().length")
        assert lines == 1, (row, lines)
    couriers = page.locator("#alerts .alert-courier")
    assert couriers.count() >= 2
    for i in range(couriers.count()):
        item = couriers.nth(i)
        assert item.evaluate("e => e.getClientRects().length") == 1, item.inner_text()
    verdicts = page.locator("#orders .eta-verdict")
    assert verdicts.count() >= 2
    for i in range(verdicts.count()):
        item = verdicts.nth(i)
        assert item.evaluate("e => e.getClientRects().length") == 1, item.inner_text()
    delivered = " ".join(page.locator(".kpi-raw").nth(2).inner_text().split())
    assert delivered.startswith("1 order ·"), delivered
    assert text(page, "summary-delivered") == "1"
