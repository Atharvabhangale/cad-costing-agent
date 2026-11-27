"""Which way a tool has to come from to reach a feature, and whether it can.

    recognized features + the B-Rep they came from → approach directions → access check

This is evidence for a *setup proposal*, nothing more. It reads the shape the
recognizers already read and the features they already produced; it parses no
file of its own, decides no grouping, and knows nothing about operations,
times, rates or money. `setup_proposal.py` turns what this module reports into
a proposed grouping of a plan's operations, and only a person applying that
proposal changes a plan.

Approach directions
-------------------
A direction here is the way the tool points *away* from the part — the same
sense as an outward face normal — so "+Z (top)" means the tool comes down from
above. Every candidate is read from the B-Rep, never assumed:

- **a blind hole** — its floor is a planar face of the hole, and that floor's
  outward-from-material normal points out through the one open end. That end
  is the only approach.
- **a through hole** — both ends are open, so both outward axis directions are
  candidates, each starting from its own end of the bore. A countersunk through
  hole is approached from the countersink's end only: the countersink is cut
  from that side.
- **a counterbore** — the annular floor of the wide bore faces out through its
  open end; that is the only approach, whatever the pilot does.
- **a pocket or slot** — the floor's outward normal.
- **a planar face** — its outward normal (facing). A planar face is also
  reachable by the *flank* of a tool whose axis lies in the face's plane
  (side milling), along any other candidate direction perpendicular to the
  face; those candidates are labelled `flank` and only count when the face is
  approached from a direction some other feature already needs.
- **a fillet or chamfer** — the outward normals of the planar faces it blends
  between, read from the edges it shares with them. Only planes it faces
  toward count: the end faces a blend merely meets are perpendicular to it,
  and a tool along them would run down its length. When none of those is
  reachable — a rounded lug end that wraps more than a quarter turn, a full
  round on a rib — a fillet whose face is a cylinder is also offered both
  directions along that cylinder's axis, labelled `flank`: a tool whose axis is
  parallel to the fillet's traces its arc with the side of the cutter, the way
  an outside profile's corner radius is cut.
- **a milled boss** (an external cylinder milled, not turned) — both directions
  along its axis, labelled `flank`: profiling round it with a tool parallel to
  its axis. The free end is the one whose rays leave the part; the end the boss
  stands on is blocked by the material under it.
- **a turned feature** (only for the features of turning operations, named by
  the caller) — labelled `lathe`, never `primary` or `flank`. A turned
  cylinder is offered both directions along its axis and a turned face its
  outward normal; the direction is the end of the part that faces the tool,
  away from the chuck, and the rays check that end is open. A turned feature
  no end reaches — a groove's bottom and walls, a recess between shoulders — is
  checked **radially** instead: from each sampled point a ray square to the
  spindle, straight out from its axis, the way a grooving or parting tool
  plunges. If every one leaves the part, the feature is offered to both
  chuckings (either presents it to a radial tool).
- **an internal turned feature** (a hole, or an internal cylinder — an internal
  groove above all) — reached by a **boring bar** from an end of the part, and
  only that way. From each end: the bore must be open from the feature to
  that end along the spindle axis (one ray on the axis); every sampled point
  of the feature must see the axis (a ray back to it meets nothing first); and
  the bar must fit: the narrowest bore it passes, less how far its insert must
  reach out beyond that bore to the feature, bounds its diameter, and the
  distance from that end face to the feature's far side is its overhang. Their
  ratio is reported as the least L/D a bar needs — a bound, since no running
  clearance is assumed — and the end is refused when it exceeds the longest
  overhang ratio the engineer stated. With none stated, the path and the view
  are checked and the reach is reported, not judged.

Features with no approach rule are reported with the reason rather than
guessed at: a hole whose ends the recognizer could not classify, an enclosed
void, an internal cylinder that no hole rule claimed, or a blend with no planar
neighbour and no cylindrical face.

A part of several bodies
------------------------
A multi-body part's bodies are checked one at a time: each feature's rays meet
only the material of its own body (`solid_index`). A bush modelled sitting in a
lug would otherwise block every face of the lug it passes in front of, as if
the two were one piece that was machined after they were fitted. Whether they
are — welded, pressed in, or made apart — the file does not say, and every
proposal for such a part says which assumption was made.

The access check
----------------
For each candidate direction, straight rays are cast from the feature along
that direction — from the centre and four rim points of a hole's open end, or
from a grid of points on a face, each lifted a hundredth of a millimetre off
the surface — and the direction is **reachable** only when every ray leaves the
part without meeting material. One blocked ray makes the direction unreachable,
and the report says how many rays were blocked and how far away the nearest hit
was, so "not reachable along +Z: 5 of 5 rays hit material 30 mm away" is a
sentence the evidence supports.

**A ray is not a tool.** What is not checked, and is stated on every proposal:
the holder and shank (anything wider than the feature), the tool's length or
reach, undercuts that a straight ray passes but a cutter cannot, and the
fixture itself. A direction reported reachable is necessary for access, not
sufficient.

Everything here is deterministic: the same file and features give the same
directions, the same rays and the same answers.
"""

from __future__ import annotations

import math

from pydantic import BaseModel, Field

from cad_costing_agent.features.model import Feature, FeatureType, Point3D
from cad_costing_agent.features.rays import (
    FACE_GRID,
    FINE_FACE_GRID,
    RAY_START_MM,
    ShapeRays,
    vertex_points,
)

# A hundredth of a millimetre: how far a ray's origin is lifted off the surface
# it starts from, so the surface itself is not reported as the first thing hit.
RAY_LIFT_MM = 0.01
# Rim rays of a hole sit at this fraction of the radius, inside the bore.
RIM_FRACTION = 0.9
# Grid points per face edge (`FACE_GRID`, then `FINE_FACE_GRID` for a face too
# thin for it) and the near-hit cut-off (`RAY_START_MM`) are `features.rays`'s,
# imported above: 3 × 3 is nine rays per face per direction.
# Directions within this of each other (1 - dot) are the same direction.
SAME_DIRECTION = 1e-6
# A face normal this close to perpendicular to a direction is a flank face.
PERPENDICULAR = 1e-6

PRIMARY = "primary"
FLANK = "flank"
LATHE = "lathe"

REACHABLE = "reachable"
UNREACHABLE = "unreachable"
NO_APPROACH = "no_approach"

AXIS_ORDER = ("+Z", "-Z", "+X", "-X", "+Y", "-Y")
AXIS_LABELS = {
    "+Z": "+Z (top)",
    "-Z": "−Z (bottom)",
    "+X": "+X",
    "-X": "−X",
    "+Y": "+Y",
    "-Y": "−Y",
}

LIMITATIONS = (
    "A ray is not a tool: straight rays from the feature are checked, not the cutter, holder or "
    "spindle, so a holder or shank wider than the feature can still collide where every ray is "
    "clear.",
    "Tool length and reach are not checked, except a boring bar's inside a bore: a deep feature "
    "reachable along a clear line may still need a tool longer than any the shop has.",
    "Undercuts are not detected: a straight ray can pass where a cutter of any real width cannot.",
    "The fixture is not modelled: whatever holds the part may itself block a direction reported "
    "clear here.",
)

BODY_NOTE = (
    "This part has several bodies, and each was checked against its own material only, as if "
    "machined before they are joined or fitted. If a body is welded or fitted to another before "
    "machining, the other body may block a direction reported clear here."
)


class ApproachUnavailable(ValueError):
    """The file carries no exact geometry to cast rays against."""


class ApproachCandidate(BaseModel):
    """One direction a tool could come from, and whether straight rays get there."""

    direction: Point3D = Field(description="Unit vector pointing from the feature out to the tool.")
    direction_key: str = Field(description="'+Z' for an axis direction, otherwise the rounded vector.")
    direction_label: str = Field(description="How the direction is named to a person, e.g. '+Z (top)'.")
    kind: str = Field(
        description=(
            "'primary' when the direction is the feature's own (a hole's open end, a floor or "
            "face normal, a blended face's normal); 'flank' for a planar face side-milled by a "
            "tool whose axis lies in its plane, or a fillet or boss profiled by a tool "
            "parallel to its axis; 'lathe' for a turned feature, the direction being the end "
            "of the part that faces the tool."
        )
    )
    basis: str = Field(description="The B-Rep fact this candidate was read from.")
    origin: Point3D | None = Field(
        default=None, description="Where the representative ray starts. A pointer for the viewer."
    )
    rays_cast: int = 0
    rays_blocked: int = 0
    nearest_hit_mm: float | None = Field(
        default=None, description="Distance to the nearest material any ray met, or null if none did."
    )
    reachable: bool = False
    reason: str = ""


class FeatureApproach(BaseModel):
    """Every candidate direction for one feature, with the access check on each."""

    feature_id: str
    feature_type: str
    subtype: str | None = None
    status: str = Field(description="'reachable', 'unreachable' or 'no_approach'.")
    solid_index: int | None = Field(
        default=None,
        description=(
            "The body whose material alone was checked, for a part of several bodies; null for "
            "a part of one body."
        ),
    )
    rule: str = Field(description="Which approach rule applied, e.g. 'blind_hole_open_end'.")
    reason: str
    candidates: list[ApproachCandidate] = Field(default_factory=list)

    @property
    def reachable_keys(self) -> list[str]:
        return [c.direction_key for c in self.candidates if c.reachable]


# ---------------------------------------------------------------- directions


def _unit(vector: tuple[float, float, float]) -> tuple[float, float, float]:
    length = math.sqrt(sum(c * c for c in vector))
    if length == 0:
        return vector
    return tuple(c / length for c in vector)  # type: ignore[return-value]


def _clean(value: float) -> float:
    rounded = round(value, 6)
    return 0.0 if rounded == 0 else rounded


def direction_key(direction: tuple[float, float, float]) -> str:
    """A stable name for a direction: '+Z' for an axis, else the rounded vector."""
    x, y, z = (_clean(c) for c in _unit(direction))
    for name, axis in (("X", (1.0, 0.0, 0.0)), ("Y", (0.0, 1.0, 0.0)), ("Z", (0.0, 0.0, 1.0))):
        dot = x * axis[0] + y * axis[1] + z * axis[2]
        if abs(1.0 - abs(dot)) < SAME_DIRECTION:
            return ("+" if dot > 0 else "-") + name
    return f"({x:g}, {y:g}, {z:g})"


def direction_label(key: str) -> str:
    return AXIS_LABELS.get(key, key)


def direction_order(key: str) -> tuple:
    """The fixed order ties are broken in: the six axes first, then the rest by name."""
    if key in AXIS_ORDER:
        return (0, AXIS_ORDER.index(key), "")
    return (1, 0, key)


def _same(a, b) -> bool:
    return abs(1.0 - (a[0] * b[0] + a[1] * b[1] + a[2] * b[2])) < SAME_DIRECTION


def _dot(a, b) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _add(a, b, scale: float = 1.0):
    return (a[0] + b[0] * scale, a[1] + b[1] * scale, a[2] + b[2] * scale)


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _perpendicular_basis(direction):
    helper = (1.0, 0.0, 0.0) if abs(direction[0]) < 0.9 else (0.0, 1.0, 0.0)
    u = _unit(_cross(direction, helper))
    v = _unit(_cross(direction, u))
    return u, v


# ---------------------------------------------------------------- the B-Rep side
#
# The shape index, face sampling and ray casting live in `features.rays`, shared
# with the pull-direction analysis so there is one ray caster. Moved unchanged.

_Shape = ShapeRays


# ---------------------------------------------------------------- the access check


def _check(
    model: _Shape,
    *,
    direction,
    kind: str,
    basis: str,
    origins: list[tuple],
    facing_normals: list[tuple] | None = None,
) -> ApproachCandidate:
    """Cast one ray per origin along `direction`; reachable only if every one is clear."""
    direction = _unit(direction)
    key = direction_key(direction)
    label = direction_label(key)
    blocked = 0
    unevaluated = 0
    facing_away = 0
    nearest: float | None = None
    for position, origin in enumerate(origins):
        if facing_normals is not None and _dot(facing_normals[position], direction) < -PERPENDICULAR:
            # This part of the surface faces away from a tool on this side.
            facing_away += 1
            blocked += 1
            continue
        evaluated, hit = model.first_hit(origin, direction)
        if not evaluated:
            unevaluated += 1
            blocked += 1
            continue
        if hit is not None:
            blocked += 1
            nearest = hit if nearest is None else min(nearest, hit)

    cast = len(origins)
    reachable = cast > 0 and blocked == 0
    if cast == 0:
        reason = f"not checked along {label}: no point on the feature could be sampled to cast from"
    elif reachable:
        reason = f"reachable along {label}: all {cast} straight ray(s) left the part without meeting material"
    else:
        parts = []
        hit_count = blocked - facing_away - unevaluated
        if hit_count:
            parts.append(
                f"{hit_count} of {cast} ray(s) hit material"
                + (f", the nearest {nearest:.3f} mm away" if nearest is not None else "")
            )
        if facing_away:
            parts.append(f"{facing_away} of {cast} sampled point(s) face away from a tool on that side")
        if unevaluated:
            parts.append(f"{unevaluated} ray(s) could not be evaluated, so are counted as blocked")
        reason = f"not reachable along {label}: " + "; ".join(parts)

    return ApproachCandidate(
        direction=Point3D.of(*direction),
        direction_key=key,
        direction_label=label,
        kind=kind,
        basis=basis,
        origin=Point3D.of(*origins[0]) if origins else None,
        rays_cast=cast,
        rays_blocked=blocked,
        nearest_hit_mm=None if nearest is None else round(nearest, 6),
        reachable=reachable,
        reason=reason,
    )


def _end_origins(centre, direction, radius: float) -> list[tuple]:
    """A hole end's centre and four rim points, lifted just outside the opening."""
    start = _add(centre, direction, RAY_LIFT_MM)
    u, v = _perpendicular_basis(direction)
    rim = RIM_FRACTION * radius
    return [start] + [
        _add(start, axis, sign * rim) for axis in (u, v) for sign in (1.0, -1.0)
    ]


def _face_origins(model: _Shape, faces: list[int]) -> tuple[list[tuple], list[tuple]]:
    origins: list[tuple] = []
    normals: list[tuple] = []
    for index in faces:
        for point, normal in model.samples(index):
            origins.append(_add(point, normal, RAY_LIFT_MM))
            normals.append(normal)
    return origins, normals


# ---------------------------------------------------------------- the rules


def _no_approach(feature: Feature, rule: str, reason: str) -> FeatureApproach:
    return FeatureApproach(
        feature_id=feature.feature_id,
        feature_type=feature.feature_type.value,
        subtype=feature.subtype,
        status=NO_APPROACH,
        rule=rule,
        reason=reason,
    )


def _bore_ends(model: _Shape, feature: Feature, radius: float):
    """The two ends of a bore of this radius, as points on its axis, from the B-Rep."""
    if feature.axis is None or feature.location is None:
        return None
    axis = _unit(feature.axis.as_tuple())
    base = feature.location.as_tuple()
    params: list[float] = []
    for index in feature.source_faces:
        info = model.describe(index)
        if info["type"] != "cylinder" or abs(info["radius"] - radius) > 1e-3:
            continue
        for v in info["v"]:
            point = _add(info["location"], _unit(info["axis"]), v)
            params.append(_dot(_add(point, base, -1.0), axis))
    if not params:
        return None
    low, high = min(params), max(params)
    return _add(base, axis, low), _add(base, axis, high), axis


def _plane_faces_square_to(model: _Shape, feature: Feature, axis) -> list[tuple[int, tuple, tuple]]:
    """(index, outward normal, origin) of the feature's planar faces square to `axis`."""
    found = []
    for index in feature.source_faces:
        info = model.describe(index)
        if info["type"] == "plane" and abs(1.0 - abs(_dot(_unit(info["normal"]), axis))) < 1e-6:
            found.append((index, _unit(info["normal"]), info["origin"]))
    return found


def _hole(model: _Shape, feature: Feature) -> FeatureApproach:
    subtype = (feature.subtype or "").lower()
    countersunk = subtype.endswith("_countersunk")
    base = subtype[: -len("_countersunk")] if countersunk else subtype
    diameter = feature.dimensions.get("diameter_mm")

    if base == "internal_groove":
        return _no_approach(
            feature,
            "internal_groove_milling_no_approach",
            "a groove inside a bore is cut on a mill by circular interpolation with a slotting "
            "cutter through the bore, and no milling approach rule covers that; turned, a boring "
            "bar reaches it through the bore",
        )
    if base in ("ambiguous", "enclosed") or not base:
        return _no_approach(
            feature,
            f"{base or 'unclassified'}_hole_no_approach",
            "the recognizer could not establish which end of this bore is open"
            if base != "enclosed"
            else "both ends of this bore are closed, so no straight approach exists",
        )
    if diameter is None:
        return _no_approach(feature, "hole_without_diameter", "no diameter was recorded for this hole")

    if base == "counterbore":
        wide = feature.dimensions.get("counterbore_diameter_mm")
        ends = _bore_ends(model, feature, (wide or 0.0) / 2.0) if wide else None
        if ends is None:
            return _no_approach(feature, "counterbore_without_wide_bore", "the wide bore was not found on the B-Rep")
        low, high, axis = ends
        floors = [f for f in _plane_faces_square_to(model, feature, axis)]
        # The annulus is the floor of the wide bore, at one of its two ends.
        annulus = next(
            (
                f
                for f in floors
                if min(abs(_dot(_add(f[2], low, -1.0), axis)), abs(_dot(_add(f[2], high, -1.0), axis)))
                < 1e-3
            ),
            None,
        )
        if annulus is None:
            return _no_approach(feature, "counterbore_without_floor", "the counterbore's annular floor was not found on the B-Rep")
        index, normal, _ = annulus
        open_end = high if _dot(high, normal) > _dot(low, normal) else low
        candidate = _check(
            model,
            direction=normal,
            kind=PRIMARY,
            basis=(
                f"face {index} is the counterbore's annular floor; its outward normal points out "
                "through the counterbore's open end, the only side the step can be cut from"
            ),
            origins=_end_origins(open_end, normal, wide / 2.0),
        )
        return _finish(feature, "counterbore_open_end", [candidate])

    ends = _bore_ends(model, feature, diameter / 2.0)
    if ends is None:
        return _no_approach(feature, "hole_without_bore", "the bore's cylindrical faces were not found on the B-Rep")
    low, high, axis = ends

    if base == "blind":
        floors = _plane_faces_square_to(model, feature, axis)
        if not floors:
            return _no_approach(feature, "blind_hole_without_floor", "the blind hole's floor was not found on the B-Rep")
        index, normal, origin = floors[0]
        open_end = high if _dot(high, normal) > _dot(low, normal) else low
        candidate = _check(
            model,
            direction=normal,
            kind=PRIMARY,
            basis=(
                f"face {index} is the floor of this blind hole; its outward-from-material normal "
                "points out through the one open end"
            ),
            origins=_end_origins(open_end, normal, diameter / 2.0),
        )
        return _finish(feature, "blind_hole_open_end", [candidate])

    if base == "through":
        candidates = []
        options = [(high, axis), (low, (-axis[0], -axis[1], -axis[2]))]
        if countersunk:
            cone = next(
                (i for i in feature.source_faces if model.describe(i)["type"] == "cone"), None
            )
            if cone is not None:
                centre = model.face_centre(cone)
                options = [
                    min(
                        options,
                        key=lambda o: sum((o[0][k] - centre[k]) ** 2 for k in range(3)),
                    )
                ]
        for end, outward in options:
            candidates.append(
                _check(
                    model,
                    direction=outward,
                    kind=PRIMARY,
                    basis=(
                        "the countersunk end of a through hole: the countersink is cut from this side"
                        if countersunk and len(options) == 1
                        else "one open end of a through hole, pointing out along the bore's axis"
                    ),
                    origins=_end_origins(end, outward, diameter / 2.0),
                )
            )
        return _finish(
            feature, "through_hole_countersunk_end" if countersunk and len(options) == 1 else "through_hole_both_ends", candidates
        )

    return _no_approach(feature, "unknown_hole_subtype", f"no approach rule for hole subtype '{feature.subtype}'")


def _recess(model: _Shape, feature: Feature) -> FeatureApproach:
    if feature.axis is None:
        return _no_approach(feature, "recess_without_axis", "no floor normal was recorded for this recess")
    axis = _unit(feature.axis.as_tuple())
    floors = [f for f in _plane_faces_square_to(model, feature, axis) if _same(f[1], axis)]
    if not floors:
        return _no_approach(feature, "recess_without_floor", "the floor was not found on the B-Rep")
    index = floors[0][0]
    origins, normals = _face_origins(model, [index])
    candidate = _check(
        model,
        direction=axis,
        kind=PRIMARY,
        basis=f"face {index} is the {feature.feature_type.value}'s floor; its outward normal is the approach",
        origins=origins,
        facing_normals=normals,
    )
    return _finish(feature, f"{feature.feature_type.value}_floor_normal", [candidate])


def _plane(model: _Shape, feature: Feature) -> FeatureApproach:
    if not feature.source_faces:
        return _no_approach(feature, "plane_without_face", "no CAD face was recorded for this plane")
    index = feature.source_faces[0]
    info = model.describe(index)
    if info["type"] != "plane":
        return _no_approach(feature, "plane_not_planar", f"face {index} is not a plane on the B-Rep")
    normal = _unit(info["normal"])
    origins, normals = _face_origins(model, [index])
    candidate = _check(
        model,
        direction=normal,
        kind=PRIMARY,
        basis=f"face {index}'s outward normal: the face is faced from this side",
        origins=origins,
        facing_normals=normals,
    )
    return _finish(feature, "plane_outward_normal", [candidate])


def _axis_candidates(model: _Shape, feature: Feature, *, kind: str, basis: str) -> list[ApproachCandidate]:
    """Both directions along the axis of the feature's cylindrical face(s), checked from its surface."""
    faces = [i for i in feature.source_faces if model.describe(i)["type"] == "cylinder"]
    if not faces:
        return []
    axis = _unit(model.describe(faces[0])["axis"])
    origins, _ = _face_origins(model, faces)
    if not origins:
        return []
    return [
        _check(model, direction=direction, kind=kind, basis=basis, origins=origins)
        for direction in (axis, (-axis[0], -axis[1], -axis[2]))
    ]


def _arc_middle(model: _Shape, feature: Feature):
    """(direction, degrees) at the middle of the arc a cylindrical fillet turns through, or None.

    Read exactly from the B-Rep: a cylinder's U parameter is its angle, so the
    face's U bounds are the arc, and the outward normal at the middle U is the
    direction every point of it faces. Up to a half turn every point faces a
    tool along it (the two edges of a half round square to it); past a half
    turn no single direction does, and the direction is None beside the arc. A
    fillet of more than one face is not read (None).
    """
    faces = [i for i in feature.source_faces if model.describe(i)["type"] == "cylinder"]
    if len(faces) != 1 or len(feature.source_faces) != 1:
        return None
    found = model.arc_and_middle_normal(faces[0])
    if found is None:
        return None
    arc, normal = found
    if arc <= 0:
        return None
    if arc > math.pi + 1e-6:
        return None, math.degrees(arc)
    return _unit(tuple(_clean(c) for c in normal)), math.degrees(arc)


def _blend(model: _Shape, feature: Feature) -> FeatureApproach:
    found = _blend_by_neighbours(model, feature)
    if found.status == REACHABLE or feature.feature_type is not FeatureType.FILLET:
        return found
    extra: list[ApproachCandidate] = []
    middle = _arc_middle(model, feature)
    if (
        middle is not None
        and middle[0] is not None
        and not any(_same(middle[0], c.direction.as_tuple()) for c in found.candidates)
    ):
        origins, normals = _face_origins(model, feature.source_faces)
        extra.append(
            _check(
                model,
                direction=middle[0],
                kind=PRIMARY,
                basis=(
                    f"the middle of the {middle[1]:.0f}° arc the fillet turns through: every "
                    "sampled point of it faces a tool from here — offered because no plane it "
                    "blends into reaches it"
                ),
                origins=origins,
                facing_normals=normals,
            )
        )
    axial = _axis_candidates(
        model,
        feature,
        kind=FLANK,
        basis=(
            "profiling the fillet's arc: a tool whose axis is parallel to the fillet's cuts it "
            "with its flank — offered because no plane it blends into reaches it"
        ),
    )
    if not axial and not extra:
        return found
    result = _finish(feature, "fillet_fallback", [*found.candidates, *extra, *axial])
    if result.status != REACHABLE and middle is not None and middle[0] is None:
        result = result.model_copy(
            update={
                "reason": (
                    f"its arc turns through {middle[1]:.0f}° about its axis, more than a half turn, "
                    "so no one direction of a 3-axis mill faces all of it, and a tool along its "
                    "axis is blocked. A rotary axis about it, or cutting it across two setups, "
                    "would reach it; neither is proposed, so place it by hand. "
                    + result.reason
                )
            }
        )
    return result


def _boss(model: _Shape, feature: Feature) -> FeatureApproach:
    if feature.subtype != "shaft":
        return _no_approach(
            feature,
            "cylinder_no_approach",
            "an internal or unclassified cylinder that no hole rule claimed has no milling "
            "approach rule",
        )
    candidates = _axis_candidates(
        model,
        feature,
        kind=FLANK,
        basis=(
            "profiling round the boss: a tool whose axis is parallel to the boss's cuts its "
            "outside with the flank, from the boss's free end"
        ),
    )
    if not candidates:
        return _no_approach(
            feature, "boss_without_cylinder_face", "the boss's cylindrical face was not found on the B-Rep"
        )
    return _finish(feature, "boss_axis_flank", candidates)


def _radial_candidates(
    model: _Shape, feature: Feature, spindle: tuple[tuple, tuple] | None
) -> list[ApproachCandidate]:
    """Both chuckings, if every ray square to the spindle from the feature leaves the part.

    A grooving or parting tool plunges square to the spindle, so a turned
    feature no end of the part reaches may still be reached radially, in
    either chucking. The spindle is the feature's own axis for a cylinder;
    for a face, the turned part's spindle when one is known and square to the
    face, else the face normal through the face's centre. A point on the axis
    has no radial direction and is counted as not evaluated.
    """
    if not feature.source_faces:
        return []
    first = model.describe(feature.source_faces[0])
    if first["type"] == "cylinder":
        centre, axis = first["location"], _unit(first["axis"])
        faces = [i for i in feature.source_faces if model.describe(i)["type"] == "cylinder"]
    elif first["type"] == "plane":
        normal = _unit(first["normal"])
        if spindle is not None and abs(abs(_dot(spindle[1], normal)) - 1.0) < 1e-6:
            centre, axis = spindle
        else:
            centre, axis = model.face_centre(feature.source_faces[0]), normal
        faces = feature.source_faces[:1]
    else:
        return []
    origins, _ = _face_origins(model, faces)
    if not origins:
        return []
    blocked = 0
    unevaluated = 0
    nearest: float | None = None
    for origin in origins:
        offset = _add(origin, centre, -1.0)
        radial = _add(offset, axis, -_dot(offset, axis))
        if math.sqrt(_dot(radial, radial)) < 1e-9:
            unevaluated += 1
            blocked += 1
            continue
        evaluated, hit = model.first_hit(origin, _unit(radial))
        if not evaluated:
            unevaluated += 1
            blocked += 1
            continue
        if hit is not None:
            blocked += 1
            nearest = hit if nearest is None else min(nearest, hit)
    cast = len(origins)
    reachable = blocked == 0
    if reachable:
        detail = f"all {cast} ray(s) square to the spindle left the part"
    else:
        parts = []
        hit_count = blocked - unevaluated
        if hit_count:
            parts.append(
                f"{hit_count} of {cast} ray(s) square to the spindle hit material"
                + (f", the nearest {nearest:.3f} mm away" if nearest is not None else "")
            )
        if unevaluated:
            parts.append(f"{unevaluated} ray(s) could not be evaluated, so are counted as blocked")
        detail = "; ".join(parts)
    candidates = []
    for direction in (axis, (-axis[0], -axis[1], -axis[2])):
        key = direction_key(direction)
        label = direction_label(key)
        candidates.append(
            ApproachCandidate(
                direction=Point3D.of(*direction),
                direction_key=key,
                direction_label=label,
                kind=LATHE,
                basis=(
                    "radial: a grooving or parting tool plunges square to the spindle, which the "
                    "chucking with either end toward the tool presents — offered because no end "
                    "of the part reaches it along the axis"
                ),
                origin=Point3D.of(*origins[0]),
                rays_cast=cast,
                rays_blocked=blocked,
                nearest_hit_mm=None if nearest is None else round(nearest, 6),
                reachable=reachable,
                reason=(
                    f"reachable radially in the chucking with {label} toward the tool: {detail}"
                    if reachable
                    else f"not reachable radially: {detail}"
                ),
            )
        )
    return candidates


def _internal(feature: Feature) -> bool:
    """A hole, or an internal cylinder: turned work a tool reaches only from inside a bore."""
    return feature.feature_type is FeatureType.HOLE or (
        feature.feature_type is FeatureType.CYLINDER and feature.subtype == "bore"
    )


def _boring_bar(
    model: _Shape, feature: Feature, body, overhang_ratio: float | None
) -> FeatureApproach:
    """Whether a boring bar reaches an internal turned feature from each end of the part.

    See the module docstring for the rule. Lengths are read from exact vertices
    (the feature's span and outermost radius; the part's ends along the axis),
    rays from the one ray caster.
    """
    cylinders = [
        (i, model.describe(i)) for i in feature.source_faces if model.describe(i)["type"] == "cylinder"
    ]
    if not cylinders:
        return _no_approach(
            feature, "boring_bar_without_cylinder", "no cylindrical face of this feature was found on the B-Rep"
        )
    reference = max(cylinders, key=lambda item: item[1]["radius"])[1]
    centre, axis = reference["location"], _unit(reference["axis"])
    origins, _ = _face_origins(model, feature.source_faces)
    if not origins:
        return _no_approach(feature, "boring_bar_without_samples", "no point on this feature could be sampled")

    def along(point) -> float:
        return _dot(_add(point, centre, -1.0), axis)

    def off_axis(point) -> tuple:
        offset = _add(point, centre, -1.0)
        return _add(offset, axis, -_dot(offset, axis))

    # Can every part of the feature see the spindle axis — the bar's side of it?
    hidden = 0
    unevaluated = 0
    nearest: float | None = None
    for origin in origins:
        radial = off_axis(origin)
        distance = math.sqrt(_dot(radial, radial))
        if distance < 1e-9:
            continue
        evaluated, hit = model.first_hit(origin, _unit((-radial[0], -radial[1], -radial[2])))
        if not evaluated:
            unevaluated += 1
        elif hit is not None and hit < distance - 1e-6:
            hidden += 1
            nearest = hit if nearest is None else min(nearest, hit)

    corners = [p for i in feature.source_faces for p in model.face_vertex_points(i)] or origins
    feature_low = min(along(p) for p in corners)
    feature_high = max(along(p) for p in corners)
    feature_reach = max(math.sqrt(_dot(off_axis(p), off_axis(p))) for p in corners)
    body_positions = [along(p) for p in vertex_points(body)]
    middle = _add(centre, axis, (feature_low + feature_high) / 2.0)

    own = {i for i, _ in cylinders}
    candidates: list[ApproachCandidate] = []
    for sense in (1.0, -1.0):
        direction = (axis[0] * sense, axis[1] * sense, axis[2] * sense)
        key = direction_key(direction)
        label = direction_label(key)
        evaluated, wall = model.first_hit(middle, direction)
        open_path = evaluated and wall is None
        if sense > 0:
            end = max(body_positions) if body_positions else feature_high
            path = (feature_high, end)
            overhang = end - feature_low
        else:
            end = min(body_positions) if body_positions else feature_low
            path = (end, feature_low)
            overhang = feature_high - end

        # The narrowest bore the bar passes on its way in: every internal
        # cylinder coaxial with the feature and overlapping that path, and the
        # feature's own bore.
        radii = [info["radius"] for _, info in cylinders]
        for index in model.material_face_indices():
            if index in own:
                continue
            info = model.describe(index)
            if info["type"] != "cylinder" or abs(abs(_dot(_unit(info["axis"]), axis)) - 1.0) > 1e-6:
                continue
            if math.sqrt(_dot(off_axis(info["location"]), off_axis(info["location"]))) > 1e-3:
                continue
            v_min, v_max = info["v"]
            ends = [along(_add(info["location"], _unit(info["axis"]), v)) for v in (v_min, v_max)]
            if max(ends) <= path[0] + 1e-6 or min(ends) >= path[1] - 1e-6:
                continue
            sample = model.samples(index)
            if not sample or _dot(sample[0][1], off_axis(sample[0][0])) >= 0:
                continue  # material inside it: a shaft, not a bore
            radii.append(info["radius"])
        bore = min(radii)
        reach = max(0.0, feature_reach - bore)
        bar = 2.0 * bore - reach
        ratio = overhang / bar if bar > 0 else None

        problems = []
        if not evaluated:
            problems.append("the ray along the axis could not be evaluated")
        elif wall is not None:
            problems.append(f"the bore is closed toward this end: material {wall:.3f} mm along the axis")
        if hidden:
            problems.append(
                f"{hidden} of {len(origins)} point(s) on the feature cannot see the spindle axis, "
                f"the nearest material {nearest:.3f} mm away"
            )
        if unevaluated:
            problems.append(f"{unevaluated} ray(s) could not be evaluated, so are counted as blocked")
        if bar <= 0:
            problems.append(
                f"the feature lies {reach:.3f} mm beyond a Ø{2 * bore:.3f} mm bore — deeper than "
                "the bore is wide, so no bar fits"
            )
        elif overhang_ratio is not None and ratio > overhang_ratio + 1e-9:
            problems.append(
                f"the bar would overhang {overhang:.1f} mm at most Ø{bar:.1f} mm: L/D at least "
                f"{ratio:.2f}, beyond the stated longest {overhang_ratio:g}"
            )
        sizing = (
            f"at most a Ø{bar:.1f} mm bar (the Ø{2 * bore:.1f} mm bore it passes, less the "
            f"{reach:.1f} mm its insert must reach beyond it) overhanging {overhang:.1f} mm: L/D at "
            f"least {ratio:.2f}"
            if bar > 0
            else ""
        )
        if problems:
            reason = f"not reachable by a boring bar from {label}: " + "; ".join(problems)
        else:
            judged = (
                f", within the stated longest {overhang_ratio:g}"
                if overhang_ratio is not None
                else " — no longest bar overhang was stated, so the reach itself is not judged"
            )
            reason = (
                f"reachable by a boring bar from {label}: the bore is open to that end along the "
                f"axis and all {len(origins)} point(s) see the axis; {sizing}{judged}"
            )
        candidates.append(
            ApproachCandidate(
                direction=Point3D.of(*direction),
                direction_key=key,
                direction_label=label,
                kind=LATHE,
                basis=(
                    f"boring bar from the {label} end: it enters along the spindle axis through "
                    "the bore and its insert reaches out to the feature"
                    + (f"; {sizing}" if sizing else "")
                ),
                origin=Point3D.of(*middle),
                rays_cast=len(origins) + 1,
                rays_blocked=hidden + unevaluated + (0 if open_path else 1),
                nearest_hit_mm=None if nearest is None else round(nearest, 6),
                reachable=not problems,
                reason=reason,
            )
        )
    return _finish(feature, "turned_boring_bar", candidates)


def _turned(
    model: _Shape,
    feature: Feature,
    spindle: tuple[tuple, tuple] | None = None,
    *,
    body=None,
    overhang_ratio: float | None = None,
) -> FeatureApproach:
    """A turned feature: which end of the part must face the tool, away from the chuck.

    An internal feature is reached by a boring bar through the bore
    (`_boring_bar`) and only so. Otherwise, when no end reaches it along the
    axis, it is checked radially (`_radial_candidates`), the way a grooving tool
    reaches an external groove.
    """
    if _internal(feature):
        return _boring_bar(model, feature, body if body is not None else model.shape, overhang_ratio)
    axial = _turned_axially(model, feature)
    if axial.status != UNREACHABLE:
        return axial
    radial = _radial_candidates(model, feature, spindle)
    if not radial:
        return axial
    return _finish(feature, "turned_radial", [*axial.candidates, *radial])


def _turned_axially(model: _Shape, feature: Feature) -> FeatureApproach:
    first = model.describe(feature.source_faces[0]) if feature.source_faces else {"type": "other"}
    if first["type"] == "plane":
        normal = _unit(first["normal"])
        origins, normals = _face_origins(model, feature.source_faces[:1])
        candidate = _check(
            model,
            direction=normal,
            kind=LATHE,
            basis=(
                f"face {feature.source_faces[0]} is faced square to the spindle, so this end of "
                "the part faces the tool"
            ),
            origins=origins,
            facing_normals=normals,
        )
        return _finish(feature, "turned_face_normal", [candidate])
    candidates = _axis_candidates(
        model,
        feature,
        kind=LATHE,
        basis=(
            "turned about this cylinder's axis: the tool reaches it from this end of the part, "
            "with the chuck holding the other"
        ),
    )
    if not candidates:
        return _no_approach(
            feature,
            "turned_without_rule",
            f"no lathe approach rule for a turned {feature.feature_type.value} without a planar or "
            "cylindrical face",
        )
    return _finish(feature, "turned_about_axis", candidates)


def _blend_by_neighbours(model: _Shape, feature: Feature) -> FeatureApproach:
    neighbours = model.planar_neighbour_normals(feature.source_faces)
    if not neighbours:
        return _no_approach(
            feature,
            "blend_without_planar_neighbour",
            f"this {feature.feature_type.value} meets no planar face, so no approach direction is read from the B-Rep",
        )
    origins, normals = _face_origins(model, feature.source_faces)
    if not normals:
        return _no_approach(feature, "blend_without_samples", "no point on the blend could be sampled")
    # The faces a blend *blends* are the ones it faces toward; the end faces it
    # merely meets (square to a fillet's axis, or beside a chamfer) are
    # perpendicular to it, and a tool along them would run down its length.
    facing = _unit(tuple(sum(n[k] for n in normals) for k in range(3)))
    candidates: list[ApproachCandidate] = []
    seen: list[tuple] = []
    for index, normal in neighbours:
        if _dot(normal, facing) <= 1e-3 or any(_same(normal, other) for other in seen):
            continue
        seen.append(normal)
        candidates.append(
            _check(
                model,
                direction=normal,
                kind=PRIMARY,
                basis=(
                    f"the outward normal of face {index}, a plane this {feature.feature_type.value} "
                    "blends into"
                ),
                origins=origins,
                facing_normals=normals,
            )
        )
    if not candidates:
        return _no_approach(
            feature,
            "blend_without_blended_plane",
            f"no plane this {feature.feature_type.value} blends into faces the same way it does",
        )
    return _finish(feature, f"{feature.feature_type.value}_neighbour_normals", candidates)


def _finish(feature: Feature, rule: str, candidates: list[ApproachCandidate]) -> FeatureApproach:
    candidates = sorted(candidates, key=lambda c: direction_order(c.direction_key))
    reachable = [c for c in candidates if c.reachable]
    if reachable:
        status = REACHABLE
        reason = "reachable along " + ", ".join(c.direction_label for c in reachable)
    else:
        status = UNREACHABLE
        reason = "not reachable along any candidate direction: " + "; ".join(c.reason for c in candidates)
    return FeatureApproach(
        feature_id=feature.feature_id,
        feature_type=feature.feature_type.value,
        subtype=feature.subtype,
        status=status,
        rule=rule,
        reason=reason,
        candidates=candidates,
    )


def _flank_candidates(
    model: _Shape, feature: Feature, approach: FeatureApproach, universe: list[tuple]
) -> FeatureApproach:
    """Add side-milling candidates to a planar face, along directions in its plane."""
    if not approach.candidates:
        return approach
    normal = approach.candidates[0].direction.as_tuple()
    origins, _ = _face_origins(model, feature.source_faces[:1])
    extra = []
    for direction in universe:
        if abs(_dot(direction, normal)) >= PERPENDICULAR:
            continue
        extra.append(
            _check(
                model,
                direction=direction,
                kind=FLANK,
                basis=(
                    "side milling: a tool whose axis lies in this face's plane cuts it with its "
                    "flank, so the face can be milled in a setup approached along this direction"
                ),
                origins=origins,
            )
        )
    if not extra:
        return approach
    return _finish(feature, approach.rule, [*approach.candidates, *extra])


_RULES = {
    FeatureType.HOLE: _hole,
    FeatureType.POCKET: _recess,
    FeatureType.SLOT: _recess,
    FeatureType.PLANE: _plane,
    FeatureType.FILLET: _blend,
    FeatureType.CHAMFER: _blend,
}


def _solids(shape) -> list:
    """The shape's solids in the order `topology.build_topology` numbers them."""
    from OCP.TopAbs import TopAbs_ShapeEnum
    from OCP.TopExp import TopExp_Explorer

    found = []
    explorer = TopExp_Explorer(shape, TopAbs_ShapeEnum.TopAbs_SOLID)
    while explorer.More():
        found.append(explorer.Current())
        explorer.Next()
    return found


def _indexed_flank_candidates(
    model: _Shape, feature: Feature, approach: FeatureApproach, rotary_axis: tuple
) -> FeatureApproach:
    """Side-milling candidates for a planar face on a 4-axis indexer.

    On an indexer every direction perpendicular to the rotary axis is in one
    setup, so a face may be side-milled along the direction that lies both in
    its plane and square to that axis — for a window wall in a ring, the
    radial direction through the window. Both senses are checked with rays.
    A face square to the rotary axis has no such direction.
    """
    head_on = [c for c in approach.candidates if c.kind == PRIMARY]
    if not head_on:
        return approach
    # The face's own normal: the 3-axis flank candidates sort in beside it.
    normal = head_on[0].direction.as_tuple()
    side = _cross(normal, rotary_axis)
    if math.sqrt(_dot(side, side)) < 1e-6:
        return approach
    side = _unit(side)
    origins, _ = _face_origins(model, feature.source_faces[:1])
    extra = [
        _check(
            model,
            direction=direction,
            kind=FLANK,
            basis=(
                "side milling on a 4-axis indexer: a tool square to the rotary axis and in this "
                "face's plane cuts it with its flank, at one index position"
            ),
            origins=origins,
        )
        for direction in (side, (-side[0], -side[1], -side[2]))
        if not any(_same(direction, c.direction.as_tuple()) for c in approach.candidates)
    ]
    if not extra:
        return approach
    return _finish(feature, approach.rule, [*approach.candidates, *extra])


def approach_directions(
    shape,
    features: list[Feature],
    *,
    turned: frozenset[str] | set[str] = frozenset(),
    rotary_axis: tuple[float, float, float] | None = None,
    boring_bar_overhang_ratio: float | None = None,
) -> list[FeatureApproach]:
    """Candidate approach directions and the access check, for each feature given.

    `shape` must be the shape these features were recognized from, so that
    their `source_faces` index into it. Faceted features carry no faces to read
    and are refused. `turned` names the features a turning operation cuts;
    those get the lathe rule, every other feature a milling or drilling rule.
    `rotary_axis`, for a 4-axis indexer, adds each planar face's side-milling
    directions square to that axis; without it the answer is the 3-axis one.
    `boring_bar_overhang_ratio` is the engineer's longest boring-bar overhang
    (length over bar diameter); without it a bar's reach is reported, not judged.
    """
    if any(feature.source_type != "brep" for feature in features):
        raise ApproachUnavailable(
            "Approach directions need exact B-Rep faces; features reconstructed from polygons "
            "carry none to cast rays from."
        )
    whole = _Shape(shape)
    solids = _solids(shape)
    several = len(solids) > 1
    per_body: dict[int, _Shape] = {}

    def model_for(feature: Feature) -> _Shape:
        if not several or not 0 <= feature.solid_index < len(solids):
            return whole
        if feature.solid_index not in per_body:
            per_body[feature.solid_index] = _Shape(shape, obstacle=solids[feature.solid_index])
        return per_body[feature.solid_index]

    # The spindle of each body's turned work, from a turned cylinder's own axis,
    # so a turned face's radial check runs square to the real spindle.
    spindles: dict[int, tuple[tuple, tuple]] = {}
    for feature in features:
        if feature.feature_id in turned and feature.solid_index not in spindles:
            for index in feature.source_faces:
                info = model_for(feature).describe(index)
                if info["type"] == "cylinder":
                    spindles[feature.solid_index] = (info["location"], _unit(info["axis"]))
                    break

    results: list[FeatureApproach] = []
    for feature in features:
        model = model_for(feature)
        if feature.feature_id in turned:
            found = _turned(
                model,
                feature,
                spindles.get(feature.solid_index),
                body=solids[feature.solid_index] if several and 0 <= feature.solid_index < len(solids) else shape,
                overhang_ratio=boring_bar_overhang_ratio,
            )
        elif feature.feature_type is FeatureType.CYLINDER:
            found = _boss(model, feature)
        else:
            rule = _RULES.get(feature.feature_type)
            found = (
                rule(model, feature)
                if rule is not None
                else _no_approach(
                    feature,
                    f"{feature.feature_type.value}_no_approach",
                    f"no approach rule for a {feature.feature_type.value}",
                )
            )
        results.append(found)

    # Flank candidates only along directions some feature of the same body
    # already needs, so a side face never invents a setup of its own by being
    # side-milled.
    by_id = {feature.feature_id: feature for feature in features}
    universes: dict[int, list[tuple]] = {}
    for approach in results:
        universe = universes.setdefault(by_id[approach.feature_id].solid_index, [])
        for candidate in approach.candidates:
            if candidate.kind != PRIMARY or not candidate.reachable:
                continue
            vector = candidate.direction.as_tuple()
            if not any(_same(vector, other) for other in universe):
                universe.append(vector)
    for universe in universes.values():
        universe.sort(key=lambda v: direction_order(direction_key(v)))

    finished = [
        _flank_candidates(
            model_for(by_id[a.feature_id]),
            by_id[a.feature_id],
            a,
            universes[by_id[a.feature_id].solid_index],
        )
        if a.rule == "plane_outward_normal"
        else a
        for a in results
    ]
    if rotary_axis is not None:
        axis = _unit(rotary_axis)
        finished = [
            _indexed_flank_candidates(model_for(by_id[a.feature_id]), by_id[a.feature_id], a, axis)
            if a.rule == "plane_outward_normal"
            else a
            for a in finished
        ]
    if not several:
        return finished
    return [
        a.model_copy(update={"solid_index": by_id[a.feature_id].solid_index}) for a in finished
    ]


# ---------------------------------------------------------------- reading the file


def shape_and_features(data: bytes, source_format: str, *, component_id: str | None = None):
    """The exact shape and the features recognized from it, or why there is none.

    `source_format` is the canonical name `cad_import` already identified — this
    reads no file extension. The shape comes from `load_exact_shape`, the feature
    layer's one route to the single readers, and the features from the same
    `recognize_features` every other path uses, so the feature ids here are the
    ids the plan's operations link to. Only the sentences are this module's.
    """
    from cad_costing_agent.features import (
        NotExact,
        load_exact_shape,
        recognize_component_features,
        recognize_features,
    )

    # A surface-model IGES is no use here, so it is refused from the Directory
    # scan, before the parse.
    loaded = load_exact_shape(
        data, source_format, component_id=component_id, analytic_solid_only=True
    )
    reason = loaded.reason

    if component_id is not None:
        if reason is NotExact.UNKNOWN_COMPONENT:
            raise LookupError(f"No component '{component_id}' in this file.")
        definition = loaded.component
        if reason is NotExact.COMPONENT_WITHOUT_GEOMETRY:
            raise ApproachUnavailable(
                f"Component '{definition.name}' carries no geometry the reader could transfer, "
                "so there is nothing to cast rays against."
            )
        if definition.is_assembly:
            # A sub-assembly's shape is a compound of its children's: rays cast
            # against it would be stopped by the other children.
            raise ApproachUnavailable(
                f"Component '{definition.name}' is a sub-assembly: its shape is its "
                "children's together, so it is not analysed as one body. Ask for one of the "
                "parts it contains."
            )
        recognition = recognize_component_features(
            loaded.shape,
            component_id=definition.name or component_id,
            component_name=definition.name,
        )
        return loaded.shape, recognition

    if reason is NotExact.FACETED_STEP:
        raise ApproachUnavailable(
            "This STEP file is a faceted export: it describes the part as loose polygons, with "
            "no exact faces to cast rays from or read a hole's open end off. Setups stay as "
            "grouped; regroup them by hand. " + " ".join(loaded.step_representation.notes)
        )
    if reason is NotExact.WIREFRAME_STEP:
        raise ValueError(
            "This STEP file contains no surface geometry to analyse — "
            + " ".join(loaded.step_representation.notes)
        )
    if reason is NotExact.IGES_SURFACE_MODEL:
        raise ApproachUnavailable(
            "This IGES file stores loose surfaces rather than a solid. Its cylinders come back "
            "as generic surfaces, so holes are not recognized and there is no inside or outside "
            "to cast rays through. Re-export with solid geometry, or as STEP."
        )
    if reason in (NotExact.IGES_NO_SHAPE, NotExact.IGES_SEWN):
        raise ApproachUnavailable(
            "This IGES file's geometry had to be sewn from loose surfaces, so it carries no "
            "exact solid to cast rays against."
        )
    if reason is NotExact.NOT_A_BREP_FORMAT:
        raise ApproachUnavailable(
            "Approach directions need an analytic B-Rep (STEP, or IGES carrying a solid). This file "
            "does not carry one."
        )

    # `IGES_NO_FACES` is left to recognition, which words a shape with no faces
    # the way it always has.
    return loaded.shape, recognize_features(loaded.shape, filename="", source_format=source_format)


__all__ = [
    "BODY_NOTE",
    "LATHE",
    "ApproachCandidate",
    "ApproachUnavailable",
    "FeatureApproach",
    "LIMITATIONS",
    "approach_directions",
    "direction_key",
    "direction_label",
    "direction_order",
    "shape_and_features",
]
