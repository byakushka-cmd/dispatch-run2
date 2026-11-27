"""stage-1 §2 durability and §11 export/import, on a stage-2 day: couriers holding several
orders, routes, couriers on their way and shared-travel pay half-travelled must all survive a
transfer to a fresh service or a SIGKILL, and the day must go on exactly as without it."""
from conftest import OPS, SLOW_LIMIT, expect
from shadow import Driver, busy_orders, mixed_town
from test_transfer_restart import kill_restart, needs_container


def play(svc, interrupt=None, at=2000):
    """Play a busy mixed-capacity day; `interrupt(svc)` runs once, at the first answer at
    or after `at`. Returns the shadow and every answer's body, in order."""
    body = mixed_town((1, 2, 3, 4))
    expect(svc.reset(body), 204)
    done = []

    def hook(driver, now):
        if interrupt and not done and now >= at:
            done.append(now)
            before = expect(svc.couriers(), 200).json()
            interrupt(svc)
            assert expect(svc.couriers(), 200).json() == before
            driver.shadow.verify(svc, OPS)

    shadow = Driver(svc, body, busy_orders(36, every=50), on_answer=hook).play()
    shadow.verify(svc, OPS)
    return shadow, done


def transfer(svc):
    doc = expect(svc.req("GET", "/_test/export", timeout=SLOW_LIMIT), 200).json()
    expect(svc.reset(), 204)
    expect(svc.req("POST", "/_test/import", json=doc, timeout=SLOW_LIMIT), 204)


def test_a_stage_2_day_goes_on_the_same_after_a_transfer(svc):
    plain, _ = play(svc)
    moved, done = play(svc, transfer)
    assert done, "the day ended before the transfer"
    assert moved.summary() == plain.summary()
    assert moved.ledger == plain.ledger


@needs_container
def test_a_stage_2_day_goes_on_the_same_after_a_kill(svc):
    plain, _ = play(svc)
    killed, done = play(svc, kill_restart)
    assert done, "the day ended before the kill"
    assert killed.summary() == plain.summary()
    assert killed.ledger == plain.ledger
