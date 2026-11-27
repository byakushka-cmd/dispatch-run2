"""stage-3.md, "Traffic": the reset's traffic table, the rate at a time, the promise at the
rate at `ready_at`, and the courier's share still counted in blocks."""
import pytest

from conftest import R1, expect
from s3_local import promise, rate, town3

TABLE = [{"from": 0, "seconds_per_block": 20}, {"from": 14400, "seconds_per_block": 32},
         {"from": 21600, "seconds_per_block": 20}]


def test_the_spec_example_table_is_accepted(svc):
    expect(svc.reset(town3(traffic=TABLE)), 204)


@pytest.mark.parametrize("table", [
    [{"from": 0, "seconds_per_block": 5}],
    [{"from": 0, "seconds_per_block": 120}],
    [{"from": 0, "seconds_per_block": 20}, {"from": 1, "seconds_per_block": 7}],
], ids=["lowest rate", "highest rate", "from rising by one"])
def test_edge_tables_are_accepted(svc, table):
    expect(svc.reset(town3(traffic=table)), 204)


@pytest.mark.parametrize("table", [
    [],
    [{"from": 60, "seconds_per_block": 20}],
    [{"from": 0, "seconds_per_block": 20}, {"from": 0, "seconds_per_block": 30}],
    [{"from": 0, "seconds_per_block": 20}, {"from": 600, "seconds_per_block": 30},
     {"from": 300, "seconds_per_block": 20}],
    [{"from": 0, "seconds_per_block": 4}],
    [{"from": 0, "seconds_per_block": 121}],
    [{"from": 0, "seconds_per_block": 20.5}],
    [{"from": 0, "seconds_per_block": "20"}],
    [{"from": 0, "seconds_per_block": True}],
    [{"from": 0, "seconds_per_block": None}],
    [{"from": 0.0, "seconds_per_block": 20}],
    [{"from": 0}],
    [{"seconds_per_block": 20}],
    [{"from": 0, "seconds_per_block": 20}, {"from": -60, "seconds_per_block": 20}],
    [[0, 20]],
    {"from": 0, "seconds_per_block": 20},
    "20",
], ids=["empty", "first from not 0", "from repeated", "from falls", "rate 4", "rate 121",
        "rate float", "rate string", "rate bool", "rate null", "from float", "no rate",
        "no from", "negative from", "entry not object", "table not list", "string"])
def test_a_bad_traffic_table_is_validation_failed(svc, table):
    expect(svc.reset(town3(traffic=table)), 422, "validation_failed")


def test_rate_reads_the_last_entry_at_or_before_t():
    """The oracle the other tests use, against the spec's own example table."""
    assert [rate(TABLE, t) for t in (0, 14399, 14400, 21599, 21600, 99999)] == \
        [20, 20, 32, 32, 20, 20]


SLOW = [{"from": 0, "seconds_per_block": 20}, {"from": 700, "seconds_per_block": 40}]
DROP = {"x": 105, "y": 105}          # 10 blocks from r1


@pytest.mark.parametrize("at", [99, 100, 101, 1000])
def test_the_promise_uses_the_rate_at_ready_at(svc, at):
    """r1 prepares in 600 s, so an order placed at 100 is ready at 700, the first second of
    the 40-s rate, though it was placed under the 20-s rate."""
    expect(svc.reset(town3(traffic=SLOW)), 204)
    order, _ = svc.accepted(at, dropoff=DROP)
    assert order["ready_at"] == at + 600
    assert order["promised_by"] == promise(at + 600, R1["location"], DROP, SLOW)
    assert order["promised_by"] == at + 600 + (400 if at + 600 >= 700 else 200) + 900


def test_without_traffic_a_block_takes_20_seconds(svc):
    expect(svc.reset(town3()), 204)
    order, _ = svc.accepted(100, dropoff=DROP)
    assert order["promised_by"] == 700 + 200 + 900


def test_the_courier_share_counts_blocks_not_seconds(svc):
    """The same order delivered under 20 s and under 120 s a block gives the same ledger
    entry: §9's shares follow the blocks travelled."""
    entries = []
    for table in (None, [{"from": 0, "seconds_per_block": 120}]):
        expect(svc.reset(town3(traffic=table)), 204)
        svc.deliver(100, dropoff={"x": 130, "y": 120})
        ledger = expect(svc.ledger(), 200).json()["entries"]
        assert len(ledger) == 1
        entries.append(ledger[0])
    assert entries[0] == entries[1]
