"""stage-2 Console: GET /console in a real browser (Playwright, Chromium), checked against
the data-testid table and against the API it reads.

Needs DISPATCH_BROWSER=1 and the `playwright` package with Chromium installed. With
DISPATCH_SHOTS=<folder> it also keeps a screenshot of each state at 375 and 1280 px wide.
"""
import os
import re

import pytest

from conftest import BASE_URL, C1, OPS, U1, expect, town_body
from shadow import busy_orders, mixed_town

pytestmark = pytest.mark.skipif(os.environ.get("DISPATCH_BROWSER") != "1",
                                reason="set DISPATCH_BROWSER=1")
SHOTS = os.environ.get("DISPATCH_SHOTS")
STATUSES = ["", "placed", "dispatched", "picked_up", "delivered"]
INTEGER = re.compile(r"-?[0-9]+")


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright  # pylint: disable=import-outside-toplevel
    with sync_playwright() as pw:
        chromium = pw.chromium.launch()
        yield chromium
        chromium.close()


@pytest.fixture(params=[(1280, 800), (375, 812)], ids=["wide", "narrow"])
def page(browser, request):
    width, height = request.param
    context = browser.new_context(viewport={"width": width, "height": height})
    pg = context.new_page()
    pg.foreign = []       # every request the page makes to another host
    pg.on("request", lambda r: None if r.url.startswith(BASE_URL + "/")
          or r.url.startswith("data:") else pg.foreign.append(r.url))
    pg.width = width
    yield pg
    assert not pg.foreign, f"the console loaded from another host: {pg.foreign}"
    context.close()


def shot(pg, name):
    if SHOTS:
        os.makedirs(SHOTS, exist_ok=True)
        pg.screenshot(path=os.path.join(SHOTS, f"{name}-{pg.width}.png"), full_page=True)


def tid(pg, name):
    return pg.locator(f'[data-testid="{name}"]')


def text(pg, name) -> str:
    loc = tid(pg, name)
    assert loc.count() == 1, f"data-testid={name} appears {loc.count()} times"
    return (loc.text_content() or "").strip()


def shown_day(pg) -> list:
    """Visible elements that show part of the day: summary, courier or order fields/rows."""
    found = []
    for prefix in ("summary-", "courier-", "order-"):
        loc = pg.locator(f'[data-testid^="{prefix}"]')
        found += [loc.nth(i).get_attribute("data-testid") for i in range(loc.count())
                  if loc.nth(i).is_visible()]
    return found


def error_shown(pg) -> bool:
    loc = tid(pg, "console-error")
    return loc.count() > 0 and loc.first.is_visible()


def open_with(pg, token):
    tid(pg, "console-token").fill(token)
    tid(pg, "console-open").click()
    pg.wait_for_load_state("networkidle")


def wait_for_day(pg):
    pg.wait_for_selector('[data-testid="summary-at"]', state="visible", timeout=5000)
    pg.wait_for_load_state("networkidle")


def busy_day(svc, n=70):
    """A day with orders in every status, some late, and > 50 orders in all."""
    body = mixed_town((1, 2, 3, 4))
    expect(svc.reset(body), 204)
    for spec in busy_orders(n, every=20):
        svc.place(spec[0], restaurant_id=spec[1], dropoff=spec[2], price=spec[3],
                  token=spec[4])
    at = 100 + 20 * n
    listed = expect(svc.couriers(), 200).json()["couriers"]
    for c in listed:             # one stop made by each courier: some picked up, one delivered
        if c["route"] and c["route"][0]["action"] == "pickup":
            oid = c["route"][0]["order_id"]
            ready = expect(svc.order(oid), 200).json()["ready_at"]
            at = max(at, ready)
            svc.report(c["courier_id"], "picked_up", oid, at,
                       token=next(x["token"] for x in body["couriers"]
                                  if x["courier_id"] == c["courier_id"]))
    expect(svc.tick(at + 3000), 200)
    return body


def check_day(pg, svc, status=""):
    """Everything the table fixes, against the API."""
    summary = svc.summary()
    for field in ("at", "accepted", "delivered", "value"):
        got = text(pg, f"summary-{field}")
        assert INTEGER.fullmatch(got) and int(got) == summary[field], (field, got)
    couriers = expect(svc.couriers(), 200).json()["couriers"]
    rows = pg.locator('[data-testid="couriers"] > *')
    assert [rows.nth(i).get_attribute("data-testid") for i in range(rows.count())] == \
        [f"courier-{c['courier_id']}" for c in couriers]
    for c in couriers:
        cid = c["courier_id"]
        assert text(pg, f"courier-{cid}-status") == c["status"]
        assert text(pg, f"courier-{cid}-load") == f"{len(c['order_ids'])}/{c['capacity']}"
        assert text(pg, f"courier-{cid}-route") == " > ".join(
            f"{s['action']} {s['order_id']}" for s in c["route"])
    params = {"status": status} if status else None
    orders = expect(svc.req("GET", "/orders", token=OPS, params=params), 200).json()["orders"]
    rows = pg.locator('[data-testid="orders"] > *')
    assert [rows.nth(i).get_attribute("data-testid") for i in range(rows.count())] == \
        [f"order-{o['order_id']}" for o in orders[:50]]
    for o in orders[:50]:
        assert text(pg, f"order-{o['order_id']}-status") == o["status"]
        assert text(pg, f"order-{o['order_id']}-courier") == (o["courier_id"] or "")
    assert not error_shown(pg)


def test_the_console_is_served_by_the_service(svc):
    resp = svc.req("GET", "/console")
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/html")


def test_before_open_nothing_of_the_day_is_shown(svc, page):
    busy_day(svc, n=10)
    page.goto(f"{BASE_URL}/console")
    page.wait_for_load_state("networkidle")
    assert tid(page, "console-token").count() == 1 and tid(page, "console-open").count() == 1
    assert tid(page, "console-refresh").count() == 1
    assert shown_day(page) == [] and not error_shown(page)
    shot(page, "1-before-open")


@pytest.mark.parametrize("token", ["not-a-token", U1["token"], C1["token"]],
                         ids=["unknown", "customer", "courier"])
def test_a_token_that_is_not_ops_shows_only_the_error(svc, page, token):
    busy_day(svc, n=10)
    page.goto(f"{BASE_URL}/console")
    open_with(page, token)
    page.wait_for_selector('[data-testid="console-error"]', state="visible", timeout=5000)
    assert text(page, "console-error"), "console-error has no message"
    assert shown_day(page) == []
    shot(page, f"2-error-{token}")


def test_the_ops_token_shows_the_day_as_the_api_gives_it(svc, page):
    busy_day(svc)
    page.goto(f"{BASE_URL}/console")
    open_with(page, OPS)
    wait_for_day(page)
    check_day(page, svc)
    shot(page, "3-busy-day")


def test_an_empty_day(svc, page):
    expect(svc.reset(town_body()), 204)
    page.goto(f"{BASE_URL}/console")
    open_with(page, OPS)
    wait_for_day(page)
    check_day(page, svc)
    assert page.locator('[data-testid="orders"] > *').count() == 0
    shot(page, "4-empty-day")


def test_the_status_filter_shows_the_matching_orders(svc, page):
    busy_day(svc)
    page.goto(f"{BASE_URL}/console")
    open_with(page, OPS)
    wait_for_day(page)
    select = tid(page, "orders-status")
    assert select.evaluate("e => e.tagName") == "SELECT"
    assert select.evaluate("e => [...e.options].map(o => o.value)") == STATUSES
    for status in STATUSES[1:] + [""]:
        select.select_option(status)
        page.wait_for_load_state("networkidle")
        check_day(page, svc, status)
    select.select_option("placed")
    page.wait_for_load_state("networkidle")
    shot(page, "5-filter-placed")


def test_refresh_reads_again_keeping_token_and_filter(svc, page):
    busy_day(svc, n=20)
    page.goto(f"{BASE_URL}/console")
    open_with(page, OPS)
    wait_for_day(page)
    tid(page, "orders-status").select_option("placed")
    page.wait_for_load_state("networkidle")
    at = svc.summary()["at"]
    for i in range(3):       # the day moves on behind the page
        svc.place(at + 60 + i, dropoff={"x": 120 + i, "y": 110})
    expect(svc.tick(at + 120), 200)
    tid(page, "console-refresh").click()
    page.wait_for_load_state("networkidle")
    assert tid(page, "console-token").input_value() == OPS
    assert tid(page, "orders-status").input_value() == "placed"
    check_day(page, svc, "placed")
    shot(page, "6-after-refresh")


def test_a_wrong_token_after_a_good_one_hides_the_day(svc, page):
    busy_day(svc, n=10)
    page.goto(f"{BASE_URL}/console")
    open_with(page, OPS)
    wait_for_day(page)
    open_with(page, U1["token"])
    page.wait_for_selector('[data-testid="console-error"]', state="visible", timeout=5000)
    assert shown_day(page) == []
    open_with(page, OPS)
    wait_for_day(page)
    check_day(page, svc)
