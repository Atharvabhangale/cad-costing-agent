"""A groove inside a bore: recognized, suggested, timed, and reached by a boring bar.

Before this, recognition read a groove inside a bore as an enclosed void — its
two walls look like floors from inside the groove — and the suggestions
declined it as "an internal void or a modelling artefact": it was in no plan
and no cost. The expected answers are stated from how each fixture is built
(`tests/approach_fixtures.py`).
"""

from __future__ import annotations

import math

import pytest
from fastapi.testclient import TestClient

from cad_costing_agent.features.approach import approach_directions, shape_and_features
from cad_costing_agent.features.model import Confidence
from cad_costing_agent.main import app
from cad_costing_agent.manufacturing_plan import build_plan
from cad_costing_agent.operation_suggestions import INTERNAL_GROOVE_RULE, TURNING, suggest_operations
from cad_costing_agent.operation_time import (
    DEFAULT_ASSUMPTIONS,
    INTERNAL_GROOVE_METHOD,
    TimeStatus,
    estimate_operation_time,
)
from cad_costing_agent.process_classification import classify_process
from cad_costing_agent.setup_proposal import features_to_analyse, propose_setups, turned_feature_ids
from tests import approach_fixtures

client = TestClient(app)


def _recognized(fixture):
    return shape_and_features(fixture(), "step")


def _holes(recognition):
    return {f.feature_id: f for f in recognition.features if f.feature_type.value == "hole"}


def _groove(recognition):
    return next(f for f in recognition.features if f.subtype == "internal_groove")


# ----------------------------------------------------------- recognition


def test_a_groove_inside_a_bore_is_an_internal_groove_not_an_enclosed_void():
    _, recognition = _recognized(approach_fixtures.tube_with_internal_groove)
    holes = _holes(recognition)
    groove = _groove(recognition)

    assert groove.dimensions == {"diameter_mm": 26.0, "depth_mm": 6.0, "bore_diameter_mm": 20.0}
    assert groove.confidence is Confidence.HIGH
    assert groove.detection_method == "complete_internal_cylinder_opening_into_a_narrower_coaxial_bore"
    assert any("opens into it: an internal groove" in line for line in groove.evidence)
    # The bore it opens into stays its own hole, on each side: nothing is merged.
    others = [h for h in holes.values() if h.feature_id != groove.feature_id]
    assert sorted((h.subtype, h.dimensions["diameter_mm"]) for h in others) == [
        ("through", 20.0),
        ("through", 20.0),
    ]


def test_a_recess_at_the_bottom_of_a_blind_bore_is_read_the_same_way():
    _, recognition = _recognized(approach_fixtures.blind_bore_with_bottom_recess)
    groove = _groove(recognition)
    assert groove.dimensions["diameter_mm"] == 26.0 and groove.dimensions["bore_diameter_mm"] == 20.0


def test_a_void_no_bore_opens_into_stays_enclosed():
    _, recognition = _recognized(approach_fixtures.block_with_sealed_void)
    (void,) = _holes(recognition).values()
    assert void.subtype == "enclosed" and void.confidence is Confidence.LOW
    assert "bore_diameter_mm" not in void.dimensions


# ----------------------------------------------------------- suggestion and time


def test_on_a_body_turned_about_it_the_groove_is_suggested_for_turning():
    _, recognition = _recognized(approach_fixtures.tube_with_internal_groove)
    result = suggest_operations(recognition)
    groove = _groove(recognition)
    (suggestion,) = [s for s in result.suggestions if s.feature_id == groove.feature_id]

    assert suggestion.operation_type == TURNING
    assert suggestion.rule_id == INTERNAL_GROOVE_RULE
    assert suggestion.confidence is Confidence.MEDIUM
    plan = build_plan(result.suggestions, units="mm")
    line = next(o for o in plan.operations if o.feature_ids == [groove.feature_id])
    assert line.operation_name == "Turn internal groove Ø26 mm × 6 mm wide in a Ø20 mm bore"


def test_on_a_body_that_does_not_turn_about_it_the_groove_is_declined_with_the_reason():
    _, recognition = _recognized(approach_fixtures.block_with_internal_groove)
    result = suggest_operations(recognition)
    groove = _groove(recognition)

    assert not [s for s in result.suggestions if s.feature_id == groove.feature_id]
    (declined,) = [d for d in result.declined if d.feature_id == groove.feature_id]
    assert declined.rule_id == "internal_groove_off_turning_axis_declined"
    assert "circular interpolation with a slotting cutter" in declined.reason


def test_the_groove_is_timed_from_the_bore_it_is_cut_from():
    estimate = estimate_operation_time(
        operation_type="turning",
        feature_type="hole",
        feature_subtype="internal_groove",
        dimensions={"diameter_mm": 26.0, "depth_mm": 6.0, "bore_diameter_mm": 20.0},
    )
    a = DEFAULT_ASSUMPTIONS
    rpm = min(max(1000 * a.turning_cutting_speed_m_per_min / (math.pi * 26.0), a.min_spindle_rpm), a.max_spindle_rpm)
    passes = math.ceil(3.0 / a.turning_depth_of_cut_mm)  # (26 - 20) / 2 of radial stock
    expected = passes * (6.0 + a.turning_approach_mm) / (a.turning_feed_mm_per_rev * rpm)

    assert estimate.time_status is TimeStatus.ESTIMATED
    assert estimate.method == INTERNAL_GROOVE_METHOD
    assert estimate.cycle_time_minutes == round(expected, 2)
    assert estimate.parameters["passes"] == passes
    assert any("can only under-state" in line for line in estimate.assumptions)


@pytest.mark.parametrize(
    "dimensions, missing",
    [
        ({"diameter_mm": 26.0, "depth_mm": 6.0}, ["bore_diameter_mm"]),
        ({"diameter_mm": 20.0, "depth_mm": 6.0, "bore_diameter_mm": 20.0}, ["bore_diameter_mm"]),
    ],
)
def test_a_groove_without_its_bore_or_with_no_stock_needs_a_time_typed(dimensions, missing):
    estimate = estimate_operation_time(
        operation_type="turning", feature_type="hole", feature_subtype="internal_groove", dimensions=dimensions
    )
    assert estimate.time_status is TimeStatus.NEEDS_USER_INPUT
    assert estimate.cycle_time_minutes is None
    assert estimate.missing == missing


def test_the_route_turns_a_part_whose_turned_work_includes_an_internal_groove():
    _, recognition = _recognized(approach_fixtures.tube_with_internal_groove)
    suggestions = suggest_operations(recognition)
    route = classify_process(recognition, suggestions).system_route
    assert route is not None and "turning" in {stage.stage for stage in route.stages}


# ----------------------------------------------------------- the boring bar's reach


def _bar(fixture, ratio=None):
    shape, recognition = _recognized(fixture)
    plan = build_plan(suggest_operations(recognition).suggestions, units="mm")
    approaches = approach_directions(
        shape,
        features_to_analyse(plan, list(recognition.features)),
        turned=turned_feature_ids(plan),
        boring_bar_overhang_ratio=ratio,
    )
    groove = _groove(recognition)
    return plan, approaches, next(a for a in approaches if a.feature_id == groove.feature_id)


def test_a_bar_reaches_a_groove_in_a_through_bore_from_either_end_and_says_how_far():
    _, _, approach = _bar(approach_fixtures.tube_with_internal_groove)

    assert approach.rule == "turned_boring_bar" and approach.status == "reachable"
    assert sorted(c.direction_key for c in approach.candidates if c.reachable) == ["+Z", "-Z"]
    for candidate in approach.candidates:
        assert candidate.kind == "lathe"
        # Ø20 bore less the 3 mm the insert reaches beyond it; 60 - 27 = 33 mm to the far wall.
        assert "at most a Ø17.0 mm bar" in candidate.reason
        assert "overhanging 33.0 mm: L/D at least 1.94" in candidate.reason
        assert "the reach itself is not judged" in candidate.reason


def test_a_stated_longest_overhang_is_enforced():
    _, _, within = _bar(approach_fixtures.tube_with_internal_groove, ratio=4.0)
    assert within.status == "reachable"
    assert all("within the stated longest 4" in c.reason for c in within.candidates)

    _, _, beyond = _bar(approach_fixtures.tube_with_internal_groove, ratio=1.5)
    assert beyond.status == "unreachable"
    assert all("beyond the stated longest 1.5" in c.reason for c in beyond.candidates)


def test_a_recess_at_the_bottom_of_a_blind_bore_is_reached_from_the_open_end_only():
    _, _, approach = _bar(approach_fixtures.blind_bore_with_bottom_recess)
    by_end = {c.direction_key: c for c in approach.candidates}

    assert by_end["+Z"].reachable and "overhanging 50.0 mm: L/D at least 2.94" in by_end["+Z"].reason
    assert not by_end["-Z"].reachable
    assert "the bore is closed toward this end: material 3.000 mm along the axis" in by_end["-Z"].reason


def test_milling_an_internal_groove_has_no_approach_and_says_why():
    shape, recognition = _recognized(approach_fixtures.block_with_internal_groove)
    groove = _groove(recognition)
    (approach,) = approach_directions(shape, [groove])
    assert approach.status == "no_approach"
    assert approach.rule == "internal_groove_milling_no_approach"


# ----------------------------------------------------------- the proposal


def test_the_groove_joins_a_lathe_chucking_and_the_proposal_states_the_bar_limit():
    plan, approaches, approach = _bar(approach_fixtures.tube_with_internal_groove)
    proposal = propose_setups(plan, approaches)
    line = next(o for o in plan.operations if o.feature_ids == [approach.feature_id])

    home = next(s for s in proposal.setups if line.operation_id in s.operation_ids)
    assert home.machine == "lathe"
    assert proposal.unplaced == []
    assert proposal.boring_bar_overhang_ratio is None
    assert any("reported, not judged" in limit for limit in proposal.limitations)


def test_a_groove_beyond_the_stated_overhang_is_left_unplaced_with_the_reason():
    plan, approaches, approach = _bar(approach_fixtures.tube_with_internal_groove, ratio=1.5)
    proposal = propose_setups(plan, approaches, boring_bar_overhang_ratio=1.5)
    line = next(o for o in plan.operations if o.feature_ids == [approach.feature_id])

    (unplaced,) = [u for u in proposal.unplaced if u.operation_id == line.operation_id]
    assert unplaced.status == "unreachable" and "beyond the stated longest 1.5" in unplaced.reason
    assert proposal.boring_bar_overhang_ratio == 1.5
    assert any("needing more than the stated 1.5 is refused" in limit for limit in proposal.limitations)


def test_the_endpoint_takes_the_overhang_ratio_and_refuses_a_nonsense_one():
    data = approach_fixtures.tube_with_internal_groove()
    _, recognition = _recognized(approach_fixtures.tube_with_internal_groove)
    plan = build_plan(suggest_operations(recognition).suggestions, units="mm")
    line = next(o for o in plan.operations if o.operation_name.startswith("Turn internal groove"))

    def propose(**extra):
        return client.post(
            "/cad/setups/propose",
            files={"file": ("tube.step", data)},
            data={"manufacturing_plan": plan.model_dump_json(), **extra},
        )

    unjudged = propose().json()
    assert line.operation_id not in [u["operation_id"] for u in unjudged["unplaced"]]
    refused = propose(boring_bar_overhang_ratio="1.5").json()
    assert line.operation_id in [u["operation_id"] for u in refused["unplaced"]]
    assert refused["boring_bar_overhang_ratio"] == 1.5
    for bad in ("0", "-2", "500"):
        assert propose(boring_bar_overhang_ratio=bad).status_code == 422, bad
