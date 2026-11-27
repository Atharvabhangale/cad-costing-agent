"""Setups proposed from tool approach directions, with a straight-ray access check.

The expected answers below are stated from how each fixture is built
(`tests/approach_fixtures.py`), not read back from the code: a blind hole on top
is reached along +Z and nowhere else, a hole under an overhanging flange is
blocked along +Z by material exactly 30 mm up, and so on.

What is defended, in order:

1. the approach directions and the access check, per fixture;
2. the proposal's exact grouping, its determinism and its confidence cap;
3. that nothing changes until a person applies it — the default plan stays
   byte-for-byte what `build_plan` produces;
4. that applying writes `user_setup_id` beside an untouched `system_setup_id`,
   records where the grouping came from, invents no time, and moves the cost by
   exactly the extra setup's committed time at the machine rate;
5. refusals for geometry with no exact faces, per-component scope, and the
   module boundaries.
"""

from __future__ import annotations

import ast
import json
import re
from functools import lru_cache
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cad_costing_agent.features.approach import (
    ApproachUnavailable,
    approach_directions,
    shape_and_features,
)
from cad_costing_agent.features.model import Confidence, Point3D
from cad_costing_agent.main import STATIC_PATH, app
from cad_costing_agent.manufacturing_plan import (
    DEFAULT_SETUP_ID,
    ManufacturingPlan,
    ManufacturingSetup,
    PlannedOperation,
    build_plan,
)
from cad_costing_agent.operation_feedback import feedback_from_plan
from cad_costing_agent.operation_suggestions import UserAction, suggest_operations
from cad_costing_agent.setup_proposal import (
    APPROACH_GROUPING,
    SetupProposal,
    apply_setup_proposal,
    features_to_analyse,
    propose_setups,
    turned_feature_ids,
)
from tests import approach_fixtures, faceted_fixtures, iges_fixtures, step_fixtures
from tests.assembly_fixtures import pump_assembly

client = TestClient(app)

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "cad_costing_agent"

# poc-default's drilling machine rate, to check the setup arithmetic by hand.
DRILLING_MACHINE_RATE = 1800.0


@lru_cache(maxsize=None)
def fixture_bytes(name: str) -> bytes:
    source = getattr(approach_fixtures, name, None) or getattr(step_fixtures, name)
    return source()


@lru_cache(maxsize=None)
def _analysed(name: str):
    shape, recognition = shape_and_features(fixture_bytes(name), "step")
    plan = build_plan(
        suggest_operations(recognition).suggestions,
        units=recognition.units,
        source_filename=f"{name}.step",
    )
    return shape, recognition, plan.model_dump_json()


def full_plan(name: str) -> ManufacturingPlan:
    return ManufacturingPlan.model_validate_json(_analysed(name)[2])


def holes_only(name: str) -> ManufacturingPlan:
    """The plan with every facing operation removed, as an engineer would remove them."""
    plan = full_plan(name)
    return plan.model_copy(
        update={
            "operations": [
                o if o.feature_type == "hole" else o.rejected() for o in plan.operations
            ]
        }
    )


def approaches(name: str):
    shape, recognition, _ = _analysed(name)
    return {a.feature_id: a for a in approach_directions(shape, list(recognition.features))}


def propose(name: str, plan: ManufacturingPlan) -> SetupProposal:
    shape, recognition, _ = _analysed(name)
    return propose_setups(
        plan, approach_directions(shape, features_to_analyse(plan, list(recognition.features)))
    )


def grouping(proposal: SetupProposal) -> list[tuple[str, list[str]]]:
    return [(s.direction_key, s.feature_ids) for s in proposal.setups]


def post_propose(name: str, plan: ManufacturingPlan, path: str = "/cad/setups/propose", **data):
    return client.post(
        path,
        files={"file": (f"{name}.step", fixture_bytes(name), "application/octet-stream")},
        data={"manufacturing_plan": plan.model_dump_json(), **data},
    )


# ----------------------------------------------------------- 1. approach directions


@pytest.mark.parametrize(
    "fixture, feature_id, reachable, blocked",
    [
        ("block_with_top_holes", "H-001", ["+Z"], []),
        ("block_with_top_holes", "H-002", ["+Z"], []),
        ("block_with_top_and_side_holes", "H-001", ["+Z"], []),
        ("block_with_top_and_side_holes", "H-002", ["+X"], []),
        ("block_with_top_and_bottom_holes", "H-001", ["+Z"], []),
        ("block_with_top_and_bottom_holes", "H-002", ["-Z"], []),
        ("block_with_through_hole", "H-001", ["+Z", "-Z"], []),
        ("bracket_with_overhung_through_hole", "H-001", ["-Z"], ["+Z"]),
        ("bracket_with_unreachable_blind_hole", "H-001", [], ["+Z"]),
    ],
)
def test_each_hole_is_approached_only_from_its_open_ends(fixture, feature_id, reachable, blocked):
    approach = approaches(fixture)[feature_id]

    assert [c.direction_key for c in approach.candidates if c.reachable] == reachable
    assert [c.direction_key for c in approach.candidates if not c.reachable] == blocked
    assert all(c.kind == "primary" for c in approach.candidates)


def test_a_blind_hole_is_approached_along_its_floors_outward_normal():
    """Read from the B-Rep: the floor's normal points out through the open end."""
    approach = approaches("block_with_top_and_bottom_holes")
    top, bottom = approach["H-001"], approach["H-002"]

    assert top.rule == bottom.rule == "blind_hole_open_end"
    assert top.candidates[0].direction.as_tuple() == (0.0, 0.0, 1.0)
    assert bottom.candidates[0].direction.as_tuple() == (0.0, 0.0, -1.0)
    assert "floor of this blind hole" in top.candidates[0].basis
    # The rays start at the open end: z = 20 on top, z = 0 underneath, lifted 0.01 mm.
    assert top.candidates[0].origin.z == pytest.approx(20.01)
    assert bottom.candidates[0].origin.z == pytest.approx(-0.01)


def test_a_blocked_direction_names_how_many_rays_hit_and_how_far_away():
    """The flange's underside is at z = 40 and the hole's top end at z = 10."""
    blocked = next(
        c for c in approaches("bracket_with_overhung_through_hole")["H-001"].candidates
        if c.direction_key == "+Z"
    )

    assert blocked.reachable is False
    assert blocked.rays_cast == blocked.rays_blocked == 5
    assert blocked.nearest_hit_mm == pytest.approx(29.99)
    assert blocked.reason == (
        "not reachable along +Z (top): 5 of 5 ray(s) hit material, the nearest 29.990 mm away"
    )


def test_a_feature_with_no_clear_direction_is_reported_unreachable_not_assigned():
    approach = approaches("bracket_with_unreachable_blind_hole")["H-001"]

    assert approach.status == "unreachable"
    assert approach.reason.startswith("not reachable along any candidate direction")


def test_a_counterbore_and_a_countersink_are_approached_from_their_cut_side_only():
    counterbore = approaches("block_with_counterbore")["H-001"]
    countersink = approaches("block_with_countersunk_hole")["H-001"]

    assert [c.direction_key for c in counterbore.candidates] == ["+Z"]
    assert counterbore.rule == "counterbore_open_end"
    assert [c.direction_key for c in countersink.candidates] == ["+Z"]
    assert countersink.rule == "through_hole_countersunk_end"


def test_a_pocket_is_approached_along_its_floor_normal():
    approach = approaches("block_with_pocket")["PKT-001"]

    assert [(c.direction_key, c.reachable) for c in approach.candidates] == [("+Z", True)]
    assert approach.candidates[0].rays_cast == 9


def test_a_planar_face_is_faced_head_on_or_side_milled_by_the_flank():
    """The block's +X face: head-on along +X, by the flank along the four
    directions in its plane, and never from behind (−X)."""
    plane = next(
        a for a in approaches("block_with_top_holes").values()
        if a.feature_type == "plane" and a.candidates and any(
            c.direction_key == "+X" and c.kind == "primary" for c in a.candidates
        )
    )

    kinds = {c.direction_key: c.kind for c in plane.candidates}
    assert kinds == {"+Z": "flank", "-Z": "flank", "+X": "primary", "+Y": "flank", "-Y": "flank"}
    assert all(c.reachable for c in plane.candidates)


def test_a_blend_takes_the_normals_of_the_planes_it_blends():
    approach = approaches("block_with_fillet")["FIL-001"]

    # The two faces it rounds between, not the two end faces it merely meets.
    # A blended plane reaches it, so no fallback is added beside it.
    assert approach.rule == "fillet_neighbour_normals"
    assert len(approach.candidates) == 2
    assert all(c.reachable and c.kind == "primary" for c in approach.candidates)
    assert all("blends into" in c.basis for c in approach.candidates)


def test_an_unturned_shaft_is_a_boss_profiled_from_its_free_end():
    # Ø30 × 40 from z = 0, then Ø20 × 30 on top. Profiled round with a tool
    # parallel to the axis, the Ø30 is clear both ways (the Ø20 sits inside its
    # radius), and the Ø20 only from the top: the shoulder is under it.
    shape, recognition = shape_and_features(step_fixtures.stepped_shaft_with_cross_hole(), "step")
    result = {a.feature_id: a for a in approach_directions(shape, list(recognition.features))}

    cylinders = {
        round(f.dimensions["diameter_mm"]): result[f.feature_id]
        for f in recognition.features
        if f.feature_type.value == "cylinder"
    }
    assert set(cylinders) == {30, 20}
    for approach in cylinders.values():
        assert approach.rule == "boss_axis_flank"
        assert all(c.kind == "flank" and "parallel to the boss" in c.basis for c in approach.candidates)
    assert cylinders[30].reachable_keys == ["+Z", "-Z"]
    assert cylinders[20].reachable_keys == ["+Z"]
    ambiguous = [a for a in result.values() if a.subtype == "ambiguous"]
    assert ambiguous and ambiguous[0].status == "no_approach"


def test_a_turned_feature_gets_the_lathe_rule_and_never_a_milling_kind():
    shape, recognition = shape_and_features(step_fixtures.stepped_shaft_with_cross_hole(), "step")
    cylinder_ids = {f.feature_id for f in recognition.features if f.feature_type.value == "cylinder"}
    result = approach_directions(shape, list(recognition.features), turned=cylinder_ids)

    turned = [a for a in result if a.feature_id in cylinder_ids]
    assert turned and all(a.rule == "turned_about_axis" for a in turned)
    assert all(c.kind == "lathe" for a in turned for c in a.candidates)
    assert all(c.kind != "lathe" for a in result if a.feature_id not in cylinder_ids for c in a.candidates)


def test_a_full_round_is_reached_from_its_arc_and_along_its_axis_when_no_blended_plane_reaches_it():
    # The R16 half round under the rib faces −Z at its middle and ±Y at its
    # edges; the side planes are square to its middle, so the neighbour rule
    # offers nothing. A tool parallel to its axis profiles it from either open end.
    shape, recognition = shape_and_features(approach_fixtures.rib_with_full_round_edge(), "step")
    fillet = next(f for f in recognition.features if f.feature_type.value == "fillet")
    approach = approach_directions(shape, [fillet])[0]

    assert approach.rule == "fillet_fallback"
    assert approach.status == "reachable"
    # Head-on from the middle of its 180° arc, read from the cylinder's own U
    # bounds; and by the flank from either open end.
    assert approach.reachable_keys == ["-Z", "+X", "-X"]
    middle = next(c for c in approach.candidates if c.direction_key == "-Z")
    assert middle.kind == "primary" and "the middle of the 180° arc" in middle.basis
    assert [c.kind for c in approach.candidates if c.direction_key in ("+X", "-X")] == ["flank", "flank"]
    assert all("offered because no plane it blends into reaches it" in c.basis for c in approach.candidates)


def test_each_body_of_a_multi_body_part_is_checked_against_itself_only():
    from cad_costing_agent.features.approach import BODY_NOTE, _plane
    from cad_costing_agent.features.rays import ShapeRays

    shape, recognition = shape_and_features(approach_fixtures.lug_with_bush_as_two_bodies(), "step")
    plan = build_plan(suggest_operations(recognition).suggestions, units="mm")
    approaches = approach_directions(
        shape, features_to_analyse(plan, list(recognition.features)), turned=turned_feature_ids(plan)
    )
    by_id = {a.feature_id: a for a in approaches}
    lug_faces = [
        f for f in recognition.features
        if f.feature_type.value == "plane" and f.solid_index == 0 and round(f.dimensions["area_mm2"]) == 3399
    ]
    assert len(lug_faces) == 2
    for face in lug_faces:
        own = by_id[face.feature_id]
        assert own.solid_index == 0
        head_on = [c for c in own.candidates if c.kind == "primary"]
        assert head_on and all(c.reachable for c in head_on)
        # The same face checked against both bodies at once is blocked by the bush.
        assert not _plane(ShapeRays(shape), face).candidates[0].reachable

    proposal = propose_setups(plan, approaches)
    assert BODY_NOTE in proposal.limitations
    features = {f.feature_id: f for f in recognition.features}
    for setup in proposal.setups:
        bodies = {features[fid].solid_index for fid in setup.feature_ids}
        assert bodies == {setup.solid_index}
        assert setup.direction_label.endswith(f"body {setup.solid_index + 1}")


def test_a_one_body_part_carries_no_body_note_or_body_label():
    shape, recognition = shape_and_features(approach_fixtures.block_with_top_and_side_holes(), "step")
    plan = build_plan(suggest_operations(recognition).suggestions, units="mm")
    proposal = propose_setups(
        plan, approach_directions(shape, features_to_analyse(plan, list(recognition.features)))
    )
    assert all(a.solid_index is None for a in proposal.features)
    assert all(s.solid_index is None and "body" not in s.direction_label for s in proposal.setups)
    assert not any("several bodies" in line for line in proposal.limitations)


def test_rays_restricted_to_one_body_agree_batched_and_single():
    from cad_costing_agent.features.approach import _solids
    from cad_costing_agent.features.rays import ShapeRays

    shape, _ = shape_and_features(approach_fixtures.lug_with_bush_as_two_bodies(), "step")
    for solid in _solids(shape):
        rays = ShapeRays(shape, obstacle=solid)
        origins = []
        for index in range(1, rays.faces.Extent() + 1):
            for point, normal in rays.samples(index, (5,)):
                origins.append(tuple(p + n * 0.01 for p, n in zip(point, normal)))
        for direction in ((1.0, 0.0, 0.0), (-1.0, 0.0, 0.0), (0.0, 0.0, 1.0)):
            batched = rays.blocked_along(origins, direction)
            single = [rays.first_hit(origin, direction) for origin in origins]
            assert batched == [(evaluated, hit is not None) for evaluated, hit in single]


def test_faceted_geometry_is_refused_with_its_reason():
    with pytest.raises(ApproachUnavailable, match="faceted export"):
        shape_and_features(faceted_fixtures.faceted_block_with_blind_hole(), "step")


# ----------------------------------------------------------- 2. the proposal


@pytest.mark.parametrize(
    "fixture, expected",
    [
        ("block_with_top_holes", [("+Z", ["H-001", "H-002"])]),
        ("block_with_top_and_side_holes", [("+Z", ["H-001"]), ("+X", ["H-002"])]),
        ("block_with_top_and_bottom_holes", [("+Z", ["H-001"]), ("-Z", ["H-002"])]),
        # Reachable from either end; the fixed order breaks the tie.
        ("block_with_through_hole", [("+Z", ["H-001"])]),
        ("bracket_with_overhung_through_hole", [("-Z", ["H-001"])]),
        ("bracket_with_unreachable_blind_hole", []),
    ],
)
def test_holes_are_grouped_one_setup_per_direction(fixture, expected):
    assert grouping(propose(fixture, holes_only(fixture))) == expected


def test_facing_the_whole_block_adds_exactly_the_flip_for_its_bottom_face():
    """Top, holes and the four sides (by the flank) from +Z; the bottom face
    can only be faced from −Z or side-milled, and head-on wins the tie."""
    proposal = propose("block_with_top_holes", full_plan("block_with_top_holes"))

    assert [s.direction_key for s in proposal.setups] == ["+Z", "-Z"]
    top, bottom = proposal.setups
    assert top.feature_ids[:2] == ["H-001", "H-002"]
    assert len(top.operation_ids) == 7
    assert len(bottom.operation_ids) == 1
    assert [o.access for o in bottom.operations] == ["primary"]
    assert sorted(o.access for o in top.operations).count("flank") == 4


def test_an_unreachable_operation_is_listed_and_left_where_it_is():
    proposal = propose(
        "bracket_with_unreachable_blind_hole", full_plan("bracket_with_unreachable_blind_hole")
    )

    assert [u.feature_ids for u in proposal.unplaced] == [["H-001"]]
    assert proposal.unplaced[0].status == "unreachable"
    assert "29.990 mm away" in proposal.unplaced[0].reason
    assert "H-001" not in [fid for s in proposal.setups for fid in s.feature_ids]
    assert proposal.confidence is Confidence.LOW


def test_confidence_is_medium_at_most_and_low_when_anything_is_unplaced():
    clean = propose("block_with_top_holes", holes_only("block_with_top_holes"))

    assert clean.confidence is Confidence.MEDIUM
    assert "a ray is not a tool" in clean.confidence_reason
    with pytest.raises(ValueError, match="never high confidence"):
        SetupProposal(confidence=Confidence.HIGH)


def test_the_proposal_states_its_limits_and_its_machine():
    proposal = propose("block_with_top_holes", holes_only("block_with_top_holes"))

    assert proposal.machine == "3_axis_mill"
    assert "4-axis" in proposal.machine_note and "5-axis" in proposal.machine_note
    assert "not guaranteed to be the fewest" in proposal.algorithm_note
    assert proposal.cover_method == "fewest"
    text = " ".join(proposal.limitations)
    for limit in ("holder", "length", "Undercuts", "fixture"):
        assert limit in text


def test_the_fewest_setups_are_found_where_greedy_would_take_more():
    # Six operations. +Z reaches 1-4, −X reaches 1, 3, 5 and +X reaches 2, 4, 6.
    # Greedy takes +Z first and then still needs both sides: three setups.
    # −X and +X together reach all six: two.
    from cad_costing_agent.features.approach import ApproachCandidate, FeatureApproach

    plan = full_plan("block_with_top_and_side_holes")
    operations = [o for o in plan.ordered if o.feature_ids][:6]
    assert len(operations) == 6
    reach = {"+Z": {0, 1, 2, 3}, "-X": {0, 2, 4}, "+X": {1, 3, 5}}
    vectors = {"+Z": (0, 0, 1), "-X": (-1, 0, 0), "+X": (1, 0, 0)}
    fake = [
        FeatureApproach(
            feature_id=operation.feature_ids[0],
            feature_type="hole",
            status="reachable",
            rule="test",
            reason="test",
            candidates=[
                ApproachCandidate(
                    direction=Point3D.of(*vectors[key]),
                    direction_key=key,
                    direction_label=key,
                    kind="primary",
                    basis="test",
                    reachable=True,
                )
                for key in ("+Z", "-X", "+X")
                if index in reach[key]
            ],
        )
        for index, operation in enumerate(operations)
    ]
    kept = plan.model_copy(
        update={
            "operations": [
                o if o in operations else o.rejected() for o in plan.operations
            ]
        }
    )

    proposal = propose_setups(kept, fake)

    assert proposal.cover_method == "fewest"
    assert sorted(s.direction_key for s in proposal.setups) == ["+X", "-X"]
    assert sorted(op for s in proposal.setups for op in s.operation_ids) == sorted(
        o.operation_id for o in operations
    )


def _ring():
    shape, recognition = shape_and_features(approach_fixtures.ring_with_radial_windows(), "step")
    plan = build_plan(suggest_operations(recognition).suggestions, units="mm")
    features = features_to_analyse(plan, list(recognition.features))
    return shape, plan, features, turned_feature_ids(plan)


def _window_walls(plan):
    return {o.operation_id for o in plan.operations if o.operation_name.startswith("Mill plane 12 ")}


def test_window_walls_in_a_ring_are_not_placed_on_a_3_axis_mill():
    shape, plan, features, turned = _ring()
    proposal = propose_setups(plan, approach_directions(shape, features, turned=turned))

    walls = _window_walls(plan)
    assert len(walls) == 12
    assert {u.operation_id for u in proposal.unplaced} == walls
    assert proposal.machine == "3_axis_mill" and proposal.rotary_axis is None
    assert all(s.machine == "3_axis_mill" and s.index_positions == [] for s in proposal.setups)


def test_a_4_axis_indexer_places_every_window_wall_in_one_setup():
    shape, plan, features, turned = _ring()
    proposal = propose_setups(
        plan,
        approach_directions(shape, features, turned=turned, rotary_axis=(0.0, 0.0, 1.0)),
        machine="4_axis_indexer",
        rotary_axis="Z",
    )

    assert proposal.unplaced == []
    indexed = [s for s in proposal.setups if s.machine == "4_axis_indexer"]
    assert len(indexed) == 1
    assert set(indexed[0].operation_ids) == _window_walls(plan)
    assert indexed[0].direction_label == "4-axis, indexed about Z"
    # Three lines through opposite windows, each reaching four walls: the fewest.
    assert len(indexed[0].index_positions) == 3
    assert indexed[0].index_cover_method == "fewest"
    assert all(placed.access == "flank" for placed in indexed[0].operations)
    assert all("4-axis indexer" in placed.evidence for placed in indexed[0].operations)
    # Directions along the rotary axis are still their own setups.
    assert {s.direction_key for s in proposal.setups if s.machine == "3_axis_mill"} == {"+Z", "-Z"}
    assert "about the Z axis" in proposal.machine_note
    assert "index line timed per part" in proposal.machine_note
    assert "never put in the setup" in proposal.machine_note
    assert proposal.confidence is Confidence.MEDIUM


def test_the_indexer_needs_a_rotary_axis_and_the_mill_takes_none():
    shape, plan, features, turned = _ring()
    approaches = approach_directions(shape, features, turned=turned)
    with pytest.raises(ValueError, match="rotary axis"):
        propose_setups(plan, approaches, machine="4_axis_indexer")
    with pytest.raises(ValueError, match="rotary axis"):
        propose_setups(plan, approaches, rotary_axis="Z")
    with pytest.raises(ValueError, match="Unknown machine"):
        propose_setups(plan, approaches, machine="5_axis")


def test_the_endpoint_chooses_the_axis_that_places_the_most_and_says_so():
    data = approach_fixtures.ring_with_radial_windows()
    _, plan, _, _ = _ring()
    form = {"manufacturing_plan": plan.model_dump_json(), "machine": "4_axis_indexer"}
    chosen = client.post("/cad/setups/propose", files={"file": ("ring.step", data)}, data=form)
    assert chosen.status_code == 200, chosen.text
    body = chosen.json()
    assert body["rotary_axis"] == "Z"
    assert body["rotary_axis_basis"].startswith("Chosen by the system")
    assert "Z: 16 placed" in body["rotary_axis_basis"]

    named = client.post(
        "/cad/setups/propose",
        files={"file": ("ring.step", data)},
        data={**form, "rotary_axis": "X"},
    ).json()
    assert named["rotary_axis"] == "X" and named["rotary_axis_basis"] == "Chosen by the engineer."

    for bad in ({"machine": "5_axis"}, {"rotary_axis": "Z"}, {"machine": "4_axis_indexer", "rotary_axis": "W"}):
        response = client.post(
            "/cad/setups/propose",
            files={"file": ("ring.step", data)},
            data={"manufacturing_plan": plan.model_dump_json(), **bad},
        )
        assert response.status_code == 400, bad


def test_applying_the_indexer_proposal_makes_one_named_indexed_setup():
    data = approach_fixtures.ring_with_radial_windows()
    _, plan, _, _ = _ring()
    response = client.post(
        "/cad/setups/apply-proposal",
        files={"file": ("ring.step", data)},
        data={"manufacturing_plan": plan.model_dump_json(), "machine": "4_axis_indexer", "rotary_axis": "Z"},
    )
    assert response.status_code == 200, response.text
    applied = response.json()
    names = [s["name"] for s in applied["plan"]["setups"]]
    assert "Indexer indexed about Z" in names
    indexer = next(s for s in applied["plan"]["setups"] if s["name"] == "Indexer indexed about Z")
    assert "4-axis indexer" in indexer["system_grouping_reason"]
    assert indexer["system_grouping"] == APPROACH_GROUPING
    assert applied["left_in_place"] == []


def test_without_the_machine_field_the_response_is_the_3_axis_one():
    data = approach_fixtures.ring_with_radial_windows()
    _, plan, _, _ = _ring()
    plain = client.post(
        "/cad/setups/propose", files={"file": ("ring.step", data)},
        data={"manufacturing_plan": plan.model_dump_json()},
    )
    named = client.post(
        "/cad/setups/propose", files={"file": ("ring.step", data)},
        data={"manufacturing_plan": plan.model_dump_json(), "machine": "3_axis_mill"},
    )
    assert plain.status_code == 200 and plain.content == named.content


# ----------------------------------------------------------- index time, per part


def _indexer_profile(minutes: float = 0.05):
    """Publish the baseline plus an index time, as a shop would, and return it as stored."""
    from cad_costing_agent.time_profiles import TimeProfile

    baseline = client.get("/time-profiles/poc-baseline-time").json()["assumptions"]
    body = {
        "time_profile_id": "indexer-shop-time", "name": "Indexer shop", "version": "1.0.0",
        "description": "test", "is_illustrative": True,
        "assumptions": {**baseline, "rotary_index_minutes_per_position": minutes},
    }
    response = client.post("/time-profiles", json=body)
    assert response.status_code == 201, response.text
    return TimeProfile.model_validate(response.json())


def _ring_plan(profile=None):
    shape, recognition = shape_and_features(approach_fixtures.ring_with_radial_windows(), "step")
    return build_plan(suggest_operations(recognition).suggestions, units="mm", profile=profile)


def _apply_indexer(plan):
    response = client.post(
        "/cad/setups/apply-proposal",
        files={"file": ("ring.step", approach_fixtures.ring_with_radial_windows())},
        data={"manufacturing_plan": plan.model_dump_json(), "machine": "4_axis_indexer", "rotary_axis": "Z"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_index_time_is_moves_times_the_profile_figure_with_no_setup_of_its_own():
    from cad_costing_agent.operation_time import TimeAssumptions, TimeStatus, estimate_index_time

    timed = estimate_index_time(17, assumptions=TimeAssumptions(rotary_index_minutes_per_position=0.05))
    assert timed.time_status is TimeStatus.ESTIMATED
    assert timed.cycle_time_minutes == 0.85 and timed.setup_time_minutes == 0.0
    assert timed.parameters == {"index_moves": 17.0, "rotary_index_minutes_per_position": 0.05}
    assert any("return to the loading position" in line for line in timed.assumptions)

    untimed = estimate_index_time(17)
    assert untimed.time_status is TimeStatus.NEEDS_USER_INPUT
    assert untimed.cycle_time_minutes is None
    assert untimed.missing == ["rotary_index_minutes_per_position"]

    # 1 move x 0.004 min reports as 0.00: refused, never rounded up.
    tiny = estimate_index_time(1, assumptions=TimeAssumptions(rotary_index_minutes_per_position=0.004))
    assert tiny.time_status is TimeStatus.NEEDS_USER_INPUT
    assert tiny.parameters["unrounded_cycle_time_minutes"] == 0.004


def test_the_seeded_profile_states_no_index_time():
    assert client.get("/time-profiles/poc-baseline-time").json()["assumptions"].get(
        "rotary_index_minutes_per_position"
    ) is None


def test_under_the_baseline_the_indexer_proposal_says_the_index_line_needs_a_time():
    data = approach_fixtures.ring_with_radial_windows()
    body = client.post(
        "/cad/setups/propose",
        files={"file": ("ring.step", data)},
        data={"manufacturing_plan": _ring_plan().model_dump_json(), "machine": "4_axis_indexer", "rotary_axis": "Z"},
    ).json()
    indexed = next(s for s in body["setups"] if s["machine"] == "4_axis_indexer")
    assert indexed["index_moves_per_part"] == len(indexed["index_positions"]) - 1
    assert indexed["index_time"]["time_status"] == "needs_user_input"
    assert "states no index time" in indexed["index_time"]["reason"]
    # The 3-axis machine has no index line at all.
    plain = client.post(
        "/cad/setups/propose",
        files={"file": ("ring.step", data)},
        data={"manufacturing_plan": _ring_plan().model_dump_json()},
    ).json()
    assert all(s["index_time"] is None and s["index_moves_per_part"] is None for s in plain["setups"])


def test_applying_adds_a_per_part_index_line_timed_from_the_plans_profile():
    profile = _indexer_profile(0.05)
    plan = _ring_plan(profile)
    applied = _apply_indexer(plan)

    assert len(applied["added_operation_ids"]) == 1
    line_id = applied["added_operation_ids"][0]
    result = ManufacturingPlan.model_validate(applied["plan"])
    line = result.get(line_id)
    indexer = next(s for s in result.setups if s.name == "Indexer indexed about Z")
    assert line_id == f"{indexer.setup_id}-INDEX"
    assert line.setup_id == indexer.setup_id
    assert line.operation_type == "milling" and line.feature_ids == []
    moves = int(line.dimensions["index_moves"])
    assert moves >= 2
    assert line.system_suggested_cycle_time == round(moves * 0.05, 2)
    assert line.system_time_profile_id == "indexer-shop-time"
    # Uncommitted: left out until accepted, never zero.
    assert line.system_time_accepted is False
    assert line_id in [o.operation_id for o in result.uncosted_operations()]
    # The setup's own estimate is still the fixturing baseline: the index time is not in it.
    members = [o for o in result.operations_in(indexer.setup_id) if o.operation_id != line_id]
    assert indexer.system_setup_time_minutes == max(o.system_suggested_setup_time for o in members)


def test_accepted_index_time_is_cycle_time_charged_per_part():
    profile = _indexer_profile(0.05)
    result = ManufacturingPlan.model_validate(_apply_indexer(_ring_plan(profile))["plan"])
    line_id = next(o.operation_id for o in result.operations if o.operation_id.endswith("-INDEX"))
    accepted = result.model_copy(
        update={
            "operations": [
                o.model_copy(update={"system_time_accepted": True}) if o.operation_id == line_id else o
                for o in result.operations
            ]
        }
    )
    requirement = next(r for r in accepted.to_operation_requirements(10) if r.operation_id == line_id)
    # Per part: a cycle time carried with the quantity, which costing multiplies it by — and no
    # setup on the line itself, so nothing of it is charged once per batch.
    assert requirement.process_type == "milling"
    assert requirement.cycle_time_minutes == accepted.get(line_id).system_suggested_cycle_time
    assert requirement.quantity == 10
    assert requirement.setup_time_minutes == 0


def test_estimating_missing_times_leaves_the_index_line_alone():
    from cad_costing_agent.manufacturing_plan import estimate_missing_times

    result = ManufacturingPlan.model_validate(_apply_indexer(_ring_plan())["plan"])
    line = next(o for o in result.operations if o.operation_id.endswith("-INDEX"))
    again = estimate_missing_times(result).get(line.operation_id)
    assert again == line


def test_the_time_editor_offers_the_index_time():
    html = (STATIC_PATH / "index.html").read_text(encoding="utf-8")
    assert 'data-param="rotary_index_minutes_per_position"' in html


# ----------------------------------------------------------- re-applying, and the fewest positions


def _accepted(plan):
    """Every system time and setup time accepted, as "use all estimates" would."""
    body = json.loads(plan.model_dump_json())
    for operation in body["operations"]:
        if operation["system_suggested_cycle_time"]:
            operation["system_time_accepted"] = True
    for setup in body["setups"]:
        if setup["system_setup_time_minutes"] is not None:
            setup["system_setup_time_accepted"] = True
    return ManufacturingPlan.model_validate(body)


def _applied(data: bytes, plan, machine="4_axis_indexer", rotary_axis="Z"):
    form = {"manufacturing_plan": plan.model_dump_json(), "machine": machine}
    if rotary_axis:
        form["rotary_axis"] = rotary_axis
    response = client.post("/cad/setups/apply-proposal", files={"file": ("part.step", data)}, data=form)
    assert response.status_code == 200, response.text
    body = response.json()
    return ManufacturingPlan.model_validate(body["plan"]), body


def _index_lines(plan):
    return [o for o in plan.operations if o.operation_id.endswith("-INDEX")]


def _cost_at_ten(plan):
    response = client.post(
        "/operations/plan-cost-preview?quantity=10&rate_set_id=poc-default",
        json=json.loads(plan.model_dump_json()),
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_applying_the_same_indexer_proposal_again_replaces_its_index_line():
    data = approach_fixtures.ring_with_radial_windows()
    first, _ = _applied(data, _ring_plan(_indexer_profile(0.05)))
    first = _accepted(first)
    old_line = _index_lines(first)[0].operation_id
    old_setup = first.get(old_line).setup_id

    second, body = _applied(data, first)
    second = _accepted(second)

    # One index line, in the new indexed setup; the old line and its emptied
    # setup are gone, so neither is charged for work that has moved.
    assert [o.operation_id for o in _index_lines(second)] == body["added_operation_ids"]
    assert body["removed_operation_ids"] == [old_line]
    assert old_setup in body["removed_setup_ids"]
    assert old_setup not in {s.setup_id for s in second.setups}
    assert old_line not in body["left_in_place"]
    assert len({o.operation_id for o in second.operations}) == len(second.operations)
    # The same work, so the same price and the same time as after the first apply
    # (the setups are new ids, so only the figures are compared).
    before, after = _cost_at_ten(first), _cost_at_ten(second)
    for key in ("total_operation_cost", "setup_cost", "run_cost"):
        assert after[key] == before[key], key
    for key in ("setup_count", "charged_setup_count", "total_setup_time_minutes", "total_cycle_time_minutes"):
        assert after["time"][key] == before["time"][key], key


def test_switching_to_the_3_axis_mill_removes_an_index_line_whose_work_all_moved():
    data = approach_fixtures.block_with_top_and_side_holes()
    plan = full_plan("block_with_top_and_side_holes")
    plan = plan.model_copy(
        update={"operations": [o if o.feature_type == "hole" else o.rejected() for o in plan.operations]}
    )
    indexed, body = _applied(data, plan, rotary_axis="Y")
    assert len(_index_lines(indexed)) == 1
    line = _index_lines(indexed)[0]

    milled, body = _applied(data, indexed, machine="3_axis_mill", rotary_axis=None)

    assert _index_lines(milled) == []
    assert body["removed_operation_ids"] == [line.operation_id]
    assert line.setup_id in body["removed_setup_ids"]
    # No setup is left holding nothing but an index line.
    assert all(
        any(not o.operation_id.endswith("-INDEX") for o in milled.operations_in(s.setup_id, active_only=False))
        for s in milled.setups
    )


def test_an_index_line_whose_setup_keeps_some_work_stays_with_its_acceptance_cleared():
    # On the indexer about Z the flat and the window walls share one setup. The
    # 3-axis mill reaches the flat but not the walls, so applying it moves the
    # flat out and leaves the walls — which still need the indexer.
    data = approach_fixtures.ring_with_radial_windows_and_a_flat()
    shape, recognition = shape_and_features(data, "step")
    plan = build_plan(
        suggest_operations(recognition).suggestions, units="mm", profile=_indexer_profile(0.05)
    )
    indexed, _ = _applied(data, plan)
    indexed = _accepted(indexed)
    line = _index_lines(indexed)[0]
    assert line.system_time_accepted is True
    work_before = {o.operation_id for o in indexed.operations_in(line.setup_id)} - {line.operation_id}

    milled, body = _applied(data, indexed, machine="3_axis_mill", rotary_axis=None)

    kept = milled.get(line.operation_id)
    work_after = {o.operation_id for o in milled.operations_in(kept.setup_id)} - {line.operation_id}
    assert work_after and work_after < work_before
    assert body["stale_index_line_ids"] == [line.operation_id]
    assert body["removed_operation_ids"] == []
    # Its moves were counted for work that has left: no longer accepted, so it is
    # left out of the cost until the engineer checks it — never silently kept.
    assert kept.system_time_accepted is False
    assert kept.operation_id in [o.operation_id for o in milled.uncosted_operations()]


def test_a_setup_the_apply_does_not_touch_keeps_its_index_line_as_it_was():
    # The 3-axis mill places none of the ring's window walls, so the indexed setup
    # that holds only them is not touched, and its accepted index line stands.
    data = approach_fixtures.ring_with_radial_windows()
    indexed, _ = _applied(data, _ring_plan(_indexer_profile(0.05)))
    indexed = _accepted(indexed)
    line = _index_lines(indexed)[0]

    milled, body = _applied(data, indexed, machine="3_axis_mill", rotary_axis=None)

    assert milled.get(line.operation_id) == indexed.get(line.operation_id).model_copy(
        update={"sequence_position": milled.get(line.operation_id).sequence_position}
    )
    assert body["removed_operation_ids"] == [] and body["stale_index_line_ids"] == []


def test_an_index_line_the_engineer_rejected_is_kept_as_the_record():
    data = approach_fixtures.ring_with_radial_windows()
    indexed, _ = _applied(data, _ring_plan(_indexer_profile(0.05)))
    line = _index_lines(indexed)[0]
    rejected = indexed.model_copy(
        update={
            "operations": [
                o.rejected() if o.operation_id == line.operation_id else o for o in indexed.operations
            ]
        }
    )

    again, body = _applied(data, rejected)

    assert again.get(line.operation_id).user_action is UserAction.REJECTED
    assert line.operation_id not in body["removed_operation_ids"]


def test_the_proposal_lists_an_index_line_as_going_with_its_setup():
    data = approach_fixtures.ring_with_radial_windows()
    indexed, _ = _applied(data, _ring_plan(_indexer_profile(0.05)))
    line = _index_lines(indexed)[0]
    proposal = client.post(
        "/cad/setups/propose",
        files={"file": ("ring.step", data)},
        data={"manufacturing_plan": indexed.model_dump_json(), "machine": "4_axis_indexer", "rotary_axis": "Z"},
    ).json()
    entry = next(u for u in proposal["unplaced"] if u["operation_id"] == line.operation_id)
    assert entry["status"] == "index_line"
    assert "goes with its setup's work" in entry["reason"]


def test_two_holes_one_direction_reaches_are_cut_at_one_index_position():
    data = approach_fixtures.block_with_two_holes_along_y()
    shape, recognition = shape_and_features(data, "step")
    plan = build_plan(suggest_operations(recognition).suggestions, units="mm")
    plan = plan.model_copy(
        update={"operations": [o if o.feature_type == "hole" else o.rejected() for o in plan.operations]}
    )
    features = features_to_analyse(plan, list(recognition.features))
    for axis_name, axis in (("Z", (0.0, 0.0, 1.0)), ("X", (1.0, 0.0, 0.0))):
        proposal = propose_setups(
            plan,
            approach_directions(shape, features, rotary_axis=axis),
            machine="4_axis_indexer",
            rotary_axis=axis_name,
        )
        indexed = next(s for s in proposal.setups if s.machine == "4_axis_indexer")
        # The through hole could be drilled from +Y, but −Y reaches both holes.
        assert indexed.index_positions == ["-Y"], axis_name
        assert indexed.index_moves_per_part is None and indexed.index_time is None
        assert all(p.index_positions == ["-Y"] and p.access == "primary" for p in indexed.operations)

    # Applying adds no index line: there is nothing to index between.
    response = client.post(
        "/cad/setups/apply-proposal",
        files={"file": ("block.step", data)},
        data={"manufacturing_plan": plan.model_dump_json(), "machine": "4_axis_indexer", "rotary_axis": "Z"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["added_operation_ids"] == []


def test_index_positions_are_the_fewest_and_each_operation_names_its_own():
    plan = full_plan("block_with_top_and_side_holes")
    shape, recognition, _ = _analysed("block_with_top_and_side_holes")
    proposal = propose_setups(
        plan,
        approach_directions(
            shape, features_to_analyse(plan, list(recognition.features)), rotary_axis=(0.0, 1.0, 0.0)
        ),
        machine="4_axis_indexer",
        rotary_axis="Y",
    )
    indexed = next(s for s in proposal.setups if s.machine == "4_axis_indexer")
    # The top hole needs +Z and the side hole +X; every face is reached from one
    # of the two, so two positions and one move — not one per face.
    assert sorted(indexed.index_positions) == ["+X", "+Z"]
    assert indexed.index_moves_per_part == 1
    by_feature = {a.feature_id: a for a in proposal.features}
    for placed in indexed.operations:
        assert placed.index_positions and set(placed.index_positions) <= set(indexed.index_positions)
        used = [
            c
            for fid in placed.feature_ids
            for c in by_feature[fid].candidates
            if c.direction_key in placed.index_positions and c.reachable and c.kind != "lathe"
        ]
        # The access named is the access at the position actually used.
        assert placed.access == ("primary" if all(c.kind == "primary" for c in used) else "flank")


# ----------------------------------------------------------- a groove, turned radially


def test_a_groove_is_reached_radially_in_either_chucking():
    shape, recognition = shape_and_features(approach_fixtures.shaft_with_groove(), "step")
    plan = build_plan(suggest_operations(recognition).suggestions, units="mm")
    turned = turned_feature_ids(plan)
    assert len(turned) == 7
    approaches = approach_directions(
        shape, features_to_analyse(plan, list(recognition.features)), turned=turned
    )
    by_feature = {a.feature_id: a for a in approaches}
    groove = {
        f.feature_id
        for f in recognition.features
        if (f.feature_type.value == "cylinder" and round(f.dimensions["diameter_mm"]) == 24)
        or (f.feature_type.value == "plane" and round(f.dimensions["area_mm2"]) == 254)
    }
    assert len(groove) == 3  # the groove's bottom and its two walls
    for fid in groove:
        approach = by_feature[fid]
        assert approach.rule == "turned_radial" and approach.status == "reachable"
        radial = [c for c in approach.candidates if "radial" in c.basis]
        assert sorted(c.direction_key for c in radial if c.reachable) == ["+Z", "-Z"]
        # No end of the shaft reaches it along the axis.
        assert not any(c.reachable for c in approach.candidates if "radial" not in c.basis)

    proposal = propose_setups(plan, approaches)
    assert proposal.unplaced == []
    assert proposal.confidence is Confidence.MEDIUM
    chuckings = {s.direction_key: s for s in proposal.setups}
    assert set(chuckings) == {"+Z", "-Z"} and all(s.machine == "lathe" for s in chuckings.values())
    # Facing the two ends still takes two chuckings.
    ends = [
        f.feature_id
        for f in recognition.features
        if f.feature_type.value == "plane" and round(f.dimensions["area_mm2"]) == 707
    ]
    assert len(ends) == 2
    homes = {s.direction_key for s in proposal.setups for fid in ends if fid in s.feature_ids}
    assert homes == {"+Z", "-Z"}


def test_a_turned_feature_an_end_reaches_gets_no_radial_candidate():
    shape, recognition = shape_and_features(step_fixtures.stepped_shaft_with_axial_hole(), "step")
    plan = build_plan(suggest_operations(recognition).suggestions, units="mm")
    approaches = approach_directions(
        shape, features_to_analyse(plan, list(recognition.features)), turned=turned_feature_ids(plan)
    )
    turned = [a for a in approaches if a.feature_id in turned_feature_ids(plan)]
    assert turned and all(a.rule in ("turned_about_axis", "turned_face_normal") for a in turned)
    assert not any("radial" in c.basis for a in turned for c in a.candidates)


def test_the_proposal_is_deterministic():
    plan = full_plan("bracket_with_overhung_through_hole")
    first = post_propose("bracket_with_overhung_through_hole", plan)
    second = post_propose("bracket_with_overhung_through_hole", plan)

    assert first.status_code == 200
    assert first.content == second.content


def test_turned_lines_go_to_lathe_chuckings_by_the_end_facing_the_tool():
    # Ø30 × 40 + Ø20 × 30 with a Ø8 blind hole down the top. Everything turned
    # is reached from the top end except the bottom face, which needs the part
    # turned round: two chuckings. The hole is drilled on the mill, and no
    # setup mixes a lathe and a mill.
    shape, recognition = shape_and_features(step_fixtures.stepped_shaft_with_axial_hole(), "step")
    plan = build_plan(suggest_operations(recognition).suggestions, units="mm")
    proposal = propose_setups(
        plan,
        approach_directions(
            shape,
            features_to_analyse(plan, list(recognition.features)),
            turned=turned_feature_ids(plan),
        ),
    )

    assert proposal.unplaced == []
    by_machine = {(s.machine, s.direction_key): s for s in proposal.setups}
    assert set(by_machine) == {("lathe", "+Z"), ("lathe", "-Z"), ("3_axis_mill", "+Z")}
    assert by_machine[("3_axis_mill", "+Z")].feature_ids == ["H-001"]
    bottom = by_machine[("lathe", "-Z")]
    assert len(bottom.operation_ids) == 1 and bottom.operations[0].access == "lathe"
    assert "turned round" in proposal.machine_note
    for setup in proposal.setups:
        processes = {plan.get(op).operation_type for op in setup.operation_ids}
        assert processes == ({"turning"} if setup.machine == "lathe" else {"drilling"})


def test_lines_with_no_tool_approach_are_not_placed_and_say_why():
    shape, recognition = shape_and_features(step_fixtures.stepped_shaft_with_axial_hole(), "step")
    plan = build_plan(suggest_operations(recognition).suggestions, units="mm")
    target = plan.ordered[1].operation_id
    welded = plan.model_copy(
        update={
            "operations": [
                o.with_operation_type("welding") if o.operation_id == target else o
                for o in plan.operations
            ]
        }
    )
    proposal = propose_setups(
        welded,
        approach_directions(
            shape,
            features_to_analyse(welded, list(recognition.features)),
            turned=turned_feature_ids(welded),
        ),
    )

    skipped = [u for u in proposal.unplaced if u.status == "not_a_tool_approach_process"]
    assert [u.operation_id for u in skipped] == [plan.ordered[1].operation_id]
    assert "'welding' is not cut by a tool" in skipped[0].reason


# ----------------------------------------------------------- 3. nothing changes by itself


def test_the_default_plan_still_has_one_assumed_setup_and_no_new_fields():
    plan = full_plan("block_with_top_and_side_holes")

    assert [s.system_grouping for s in plan.setups] == ["system_assumed"]
    assert plan.setups[0].system_grouping_confidence is Confidence.LOW
    assert {o.system_setup_id for o in plan.operations} == {DEFAULT_SETUP_ID}
    assert all(o.user_setup_id is None for o in plan.operations)
    # No field was added to the plan's models, so every stored plan and every
    # plan `build_plan` produces serializes exactly as before.
    assert set(ManufacturingSetup.model_fields) == {
        "setup_id", "sequence_position", "name", "description", "process_context", "origin",
        "system_operation_ids", "system_grouping", "system_grouping_reason",
        "system_grouping_confidence", "system_grouping_assumptions",
        "system_setup_time_minutes", "system_setup_time_source", "user_action",
        "user_setup_time_minutes", "system_setup_time_accepted",
    }
    assert "approach" not in " ".join(PlannedOperation.model_fields)
    assert "approach" not in " ".join(ManufacturingPlan.model_fields)


def test_proposing_changes_nothing_in_the_plan_sent():
    plan = full_plan("block_with_top_and_side_holes")
    before = plan.model_dump_json()

    response = post_propose("block_with_top_and_side_holes", plan)

    assert response.status_code == 200
    assert plan.model_dump_json() == before
    assert response.json()["kind"] == "proposal"
    assert "plan" not in response.json()


def test_suggesting_operations_does_not_propose_setups():
    response = client.post(
        "/cad/operations/suggest",
        files={"file": ("p.step", fixture_bytes("block_with_top_and_side_holes"))},
    )
    assert response.status_code == 200
    assert "setup" not in " ".join(response.json()).lower()


# ----------------------------------------------------------- 4. applying it


def test_applying_writes_user_setups_and_never_touches_the_system_grouping():
    plan = holes_only("block_with_top_and_side_holes")
    applied = apply_setup_proposal(plan, propose("block_with_top_and_side_holes", plan))
    result = applied.plan

    assert applied.created_setup_ids == ["SETUP-002", "SETUP-003"]
    # SETUP-001 still holds the removed facing lines, so it stays.
    assert applied.removed_setup_ids == []
    hole_ops = {o.feature_ids[0]: o for o in result.operations if o.feature_type == "hole"}
    assert hole_ops["H-001"].system_setup_id == DEFAULT_SETUP_ID
    assert hole_ops["H-001"].user_setup_id == "SETUP-002"
    assert hole_ops["H-002"].system_setup_id == DEFAULT_SETUP_ID
    assert hole_ops["H-002"].user_setup_id == "SETUP-003"
    assert all(o.system_setup_id == DEFAULT_SETUP_ID for o in result.operations)
    # The system's own setup is untouched, field for field.
    assert result.setup(DEFAULT_SETUP_ID) == plan.setup(DEFAULT_SETUP_ID)

    created = [result.setup(sid) for sid in applied.created_setup_ids]
    assert [s.name for s in created] == ["Approach +Z (top)", "Approach +X"]
    assert all(s.system_grouping == APPROACH_GROUPING for s in created)
    assert all(s.system_grouping_confidence is Confidence.MEDIUM for s in created)
    assert all(s.user_action is UserAction.ACCEPTED for s in created)
    assert "reachable along +X" in " ".join(created[1].system_grouping_assumptions)


def test_a_new_setup_carries_the_profile_estimate_uncommitted():
    """Derived the way the default setup's is — the largest per-process
    baseline among its operations — and charged nothing until accepted."""
    plan = holes_only("block_with_top_and_side_holes")
    result = apply_setup_proposal(plan, propose("block_with_top_and_side_holes", plan)).plan

    for setup_id in ("SETUP-002", "SETUP-003"):
        setup = result.setup(setup_id)
        members = result.operations_in(setup_id)
        assert setup.system_setup_time_minutes == max(
            o.system_suggested_setup_time for o in members
        )
        assert setup.system_setup_time_source == "largest_process_baseline"
        assert setup.system_setup_time_accepted is False
        assert setup.setup_time_minutes is None
        assert setup.charged_setup_time == 0.0


def test_a_setup_the_apply_empties_is_removed_and_one_still_holding_work_is_kept():
    whole = full_plan("block_with_top_holes")
    applied = apply_setup_proposal(whole, propose("block_with_top_holes", whole))
    assert applied.removed_setup_ids == [DEFAULT_SETUP_ID]
    assert [s.setup_id for s in applied.plan.ordered_setups] == ["SETUP-002", "SETUP-003"]

    blocked = full_plan("bracket_with_unreachable_blind_hole")
    applied = apply_setup_proposal(blocked, propose("bracket_with_unreachable_blind_hole", blocked))
    assert applied.removed_setup_ids == []
    hole = next(o for o in applied.plan.operations if o.feature_ids == ["H-001"])
    assert hole.setup_id == DEFAULT_SETUP_ID and hole.user_setup_id is None
    assert hole.operation_id in applied.left_in_place


def test_the_feedback_record_says_the_grouping_came_from_the_approach_proposal():
    plan = holes_only("block_with_top_and_side_holes")
    result = apply_setup_proposal(plan, propose("block_with_top_and_side_holes", plan)).plan

    records = {r.operation_id: r for r in feedback_from_plan(result)}
    hole = next(o for o in result.operations if o.feature_ids == ["H-002"])
    record = records[hole.operation_id]
    assert record.system_setup_id == DEFAULT_SETUP_ID
    assert record.final_setup_id == "SETUP-003"
    assert record.setup_changed is True
    assert record.system_setup_grouping == APPROACH_GROUPING


def preview(plan: ManufacturingPlan) -> dict:
    response = client.post(
        "/operations/plan-cost-preview?quantity=1&rate_set_id=poc-default",
        json=json.loads(plan.model_dump_json()),
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_once_accepted_the_cost_rises_by_exactly_the_extra_setup_time_at_the_rate():
    """The whole top-and-side plan, every time accepted: one setup becomes two.

    Before: one assumed setup, its 10-minute estimate (the largest per-process
    baseline: milling's) accepted. After applying — +Z holds H-001 and the top
    and four sides, +X holds H-002, the +X face and the bottom by the flank, and
    the emptied SETUP-001 is removed — and accepting both new 10-minute
    estimates: two setups of 10 minutes. Each setup is charged at the machine
    rate of its first costed operation, a drilled hole in both, so setup cost
    rises by 10 min × ₹1,800/h ÷ 60 = ₹300.00, once. Cycle time and run cost do
    not move.
    """
    base = full_plan("block_with_top_and_side_holes")
    committed = base.model_copy(
        update={"operations": [o.accepted(use_estimated_time=True) for o in base.operations]}
    )
    committed = committed.replacing_setup(
        committed.setup(DEFAULT_SETUP_ID).accepted(use_estimated_time=True)
    )
    before = preview(committed)

    result = apply_setup_proposal(committed, propose("block_with_top_and_side_holes", committed))
    applied = result.plan
    uncommitted = preview(applied)
    accepted = applied
    for setup_id in ("SETUP-002", "SETUP-003"):
        accepted = accepted.replacing_setup(accepted.setup(setup_id).accepted(use_estimated_time=True))
    after = preview(accepted)

    assert result.removed_setup_ids == [DEFAULT_SETUP_ID]
    assert [applied.operations_in(sid)[0].operation_type for sid in ("SETUP-002", "SETUP-003")] == [
        "drilling",
        "drilling",
    ]
    minutes = applied.setup("SETUP-003").system_setup_time_minutes
    assert minutes == committed.setup(DEFAULT_SETUP_ID).system_setup_time_minutes == 10.0
    assert before["time"]["total_setup_time_minutes"] == 10.0
    assert after["time"]["total_setup_time_minutes"] == 20.0
    assert after["time"]["total_cycle_time_minutes"] == before["time"]["total_cycle_time_minutes"]
    assert after["run_cost"] == before["run_cost"]
    assert after["setup_cost"] - before["setup_cost"] == pytest.approx(
        minutes * DRILLING_MACHINE_RATE / 60.0
    )
    assert after["setup_cost"] - before["setup_cost"] == pytest.approx(300.0)
    assert after["total_operation_cost"] - before["total_operation_cost"] == pytest.approx(300.0)
    # Applied but not yet accepted: no setup is charged, and both say so.
    assert uncommitted["setup_cost"] == 0.0
    assert uncommitted["time"]["setups_needing_time"] == ["SETUP-002", "SETUP-003"]


def test_the_apply_endpoint_recomputes_the_proposal_and_returns_the_plan():
    plan = holes_only("block_with_top_and_side_holes")
    response = post_propose("block_with_top_and_side_holes", plan, path="/cad/setups/apply-proposal")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["created_setup_ids"] == ["SETUP-002", "SETUP-003"]
    assert [s["direction_key"] for s in body["proposal"]["setups"]] == ["+Z", "+X"]
    returned = ManufacturingPlan.model_validate(body["plan"])
    assert returned == apply_setup_proposal(plan, propose("block_with_top_and_side_holes", plan)).plan


def test_applying_with_nothing_placed_is_refused():
    plan = holes_only("bracket_with_unreachable_blind_hole")
    response = post_propose(
        "bracket_with_unreachable_blind_hole", plan, path="/cad/setups/apply-proposal"
    )

    assert response.status_code == 422
    assert "places no operation" in response.json()["detail"]


# ----------------------------------------------------------- 5. scope and refusals


def test_a_faceted_file_gets_no_proposal_and_says_why():
    data = faceted_fixtures.faceted_block_with_blind_hole()
    plan = full_plan("block_with_top_holes")
    files = {"file": ("faceted.step", data, "application/octet-stream")}
    form = {"manufacturing_plan": plan.model_dump_json()}

    proposed = client.post("/cad/setups/propose", files=files, data=form)
    applied = client.post("/cad/setups/apply-proposal", files=files, data=form)

    assert proposed.status_code == 200
    assert proposed.json()["available"] is False
    assert "faceted export" in proposed.json()["unavailable_reason"]
    assert proposed.json()["setups"] == []
    assert applied.status_code == 422


def test_an_iges_solid_is_analysed_and_a_surface_export_is_not():
    plan = full_plan("block_with_through_hole")
    solid = client.post(
        "/cad/setups/propose",
        files={"file": ("p.igs", iges_fixtures.block_with_hole_solid(), "application/octet-stream")},
        data={"manufacturing_plan": plan.model_dump_json()},
    )
    surfaces = client.post(
        "/cad/setups/propose",
        files={"file": ("p.igs", iges_fixtures.block_with_hole_surfaces(), "application/octet-stream")},
        data={"manufacturing_plan": plan.model_dump_json()},
    )

    assert solid.status_code == 200 and solid.json()["available"] is True
    assert solid.json()["setups"]
    assert surfaces.status_code == 200 and surfaces.json()["available"] is False
    assert "loose surfaces" in surfaces.json()["unavailable_reason"]


def test_an_stl_is_refused_as_the_features_path_refuses_it():
    import trimesh

    stl = trimesh.creation.box(extents=(40.0, 30.0, 20.0)).export(file_type="stl")
    response = client.post(
        "/cad/setups/propose",
        files={"file": ("box.stl", stl, "application/octet-stream")},
        data={"manufacturing_plan": full_plan("block_with_top_holes").model_dump_json()},
    )

    assert response.status_code == 400


def test_a_component_plan_is_proposed_on_its_own_shape_with_its_own_ids():
    plans = client.post(
        "/cad/assembly/plans",
        files={"file": ("pump.step", pump_assembly(), "application/octet-stream")},
        data={"rate_set_id": "poc-default"},
    )
    assert plans.status_code == 200, plans.text
    entry = next(
        e for e in plans.json()["plan"]["component_plans"] if e["component_name"] == "HOUSING"
    )
    plan = ManufacturingPlan.model_validate(entry["plan"])

    response = client.post(
        "/cad/setups/apply-proposal",
        files={"file": ("pump.step", pump_assembly(), "application/octet-stream")},
        data={"manufacturing_plan": plan.model_dump_json(), "component_id": entry["definition_id"]},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["proposal"]["component_id"] == entry["definition_id"]
    assert all(fid.startswith("HOUSING/") for s in body["proposal"]["setups"] for fid in s["feature_ids"])
    assert body["created_setup_ids"] == ["HOUSING/SETUP-002", "HOUSING/SETUP-003"]
    assert [s["direction_key"] for s in body["proposal"]["setups"]] == ["+Z", "-Z"]


def test_an_unknown_component_is_a_404():
    response = client.post(
        "/cad/setups/propose",
        files={"file": ("pump.step", pump_assembly(), "application/octet-stream")},
        data={
            "manufacturing_plan": full_plan("block_with_top_holes").model_dump_json(),
            "component_id": "NO_SUCH_PART",
        },
    )
    assert response.status_code == 404


# ----------------------------------------------------------- module boundaries


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
    return found


def test_the_approach_module_imports_no_plan_and_no_costing():
    imported = {m for m in _imports(PACKAGE / "features" / "approach.py") if m.startswith("cad_costing_agent")}

    assert imported <= {
        "cad_costing_agent.features",
        "cad_costing_agent.features.model",
        "cad_costing_agent.features.rays",
        "cad_costing_agent.features.step_text",
        "cad_costing_agent.cad_assembly",
        "cad_costing_agent.cad_geometry",
        "cad_costing_agent.cad_iges",
    }, imported


def test_the_proposal_module_imports_the_plan_and_the_approach_evidence_only():
    imported = {m for m in _imports(PACKAGE / "setup_proposal.py") if m.startswith("cad_costing_agent")}

    assert imported == {
        "cad_costing_agent.features.approach",
        "cad_costing_agent.features.model",
        "cad_costing_agent.manufacturing_plan",
        "cad_costing_agent.operation_suggestions",
    }


def _modules_importing(module: str) -> list[str]:
    """Package files that import `cad_costing_agent.<module>`, in either spelling."""
    package, _, name = f"cad_costing_agent.{module}".rpartition(".")
    readers = []
    for path in sorted(PACKAGE.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            direct = isinstance(node, ast.ImportFrom) and node.module == f"{package}.{name}"
            named = (
                isinstance(node, ast.ImportFrom)
                and node.module == package
                and any(alias.name == name for alias in node.names)
            )
            plain = isinstance(node, ast.Import) and any(
                alias.name == f"{package}.{name}" for alias in node.names
            )
            if direct or named or plain:
                readers.append(path.relative_to(PACKAGE).as_posix())
                break
    return readers


def test_only_main_imports_the_proposal_and_only_it_and_main_read_the_approach():
    assert _modules_importing("setup_proposal") == ["main.py"]
    assert _modules_importing("features.approach") == ["main.py", "setup_proposal.py"]


def _code_without_prose(path: Path) -> str:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                if isinstance(body[0].value.value, str):
                    body.pop(0)
    return ast.unparse(tree)


def test_neither_module_contains_rate_or_money_arithmetic():
    for path in (PACKAGE / "features" / "approach.py", PACKAGE / "setup_proposal.py"):
        code = _code_without_prose(path)
        for forbidden in ("rate_per_hour", "RateSet", "Money", "calculate_", "currency"):
            assert forbidden not in code, (path.name, forbidden)


def test_the_proposal_never_writes_a_system_setup_id():
    """No keyword argument, update key or attribute anywhere in the module
    names `system_setup_id`: operations are moved only through the plan's own
    `with_operation_in_setup`, which writes `user_setup_id`."""
    tree = ast.parse((PACKAGE / "setup_proposal.py").read_text(encoding="utf-8"))

    for node in ast.walk(tree):
        if isinstance(node, ast.keyword):
            assert node.arg != "system_setup_id"
        if isinstance(node, ast.Dict):
            assert not any(
                isinstance(key, ast.Constant) and key.value == "system_setup_id" for key in node.keys
            )
        if isinstance(node, ast.Attribute):
            assert node.attr != "system_setup_id"
    assert "with_operation_in_setup" in _code_without_prose(PACKAGE / "setup_proposal.py")


# ----------------------------------------------------------- the browser


def _js_without_comments(source: str) -> str:
    source = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
    return "\n".join(re.sub(r"(^|\s)//.*$", "", line) for line in source.splitlines())


def _approach_section() -> str:
    source = (STATIC_PATH / "plan.js").read_text(encoding="utf-8")
    start = source.index("// ------------------------------------------------- setups by approach direction")
    end = source.index("// ---------------------------------------------------------- the cost impact")
    return _js_without_comments(source[start:end])


def test_the_browser_sends_the_decision_to_the_server_and_groups_nothing():
    section = _approach_section()

    assert "/cad/setups/propose" in section
    assert "/cad/setups/apply-proposal" in section
    assert "planPayload()" in section
    assert "state.planComponentId" in section
    # No grouping, counting or direction maths of its own.
    for pattern in (
        r"direction\.[xyz]\s*[-+*/]",
        r"\.reduce\(",
        r"\.sort\(",
        r"system_setup_id\s*=(?!=)",
        r"user_setup_id\s*=(?!=)",
        r"Math\.",
    ):
        assert not re.search(pattern, section), pattern


def test_every_server_string_the_panel_prints_is_escaped():
    """Within the two functions that build markup from the server's proposal."""
    full = _approach_section()
    section = full[full.index("function approachSetupItem") : full.index("function showApproachSetup")]

    for field in ("direction_label", "operation_name", "reason", "confidence_reason", "unavailable_reason"):
        for match in re.finditer(r"\$\{([^}]*\b" + field + r"\b[^}]*)\}", section):
            assert "escapeHtml(" in match.group(1), match.group(0)


def test_the_panel_is_in_the_manufacturing_plan_card():
    markup = (STATIC_PATH / "index.html").read_text(encoding="utf-8")

    assert 'id="approach-toggle"' in markup
    assert "Proposed setups by approach direction" in markup
    assert markup.index('id="ops-body"') < markup.index('id="approach-toggle"') < markup.index(
        'id="suggestions-card"'
    )


def test_operations_keep_their_plan_order_inside_each_new_setup():
    plan = full_plan("block_with_top_holes")
    result = apply_setup_proposal(plan, propose("block_with_top_holes", plan)).plan
    original = [o.operation_id for o in plan.ordered]

    for setup in result.ordered_setups:
        members = result.operations_in(setup.setup_id)
        assert [o.sequence_position for o in members] == list(range(1, len(members) + 1))
        ids = [o.operation_id for o in members]
        assert ids == sorted(ids, key=original.index)
