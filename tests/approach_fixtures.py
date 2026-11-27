"""STEP fixtures for tool approach directions and setup proposals.

Built with OpenCASCADE from boxes and cylinders, written through OCCT's own
STEP writer, exactly as `tests/step_fixtures.py` builds its parts, so the
expected approach directions can be stated from the construction:

- the block is 60 × 40 × 20 mm, its top face at z = 20 and bottom at z = 0;
- "+Z" is the tool coming down from above, "−Z" from below, and so on.

Kept in their own module so the recognizer fixtures, and the expectations
written against them, are untouched.
"""

from __future__ import annotations

from tests.step_fixtures import BLOCK, _box, _cut, _cylinder, _fuse, to_step


def _bracket():
    """The C-bracket body, with coplanar faces from the fuses merged into one each."""
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain

    shape = _fuse(_box(60.0, 40.0, 10.0), _box(10.0, 40.0, 50.0))
    shape = _fuse(shape, _box(45.0, 40.0, 10.0, at=(0.0, 0.0, 40.0)))
    unify = ShapeUpgrade_UnifySameDomain(shape, True, True, True)
    unify.Build()
    return unify.Shape()


# --- 1. holes on top only ----------------------------------------------------
# Two Ø8 blind holes, 12 deep, opening on the top face. Expected: both holes
# approach along +Z only, and +Z reaches them.
def block_with_top_holes() -> bytes:
    shape = _box(*BLOCK)
    for x in (15.0, 45.0):
        shape = _cut(shape, _cylinder(4.0, 20.0, (x, 20.0, 8.0)))
    return to_step(shape)


# --- 2. a hole on top and a hole in one side ---------------------------------
# A Ø8 blind hole from the top (+Z) and a Ø6 blind hole 10 deep into the +X
# face (x = 60), at mid-height. Expected: two distinct directions, +Z and +X.
def block_with_top_and_side_holes() -> bytes:
    shape = _cut(_box(*BLOCK), _cylinder(4.0, 20.0, (20.0, 20.0, 8.0)))
    shape = _cut(shape, _cylinder(3.0, 20.0, (50.0, 20.0, 10.0), direction=(1.0, 0.0, 0.0)))
    return to_step(shape)


# --- 3. blind holes from the top and from the bottom -------------------------
# A Ø8 blind hole 8 deep from the top and a Ø6 blind hole 8 deep from the
# bottom, offset so they do not meet. Expected: +Z and −Z, opposite.
def block_with_top_and_bottom_holes() -> bytes:
    shape = _cut(_box(*BLOCK), _cylinder(4.0, 20.0, (15.0, 20.0, 12.0)))
    return to_step(_cut(shape, _cylinder(3.0, 9.0, (45.0, 20.0, -1.0))))


# --- 4. one through hole ------------------------------------------------------
# The recognizer fixture's Ø10 through hole: both ends open, so the hole is
# reachable along +Z and along −Z.
def block_with_through_hole() -> bytes:
    return to_step(_cut(_box(*BLOCK), _cylinder(5.0, 40.0, (30.0, 20.0, -10.0))))


# --- 5. a bracket whose top flange hangs over a hole in its base -------------
# A C-shaped bracket: a 60 × 40 × 10 base (z 0..10), an upright 10 mm wall at
# x 0..10 rising to z = 50, and a 10 mm top flange (z 40..50) reaching out to
# x = 45. A Ø8 through hole in the base at x = 30 sits under the top flange:
# along +Z every ray from its top end meets the flange's underside 30 mm up, so
# +Z is blocked; along −Z it leaves the part, so −Z is the approach used.
def bracket_with_overhung_through_hole() -> bytes:
    return to_step(_cut(_bracket(), _cylinder(4.0, 30.0, (30.0, 20.0, -10.0))))


# --- 6. a hole no straight tool path reaches ---------------------------------
# The same bracket with a Ø8 blind hole 6 deep opening upward on the base's top
# face, under the flange. Its only candidate is +Z (out of its open end), and
# that is blocked by the flange, so it is reported unreachable.
def bracket_with_unreachable_blind_hole() -> bytes:
    return to_step(_cut(_bracket(), _cylinder(4.0, 10.0, (30.0, 20.0, 4.0))))


APPROACH_FIXTURES = {
    "block_with_top_holes": block_with_top_holes,
    "block_with_top_and_side_holes": block_with_top_and_side_holes,
    "block_with_top_and_bottom_holes": block_with_top_and_bottom_holes,
    "block_with_through_hole": block_with_through_hole,
    "bracket_with_overhung_through_hole": bracket_with_overhung_through_hole,
    "bracket_with_unreachable_blind_hole": bracket_with_unreachable_blind_hole,
}


# An 80 mm rib, 32 thick in Y and standing 24 mm above a full round: the bottom
# edge is a single R16 half cylinder along X (z 0..16 round the axis at
# y = 16, z = 16). No plane it blends into faces the way it does — the two side
# faces are square to its middle — so only a tool parallel to its axis, coming
# along X from either open end, profiles it. Expected: reachable along +X and
# −X, by the flank, and along nothing else.
def rib_with_full_round_edge() -> bytes:
    return to_step(
        _fuse(
            _box(80.0, 32.0, 24.0, at=(0.0, 0.0, 16.0)),
            _cylinder(16.0, 80.0, (0.0, 16.0, 16.0), direction=(1.0, 0.0, 0.0)),
        )
    )


# Two bodies in one file: a 12 mm lug (x 0..12) with a Ø16 bore along X, and a
# separate Ø50 × 36 bush through it, standing 12 mm proud of both lug faces.
# The two overlap, the way a real export (model2.stp) models a bush in its lug:
# the lug's own faces run under the bush. Checked as one piece, the bush blocks
# the lug faces head-on; each body checked against its own material, the lug's
# faces are clear along ±X.
def lug_with_bush_as_two_bodies() -> bytes:
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    lug = _cut(
        _box(12.0, 60.0, 60.0),
        _cylinder(8.0, 40.0, (-10.0, 30.0, 30.0), direction=(1.0, 0.0, 0.0)),
    )
    bush = _cut(
        _cylinder(25.0, 36.0, (-12.0, 30.0, 30.0), direction=(1.0, 0.0, 0.0)),
        _cylinder(6.0, 50.0, (-20.0, 30.0, 30.0), direction=(1.0, 0.0, 0.0)),
    )
    builder = BRep_Builder()
    compound = TopoDS_Compound()
    builder.MakeCompound(compound)
    builder.Add(compound, lug)
    builder.Add(compound, bush)
    return to_step(compound)


# A ring like a bearing cage: Ø40 outside, Ø34 bore, 30 tall, with six 6 mm wide
# windows cut radially through its wall at 30°, 90°, ... 330°. Each window's two
# side walls face each other across 6 mm, so head-on they are blocked by the
# opposite wall; a tool reaches them radially, through the window. Expected: on
# a 3-axis mill those walls are not placed (no direction another feature needs
# lies in their planes); on a 4-axis indexer about Z every wall is reached at its
# own index position, all in one setup.
def ring_with_radial_windows() -> bytes:
    import math

    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt, gp_Trsf

    ring = _cut(_cylinder(20.0, 30.0, (0.0, 0.0, 0.0)), _cylinder(17.0, 40.0, (0.0, 0.0, -5.0)))
    for k in range(6):
        window = _box(10.0, 6.0, 12.0, at=(14.0, -3.0, 9.0))
        turn = gp_Trsf()
        turn.SetRotation(gp_Ax1(gp_Pnt(0.0, 0.0, 0.0), gp_Dir(0.0, 0.0, 1.0)), math.radians(30.0 + 60.0 * k))
        ring = _cut(ring, BRepBuilderAPI_Transform(window, turn).Shape())
    return to_step(ring)


# The ring above with a flat milled on its outside at 0°, between the windows at
# 330° and 30°: the cylinder cut back to x = 19.5 over its whole height. The flat
# faces +X, so a 3-axis mill reaches it along +X; on an indexer about Z it is
# one more position-reachable face beside the window walls. Expected: an
# indexer setup holding the walls and the flat, from which a later 3-axis
# apply moves only the flat — the window walls stay, as the 3-axis mill cannot
# reach them.
def ring_with_radial_windows_and_a_flat() -> bytes:
    import math

    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt, gp_Trsf

    ring = _cut(_cylinder(20.0, 30.0, (0.0, 0.0, 0.0)), _cylinder(17.0, 40.0, (0.0, 0.0, -5.0)))
    for k in range(6):
        window = _box(10.0, 6.0, 12.0, at=(14.0, -3.0, 9.0))
        turn = gp_Trsf()
        turn.SetRotation(gp_Ax1(gp_Pnt(0.0, 0.0, 0.0), gp_Dir(0.0, 0.0, 1.0)), math.radians(30.0 + 60.0 * k))
        ring = _cut(ring, BRepBuilderAPI_Transform(window, turn).Shape())
    return to_step(_cut(ring, _box(10.0, 20.0, 40.0, at=(19.5, -10.0, -5.0))))


# A 60 x 40 x 20 block with two Ø6 holes along Y: one through, one blind from
# the −Y face, 9 deep. Expected: −Y reaches both, so on an indexer they are cut
# at one position — no index move — exactly as the 3-axis mill cuts them in one
# −Y setup.
def block_with_two_holes_along_y() -> bytes:
    shape = _box(*BLOCK)
    shape = _cut(shape, _cylinder(3.0, 60.0, (15.0, -10.0, 10.0), direction=(0.0, 1.0, 0.0)))
    return to_step(_cut(shape, _cylinder(3.0, 10.0, (45.0, -1.0, 10.0), direction=(0.0, 1.0, 0.0))))


# A Ø30 x 60 shaft along Z with a 6 mm wide groove down to Ø24 at z 27..33.
# Expected: the groove's bottom and its two walls are reached by no end of the
# shaft along the axis — every axial ray meets the groove's other side — but
# every ray square to the spindle leaves through the groove's opening, so a
# grooving tool reaches them in either chucking. The two end faces still need
# two chuckings.
def shaft_with_groove() -> bytes:
    shaft = _cylinder(15.0, 60.0, (0.0, 0.0, 0.0))
    ring = _cut(_cylinder(20.0, 6.0, (0.0, 0.0, 27.0)), _cylinder(12.0, 6.0, (0.0, 0.0, 27.0)))
    return to_step(_cut(shaft, ring))


# A Ø40 x 60 tube with a Ø20 through bore and, at z 27..33, a Ø26 groove inside
# the bore. Expected: the groove is an internal groove, not an enclosed void —
# its walls are annuli the Ø20 bore breaks through — turned by a boring bar from
# either end: at most a Ø17 bar (Ø20 bore less the 3 mm the insert reaches
# beyond it) overhanging 33 mm, so L/D at least 33 / 17.
def tube_with_internal_groove() -> bytes:
    tube = _cut(_cylinder(20.0, 60.0, (0.0, 0.0, 0.0)), _cylinder(10.0, 80.0, (0.0, 0.0, -10.0)))
    groove = _cut(_cylinder(13.0, 6.0, (0.0, 0.0, 27.0)), _cylinder(5.0, 6.0, (0.0, 0.0, 27.0)))
    return to_step(_cut(tube, groove))


# The same Ø40 x 60 body with a Ø20 bore from the top down to z = 10 and a Ø26
# recess, 6 mm long, at its bottom. Expected: an internal groove opening into
# the bore at one end only; a bar reaches it from the top alone, overhanging
# 50 mm (L/D at least 50 / 17); the bottom is closed 3 mm from its middle.
def blind_bore_with_bottom_recess() -> bytes:
    body = _cut(_cylinder(20.0, 60.0, (0.0, 0.0, 0.0)), _cylinder(10.0, 50.0, (0.0, 0.0, 10.0)))
    return to_step(_cut(body, _cylinder(13.0, 6.0, (0.0, 0.0, 10.0))))


# A 60 x 40 x 40 block with a Ø20 through bore along Z and a Ø26 groove inside
# it at z 17..23. Expected: an internal groove, but the block does not turn
# about the bore, so no lathe operation is suggested — it is declined with the
# mill's way of cutting it named.
def block_with_internal_groove() -> bytes:
    block = _cut(_box(60.0, 40.0, 40.0), _cylinder(10.0, 80.0, (30.0, 20.0, -10.0)))
    groove = _cut(_cylinder(13.0, 6.0, (30.0, 20.0, 17.0)), _cylinder(5.0, 6.0, (30.0, 20.0, 17.0)))
    return to_step(_cut(block, groove))


# A 40 mm cube with a Ø16 x 10 cylindrical void sealed inside it. Expected: an
# enclosed hole — no bore opens into it — declined as before.
def block_with_sealed_void() -> bytes:
    return to_step(_cut(_box(40.0, 40.0, 40.0), _cylinder(8.0, 10.0, (20.0, 20.0, 15.0))))
