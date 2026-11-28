from decimal import Decimal
from types import SimpleNamespace

import pytest

from depotload.capacity_estimate.estimation import (assess, decide, parse_samples,
                                                    parse_swaps, qualified)
from depotload.capacity_estimate.service import capacity_evidence, review_capacity
from depotload.depot_allocation.contracts import Allocation, Order, ShiftPlan
from depotload.dispatch_recheck.contracts import GateIssue
from depotload.dispatch_recheck.reconciliation import audit_plan
from depotload.pipeline import run


def sample(**adjust):
    row = {"coach": "C1", "duty": "D1", "bay": "N1", "start": 600, "ending": 640,
           "delivered_kwh": "48.80", "soc_before": 20, "soc_after": 40,
           "verified": True, "booked": 645}
    row.update(adjust)
    return row


def degraded_pair():
    return [sample(), sample(bay="N2", start=700, ending=745, delivered_kwh="36.60",
                             soc_before=40, soc_after=55, booked=750)]


def fleet(*coaches):
    return [SimpleNamespace(coach=coach, battery_kwh=nameplate)
            for coach, nameplate in coaches]


def test_two_independent_confirmations_switch_to_estimated_capacity():
    admitted = qualified(parse_samples(degraded_pair()), (), 900)
    assert len(admitted) == 2
    decision = decide("C1", 264, admitted)
    assert decision.source == "估算容量" and not decision.manual
    assert decision.capacity_kwh == Decimal("244.00")
    assert decision.confirmations == 2 and decision.qualified == 2


def test_insufficient_evidence_keeps_nameplate():
    decision = decide("C1", 264, qualified(parse_samples([sample()]), (), 900))
    assert decision.source == "铭牌容量"
    assert decision.capacity_kwh == Decimal("264")
    assert decision.confirmations == 1
    empty = decide("C1", 264, ())
    assert empty.source == "铭牌容量" and empty.qualified == 0


def test_unverified_sample_never_enters_estimation():
    assert qualified(parse_samples([sample(verified=False)]), (), 900) == ()


def test_late_booking_joins_estimation_only_after_posting():
    rows = degraded_pair()[:1] + [sample(bay="N2", start=700, ending=745, delivered_kwh="36.60",
                                         soc_before=40, soc_after=55, booked=950)]
    before = review_capacity(fleet(("C1", 264)), rows, [], 900)["C1"]
    assert before.qualified == 1 and before.source == "铭牌容量"
    after = review_capacity(fleet(("C1", 264)), rows, [], 960)["C1"]
    assert after.qualified == 2 and after.source == "估算容量"


def test_samples_before_pack_swap_do_not_count():
    rows = [sample(start=600, ending=640, booked=645),
            sample(bay="N2", start=720, ending=765, delivered_kwh="44.40",
                   soc_before=30, soc_after=50, booked=770)]
    swaps = [{"coach": "C1", "at": 700}]
    decision = review_capacity(fleet(("C1", 264)), rows, swaps, 900)["C1"]
    assert decision.qualified == 1 and decision.source == "铭牌容量"
    without_swap = review_capacity(fleet(("C1", 264)), rows, [], 900)["C1"]
    assert without_swap.qualified == 2 and without_swap.source == "估算容量"
    assert without_swap.capacity_kwh == Decimal("233.00")


def test_rise_below_ten_points_has_too_much_rounding_error():
    tiny = parse_samples([sample(soc_before=50, soc_after=59, delivered_kwh="20.00")])
    assert qualified(tiny, (), 900) == ()
    edge = parse_samples([sample(soc_before=50, soc_after=60, delivered_kwh="24.00")])
    assert len(qualified(edge, (), 900)) == 1


def test_divergent_samples_go_manual_and_hold_no_gun():
    rows = [sample(delivered_kwh="40.00"),
            sample(bay="N2", start=660, ending=700, delivered_kwh="55.20",
                   soc_before=30, soc_after=54, booked=705)]
    decision = decide("C1", 228, qualified(parse_samples(rows), (), 900))
    assert decision.manual and decision.source == "人工点验"
    assert decision.spread_kwh == Decimal("30.00")


def test_spread_exactly_at_tenth_of_nameplate_stays_automatic():
    rows = [sample(delivered_kwh="45.60"),
            sample(bay="N2", start=660, ending=700, delivered_kwh="62.70",
                   soc_before=30, soc_after=55, booked=705)]
    decision = decide("C1", 228, qualified(parse_samples(rows), (), 900))
    assert decision.spread_kwh == Decimal("22.80")
    assert not decision.manual and decision.source == "铭牌容量"


def test_duplicate_session_idempotent_and_conflicting_session_dropped():
    assert len(qualified(parse_samples([sample(), sample()]), (), 900)) == 1
    conflict = parse_samples([sample(), sample(delivered_kwh="40.00")])
    assert qualified(conflict, (), 900) == ()


@pytest.mark.parametrize("changed", [
    {"delivered_kwh": "NaN"}, {"delivered_kwh": "-3"}, {"delivered_kwh": "700"},
    {"soc_before": 40, "soc_after": 40}, {"soc_before": -1}, {"soc_after": 101},
    {"soc_before": True}, {"verified": 1}, {"ending": 600}, {"booked": -1},
    {"start": 605.5},
])
def test_invalid_sample_rejected(changed):
    with pytest.raises(ValueError):
        parse_samples([sample(**changed)])


def test_missing_fields_and_bad_swap_rejected():
    with pytest.raises(ValueError, match="必填"):
        parse_samples([{"coach": "C1"}])
    with pytest.raises(ValueError, match="必填"):
        parse_swaps([{"at": 700}])
    with pytest.raises(ValueError, match="分钟"):
        parse_swaps([{"coach": "C1", "at": -5}])
    with pytest.raises(ValueError, match="时点"):
        qualified((), (), -1)


def test_assess_covers_every_coach_and_evidence_is_serializable():
    decisions = review_capacity(fleet(("C1", 264), ("C2", 228)), degraded_pair(), [], 900)
    assert set(decisions) == {"C1", "C2"}
    assert decisions["C1"].source == "估算容量"
    assert decisions["C2"].source == "铭牌容量" and decisions["C2"].qualified == 0
    rows = capacity_evidence(decisions)
    assert [row["coach"] for row in rows] == ["C1", "C2"]
    assert rows[0]["estimates_kwh"] == [244.0, 244.0]


def shift_plan(needed):
    return ShiftPlan((Order("DA", "安排充电", needed, needed, ()),),
                     (Allocation("DA", "B", "G1", "F", 30, 45, needed),), needed)


def test_handover_rechecks_gap_with_same_estimate():
    plan = shift_plan(Decimal("12.34"))
    good = audit_plan(plan, {"DA": 50}, {("F", 30): 60}, 5, "d", {"DA": Decimal("12.34")})
    assert good.ready
    drift = audit_plan(plan, {"DA": 50}, {("F", 30): 60}, 5, "d", {"DA": Decimal("12.35")})
    assert not drift.ready
    assert GateIssue.NEED_ESTIMATE_DIFF in {item.name for item in drift.issues}
    for expectations in ({}, {"DA": Decimal("12.34"), "DB": Decimal("3")}):
        check = audit_plan(plan, {"DA": 50}, {("F", 30): 60}, 5, "d", expectations)
        assert GateIssue.NEED_ESTIMATE_DIFF in {item.name for item in check.issues}


def test_pipeline_recomputes_gap_with_estimated_capacity():
    batch = run()
    row = next(item for item in batch["rows"] if item["duty"] == "北-312")
    assert row["capacity_source"] == "估算容量"
    assert row["capacity_kwh"] == pytest.approx(244.0)
    assert row["needed"] == pytest.approx(row["route_kwh"] + 24 - 244.0 * 0.09, abs=0.01)


def test_pipeline_single_confirmation_keeps_nameplate():
    batch = run()
    row = next(item for item in batch["rows"] if item["duty"] == "北-313")
    assert row["capacity_source"] == "铭牌容量"
    assert row["capacity_kwh"] == pytest.approx(282.0)


def test_pipeline_divergent_coach_goes_manual_without_gun_slot():
    batch = run()
    row = next(item for item in batch["rows"] if item["duty"] == "北-314")
    assert row["status"] == "人工点验"
    assert row["assigned"] == 0
    assert "容量样本分歧" in row["reasons"]
    slots = [item for item in batch["stages"][4]["records"] if "bay" in item]
    assert slots and not any(item["duty"] == "北-314" for item in slots)


def test_pipeline_capacity_evidence_and_handover_recheck():
    batch = run()
    regression = {item["coach"]: item for item in batch["stages"][2]["records"] if "qualified" in item}
    assert regression["ZL-422"]["source"] == "估算容量"
    assert regression["ZL-424"]["source"] == "人工点验"
    assert regression["ZL-426"]["qualified"] == 1
    assert regression["ZL-427"]["qualified"] == 0
    review = batch["stages"][-1]["records"]
    assert review[0]["ready"]
    marker = next(item for item in review if "need_rechecked" in item)
    assert marker["need_rechecked"] == len(batch["rows"])
    assert marker["need_mismatch"] == 0
