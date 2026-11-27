"""Deterministic processing-time estimation. Times only — never money.

    features → suggested operations → **estimated setup/cycle time** → review → costing

This is the first module in the project that produces a *time*, and a time is a
much stronger claim than an operation: "this hole is drilled" is a fact about
geometry, while "it takes 1.8 minutes" is a claim about a machine, a tool, a
material and a shop. So everything here is arranged to make that claim weak,
visible and overridable:

- **Nothing is hidden.** Every estimate reports the formula that produced it,
  the geometry it consumed, and every parameter value it used. There are no
  unexplained constants: they all live in `TimeAssumptions`, which is a normal
  configurable model, and every one that affected a number is echoed back in
  `assumptions`.
- **Nothing is invented.** Where the feature does not carry the dimensions a
  formula needs — or where the file's units were never established — the result
  is `needs_user_input` with the missing pieces named. A default time is never
  substituted, because a time that appears without an explanation becomes money
  that appears without an explanation.
- **Nothing is confident.** A generic parameter baseline cannot justify `high`,
  so every estimate is capped at `medium` and drops to the confidence of the
  operation suggestion behind it when that is lower.
- **Nothing is committed.** Producing an estimate does not adopt it. Whether a
  number reaches costing is decided in `manufacturing_plan`, by a person.

**This module calculates no cost and imports no costing arithmetic.** Time
assumptions and rate sets are deliberately separate concerns: assumptions
determine duration, rates determine money, and mixing them would make a
shop-floor parameter silently change a price.

**Nothing rounds to nothing.** A formula whose cycle would be reported as zero
at the resolution an estimate is reported to (0.01 min; 0.0001 min for a
moulding or die-casting shot — so below half of it) is `needs_user_input`, with
the unrounded figure recorded in
`parameters["unrounded_cycle_time_minutes"]`. A zero-minute estimate would be
accepted and then left out of the cost, and no minimum time is invented to
avoid that. A setup time is a profile's own stated figure rather than a
formula's result, and zero is a legitimate one.

No AI, no ML, no learning, no randomness. The same inputs always give the same
times — a quotation has to be reproducible.

The formulas
------------
Textbook machining relationships, not a machining database. Each is one line
and each names its inputs.

Spindle speed, shared by all three processes::

    rpm = clamp(1000 · Vc / (π · D), min_rpm, max_rpm)

**Drilling** — one hole, feed per revolution along the axis::

    feed_rate = f_rev · rpm
    travel    = depth + approach + breakthrough (through holes only)
    cycle     = travel / feed_rate

**Milling** — a cutter sweeping an area, feed per tooth::

    feed_rate = f_tooth · teeth · rpm
    stepover  = cutter_diameter · stepover_ratio
    passes    = ceil(depth / axial_depth_of_cut)      (pockets and slots)
    path      = (area / stepover) · passes
    cycle     = (path + approach · passes) / feed_rate

Facing a plane is the same with a single pass and no depth. A fillet or chamfer
is a single pass along its length rather than over an area, because a blend is
finished by following it.

**Milling a boss** — an external cylinder being milled has a diameter and a
length and no area, so the cutter goes round it (`boss_milling_time_v1`)::

    path_per_pass = π · (D + cutter_diameter)         (the cutter centre's circle)
    passes        = ceil(length / axial_depth_of_cut)
    cycle         = path_per_pass · passes / feed_rate

It reads only the milling parameters a pocket is already timed with, so it
adds none. It is one radial pass at full finishing engagement: the stock around
the boss is not roughed away, because the CAD does not say what stock was
there, and there is no approach, retract or tool change — every estimate says
so. It is reached by what the feature is (a cylinder whose subtype is `shaft`),
never by what the operation is called.

**Turning** — passes along a cylinder, feed per revolution::

    feed_rate = f_rev · rpm
    passes    = ceil(stock_allowance / depth_of_cut)
    cycle     = passes · (length + approach) / feed_rate

**Welding** — one weld an engineer described, since no weld is detected from CAD::

    passes = ceil(size / mm_per_pass)          (size: fillet leg, or butt plate thickness)
    arc    = length · passes / travel_speed    (travel speed for the weld process)
    cycle  = arc / arc_on_factor               (handling, cleaning between passes)
           + reposition_per_weld + tack_per_weld   (each only if the profile gives it)
           + length / butt_prep_rate           (butt welds only, if the profile gives it)
           + length / finishing_rate           (if the profile gives it)

The per-weld handling figures and the length-driven preparation and finishing
are each optional on their own: a profile that times welds without them gives
exactly the arc-derived time above. They are added once per weld line, per
part, to the *cycle* — never to the setup, which belongs to a fixturing and is
charged once however many welds it holds. Each is recorded as its own named
component (`weld_prep_minutes`, `weld_finishing_minutes`), so the costing can
tell a weld that carries its own grinding from one that does not.

Its parameters default to *absent*: a profile with none says so and the time is
entered by hand, rather than a built-in figure pretending to be a welding shop.

**Sheet cutting** — one flat blank, from its measured flat pattern::

    speed, pierce = the profile's cutting table at the sheet thickness
                    (a row, or linear between the two rows either side;
                     outside the table: no time — never extrapolated)
    cycle = cut_perimeter / speed + pierces · pierce_seconds / 60
          + handling_per_part                    (only if the profile gives it)

**Bending** — one part on a press brake, from its measured bend count::

    cycle = bends · minutes_per_bend
          + (bends − 1) · reposition_per_bend    (only if the profile gives it)
          + handling_per_part                    (only if the profile gives it)

Both default to *absent* exactly as welding does, and the cut perimeter, pierce
count, thickness and bend count are read from `features.sheet_metal`'s
measurement — a K-factor the engineer entered decides the perimeter.

**Injection moulding** — one shot, from the measured governing wall::

    cooling = s² / (π² · α) · ln((4/π) · (T_melt − T_mould) / (T_eject − T_mould))
    shot    = fill + pack + cooling + open_eject           (seconds)
    cycle   = shot / cavities / 60                         (minutes per part)

The standard one-dimensional slab result: a plate of thickness `s` cooled from
both faces, held at the mould temperature, until its centre reaches the
ejection temperature (first term of the series solution). `s` is the governing
wall — the thickest region found by `features.wall_thickness` — and `α` and the
three temperatures are the profile's row for the part's material, keyed by the
material's name: material properties, never inferred from the CAD and never
defaulted. The cavity count is the engineer's; absent, no time is given. A
moulding cycle is seconds per part, so it is reported to 0.0001 min rather than
the 0.01 min (0.6 s) every machining time is rounded to.

**High-pressure die casting** — one shot, from the casting's measured volume and area::

    modulus        = V / A                                   (mm; exact B-Rep volume and area)
    solidification = B · modulus^n                           (Chvorinov's rule, seconds)
    shot           = fill + solidification + open_eject + spray
                   + cores · core_seconds                    (only for confirmed cores)
    cycle          = shot / cavities / 60                    (minutes per part)

Chvorinov's rule relates the solidification time of a casting to its volume and
the surface area in contact with the mould: "t = B(V/A)^n", where "B is the mold
constant" and "the constant n is usually 2" (Askeland), or "between 1.5 and 2"
(Degarmo), as quoted in https://en.wikipedia.org/wiki/Chvorinov%27s_rule. Unlike
the slab cooling formula above, B carries the latent heat: "The mold constant B
depends on the properties of the metal, such as density, heat capacity, heat of
fusion and superheat, and the mold, such as initial temperature, density,
thermal conductivity, heat capacity and wall thickness." So B and n are a row
per alloy in the profile, keyed by the material's name, never defaulted and
never borrowed from another alloy. V and A are the part's own, measured once on
the exact B-Rep by the geometry every estimate is costed from; the whole surface
is taken as die contact, and the biscuit, runners and overflows, which a shot
also solidifies, are not modelled. Reported to 0.0001 min, like moulding.

**Cores** (moulding and die casting): a side action moved once per shot. Only a
core count the engineer confirmed is timed, at the profile's seconds per core
(absent by default); with cores confirmed and no such figure, no time is given.

Setup time is a flat per-process figure, and is per *operation line* rather than
per physical setup — six drilled holes listed separately carry six setups. That
is stated in the assumptions rather than being quietly consolidated, because
whether two operations share a setup is a fixturing decision this module cannot
make.
"""

from __future__ import annotations

import math
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from cad_costing_agent.features.model import Confidence

# Rounded to this many decimals before being reported, so repeated runs are
# byte-identical rather than differing in floating-point noise. A hundredth of a
# minute is 0.6 s — far finer than any of these estimates is actually good to.
TIME_DECIMALS = 2

# A generic parameter baseline can never justify `high`, however cleanly the
# geometry was measured: the numbers below describe a plausible shop, not the
# user's shop. This ceiling is what keeps the UI from asserting an exact
# machining time.
METHOD_CONFIDENCE_CEILING = Confidence.MEDIUM

_CONFIDENCE_RANK = {Confidence.LOW: 0, Confidence.MEDIUM: 1, Confidence.HIGH: 2}


def _weakest(*levels: Confidence) -> Confidence:
    return min(levels, key=lambda level: _CONFIDENCE_RANK[level])


class TimeStatus(str, Enum):
    """Whether a time could be estimated at all."""

    ESTIMATED = "estimated"
    NEEDS_USER_INPUT = "needs_user_input"


class WeldSpec(BaseModel):
    """One weld as the engineer described it. Nothing here comes from the CAD.

    A weld is not a recognized feature — a STEP solid of a fabrication does not
    say where its welds are — so every figure is typed by a person, and a
    missing one leaves the weld needing input rather than taking a default.
    """

    model_config = ConfigDict(frozen=True)

    weld_type: Literal["fillet", "butt"] = "fillet"
    process: Literal["mig", "tig"] = "mig"
    length_mm: float | None = Field(default=None, gt=0, le=1_000_000.0, allow_inf_nan=False)
    size_mm: float | None = Field(
        default=None,
        gt=0,
        le=500.0,
        allow_inf_nan=False,
        description="Fillet leg length, or the plate thickness of a butt weld.",
    )


class SheetCuttingPoint(BaseModel):
    """One row of a profile's sheet-cutting table: at this thickness, this speed and pierce."""

    model_config = ConfigDict(frozen=True)

    thickness_mm: float = Field(gt=0, le=200.0, allow_inf_nan=False)
    cut_speed_mm_per_min: float = Field(gt=0, le=100_000.0, allow_inf_nan=False)
    pierce_seconds: float = Field(ge=0, le=600.0, allow_inf_nan=False)


class MouldingMaterial(BaseModel):
    """One material's thermal data for the moulding cooling time, keyed by its name.

    Material properties, not shop figures: the profile carries them because the
    same polymer cools the same way in any shop, and keying them by the material
    name the cost request already uses means nothing about them is read from the
    CAD or assumed for a material the profile does not list.
    """

    model_config = ConfigDict(frozen=True)

    material: str = Field(
        min_length=1,
        max_length=100,
        description="The material name as the cost request and rate set name it, e.g. 'abs'.",
    )
    thermal_diffusivity_mm2_per_s: float = Field(gt=0, le=100.0, allow_inf_nan=False)
    melt_temperature_c: float = Field(gt=-273.15, le=2000.0, allow_inf_nan=False)
    mould_temperature_c: float = Field(gt=-273.15, le=2000.0, allow_inf_nan=False)
    eject_temperature_c: float = Field(gt=-273.15, le=2000.0, allow_inf_nan=False)
    note: str = Field(default="", max_length=500, description="Where the figures came from.")

    @model_validator(mode="after")
    def _ordered(self) -> "MouldingMaterial":
        if not self.melt_temperature_c > self.eject_temperature_c > self.mould_temperature_c:
            raise ValueError(
                f"'{self.material}': the melt temperature must be above the ejection temperature, "
                "and the ejection temperature above the mould temperature — a part is ejected "
                "hotter than the mould and colder than the melt."
            )
        return self


class DieCastingAlloy(BaseModel):
    """One alloy's Chvorinov mould constant and exponent for die casting, keyed by its name.

    A property of the alloy in a given die (B also depends on the die material
    and temperatures, which is why the profile, not the code, carries it). Keyed
    by the material name the cost request and rate set already use, so nothing
    about it is read from the CAD or assumed for an alloy the profile omits.
    """

    model_config = ConfigDict(frozen=True)

    material: str = Field(
        min_length=1,
        max_length=100,
        description="The alloy name as the cost request and rate set name it, e.g. 'aluminium'.",
    )
    mould_constant: float = Field(
        gt=0,
        le=1000.0,
        allow_inf_nan=False,
        description="Chvorinov's B, in seconds per mm^n (s/mm² when n = 2).",
    )
    exponent: float = Field(
        gt=0,
        le=3.0,
        allow_inf_nan=False,
        description="Chvorinov's n: usually 2 (Askeland), between 1.5 and 2 (Degarmo).",
    )
    note: str = Field(default="", max_length=500, description="Where the figures came from.")


class TimeAssumptions(BaseModel):
    """The cutting parameters the estimator runs on. Deliberately small.

    This is a baseline to be replaced by the user's own figures, not a machining
    database: one representative parameter set per process, each value named
    after the quantity it actually is. Everything here is **illustrative**, in
    exactly the sense the rate sets are — plausible for general steel machining
    on a modest CNC, and not a substitute for a shop's real feeds and speeds.

    Kept separate from `RateSet` on purpose. These decide how long something
    takes; rates decide what an hour costs. Letting one model carry both would
    mean editing a feed rate could silently change a price.
    """

    model_config = ConfigDict(frozen=True)

    is_illustrative: bool = Field(
        default=True,
        description=(
            "True for the built-in baseline. Estimates made with it carry a warning, exactly as "
            "illustrative rates do."
        ),
    )

    # --- drilling ---
    drilling_cutting_speed_m_per_min: float = Field(default=25.0, gt=0, le=2000.0)
    drilling_feed_mm_per_rev: float = Field(default=0.15, gt=0, le=10.0)
    drilling_approach_mm: float = Field(default=2.0, ge=0, le=1000.0)
    drilling_breakthrough_mm: float = Field(
        default=3.0, ge=0, description="Extra travel past a through hole to clear the drill point."
    )
    drilling_setup_minutes: float = Field(default=5.0, ge=0, le=10000.0)
    # A large hole is not drilled in one pass: a pilot first, then drills no
    # more than `drilling_max_step_ratio` times the one before, then the final
    # size (see `drilling_steps`). The defaults are ILLUSTRATIVE, assembled from
    # common practice rather than any standard — no ISO or DIN document
    # prescribes a pilot sequence: a pilot above about ½" (13 mm), the 6 mm
    # pilot of the NIMI fitter-trade practice, and a ratio that reproduces a
    # shop's "three drills for Ø20". Replace them with your own.
    drilling_pilot_threshold_mm: float = Field(
        default=13.0,
        gt=0,
        le=1000.0,
        description="Holes larger than this are drilled in steps; smaller ones in one pass.",
    )
    drilling_pilot_diameter_mm: float = Field(
        default=6.0, gt=0, le=1000.0, description="The first, smallest drill of a stepped hole."
    )
    drilling_max_step_ratio: float = Field(
        default=2.5,
        gt=1.0,
        le=10.0,
        description="Each drill is at most this many times the diameter of the one before it.",
    )

    # --- milling ---
    milling_cutting_speed_m_per_min: float = Field(default=80.0, gt=0, le=2000.0)
    milling_feed_per_tooth_mm: float = Field(default=0.08, gt=0, le=10.0)
    milling_teeth: int = Field(default=4, gt=0, le=100)
    milling_cutter_diameter_mm: float = Field(default=12.0, gt=0, le=1000.0)
    milling_stepover_ratio: float = Field(
        default=0.6, gt=0, le=1.0, description="Fraction of the cutter diameter stepped over."
    )
    milling_axial_depth_of_cut_mm: float = Field(default=2.0, gt=0, le=500.0)
    milling_approach_mm: float = Field(default=5.0, ge=0, le=1000.0)
    milling_setup_minutes: float = Field(default=10.0, ge=0, le=10000.0)

    # --- turning ---
    turning_cutting_speed_m_per_min: float = Field(default=120.0, gt=0, le=2000.0)
    turning_feed_mm_per_rev: float = Field(default=0.2, gt=0, le=10.0)
    turning_depth_of_cut_mm: float = Field(default=1.5, gt=0, le=500.0)
    turning_stock_allowance_mm: float = Field(
        default=2.0, ge=0, description="Radial material to remove; decides the number of passes."
    )
    turning_approach_mm: float = Field(default=3.0, ge=0, le=1000.0)
    turning_facing_allowance_mm: float = Field(
        default=1.0,
        ge=0,
        le=100.0,
        description="Axial material taken off an end face or shoulder when it is faced.",
    )
    turning_setup_minutes: float = Field(default=12.0, ge=0, le=10000.0)

    # --- welding ---
    #
    # None by default, unlike everything above: the built-in baseline describes
    # a machining shop, and no welding figure is assumed on its behalf. A
    # profile that leaves these out estimates no weld; one that publishes them
    # does, under its own name and version.
    welding_mig_travel_speed_mm_per_min: float | None = Field(default=None, gt=0, le=5000.0)
    welding_tig_travel_speed_mm_per_min: float | None = Field(default=None, gt=0, le=5000.0)
    welding_mm_per_pass: float | None = Field(
        default=None,
        gt=0,
        le=50.0,
        description="Weld size one pass deposits; a larger leg or thicker butt needs more passes.",
    )
    welding_arc_on_factor: float | None = Field(
        default=None,
        gt=0,
        le=1.0,
        description="Fraction of welding time the arc is on; the rest is handling and cleaning.",
    )
    welding_setup_minutes: float | None = Field(default=None, ge=0, le=10000.0)
    # Per-weld handling. Optional even in a profile that times welds: absent,
    # a weld's time is its arc-derived time alone, exactly as before these
    # existed. They are per weld and per part, so they join the cycle time —
    # not the setup, which is charged once per fixturing.
    welding_reposition_minutes_per_weld: float | None = Field(
        default=None,
        ge=0,
        le=1000.0,
        description=(
            "Time to reach a weld's start, or turn the work to it, added once to each weld's "
            "cycle time. Not covered by the arc-on factor, which scales with weld length."
        ),
    )
    welding_tack_minutes_per_weld: float | None = Field(
        default=None,
        ge=0,
        le=1000.0,
        description=(
            "Time to clamp and tack the joint before a weld is run, added once to each weld's "
            "cycle time. On a route whose fit-up stage is priced by its stage rate, a weld "
            "carrying this time is refused at costing: tacking would be charged twice."
        ),
    )
    # Length-driven preparation and finishing. Optional on their own, like the
    # handling above: absent, a weld's time is exactly what it was. Expressed as
    # a rate along the joint, in the unit the travel speeds use.
    welding_butt_prep_mm_per_min: float | None = Field(
        default=None,
        gt=0,
        le=5000.0,
        description=(
            "Joint length edge-prepared (bevelled) per minute before a BUTT weld, both edges "
            "together. A fillet weld needs no edge preparation and is never charged it."
        ),
    )
    welding_finishing_mm_per_min: float | None = Field(
        default=None,
        gt=0,
        le=5000.0,
        description=(
            "Weld length ground and cleaned per minute after welding, once along the finished "
            "weld. Cleaning between passes is in the arc-on factor, not here. On a route whose "
            "weld-finishing stage is priced by its stage rate, a weld carrying this time is "
            "refused: the same grinding would be charged twice."
        ),
    )

    # --- 4-axis indexing ---
    # None by default: the seeded profile times no index move, so an index line
    # under it needs a time entered. Per part, so it is cycle time — never the
    # setup, which is charged once per batch.
    rotary_index_minutes_per_position: float | None = Field(
        default=None,
        gt=0,
        le=60.0,
        description=(
            "Time for a 4-axis indexer to unclamp, turn to the next position and clamp again, "
            "once per index move, per part. Added to cycle time, never to the setup."
        ),
    )

    # --- sheet cutting and bending ---
    #
    # None by default, like welding: the built-in baseline describes a
    # machining shop, and no laser, plasma or press-brake figure is assumed on
    # its behalf. The cut and bend operations they time are measured from the
    # flat pattern (`features.sheet_metal`), never typed.
    sheet_cutting_table: tuple[SheetCuttingPoint, ...] | None = Field(
        default=None,
        description=(
            "Cut speed and pierce time by sheet thickness, thinnest first. Between two rows both "
            "are interpolated linearly; outside the table no time is given — a cut speed is never "
            "extrapolated."
        ),
    )
    sheet_cutting_setup_minutes: float | None = Field(default=None, ge=0, le=10000.0)
    sheet_cutting_handling_minutes_per_part: float | None = Field(
        default=None,
        ge=0,
        le=1000.0,
        description="Unloading and sorting one cut part, added to its cycle time. Optional.",
    )
    bending_minutes_per_bend: float | None = Field(
        default=None, gt=0, le=1000.0, description="One press-brake stroke, with its gauging."
    )
    bending_setup_minutes: float | None = Field(default=None, ge=0, le=10000.0)
    bending_reposition_minutes_per_bend: float | None = Field(
        default=None,
        ge=0,
        le=1000.0,
        description=(
            "Turning or flipping the part between bends, added once for every bend after the "
            "first. Optional."
        ),
    )
    bending_handling_minutes_per_part: float | None = Field(
        default=None,
        ge=0,
        le=1000.0,
        description="Loading and unloading the part at the brake, added once per part. Optional.",
    )

    # --- injection moulding ---
    #
    # None by default, like welding and sheet: the built-in baseline describes a
    # machining shop, and no moulding figure is assumed on its behalf. The wall
    # the cooling time is governed by is measured (`features.wall_thickness`),
    # and the cavity count is the engineer's.
    moulding_materials: tuple[MouldingMaterial, ...] | None = Field(
        default=None,
        description=(
            "Thermal data per material, keyed by material name: diffusivity and the melt, mould "
            "and ejection temperatures the cooling time is worked out from. A material the profile "
            "does not list gets no moulding time."
        ),
    )
    moulding_fill_seconds: float | None = Field(
        default=None, ge=0, le=600.0, allow_inf_nan=False, description="Injecting one shot."
    )
    moulding_pack_seconds: float | None = Field(
        default=None,
        ge=0,
        le=600.0,
        allow_inf_nan=False,
        description="Packing and holding pressure after the fill, before cooling is timed.",
    )
    moulding_open_eject_seconds: float | None = Field(
        default=None,
        ge=0,
        le=600.0,
        allow_inf_nan=False,
        description="Opening the mould, ejecting the shot and closing again.",
    )
    moulding_setup_minutes: float | None = Field(
        default=None,
        ge=0,
        le=10000.0,
        description="Hanging the mould, heating it and proving the first shots, once per setup.",
    )
    # Optional on its own, like a weld's handling: absent, a moulding shot is
    # timed exactly as before. Only a core count the engineer confirmed uses it.
    moulding_core_seconds_per_core: float | None = Field(
        default=None,
        ge=0,
        le=600.0,
        allow_inf_nan=False,
        description=(
            "Setting and pulling one core or side action, added to every shot once per core the "
            "engineer confirmed. With cores confirmed and no figure here, no time is given."
        ),
    )

    # --- high-pressure die casting ---
    #
    # None by default, like moulding: no die-casting figure is assumed on a
    # machining shop's behalf. The casting's volume and surface area are
    # measured from the CAD; the cavity and core counts are the engineer's.
    die_casting_alloys: tuple[DieCastingAlloy, ...] | None = Field(
        default=None,
        description=(
            "Chvorinov's mould constant B and exponent n per alloy, keyed by material name. An "
            "alloy the profile does not list gets no die-casting time."
        ),
    )
    die_casting_fill_seconds: float | None = Field(
        default=None, ge=0, le=600.0, allow_inf_nan=False, description="Injecting one shot."
    )
    die_casting_open_eject_seconds: float | None = Field(
        default=None,
        ge=0,
        le=600.0,
        allow_inf_nan=False,
        description="Opening the die, extracting the shot and closing again.",
    )
    die_casting_spray_seconds: float | None = Field(
        default=None,
        ge=0,
        le=600.0,
        allow_inf_nan=False,
        description="Spraying die release agent between shots.",
    )
    die_casting_setup_minutes: float | None = Field(
        default=None,
        ge=0,
        le=10000.0,
        description="Hanging the die, heating it and proving the first shots, once per setup.",
    )
    die_casting_core_seconds_per_core: float | None = Field(
        default=None,
        ge=0,
        le=600.0,
        allow_inf_nan=False,
        description=(
            "Setting and pulling one core or slide, added to every shot once per core the "
            "engineer confirmed. With cores confirmed and no figure here, no time is given."
        ),
    )

    # --- shared spindle limits ---
    #
    # These two are the one place the model deliberately *clamps* rather than
    # refusing: a machine really does have a top and bottom speed, so
    # 1000·Vc/(π·D) running away as D shrinks is physics meeting a real limit,
    # not bad input. Every other bound above is an upper guard against a typo —
    # a feed of 800 mm/rev is a slipped decimal point, not a machining choice —
    # and none of them silently changes a value the user did enter.
    min_spindle_rpm: float = Field(default=50.0, gt=0, le=200_000.0)
    max_spindle_rpm: float = Field(default=6000.0, gt=0, le=200_000.0)

    @model_validator(mode="after")
    def _check_cutting_table(self) -> "TimeAssumptions":
        table = self.sheet_cutting_table
        if table is None:
            return self
        if not table:
            raise ValueError(
                "sheet_cutting_table must have at least one row, or be left out for a profile "
                "that times no sheet cutting."
            )
        thicknesses = [row.thickness_mm for row in table]
        if any(later <= earlier for earlier, later in zip(thicknesses, thicknesses[1:])):
            raise ValueError(
                "sheet_cutting_table rows must be listed thinnest first, each thickness once — "
                f"got {', '.join(f'{t:g}' for t in thicknesses)} mm."
            )
        return self

    @model_validator(mode="after")
    def _check_moulding_materials(self) -> "TimeAssumptions":
        rows = self.moulding_materials
        if rows is None:
            return self
        if not rows:
            raise ValueError(
                "moulding_materials must have at least one row, or be left out for a profile that "
                "times no moulding."
            )
        names = [row.material.strip().lower() for row in rows]
        if len(set(names)) != len(names):
            raise ValueError("moulding_materials lists a material more than once.")
        return self

    @model_validator(mode="after")
    def _check_die_casting_alloys(self) -> "TimeAssumptions":
        rows = self.die_casting_alloys
        if rows is None:
            return self
        if not rows:
            raise ValueError(
                "die_casting_alloys must have at least one row, or be left out for a profile that "
                "times no die casting."
            )
        names = [row.material.strip().lower() for row in rows]
        if len(set(names)) != len(names):
            raise ValueError("die_casting_alloys lists an alloy more than once.")
        return self

    @model_validator(mode="after")
    def _check_spindle_range(self) -> "TimeAssumptions":
        if self.min_spindle_rpm >= self.max_spindle_rpm:
            raise ValueError(
                f"min_spindle_rpm ({self.min_spindle_rpm:g}) must be below max_spindle_rpm "
                f"({self.max_spindle_rpm:g}) — the clamp would otherwise pin every operation to "
                "a single speed."
            )
        return self


DEFAULT_ASSUMPTIONS = TimeAssumptions()

NEEDS_INPUT_NOTE = (
    "No time was estimated for this operation, so it cannot be costed until you enter one. "
    "Nothing is assumed."
)


class OperationTimeEstimate(BaseModel):
    """One deterministic time estimate, with everything that produced it.

    `setup_time_minutes` and `cycle_time_minutes` are `None` when
    `time_status` is `needs_user_input` — deliberately null rather than zero, so
    nothing downstream can add a missing time into a total by accident.
    """

    model_config = ConfigDict(frozen=True)

    time_status: TimeStatus
    estimated: bool = Field(description="True when a time was produced; mirrors `time_status`.")

    setup_time_minutes: float | None = None
    cycle_time_minutes: float | None = Field(
        default=None, description="Per part, before quantity is applied by costing."
    )
    total_time_minutes: float | None = Field(
        default=None,
        description=(
            "setup + cycle, for a single part. The batch total depends on quantity, which the "
            "existing costing applies — it is not multiplied in here."
        ),
    )

    confidence: Confidence | None = Field(
        default=None, description="Capped at medium; never higher than the operation suggestion."
    )
    method: str | None = Field(default=None, description="e.g. 'drilling_time_baseline_v1'.")
    reason: str = Field(description="One line: what was estimated, or what is missing.")
    evidence: list[str] = Field(
        default_factory=list, description="The geometry the formula consumed."
    )
    assumptions: list[str] = Field(
        default_factory=list, description="Every parameter value that affected the number."
    )
    missing: list[str] = Field(
        default_factory=list, description="Dimensions the formula needed but did not get."
    )
    is_illustrative: bool = Field(
        default=True, description="Whether the assumptions used were the illustrative baseline."
    )

    # --- provenance: which profile produced this number ---
    #
    # Recorded per estimate so a historical operation can answer "why 2.37
    # minutes?" on its own. Only the identity is carried here; the profile's
    # full contents are snapshotted once on the estimate rather than repeated on
    # every line.
    time_profile_id: str | None = None
    time_profile_version: str | None = None
    time_profile_name: str | None = None
    parameters: dict[str, float] = Field(
        default_factory=dict,
        description=(
            "The parameter values that actually entered this calculation — the ones for this "
            "process plus the spindle limits, not the whole profile. `assumptions` says the same "
            "thing in prose; this says it in numbers a later reader can compute with."
        ),
    )

    # --- drilling only: how the hole is opened up, smallest drill first ---
    drilling_steps: list[float] = Field(
        default_factory=list,
        description="The drill diameters this cycle time is for, smallest first. Empty unless drilling.",
    )
    drilling_options: list["DrillingOption"] = Field(
        default_factory=list,
        description=(
            "Every drilling sequence offered for this hole, each with its own estimated cycle "
            "time, so an engineer who picks a different one is given a time the system worked "
            "out rather than one nobody did. Exactly one is `suggested`."
        ),
    )


class DrillingOption(BaseModel):
    """One way to drill a hole: the drills used, smallest first, and how long they take."""

    model_config = ConfigDict(frozen=True)

    steps: list[float] = Field(description="Drill diameters in mm, smallest first; the last is the hole.")
    label: str = Field(description="e.g. 'Step drilling: Ø6 → Ø15 → Ø20'.")
    cycle_time_minutes: float = Field(description="All the passes together, per part.")
    suggested: bool = Field(description="True for the sequence the drilling rule recommends.")


OperationTimeEstimate.model_rebuild()


# --------------------------------------------------------------- the formulas


def drilling_steps(diameter_mm: float, a: TimeAssumptions) -> list[float]:
    """The drills a hole of this diameter is opened up with, smallest first.

    At or below `drilling_pilot_threshold_mm` it is one pass. Above it: the
    pilot, then each drill at most `drilling_max_step_ratio` times the previous,
    then the final size. With the defaults (13 mm, 6 mm, 2.5): Ø12 → [12];
    Ø14 → [6, 14]; Ø20 → [6, 15, 20]; Ø40 → [6, 15, 37.5, 40].

    Intermediate sizes are the ratio applied exactly, not rounded to a stock
    drill: which drills a shop keeps is not something this model knows.
    """
    diameter = round(diameter_mm, 3)
    pilot = a.drilling_pilot_diameter_mm
    if diameter <= a.drilling_pilot_threshold_mm or diameter <= pilot:
        return [diameter]
    steps = [round(pilot, 3)]
    while diameter / steps[-1] > a.drilling_max_step_ratio:
        steps.append(round(steps[-1] * a.drilling_max_step_ratio, 3))
    steps.append(diameter)
    return steps


def _steps_label(steps: list[float]) -> str:
    chain = " → ".join(f"Ø{step:g}" for step in steps)
    if len(steps) == 1:
        return f"Single drill: {chain}"
    if len(steps) == 2:
        return f"Pilot + drill: {chain}"
    return f"Step drilling: {chain}"


def _valid_steps(steps: list[float], diameter: float) -> str | None:
    """Why an engineer's drilling sequence cannot be used, or None if it can."""
    if not steps:
        return "the drilling sequence is empty"
    if any(not math.isfinite(step) or step <= 0 for step in steps):
        return "every drill in the sequence must be a positive diameter"
    if any(later <= earlier for earlier, later in zip(steps, steps[1:])):
        return "the drills must get larger at every step, smallest first"
    if abs(steps[-1] - diameter) > 0.01:
        return f"the last drill (Ø{steps[-1]:g}) must be the hole's own Ø{diameter:g}"
    return None


def _round(value: float) -> float:
    return round(value, TIME_DECIMALS)


def time_resolution_minutes(process: str) -> float:
    """The smallest cycle time an estimate for this process can report."""
    return 10.0 ** -(MOULDING_TIME_DECIMALS if process in _FINE_TIME_PROCESSES else TIME_DECIMALS)


def _reported_cycle(cycle: float, process: str) -> float:
    """A formula's cycle as an estimate reports it: rounded to the process's resolution."""
    return round(
        cycle, MOULDING_TIME_DECIMALS if process in _FINE_TIME_PROCESSES else TIME_DECIMALS
    )


def _rounds_to_nothing(cycle: float, process: str) -> bool:
    """Whether a formula's cycle would be reported as zero minutes.

    The test is on the reported figure itself, so there is exactly one boundary:
    half the resolution, where rounding stops giving 0.00. A cycle that reports
    as 0.01 is an ordinary rounded estimate; one that reports as 0.00 is not a
    time at all.
    """
    return _reported_cycle(cycle, process) <= 0


def _spindle_rpm(cutting_speed_m_per_min: float, diameter_mm: float, a: TimeAssumptions) -> float:
    """rpm = 1000·Vc / (π·D), clamped to the machine's usable range."""
    raw = (1000.0 * cutting_speed_m_per_min) / (math.pi * diameter_mm)
    return min(max(raw, a.min_spindle_rpm), a.max_spindle_rpm)


def _assumptions_of(profile) -> TimeAssumptions:
    """The parameters a profile carries, or the built-in baseline."""
    if profile is None:
        return DEFAULT_ASSUMPTIONS
    return getattr(profile, "assumptions", None) or DEFAULT_ASSUMPTIONS


def _provenance(profile) -> dict[str, str | None]:
    """Identity fields for whichever profile supplied the parameters, if any."""
    return {
        "time_profile_id": getattr(profile, "time_profile_id", None),
        "time_profile_version": getattr(profile, "version", None),
        "time_profile_name": getattr(profile, "name", None),
    }


def _needs_input(
    reason: str, missing: list[str], illustrative: bool, profile=None
) -> OperationTimeEstimate:
    return OperationTimeEstimate(
        time_status=TimeStatus.NEEDS_USER_INPUT,
        estimated=False,
        reason=reason,
        missing=missing,
        is_illustrative=illustrative,
        **_provenance(profile),
    )


def _positive(dimensions: dict[str, float], key: str) -> float | None:
    value = dimensions.get(key)
    if value is None:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0 else None


def _drill_pass(diameter: float, travel: float, a: TimeAssumptions) -> tuple[float, float, float]:
    """One drill through the hole's depth: (minutes, rpm, feed rate in mm/min)."""
    rpm = _spindle_rpm(a.drilling_cutting_speed_m_per_min, diameter, a)
    feed_rate = a.drilling_feed_mm_per_rev * rpm
    return travel / feed_rate, rpm, feed_rate


def _drilling_geometry(
    dimensions: dict[str, float], subtype: str | None, a: TimeAssumptions
) -> tuple[float, float, bool, float] | OperationTimeEstimate:
    """(diameter, depth, through, travel), or a refusal naming what is missing."""
    diameter = _positive(dimensions, "diameter_mm")
    depth = _positive(dimensions, "depth_mm")
    missing = [name for name, value in [("diameter_mm", diameter), ("depth_mm", depth)] if value is None]
    if missing:
        return _needs_input(
            "Drilling time needs the hole's diameter and depth, and this feature does not "
            f"carry {' and '.join(missing)}. No time is assumed.",
            missing,
            a.is_illustrative,
        )
    # A through hole must clear the drill point on the far side; a blind hole
    # stops at depth. Anything whose ends were never classified is treated as
    # blind, which is the shorter of the two — stated in the assumptions rather
    # than silently rounded up. Every drill of a stepped hole travels the same
    # depth: each one opens up the whole hole.
    through = (subtype or "").startswith("through")
    breakthrough = a.drilling_breakthrough_mm if through else 0.0
    return diameter, depth, through, depth + a.drilling_approach_mm + breakthrough


def drilling_options(
    dimensions: dict[str, float], subtype: str | None, a: TimeAssumptions
) -> list[DrillingOption]:
    """Single drill, pilot + drill, and the rule's step sequence, each with its time.

    Empty when the hole's geometry is incomplete. The rule's sequence is the
    one marked `suggested`; the others are there so choosing one does not leave
    the engineer without an estimate.
    """
    geometry = _drilling_geometry(dimensions, subtype, a)
    if isinstance(geometry, OperationTimeEstimate):
        return []
    diameter, _, _, travel = geometry
    suggested = drilling_steps(diameter, a)
    candidates = [[round(diameter, 3)]]
    if a.drilling_pilot_diameter_mm < diameter:
        candidates.append([round(a.drilling_pilot_diameter_mm, 3), round(diameter, 3)])
    candidates.append(suggested)

    options: list[DrillingOption] = []
    for steps in candidates:
        if any(option.steps == steps for option in options):
            continue
        cycle = sum(_drill_pass(step, travel, a)[0] for step in steps)
        # An alternative whose time rounds to nothing is not offered: it would
        # carry 0.00 as "its own system-computed time". The suggested sequence
        # is kept — when it is the one that rounds to nothing the whole estimate
        # is refused, and that refusal offers no options.
        if steps != suggested and _rounds_to_nothing(cycle, "drilling"):
            continue
        options.append(
            DrillingOption(
                steps=steps,
                label=_steps_label(steps),
                cycle_time_minutes=_round(cycle),
                suggested=steps == suggested,
            )
        )
    return options


def _drilling(
    dimensions: dict[str, float],
    subtype: str | None,
    a: TimeAssumptions,
    steps: list[float] | None = None,
) -> tuple[float, str, list[str], list[str], dict[str, float]] | OperationTimeEstimate:
    geometry = _drilling_geometry(dimensions, subtype, a)
    if isinstance(geometry, OperationTimeEstimate):
        return geometry
    diameter, depth, through, travel = geometry
    breakthrough = a.drilling_breakthrough_mm if through else 0.0

    chosen = drilling_steps(diameter, a) if steps is None else [round(s, 3) for s in steps]
    problem = _valid_steps(chosen, diameter)
    if problem is not None:
        return _needs_input(
            f"This drilling sequence cannot be timed: {problem}. No time is assumed.",
            ["drilling_steps"],
            a.is_illustrative,
        )

    passes = [(step, *_drill_pass(step, travel, a)) for step in chosen]
    cycle = sum(minutes for _, minutes, _, _ in passes)
    _, _, rpm, feed_rate = passes[-1]

    evidence = [
        f"Ø{diameter:g} mm × {depth:g} mm deep"
        + (" through hole" if through else f" {subtype or 'hole'}"),
    ]
    if len(passes) > 1:
        evidence.append(
            f"drilled in {len(passes)} steps, smallest first: "
            + " → ".join(f"Ø{step:g}" for step, *_ in passes)
            + (
                " (the drilling rule's sequence)"
                if steps is None
                else " (the sequence the engineer chose)"
            )
        )
        evidence.extend(
            f"pass Ø{step:g}: {minutes:.2f} min at {pass_rpm:.0f} rpm, {pass_feed:.1f} mm/min"
            for step, minutes, pass_rpm, pass_feed in passes
        )
    else:
        evidence.extend(
            [
                f"spindle speed {rpm:.0f} rpm = 1000 × {a.drilling_cutting_speed_m_per_min:g} m/min "
                f"/ (π × {diameter:g} mm)",
                f"feed rate {feed_rate:.1f} mm/min = {a.drilling_feed_mm_per_rev:g} mm/rev × "
                f"{rpm:.0f} rpm",
            ]
        )
    evidence.append(
        f"drill travel {travel:g} mm = {depth:g} mm depth + {a.drilling_approach_mm:g} mm approach"
        + (f" + {a.drilling_breakthrough_mm:g} mm breakthrough" if through else "")
        + (" for each drill" if len(passes) > 1 else "")
    )
    assumptions = [
        f"cutting speed {a.drilling_cutting_speed_m_per_min:g} m/min",
        f"feed {a.drilling_feed_mm_per_rev:g} mm/rev",
        f"approach allowance {a.drilling_approach_mm:g} mm",
        f"breakthrough allowance {a.drilling_breakthrough_mm:g} mm (through holes only)",
        f"spindle limited to {a.min_spindle_rpm:g}–{a.max_spindle_rpm:g} rpm",
        f"holes above Ø{a.drilling_pilot_threshold_mm:g} mm are stepped from a "
        f"Ø{a.drilling_pilot_diameter_mm:g} mm pilot, each drill at most "
        f"{a.drilling_max_step_ratio:g}× the previous — an illustrative shop rule, not a standard",
    ]
    if len(passes) > 1:
        assumptions.append(
            "every drill travels the full depth at the same cutting speed and feed; drill changes "
            "are not timed"
        )
    if not through:
        assumptions.append(
            "this hole's ends were not classified as through, so no breakthrough travel was added"
        )
    parameters = {
        "drilling_cutting_speed_m_per_min": a.drilling_cutting_speed_m_per_min,
        "drilling_feed_mm_per_rev": a.drilling_feed_mm_per_rev,
        "drilling_approach_mm": a.drilling_approach_mm,
        "drilling_breakthrough_mm": breakthrough,
        "drilling_setup_minutes": a.drilling_setup_minutes,
        "drilling_pilot_threshold_mm": a.drilling_pilot_threshold_mm,
        "drilling_pilot_diameter_mm": a.drilling_pilot_diameter_mm,
        "drilling_max_step_ratio": a.drilling_max_step_ratio,
        "drilling_step_count": float(len(passes)),
        "min_spindle_rpm": a.min_spindle_rpm,
        "max_spindle_rpm": a.max_spindle_rpm,
        "resolved_spindle_rpm": round(rpm, 3),
        "resolved_feed_rate_mm_per_min": round(feed_rate, 3),
    }
    method = "drilling_time_baseline_v1" if len(passes) == 1 else "drilling_time_stepped_v1"
    return cycle, method, evidence, assumptions, parameters


def _milling_area(dimensions: dict[str, float]) -> tuple[float | None, str]:
    """The area a cutter has to sweep, and how it was determined."""
    for key, description in [
        ("floor_area_mm2", "floor area"),
        ("area_mm2", "face area"),
    ]:
        value = _positive(dimensions, key)
        if value is not None:
            return value, description
    length = _positive(dimensions, "length_mm")
    width = _positive(dimensions, "width_mm")
    if length is not None and width is not None:
        return length * width, f"{length:g} × {width:g} mm footprint"
    return None, ""


def _milling(
    dimensions: dict[str, float], feature_type: str | None, a: TimeAssumptions
) -> tuple[float, str, list[str], list[str], dict[str, float]] | OperationTimeEstimate:
    rpm = _spindle_rpm(a.milling_cutting_speed_m_per_min, a.milling_cutter_diameter_mm, a)
    feed_rate = a.milling_feed_per_tooth_mm * a.milling_teeth * rpm

    shared_parameters = {
        "milling_cutting_speed_m_per_min": a.milling_cutting_speed_m_per_min,
        "milling_feed_per_tooth_mm": a.milling_feed_per_tooth_mm,
        "milling_teeth": float(a.milling_teeth),
        "milling_cutter_diameter_mm": a.milling_cutter_diameter_mm,
        "milling_approach_mm": a.milling_approach_mm,
        "milling_setup_minutes": a.milling_setup_minutes,
        "min_spindle_rpm": a.min_spindle_rpm,
        "max_spindle_rpm": a.max_spindle_rpm,
        "resolved_spindle_rpm": round(rpm, 3),
        "resolved_feed_rate_mm_per_min": round(feed_rate, 3),
    }
    shared_assumptions = [
        f"cutting speed {a.milling_cutting_speed_m_per_min:g} m/min",
        f"feed {a.milling_feed_per_tooth_mm:g} mm/tooth × {a.milling_teeth} teeth",
        f"cutter diameter {a.milling_cutter_diameter_mm:g} mm",
        f"approach allowance {a.milling_approach_mm:g} mm",
        f"spindle limited to {a.min_spindle_rpm:g}–{a.max_spindle_rpm:g} rpm",
    ]

    # A blend is finished by following it, not by sweeping an area, so its
    # length is the path rather than one side of a rectangle.
    if feature_type in {"fillet", "chamfer"}:
        length = _positive(dimensions, "length_mm")
        if length is None:
            return _needs_input(
                f"Finishing a {feature_type} needs its length, which this feature does not "
                "carry. No time is assumed.",
                ["length_mm"],
                a.is_illustrative,
            )
        path = length + a.milling_approach_mm
        cycle = path / feed_rate
        evidence = [
            f"{feature_type} {length:g} mm long, finished in one pass along its length",
            f"spindle speed {rpm:.0f} rpm from a {a.milling_cutter_diameter_mm:g} mm cutter",
            f"feed rate {feed_rate:.1f} mm/min",
            f"tool path {path:g} mm = {length:g} mm + {a.milling_approach_mm:g} mm approach",
        ]
        return (
            cycle,
            "milling_blend_finishing_time_baseline_v1",
            evidence,
            [*shared_assumptions, "one finishing pass along the blend, no radial stepover"],
            {**shared_parameters, "passes": 1},
        )

    area, how = _milling_area(dimensions)
    if area is None:
        return _needs_input(
            "Milling time needs an area to sweep — a face area, a floor area, or a length and "
            "width — and this feature carries none. No time is assumed.",
            ["area_mm2"],
            a.is_illustrative,
        )

    stepover = a.milling_cutter_diameter_mm * a.milling_stepover_ratio

    # A pocket or slot is cut to depth in axial passes; a face is one pass.
    depth = _positive(dimensions, "depth_mm")
    if feature_type in {"pocket", "slot"}:
        if depth is None:
            return _needs_input(
                f"Milling a {feature_type} needs its depth to work out how many passes it takes, "
                "and this feature does not carry one. No time is assumed.",
                ["depth_mm"],
                a.is_illustrative,
            )
        passes = math.ceil(depth / a.milling_axial_depth_of_cut_mm)
        method = "milling_pocket_time_baseline_v1"
        depth_evidence = [
            f"{passes} axial pass(es) = ceil({depth:g} mm deep / "
            f"{a.milling_axial_depth_of_cut_mm:g} mm per pass)"
        ]
        depth_assumptions = [f"axial depth of cut {a.milling_axial_depth_of_cut_mm:g} mm"]
    else:
        passes = 1
        method = "milling_facing_time_baseline_v1"
        depth_evidence = ["a single facing pass; no depth of cut is implied by a planar face"]
        depth_assumptions = [
            "one pass — geometry does not say how much stock stands above this face"
        ]

    path = (area / stepover) * passes
    cycle = (path + a.milling_approach_mm * passes) / feed_rate

    evidence = [
        f"{how} {area:g} mm²",
        f"spindle speed {rpm:.0f} rpm from a {a.milling_cutter_diameter_mm:g} mm cutter",
        f"feed rate {feed_rate:.1f} mm/min = {a.milling_feed_per_tooth_mm:g} mm/tooth × "
        f"{a.milling_teeth} teeth × {rpm:.0f} rpm",
        f"stepover {stepover:g} mm = {a.milling_cutter_diameter_mm:g} mm × "
        f"{a.milling_stepover_ratio:g}",
        *depth_evidence,
        f"tool path {path:.0f} mm = ({area:g} mm² / {stepover:g} mm) × {passes} pass(es)",
    ]
    return (
        cycle,
        method,
        evidence,
        [*shared_assumptions, f"stepover {a.milling_stepover_ratio:g} × cutter diameter",
         *depth_assumptions],
        {
            **shared_parameters,
            "milling_stepover_ratio": a.milling_stepover_ratio,
            "resolved_stepover_mm": round(stepover, 3),
            "milling_axial_depth_of_cut_mm": a.milling_axial_depth_of_cut_mm,
            "passes": float(passes),
        },
    )


def _boss_milling(
    dimensions: dict[str, float], a: TimeAssumptions
) -> tuple[float, str, list[str], list[str], dict[str, float]] | OperationTimeEstimate:
    """Profiling an external cylinder with the side of the milling cutter.

    The cutter's centre travels a circle of diameter D + cutter diameter around
    the boss, once per axial pass, at the same feed every other milling formula
    here uses. Nothing new is assumed: the cutter, its feed and its axial depth
    per pass are the milling parameters a pocket is already timed with, which
    is why a boss is timed under any profile that times a pocket.

    What it leaves out is stated on every estimate, because it is most of what
    a real boss costs: the stock around the boss is not roughed away (the CAD
    does not say what stock was there), and there is no approach, retract or
    tool change.
    """
    diameter = _positive(dimensions, "diameter_mm")
    length = _positive(dimensions, "length_mm")
    missing = [
        name for name, value in [("diameter_mm", diameter), ("length_mm", length)] if value is None
    ]
    if missing:
        return _needs_input(
            "Milling a boss needs the cylinder's diameter and length, and this feature does not "
            f"carry {' and '.join(missing)}. No time is assumed.",
            missing,
            a.is_illustrative,
        )

    cutter = a.milling_cutter_diameter_mm
    rpm = _spindle_rpm(a.milling_cutting_speed_m_per_min, cutter, a)
    feed_rate = a.milling_feed_per_tooth_mm * a.milling_teeth * rpm
    passes = math.ceil(length / a.milling_axial_depth_of_cut_mm)
    path_per_pass = math.pi * (diameter + cutter)
    path = path_per_pass * passes
    cycle = path / feed_rate

    evidence = [
        f"Ø{diameter:g} mm × {length:g} mm long external cylinder, milled as a boss",
        f"spindle speed {rpm:.0f} rpm from a {cutter:g} mm cutter",
        f"feed rate {feed_rate:.1f} mm/min = {a.milling_feed_per_tooth_mm:g} mm/tooth × "
        f"{a.milling_teeth} teeth × {rpm:.0f} rpm",
        f"path per pass {path_per_pass:.1f} mm = π × ({diameter:g} mm + {cutter:g} mm cutter) — "
        "the circle the cutter's centre travels around the boss",
        f"{passes} axial pass(es) = ceil({length:g} mm long / "
        f"{a.milling_axial_depth_of_cut_mm:g} mm per pass)",
        f"tool path {path:.0f} mm = {path_per_pass:.1f} mm × {passes} pass(es)",
    ]
    assumptions = [
        f"cutting speed {a.milling_cutting_speed_m_per_min:g} m/min",
        f"feed {a.milling_feed_per_tooth_mm:g} mm/tooth × {a.milling_teeth} teeth",
        f"cutter diameter {a.milling_cutter_diameter_mm:g} mm",
        f"axial depth of cut {a.milling_axial_depth_of_cut_mm:g} mm — the same depth per pass a "
        "pocket is timed with",
        f"spindle limited to {a.min_spindle_rpm:g}–{a.max_spindle_rpm:g} rpm",
        "one radial pass around the boss at full finishing engagement at each depth",
        "no roughing of the surrounding stock — the CAD does not say what stock stood around "
        "this boss, so clearing it is not in this time and the real operation is longer",
        "no approach or retract move and no tool change is included",
    ]
    parameters = {
        "milling_cutting_speed_m_per_min": a.milling_cutting_speed_m_per_min,
        "milling_feed_per_tooth_mm": a.milling_feed_per_tooth_mm,
        "milling_teeth": float(a.milling_teeth),
        "milling_cutter_diameter_mm": a.milling_cutter_diameter_mm,
        "milling_axial_depth_of_cut_mm": a.milling_axial_depth_of_cut_mm,
        "milling_setup_minutes": a.milling_setup_minutes,
        "min_spindle_rpm": a.min_spindle_rpm,
        "max_spindle_rpm": a.max_spindle_rpm,
        "resolved_spindle_rpm": round(rpm, 3),
        "resolved_feed_rate_mm_per_min": round(feed_rate, 3),
        "resolved_path_per_pass_mm": round(path_per_pass, 3),
        "passes": float(passes),
    }
    return cycle, "boss_milling_time_v1", evidence, assumptions, parameters


def _facing(
    dimensions: dict[str, float], a: TimeAssumptions
) -> tuple[float, str, list[str], list[str], dict[str, float]] | OperationTimeEstimate:
    """Facing an end face or shoulder on the lathe: the tool crosses the radius."""
    # A circular planar face's in-plane extent is its diameter.
    diameter = _positive(dimensions, "length_mm") or _positive(dimensions, "width_mm")
    if diameter is None:
        return _needs_input(
            "Facing time needs the face's diameter, and this face carries no in-plane size. "
            "No time is assumed.",
            ["length_mm"],
            a.is_illustrative,
        )
    rpm = _spindle_rpm(a.turning_cutting_speed_m_per_min, diameter, a)
    feed_rate = a.turning_feed_mm_per_rev * rpm
    passes = max(1, math.ceil(a.turning_facing_allowance_mm / a.turning_depth_of_cut_mm))
    travel = diameter / 2.0 + a.turning_approach_mm
    cycle = passes * travel / feed_rate

    evidence = [
        f"Ø{diameter:g} mm face, square to the turning axis",
        f"spindle speed {rpm:.0f} rpm at the outer diameter (the slowest point of the cut)",
        f"feed rate {feed_rate:.1f} mm/min = {a.turning_feed_mm_per_rev:g} mm/rev × {rpm:.0f} rpm",
        f"{passes} pass(es) = ceil({a.turning_facing_allowance_mm:g} mm facing allowance / "
        f"{a.turning_depth_of_cut_mm:g} mm depth of cut)",
        f"travel per pass {travel:g} mm = {diameter / 2:g} mm radius + "
        f"{a.turning_approach_mm:g} mm approach",
    ]
    assumptions = [
        f"cutting speed {a.turning_cutting_speed_m_per_min:g} m/min, held at the outer diameter's "
        "spindle speed across the face — no constant-surface-speed, so this errs long",
        f"feed {a.turning_feed_mm_per_rev:g} mm/rev",
        f"facing allowance {a.turning_facing_allowance_mm:g} mm",
        "the tool crosses the full radius; a face with a bore through it is timed as if solid",
        f"spindle limited to {a.min_spindle_rpm:g}–{a.max_spindle_rpm:g} rpm",
    ]
    parameters = {
        "turning_cutting_speed_m_per_min": a.turning_cutting_speed_m_per_min,
        "turning_feed_mm_per_rev": a.turning_feed_mm_per_rev,
        "turning_depth_of_cut_mm": a.turning_depth_of_cut_mm,
        "turning_facing_allowance_mm": a.turning_facing_allowance_mm,
        "turning_approach_mm": a.turning_approach_mm,
        "turning_setup_minutes": a.turning_setup_minutes,
        "min_spindle_rpm": a.min_spindle_rpm,
        "max_spindle_rpm": a.max_spindle_rpm,
        "resolved_spindle_rpm": round(rpm, 3),
        "resolved_feed_rate_mm_per_min": round(feed_rate, 3),
        "passes": float(passes),
    }
    return cycle, "facing_time_baseline_v1", evidence, assumptions, parameters


def _turning(
    dimensions: dict[str, float], a: TimeAssumptions, stock_diameter_mm: float | None = None
) -> tuple[float, str, list[str], list[str], dict[str, float]] | OperationTimeEstimate:
    diameter = _positive(dimensions, "diameter_mm")
    length = _positive(dimensions, "length_mm")
    missing = [
        name for name, value in [("diameter_mm", diameter), ("length_mm", length)] if value is None
    ]
    if missing:
        return _needs_input(
            "Turning time needs the cylinder's diameter and length, and this feature does not "
            f"carry {' and '.join(missing)}. No time is assumed.",
            missing,
            a.is_illustrative,
        )
    if stock_diameter_mm is not None and stock_diameter_mm < diameter:
        return _needs_input(
            f"The bar (Ø{stock_diameter_mm:g} mm) is smaller than this Ø{diameter:g} mm diameter, "
            "so it cannot be turned from it. Check the bar size. No time is assumed.",
            ["stock_diameter_mm"],
            a.is_illustrative,
        )

    rpm = _spindle_rpm(a.turning_cutting_speed_m_per_min, diameter, a)
    feed_rate = a.turning_feed_mm_per_rev * rpm
    # From a known bar, the radial stock is what lies between the bar and this
    # diameter — a Ø20 step on a Ø45 bar has 12.5 mm to come off, not a fixed
    # allowance. Without a bar the old fixed allowance stands, stated as such.
    radial = (
        (stock_diameter_mm - diameter) / 2.0
        if stock_diameter_mm is not None
        else a.turning_stock_allowance_mm
    )
    passes = max(1, math.ceil(radial / a.turning_depth_of_cut_mm))
    travel = length + a.turning_approach_mm
    cycle = passes * travel / feed_rate

    evidence = [
        f"Ø{diameter:g} mm × {length:g} mm long external cylinder",
        f"spindle speed {rpm:.0f} rpm = 1000 × {a.turning_cutting_speed_m_per_min:g} m/min "
        f"/ (π × {diameter:g} mm)",
        f"feed rate {feed_rate:.1f} mm/min = {a.turning_feed_mm_per_rev:g} mm/rev × {rpm:.0f} rpm",
        (
            f"{passes} pass(es) = ceil({radial:g} mm radial stock (Ø{stock_diameter_mm:g} bar to "
            f"Ø{diameter:g}) / {a.turning_depth_of_cut_mm:g} mm depth of cut)"
            if stock_diameter_mm is not None
            else f"{passes} pass(es) = ceil({a.turning_stock_allowance_mm:g} mm radial stock / "
            f"{a.turning_depth_of_cut_mm:g} mm depth of cut)"
        ),
        f"travel per pass {travel:g} mm = {length:g} mm + {a.turning_approach_mm:g} mm approach",
    ]
    assumptions = [
        f"cutting speed {a.turning_cutting_speed_m_per_min:g} m/min",
        f"feed {a.turning_feed_mm_per_rev:g} mm/rev",
        f"depth of cut {a.turning_depth_of_cut_mm:g} mm",
        (
            f"turned from a Ø{stock_diameter_mm:g} mm bar — the proposed bar stock, which the "
            "engineer can change"
            if stock_diameter_mm is not None
            else f"radial stock allowance {a.turning_stock_allowance_mm:g} mm — the CAD says "
            "nothing about the bar this is turned from and no bar size was given, so the number "
            "of passes rests on this figure"
        ),
        f"approach allowance {a.turning_approach_mm:g} mm",
        f"spindle limited to {a.min_spindle_rpm:g}–{a.max_spindle_rpm:g} rpm",
    ]
    parameters = {
        "turning_cutting_speed_m_per_min": a.turning_cutting_speed_m_per_min,
        "turning_feed_mm_per_rev": a.turning_feed_mm_per_rev,
        "turning_depth_of_cut_mm": a.turning_depth_of_cut_mm,
        "turning_stock_allowance_mm": a.turning_stock_allowance_mm,
        "turning_approach_mm": a.turning_approach_mm,
        "turning_setup_minutes": a.turning_setup_minutes,
        "min_spindle_rpm": a.min_spindle_rpm,
        "max_spindle_rpm": a.max_spindle_rpm,
        "resolved_spindle_rpm": round(rpm, 3),
        "resolved_feed_rate_mm_per_min": round(feed_rate, 3),
        "passes": float(passes),
    }
    if stock_diameter_mm is not None:
        parameters["turning_stock_diameter_mm"] = stock_diameter_mm
        return cycle, "turning_time_from_bar_v1", evidence, assumptions, parameters
    return cycle, "turning_time_baseline_v1", evidence, assumptions, parameters


INTERNAL_GROOVE_METHOD = "internal_groove_turning_v1"


def _internal_groove(
    dimensions: dict[str, float], a: TimeAssumptions
) -> tuple[float, str, list[str], list[str], dict[str, float]] | OperationTimeEstimate:
    """A groove inside a bore, cut by a bar through the bore: the turning model, inside out.

    The radial stock is exact — the groove's diameter less the bore's it is cut
    from — so no allowance is assumed. Passes traverse the groove's width at the
    turning parameters, the way an external groove is timed. Reached only for
    turning on a hole whose subtype is `internal_groove`, by the feature.
    """
    diameter = _positive(dimensions, "diameter_mm")
    width = _positive(dimensions, "depth_mm")
    bore = _positive(dimensions, "bore_diameter_mm")
    missing = [
        name
        for name, value in (("diameter_mm", diameter), ("depth_mm", width), ("bore_diameter_mm", bore))
        if value is None
    ]
    if missing:
        return _needs_input(
            "An internal groove's time needs its diameter, its width and the diameter of the "
            f"bore it is cut from, and this feature does not carry {' and '.join(missing)}. No "
            "time is assumed.",
            missing,
            a.is_illustrative,
        )
    radial = (diameter - bore) / 2.0
    if radial <= 0:
        return _needs_input(
            f"The groove (Ø{diameter:g} mm) is not wider than the bore it is cut from "
            f"(Ø{bore:g} mm), so there is no stock to time. No time is assumed.",
            ["bore_diameter_mm"],
            a.is_illustrative,
        )

    rpm = _spindle_rpm(a.turning_cutting_speed_m_per_min, diameter, a)
    feed_rate = a.turning_feed_mm_per_rev * rpm
    passes = max(1, math.ceil(radial / a.turning_depth_of_cut_mm))
    travel = width + a.turning_approach_mm
    cycle = passes * travel / feed_rate

    evidence = [
        f"Ø{diameter:g} mm internal groove, {width:g} mm wide, cut from a Ø{bore:g} mm bore",
        f"spindle speed {rpm:.0f} rpm = 1000 × {a.turning_cutting_speed_m_per_min:g} m/min "
        f"/ (π × {diameter:g} mm)",
        f"feed rate {feed_rate:.1f} mm/min = {a.turning_feed_mm_per_rev:g} mm/rev × {rpm:.0f} rpm",
        f"{passes} pass(es) = ceil({radial:g} mm radial stock (Ø{bore:g} bore to Ø{diameter:g}) / "
        f"{a.turning_depth_of_cut_mm:g} mm depth of cut)",
        f"travel per pass {travel:g} mm = {width:g} mm + {a.turning_approach_mm:g} mm approach",
    ]
    assumptions = [
        f"cutting speed {a.turning_cutting_speed_m_per_min:g} m/min, feed "
        f"{a.turning_feed_mm_per_rev:g} mm/rev, depth of cut {a.turning_depth_of_cut_mm:g} mm — "
        "the turning parameters; a bar reaching through a bore is usually cut lighter than an "
        "external tool, so this can only under-state",
        "timed as passes traversing the groove's width, as an external groove is; a groove no "
        "wider than the grooving insert is plunged in one pass, and the insert's width is not "
        "known, so the two are not told apart",
        "passing the bar into the bore and out again is the approach allowance only",
        f"approach allowance {a.turning_approach_mm:g} mm",
        f"spindle limited to {a.min_spindle_rpm:g}–{a.max_spindle_rpm:g} rpm",
    ]
    parameters = {
        "turning_cutting_speed_m_per_min": a.turning_cutting_speed_m_per_min,
        "turning_feed_mm_per_rev": a.turning_feed_mm_per_rev,
        "turning_depth_of_cut_mm": a.turning_depth_of_cut_mm,
        "turning_approach_mm": a.turning_approach_mm,
        "turning_setup_minutes": a.turning_setup_minutes,
        "min_spindle_rpm": a.min_spindle_rpm,
        "max_spindle_rpm": a.max_spindle_rpm,
        "resolved_spindle_rpm": round(rpm, 3),
        "resolved_feed_rate_mm_per_min": round(feed_rate, 3),
        "passes": float(passes),
    }
    return cycle, INTERNAL_GROOVE_METHOD, evidence, assumptions, parameters


_WELDING_PARAMETERS = (
    "welding_mm_per_pass",
    "welding_arc_on_factor",
    "welding_setup_minutes",
)

# Added to a weld's cycle time when the profile supplies them, and not required
# for a weld to be timed: (field, what the explanation calls it, what it says
# about the route). Tacking is the work a route's fit-up stage prices, so the
# costing charges it in the weld only when fit-up is priced by weld time;
# repositioning is no stage's work and is never guarded.
_WELDING_HANDLING = (
    (
        "welding_reposition_minutes_per_weld",
        "repositioning",
        "; not fit-up work — no route stage prices it, so it stays in the weld's time",
    ),
    (
        "welding_tack_minutes_per_weld",
        "clamping and tacking",
        "; the work a route's fit-up stage prices, so it is charged here only when fit-up is "
        "priced by weld time",
    ),
)


INDEX_METHOD = "rotary_index_time_v1"


def estimate_index_time(
    index_moves: int,
    *,
    assumptions: TimeAssumptions | None = None,
    profile=None,
    suggestion_confidence: Confidence | None = None,
) -> OperationTimeEstimate:
    """The time a 4-axis indexer spends turning between positions, per part.

    cycle = index_moves x `rotary_index_minutes_per_position`. The moves are the
    ones between the positions a setup proposal found; a return to the loading
    position is not counted, and every estimate says so. No setup of its own:
    the indexed setup's fixturing is already its setup. A profile that states no
    index time gives `needs_user_input`, never a default.
    """
    if assumptions is not None:
        profile = None
    a = assumptions if assumptions is not None else _assumptions_of(profile)
    if index_moves < 1:
        return _needs_input(
            "There is no index move to time: the setup is cut at one position.",
            ["index_moves"],
            a.is_illustrative,
            profile,
        )
    per_move = a.rotary_index_minutes_per_position
    if per_move is None:
        return _needs_input(
            f"The time profile states no index time, so the {index_moves} index move(s) per part "
            "are not timed. Enter a cycle time for this line, or use a time profile that states "
            "rotary_index_minutes_per_position. No index time is assumed.",
            ["rotary_index_minutes_per_position"],
            a.is_illustrative,
            profile,
        )
    cycle = index_moves * per_move
    parameters = {"index_moves": float(index_moves), "rotary_index_minutes_per_position": per_move}
    evidence = [f"{index_moves} index move(s) per part, between the positions the setup proposal found"]
    formula = [
        f"cycle = {index_moves} move(s) x {per_move:g} min per move (unclamp, turn, clamp) = "
        f"{cycle:.6f} min per part",
        "a return to the loading position after the last cut is not counted",
        "no setup of its own: the indexed setup's fixturing is its setup",
    ]
    if _rounds_to_nothing(cycle, "milling"):
        return OperationTimeEstimate(
            time_status=TimeStatus.NEEDS_USER_INPUT,
            estimated=False,
            method=INDEX_METHOD,
            reason=(
                f"The index time comes to {cycle:.6f} min per part, which rounds to 0 at the "
                f"{time_resolution_minutes('milling'):g} min an estimate is reported to. Enter a "
                "cycle time for this line. No minimum time is assumed."
            ),
            evidence=evidence,
            assumptions=formula,
            missing=["cycle_time_minutes"],
            is_illustrative=a.is_illustrative,
            parameters={**parameters, "unrounded_cycle_time_minutes": round(cycle, 9)},
            **_provenance(profile),
        )
    confidence = (
        METHOD_CONFIDENCE_CEILING
        if suggestion_confidence is None
        else _weakest(suggestion_confidence, METHOD_CONFIDENCE_CEILING)
    )
    cycle = _round(cycle)
    return OperationTimeEstimate(
        time_status=TimeStatus.ESTIMATED,
        estimated=True,
        setup_time_minutes=0.0,
        cycle_time_minutes=cycle,
        total_time_minutes=cycle,
        confidence=confidence,
        method=INDEX_METHOD,
        reason=(
            f"{index_moves} index move(s) per part at {per_move:g} min each, charged per part "
            "like any cycle time."
        ),
        evidence=evidence,
        assumptions=formula,
        is_illustrative=a.is_illustrative,
        parameters=parameters,
        **_provenance(profile),
    )


def _welding(weld: WeldSpec | None, a: TimeAssumptions):
    """One described weld's time — arc time, plus any per-weld handling the
    profile states — or the reason none can be given."""
    speed_field = f"welding_{weld.process if weld else 'mig'}_travel_speed_mm_per_min"
    absent = [name for name in (speed_field, *_WELDING_PARAMETERS) if getattr(a, name) is None]
    if absent:
        return _needs_input(
            "This time profile has no welding parameters ("
            + ", ".join(absent)
            + "), so no weld time is estimated. Select a profile that publishes them, or enter "
            "the time.",
            absent,
            a.is_illustrative,
        )
    missing = []
    if weld is None or weld.length_mm is None:
        missing.append("weld_length_mm")
    if weld is None or weld.size_mm is None:
        missing.append("weld_size_mm")
    if missing:
        return _needs_input(
            "A weld's time needs its length and size, and neither can be read from the CAD "
            "model. Enter them on the weld.",
            missing,
            a.is_illustrative,
        )

    speed = getattr(a, speed_field)
    passes = max(1, math.ceil(round(weld.size_mm / a.welding_mm_per_pass, 9)))
    arc = weld.length_mm * passes / speed
    cycle = arc / a.welding_arc_on_factor
    size_name = "leg" if weld.weld_type == "fillet" else "plate thickness"
    evidence = [
        f"{weld.weld_type} weld, {weld.process.upper()}, {weld.length_mm:g} mm long, "
        f"{size_name} {weld.size_mm:g} mm — entered by the engineer, not read from the CAD",
    ]
    assumptions = [
        f"{passes} pass(es) = ceil({weld.size_mm:g} mm / {a.welding_mm_per_pass:g} mm per pass)",
        f"travel speed {speed:g} mm/min ({weld.process.upper()})",
        f"arc time {arc:.2f} min = {weld.length_mm:g} × {passes} / {speed:g}",
        f"arc-on factor {a.welding_arc_on_factor:g}: cycle = arc time / factor",
    ]
    parameters = {
        speed_field: speed,
        "welding_mm_per_pass": a.welding_mm_per_pass,
        "welding_arc_on_factor": a.welding_arc_on_factor,
        "welding_setup_minutes": a.welding_setup_minutes,
        "weld_length_mm": weld.length_mm,
        "weld_size_mm": weld.size_mm,
        "weld_passes": float(passes),
    }
    # Per-weld handling, only where the profile states it. A profile without
    # either leaves the cycle, the explanation and the recorded parameters
    # exactly as they were.
    handling = [
        (field, label, note, getattr(a, field))
        for field, label, note in _WELDING_HANDLING
        if getattr(a, field) is not None
    ]
    # Each addition is (minutes, how the cycle line writes it).
    added: list[tuple[float, str]] = []
    for field, label, note, minutes in handling:
        added.append((minutes, f"{minutes:g}"))
        parameters[field] = minutes
        assumptions.append(
            f"{label} {minutes:g} min per weld, added to the cycle time (per part, not setup)"
            + note
        )
    # Edge preparation: a butt joint is bevelled before it is welded; a fillet
    # is welded on square edges, so it is never charged preparation.
    prep_rate = a.welding_butt_prep_mm_per_min
    if prep_rate is not None:
        if weld.weld_type == "butt":
            prep = weld.length_mm / prep_rate
            added.append((prep, f"{prep:.2f}"))
            parameters["welding_butt_prep_mm_per_min"] = prep_rate
            parameters["weld_prep_minutes"] = round(prep, 6)
            assumptions.append(
                f"edge preparation {prep:.2f} min = {weld.length_mm:g} mm / {prep_rate:g} mm/min "
                "(butt joint bevelled before welding), added to the cycle time. No route stage "
                "prices bevelling — 'Cutting stock to size' cuts to size — so if a shop's cutting "
                "rate already includes it, leave this parameter out of the profile"
            )
        else:
            assumptions.append(
                "no edge preparation: the profile's preparation rate applies to butt welds only, "
                "and a fillet weld is welded on square edges"
            )
    # Finishing: grinding and cleaning the finished weld, once along its length.
    finish_rate = a.welding_finishing_mm_per_min
    if finish_rate is not None:
        finishing = weld.length_mm / finish_rate
        added.append((finishing, f"{finishing:.2f}"))
        parameters["welding_finishing_mm_per_min"] = finish_rate
        parameters["weld_finishing_minutes"] = round(finishing, 6)
        assumptions.append(
            f"finishing {finishing:.2f} min = {weld.length_mm:g} mm / {finish_rate:g} mm/min "
            "(grinding and cleaning the finished weld), added to the cycle time. This is the "
            "work a route's weld-finishing stage prices, so it is charged here only when that "
            "stage is priced by weld time"
        )
    if added:
        for minutes, _ in added:
            cycle += minutes
        assumptions.append(
            f"cycle {cycle:.2f} min = {arc:.2f} / {a.welding_arc_on_factor:g}"
            + "".join(f" + {text}" for _, text in added)
        )
        parameters["weld_arc_cycle_minutes"] = round(arc / a.welding_arc_on_factor, 6)
    return cycle, "welding_time_baseline_v1", evidence, assumptions, parameters


def _count(dimensions: dict[str, float], key: str) -> int | None:
    """A whole, positive count from the dimensions, or None."""
    value = _positive(dimensions, key)
    if value is None or value != int(value):
        return None
    return int(value)


def _cutting_point(a: TimeAssumptions, thickness: float):
    """(cut speed, pierce seconds, how they were read) at this thickness, or None outside the table.

    Exactly on a row, that row. Between two rows, each figure is interpolated
    linearly between them, and both rows are named. Outside the table there is
    no answer: past the thickest row the machine may not cut at all, and below
    the thinnest a speed is not a straight-line guess either.
    """
    rows = a.sheet_cutting_table
    for row in rows:
        if abs(row.thickness_mm - thickness) <= 1e-9:
            return row.cut_speed_mm_per_min, row.pierce_seconds, f"the {row.thickness_mm:g} mm row", (row, row)
    for low, high in zip(rows, rows[1:]):
        if low.thickness_mm < thickness < high.thickness_mm:
            share = (thickness - low.thickness_mm) / (high.thickness_mm - low.thickness_mm)
            speed = low.cut_speed_mm_per_min + share * (high.cut_speed_mm_per_min - low.cut_speed_mm_per_min)
            pierce = low.pierce_seconds + share * (high.pierce_seconds - low.pierce_seconds)
            how = (
                f"interpolated linearly between the {low.thickness_mm:g} mm row "
                f"({low.cut_speed_mm_per_min:g} mm/min, {low.pierce_seconds:g} s) and the "
                f"{high.thickness_mm:g} mm row ({high.cut_speed_mm_per_min:g} mm/min, "
                f"{high.pierce_seconds:g} s)"
            )
            return speed, pierce, how, (low, high)
    return None


def _sheet_cutting(dimensions: dict[str, float], a: TimeAssumptions):
    """Cutting one flat blank: its whole cut perimeter, plus a pierce per contour."""
    absent = [
        name
        for name in ("sheet_cutting_table", "sheet_cutting_setup_minutes")
        if getattr(a, name) is None
    ]
    if absent:
        return _needs_input(
            "This time profile has no sheet-cutting parameters (" + ", ".join(absent) + "), so no "
            "cutting time is estimated. Select a profile that publishes them, or enter the time.",
            absent,
            a.is_illustrative,
        )
    perimeter = _positive(dimensions, "cut_perimeter_mm")
    pierces = _count(dimensions, "pierce_count")
    thickness = _positive(dimensions, "thickness_mm")
    missing = [
        name
        for name, value in (
            ("cut_perimeter_mm", perimeter),
            ("pierce_count", pierces),
            ("thickness_mm", thickness),
        )
        if value is None
    ]
    if missing:
        return _needs_input(
            "A cutting time needs the flat pattern's cut perimeter, its pierce count and the sheet "
            "thickness. Measure the part as sheet metal with a K-factor to get them.",
            missing,
            a.is_illustrative,
        )
    point = _cutting_point(a, thickness)
    if point is None:
        table = a.sheet_cutting_table
        return _needs_input(
            f"The sheet is {thickness:g} mm thick, outside this profile's cutting table "
            f"({table[0].thickness_mm:g}–{table[-1].thickness_mm:g} mm). A cut speed is not "
            "extrapolated: enter the time, or publish a table that covers this thickness.",
            ["sheet_cutting_table"],
            a.is_illustrative,
        )
    speed, pierce_seconds, how, (low, high) = point
    cut = perimeter / speed
    pierce = pierces * pierce_seconds / 60.0
    cycle = cut + pierce
    evidence = [
        f"flat pattern: cut perimeter {perimeter:g} mm, {pierces} pierce(s), sheet {thickness:g} mm "
        "— measured from the unfolded CAD model",
    ]
    assumptions = [
        f"cut speed {speed:g} mm/min and pierce {pierce_seconds:g} s at {thickness:g} mm: {how}",
        f"cut {cut:.2f} min = {perimeter:g} mm / {speed:g} mm/min",
        f"pierces {pierce:.2f} min = {pierces} × {pierce_seconds:g} s / 60",
    ]
    parameters = {
        "sheet_cutting_setup_minutes": a.sheet_cutting_setup_minutes,
        "sheet_cut_speed_mm_per_min": round(speed, 6),
        "sheet_pierce_seconds": round(pierce_seconds, 6),
        "sheet_cut_table_lower_thickness_mm": low.thickness_mm,
        "sheet_cut_table_upper_thickness_mm": high.thickness_mm,
        "thickness_mm": thickness,
        "cut_perimeter_mm": perimeter,
        "pierce_count": float(pierces),
        "sheet_cut_minutes": round(cut, 6),
        "sheet_pierce_minutes": round(pierce, 6),
    }
    cycle_line = f"cycle {{cycle:.2f}} min = {cut:.2f} + {pierce:.2f}"
    handling = a.sheet_cutting_handling_minutes_per_part
    if handling is not None:
        cycle += handling
        cycle_line += f" + {handling:g}"
        parameters["sheet_cutting_handling_minutes_per_part"] = handling
        assumptions.append(f"unloading and sorting {handling:g} min per part, added to the cycle time")
    assumptions.append(cycle_line.format(cycle=cycle))
    return cycle, "sheet_cutting_time_v1", evidence, assumptions, parameters


def _bending(dimensions: dict[str, float], a: TimeAssumptions):
    """Bending one part on a press brake: a stroke per measured bend."""
    absent = [
        name for name in ("bending_minutes_per_bend", "bending_setup_minutes") if getattr(a, name) is None
    ]
    if absent:
        return _needs_input(
            "This time profile has no bending parameters (" + ", ".join(absent) + "), so no "
            "bending time is estimated. Select a profile that publishes them, or enter the time.",
            absent,
            a.is_illustrative,
        )
    bends = _count(dimensions, "bend_count")
    if bends is None:
        return _needs_input(
            "A bending time needs the part's bend count. Measure the part as sheet metal to get it.",
            ["bend_count"],
            a.is_illustrative,
        )
    per_bend = a.bending_minutes_per_bend
    strokes = bends * per_bend
    cycle = strokes
    evidence = [f"{bends} bend(s) — measured from the CAD model's bend faces"]
    assumptions = [f"strokes {strokes:.2f} min = {bends} × {per_bend:g} min per bend"]
    parameters = {
        "bending_minutes_per_bend": per_bend,
        "bending_setup_minutes": a.bending_setup_minutes,
        "bend_count": float(bends),
    }
    added = []
    reposition = a.bending_reposition_minutes_per_bend
    if reposition is not None:
        turns = (bends - 1) * reposition
        cycle += turns
        added.append(f"{turns:.2f}")
        parameters["bending_reposition_minutes_per_bend"] = reposition
        assumptions.append(
            f"repositioning {turns:.2f} min = {bends - 1} × {reposition:g} min, between bends "
            "(none before the first)"
        )
    handling = a.bending_handling_minutes_per_part
    if handling is not None:
        cycle += handling
        added.append(f"{handling:g}")
        parameters["bending_handling_minutes_per_part"] = handling
        assumptions.append(f"loading and unloading {handling:g} min per part, added to the cycle time")
    if added:
        assumptions.append(f"cycle {cycle:.2f} min = {strokes:.2f} + " + " + ".join(added))
    return cycle, "bending_time_v1", evidence, assumptions, parameters


_MOULDING_PARAMETERS = (
    "moulding_materials",
    "moulding_fill_seconds",
    "moulding_pack_seconds",
    "moulding_open_eject_seconds",
    "moulding_setup_minutes",
)

# A moulding cycle is seconds per part; 0.01 min (0.6 s) would be more than 10%
# of a multi-cavity part's share of a shot. Reported to 0.0001 min (0.006 s).
MOULDING_TIME_DECIMALS = 4


def moulding_cooling_seconds(
    wall_mm: float,
    diffusivity_mm2_per_s: float,
    melt_c: float,
    mould_c: float,
    eject_c: float,
) -> float:
    """t = s² / (π²·α) · ln((4/π)·(T_melt − T_mould)/(T_eject − T_mould)), in seconds."""
    return (wall_mm**2) / (math.pi**2 * diffusivity_mm2_per_s) * math.log(
        (4.0 / math.pi) * (melt_c - mould_c) / (eject_c - mould_c)
    )


def moulding_material_row(a: TimeAssumptions, material: str | None) -> MouldingMaterial | None:
    """The profile's thermal row for this material name, or None."""
    key = (material or "").strip().lower()
    return next(
        (row for row in (a.moulding_materials or ()) if row.material.strip().lower() == key), None
    )


def _moulding(dimensions: dict[str, float], material: str | None, a: TimeAssumptions):
    """One shot of an injection mould, shared by its cavities."""
    absent = [name for name in _MOULDING_PARAMETERS if getattr(a, name) is None]
    if absent:
        return _needs_input(
            "This time profile has no moulding parameters (" + ", ".join(absent) + "), so no "
            "moulding time is estimated. Select a profile that publishes them, or enter the time.",
            absent,
            a.is_illustrative,
        )
    wall = _positive(dimensions, "governing_wall_mm")
    cavities = _count(dimensions, "cavities")
    missing = [
        name
        for name, value in (
            ("governing_wall_mm", wall),
            ("cavities", cavities),
            ("material", (material or "").strip() or None),
        )
        if value is None
    ]
    if missing:
        return _needs_input(
            "A moulding time needs the governing wall measured from the CAD model, the number of "
            "cavities in the mould (the engineer's — none is assumed, not even one) and the part's "
            f"material. Missing: {', '.join(missing)}.",
            missing,
            a.is_illustrative,
        )
    row = moulding_material_row(a, material)
    if row is None:
        listed = ", ".join(r.material for r in a.moulding_materials)
        return _needs_input(
            f"This time profile has no thermal data for '{material}' (it lists {listed}), so its "
            "cooling time cannot be worked out. Nothing is borrowed from another material: publish "
            "a profile version with a row for it, or enter the time.",
            ["moulding_materials"],
            a.is_illustrative,
        )
    alpha = row.thermal_diffusivity_mm2_per_s
    melt, mould, eject = row.melt_temperature_c, row.mould_temperature_c, row.eject_temperature_c
    cooling = moulding_cooling_seconds(wall, alpha, melt, mould, eject)
    fill, pack = a.moulding_fill_seconds, a.moulding_pack_seconds
    open_eject = a.moulding_open_eject_seconds
    cores = _confirmed_cores(dimensions, a.moulding_core_seconds_per_core,
                             "moulding_core_seconds_per_core", a.is_illustrative)
    if isinstance(cores, OperationTimeEstimate):
        return cores
    shot = fill + pack + cooling + open_eject
    if cores is not None:
        shot += cores[0] * cores[1]
    per_part = shot / cavities
    cycle = per_part / 60.0
    plural = "y" if cavities == 1 else "ies"
    evidence = [
        f"governing wall {wall:g} mm — the thickest region found in the CAD model (the largest "
        "ball that fits inside the material at a sampled wall)",
        f"{cavities} cavit{plural} — entered by the engineer, not read from the CAD",
    ]
    if cores is not None:
        evidence.append(_CORE_EVIDENCE.format(count=cores[0]))
    assumptions = [
        f"{row.material}: thermal diffusivity {alpha:g} mm²/s, melt {melt:g} °C, mould {mould:g} "
        f"°C, ejection {eject:g} °C — the profile's row for this material"
        + (f" ({row.note})" if row.note else ""),
        f"cooling {cooling:.6f} s = {wall:g}² / (π² × {alpha:g}) × ln((4/π) × ({melt:g} − "
        f"{mould:g}) / ({eject:g} − {mould:g})) — a slab of the governing wall cooled from both "
        "faces until its centre reaches the ejection temperature",
        f"shot {shot:.6f} s = fill {fill:g} + pack {pack:g} + cooling {cooling:.6f} + open and "
        f"eject {open_eject:g}" + _core_term(cores),
        f"per part {per_part:.6f} s = shot / {cavities} cavit{plural}; cycle {cycle:.4f} min",
        "a round boss of the same thickness cools faster than the slab assumed here, so a wall "
        "that is really a boss errs long; a thick region the wall measurement did not find errs "
        "short",
    ]
    parameters = {
        "moulding_fill_seconds": fill,
        "moulding_pack_seconds": pack,
        "moulding_open_eject_seconds": open_eject,
        "moulding_setup_minutes": a.moulding_setup_minutes,
        "moulding_thermal_diffusivity_mm2_per_s": alpha,
        "moulding_melt_temperature_c": melt,
        "moulding_mould_temperature_c": mould,
        "moulding_eject_temperature_c": eject,
        "governing_wall_mm": wall,
        "cavities": float(cavities),
        "moulding_cooling_seconds": round(cooling, 6),
        "moulding_shot_seconds": round(shot, 6),
        "moulding_seconds_per_part": round(per_part, 6),
    }
    if cores is not None:
        parameters["cores"] = float(cores[0])
        parameters["moulding_core_seconds_per_core"] = cores[1]
    return cycle, "injection_moulding_time_v1", evidence, assumptions, parameters


_CORE_EVIDENCE = (
    "{count} core(s) or side action(s) — confirmed by the engineer (the undercut regions the "
    "pull-direction measurement found are only a proposal)"
)


def _confirmed_cores(dimensions: dict[str, float], per_core: float | None, field: str, illustrative: bool):
    """(cores, seconds per core) for a shot, None when no core was confirmed, or a refusal.

    `cores` is in the dimensions only when the engineer confirmed a count of at
    least one. A count that is not a whole number, or one with no per-core time
    in the profile, gives no time rather than a shot without its cores.
    """
    if "cores" not in dimensions:
        return None
    cores = _count(dimensions, "cores")
    if cores is None:
        return _needs_input(
            "The confirmed core count must be a whole number of at least 1. Missing: cores.",
            ["cores"],
            illustrative,
        )
    if per_core is None:
        return _needs_input(
            f"{cores} core(s) were confirmed, and this time profile has no time per core "
            f"({field}), so the shot cannot be timed with them. Nothing is assumed: select a "
            "profile that publishes one, or enter the time.",
            [field],
            illustrative,
        )
    return cores, per_core


def _core_term(cores) -> str:
    return "" if cores is None else f" + cores {cores[0]} × {cores[1]:g}"


_DIE_CASTING_PARAMETERS = (
    "die_casting_alloys",
    "die_casting_fill_seconds",
    "die_casting_open_eject_seconds",
    "die_casting_spray_seconds",
    "die_casting_setup_minutes",
)


def chvorinov_seconds(volume_mm3: float, area_mm2: float, mould_constant: float, exponent: float) -> float:
    """t = B · (V/A)^n, in seconds, with V in mm³, A in mm² and B in s/mm^n."""
    return mould_constant * (volume_mm3 / area_mm2) ** exponent


def die_casting_alloy_row(a: TimeAssumptions, material: str | None) -> DieCastingAlloy | None:
    """The profile's Chvorinov row for this alloy name, or None."""
    key = (material or "").strip().lower()
    return next(
        (row for row in (a.die_casting_alloys or ()) if row.material.strip().lower() == key), None
    )


def _die_casting(dimensions: dict[str, float], material: str | None, a: TimeAssumptions):
    """One shot of a high-pressure die, shared by its cavities."""
    absent = [name for name in _DIE_CASTING_PARAMETERS if getattr(a, name) is None]
    if absent:
        return _needs_input(
            "This time profile has no die-casting parameters (" + ", ".join(absent) + "), so no "
            "die-casting time is estimated. Select a profile that publishes them, or enter the "
            "time.",
            absent,
            a.is_illustrative,
        )
    volume = _positive(dimensions, "casting_volume_mm3")
    area = _positive(dimensions, "casting_surface_area_mm2")
    cavities = _count(dimensions, "cavities")
    missing = [
        name
        for name, value in (
            ("casting_volume_mm3", volume),
            ("casting_surface_area_mm2", area),
            ("cavities", cavities),
            ("material", (material or "").strip() or None),
        )
        if value is None
    ]
    if missing:
        return _needs_input(
            "A die-casting time needs the casting's volume and surface area measured from the CAD "
            "model, the number of cavities in the die (the engineer's — none is assumed, not even "
            f"one) and the part's alloy. Missing: {', '.join(missing)}.",
            missing,
            a.is_illustrative,
        )
    row = die_casting_alloy_row(a, material)
    if row is None:
        listed = ", ".join(r.material for r in a.die_casting_alloys)
        return _needs_input(
            f"This time profile has no Chvorinov constant for '{material}' (it lists {listed}), so "
            "its solidification time cannot be worked out. Nothing is borrowed from another "
            "alloy: publish a profile version with a row for it, or enter the time.",
            ["die_casting_alloys"],
            a.is_illustrative,
        )
    cores = _confirmed_cores(dimensions, a.die_casting_core_seconds_per_core,
                             "die_casting_core_seconds_per_core", a.is_illustrative)
    if isinstance(cores, OperationTimeEstimate):
        return cores
    b, n = row.mould_constant, row.exponent
    modulus = volume / area
    solidification = chvorinov_seconds(volume, area, b, n)
    fill, open_eject = a.die_casting_fill_seconds, a.die_casting_open_eject_seconds
    spray = a.die_casting_spray_seconds
    shot = fill + solidification + open_eject + spray
    if cores is not None:
        shot += cores[0] * cores[1]
    per_part = shot / cavities
    cycle = per_part / 60.0
    plural = "y" if cavities == 1 else "ies"
    evidence = [
        f"casting volume {volume:g} mm³ and surface area {area:g} mm² — measured on the CAD "
        f"model's exact B-Rep; modulus V/A = {modulus:.6f} mm",
        f"{cavities} cavit{plural} — entered by the engineer, not read from the CAD",
    ]
    if cores is not None:
        evidence.append(_CORE_EVIDENCE.format(count=cores[0]))
    assumptions = [
        f"{row.material}: Chvorinov mould constant B {b:g} s/mm^{n:g}, exponent n {n:g} — the "
        "profile's row for this alloy" + (f" ({row.note})" if row.note else ""),
        f"solidification {solidification:.6f} s = {b:g} × ({volume:g} / {area:g})^{n:g} — "
        "Chvorinov's rule, t = B·(V/A)^n",
        f"shot {shot:.6f} s = fill {fill:g} + solidification {solidification:.6f} + open and "
        f"eject {open_eject:g} + die spray {spray:g}" + _core_term(cores),
        f"per part {per_part:.6f} s = shot / {cavities} cavit{plural}; cycle {cycle:.4f} min",
        "the whole part surface is taken as in contact with the die, and the biscuit, runners "
        "and overflows, which solidify in the same shot and can take longer, are not modelled",
    ]
    parameters = {
        "die_casting_fill_seconds": fill,
        "die_casting_open_eject_seconds": open_eject,
        "die_casting_spray_seconds": spray,
        "die_casting_setup_minutes": a.die_casting_setup_minutes,
        "die_casting_mould_constant": b,
        "die_casting_exponent": n,
        "casting_volume_mm3": volume,
        "casting_surface_area_mm2": area,
        "casting_modulus_mm": round(modulus, 6),
        "cavities": float(cavities),
        "die_casting_solidification_seconds": round(solidification, 6),
        "die_casting_shot_seconds": round(shot, 6),
        "die_casting_seconds_per_part": round(per_part, 6),
    }
    if cores is not None:
        parameters["cores"] = float(cores[0])
        parameters["die_casting_core_seconds_per_core"] = cores[1]
    return cycle, "die_casting_time_v1", evidence, assumptions, parameters


_SETUP_MINUTES = {
    "drilling": lambda a: a.drilling_setup_minutes,
    "milling": lambda a: a.milling_setup_minutes,
    "turning": lambda a: a.turning_setup_minutes,
    "welding": lambda a: a.welding_setup_minutes,
    "sheet_cutting": lambda a: a.sheet_cutting_setup_minutes,
    "bending": lambda a: a.bending_setup_minutes,
    "injection_moulding": lambda a: a.moulding_setup_minutes,
    "die_casting": lambda a: a.die_casting_setup_minutes,
}

# Processes whose cycle is seconds per part, reported to MOULDING_TIME_DECIMALS.
_FINE_TIME_PROCESSES = frozenset({"injection_moulding", "die_casting"})

# The one-line reason an estimate gives, by process. Machining's is generic.
_TIME_REASONS = {
    "welding": (
        "Welding time derived from the weld the engineer described and the profile's welding "
        "parameters."
    ),
    "sheet_cutting": (
        "Sheet cutting time derived from the flat pattern's cut perimeter and pierces and the "
        "profile's cutting table."
    ),
    "bending": "Bending time derived from the measured bend count and the profile's bending parameters.",
    "injection_moulding": (
        "Injection-moulding time derived from the measured governing wall, the material's thermal "
        "data and the profile's shot times, shared by the engineer's cavity count."
    ),
    "die_casting": (
        "Die-casting time derived from the casting's measured volume and surface area by "
        "Chvorinov's rule with the alloy's constant, and the profile's shot times, shared by the "
        "engineer's cavity count."
    ),
}


# ---------------------------------------------------------------- the entry point


def estimate_operation_time(
    *,
    operation_type: str,
    feature_type: str | None = None,
    feature_subtype: str | None = None,
    dimensions: dict[str, float] | None = None,
    units: str = "mm",
    suggestion_confidence: Confidence | None = None,
    assumptions: TimeAssumptions | None = None,
    profile=None,
    drilling_steps: list[float] | None = None,
    stock_diameter_mm: float | None = None,
    weld: WeldSpec | None = None,
    material: str | None = None,
) -> OperationTimeEstimate:
    """Estimate setup and cycle time for one operation. Deterministic.

    For injection moulding, `material` is the part's material name, which picks
    the profile's thermal row; for die casting it picks the alloy's Chvorinov
    row. Every other process ignores it.

    For welding, `weld` is the engineer's description of the weld; nothing
    about a weld is read from the geometry.

    For drilling, `drilling_steps` times a sequence the engineer chose;
    omitted, the drilling rule's own sequence is timed. Either way every
    sequence on offer is returned in `drilling_options` with its time.

    Takes the *normalized* description of an operation rather than a CAD file or
    a shape: recognition has already run, and re-deriving geometry here would
    both duplicate it and make an estimate cost seconds instead of microseconds.

    Returns `needs_user_input` — never a fallback number — when the operation
    type has no formula, when the file's units were never established, or when
    the geometry lacks a dimension the formula requires.

    `profile` is an optional `TimeProfileReference` recorded on the result so a
    historical estimate can say which published assumptions produced it. It is
    typed loosely on purpose: this module must not import the profile layer,
    because the profile layer imports `TimeAssumptions` from here. When a
    profile is given its `assumptions` are used unless explicit ones override.
    """
    # Explicit assumptions override a profile's — and then no profile produced
    # this number, so none is recorded against it. Attributing a prediction to
    # parameters it was not made with is worse than attributing it to nothing.
    if assumptions is not None:
        profile = None
    a = assumptions if assumptions is not None else _assumptions_of(profile)
    dimensions = dimensions or {}
    process = (operation_type or "").strip().lower()

    # Dimensions from an analytic STEP are normalized to millimetres by the
    # reader. A faceted export's are in whatever the file was written in, which
    # recognition reports as "as written in the file" — a diameter that might be
    # 10 mm or 0.01 m. Guessing between those is a factor-of-1000 error in a
    # time, so it is refused instead.
    if (units or "").strip().lower() != "mm":
        return _needs_input(
            f"This model's dimensions are '{units}', not millimetres, so a machining time "
            "cannot be derived from them without guessing the scale. Enter the times, or use a "
            "STEP file whose units the reader can normalise.",
            ["units"],
            a.is_illustrative,
            profile,
        )

    if process not in _SETUP_MINUTES:
        return _needs_input(
            f"There is no time formula for '{operation_type or 'this operation'}'. Times for it "
            "have to be entered rather than estimated.",
            ["cycle_time_minutes"],
            a.is_illustrative,
            profile,
        )

    drilling_fields: dict = {}
    if process == "drilling":
        outcome = _drilling(dimensions, feature_subtype, a, drilling_steps)
        options = drilling_options(dimensions, feature_subtype, a)
        chosen = (
            [round(step, 3) for step in drilling_steps]
            if drilling_steps is not None
            else next((option.steps for option in options if option.suggested), [])
        )
        drilling_fields = {"drilling_steps": chosen, "drilling_options": options}
    elif process == "welding":
        outcome = _welding(weld, a)
    elif process == "sheet_cutting":
        outcome = _sheet_cutting(dimensions, a)
    elif process == "bending":
        outcome = _bending(dimensions, a)
    elif process == "injection_moulding":
        outcome = _moulding(dimensions, material, a)
    elif process == "die_casting":
        outcome = _die_casting(dimensions, material, a)
    elif process == "turning" and (feature_type or "").lower() == "plane":
        outcome = _facing(dimensions, a)
    elif (
        process == "turning"
        and (feature_type or "").lower() == "hole"
        and (feature_subtype or "").lower() == "internal_groove"
    ):
        # Inside a bore: the stock is the groove less the bore, never a bar.
        outcome = _internal_groove(dimensions, a)
    elif process == "turning":
        outcome = _turning(dimensions, a, stock_diameter_mm)
    elif (
        process == "milling"
        and (feature_type or "").lower() == "cylinder"
        and (feature_subtype or "").lower() == "shaft"
    ):
        # An external cylinder has a diameter and a length and no area to sweep:
        # the cutter goes round it. Chosen by what the feature is, never by what
        # the operation is called.
        outcome = _boss_milling(dimensions, a)
    else:
        outcome = _milling(dimensions, feature_type, a)

    if isinstance(outcome, OperationTimeEstimate):  # the formula declined
        return outcome.model_copy(update=_provenance(profile))

    cycle, method, evidence, formula_assumptions, parameters = outcome

    # A formula can give a positive time smaller than an estimate is reported
    # to: a Ø1 mm hole 0.2 mm deep drills in a fraction of a second. Rounded,
    # that is 0.00 min — and a zero-minute "estimate" is not a time anyone can
    # accept: the plan costs only a cycle above zero, so the operation would be
    # estimated, accepted and absent. It is refused instead, with the unrounded
    # figure recorded so the engineer can see what the formula said. No minimum
    # is substituted and nothing is rounded up.
    resolution = time_resolution_minutes(process)
    if _rounds_to_nothing(cycle, process):
        return OperationTimeEstimate(
            time_status=TimeStatus.NEEDS_USER_INPUT,
            estimated=False,
            method=method,
            reason=(
                f"The {process.replace('_', ' ')} formula gives a cycle of {cycle:.6f} min "
                f"({cycle * 60:.3f} s), which rounds to 0 at the {resolution:g} min an estimate "
                "is reported to. It is not offered as an estimate, because a zero-minute time "
                "would be accepted and then left out of the cost: enter a cycle time for this "
                "operation. No minimum time is assumed."
            ),
            evidence=evidence,
            assumptions=[
                *formula_assumptions,
                f"unrounded cycle {cycle:.6f} min — rounds to 0 at the {resolution:g} min "
                "reporting resolution, so it is recorded here and not used as a time",
            ],
            missing=["cycle_time_minutes"],
            is_illustrative=a.is_illustrative,
            parameters={
                **parameters,
                "unrounded_cycle_time_minutes": round(cycle, 9),
                "time_resolution_minutes": resolution,
            },
            drilling_steps=drilling_fields.get("drilling_steps", []),
            **_provenance(profile),
        )

    setup = _SETUP_MINUTES[process](a)

    confidence = (
        METHOD_CONFIDENCE_CEILING
        if suggestion_confidence is None
        else _weakest(suggestion_confidence, METHOD_CONFIDENCE_CEILING)
    )

    if process in _FINE_TIME_PROCESSES:
        cycle = round(cycle, MOULDING_TIME_DECIMALS)
        setup = _round(setup)
        total = round(setup + cycle, MOULDING_TIME_DECIMALS)
    else:
        cycle = _round(cycle)
        setup = _round(setup)
        total = _round(setup + cycle)

    return OperationTimeEstimate(
        time_status=TimeStatus.ESTIMATED,
        estimated=True,
        setup_time_minutes=setup,
        cycle_time_minutes=cycle,
        total_time_minutes=total,
        confidence=confidence,
        method=method,
        reason=_TIME_REASONS.get(
            process,
            f"{process.capitalize()} time derived from the feature's own dimensions and the "
            "configured cutting parameters.",
        ),
        evidence=evidence,
        assumptions=[
            *formula_assumptions,
            f"setup {setup:g} min per operation line — six holes listed separately carry six "
            "setups, because whether they share one is a fixturing decision this model cannot make",
        ],
        is_illustrative=a.is_illustrative,
        parameters=parameters,
        **drilling_fields,
        **_provenance(profile),
    )


def estimate_for_suggestion(
    suggestion,
    *,
    units: str = "mm",
    assumptions: TimeAssumptions | None = None,
    profile=None,
) -> OperationTimeEstimate:
    """Estimate the time for a Step 19 `OperationSuggestion`.

    Uses the suggestion's *effective* process, so a user's edit is estimated
    rather than the process that was originally proposed. Typed loosely so this
    module does not depend on the suggestion layer.
    """
    return estimate_operation_time(
        operation_type=getattr(suggestion, "effective_operation_type", suggestion.operation_type),
        feature_type=suggestion.feature_type,
        feature_subtype=suggestion.feature_subtype,
        dimensions=suggestion.dimensions,
        units=units,
        suggestion_confidence=suggestion.confidence,
        assumptions=assumptions,
        profile=profile,
    )


__all__ = [
    "DEFAULT_ASSUMPTIONS",
    "INDEX_METHOD",
    "INTERNAL_GROOVE_METHOD",
    "estimate_index_time",
    "DrillingOption",
    "drilling_options",
    "drilling_steps",
    "METHOD_CONFIDENCE_CEILING",
    "MOULDING_TIME_DECIMALS",
    "DieCastingAlloy",
    "chvorinov_seconds",
    "die_casting_alloy_row",
    "MouldingMaterial",
    "moulding_cooling_seconds",
    "moulding_material_row",
    "NEEDS_INPUT_NOTE",
    "OperationTimeEstimate",
    "SheetCuttingPoint",
    "TimeAssumptions",
    "TimeStatus",
    "WeldSpec",
    "estimate_for_suggestion",
    "estimate_operation_time",
    "time_resolution_minutes",
]


# ------------------------------------------------------- the batch request shape
#
# Estimation takes *normalized* operations, not a CAD file. Recognition has
# already run by the time anyone wants a time, and re-uploading the model to get
# one would mean parsing a 200 MB export again for an answer that costs
# microseconds. This is the shape `POST /operations/estimate-time` accepts.


class OperationTimeInput(BaseModel):
    """One operation to estimate, described the way the suggestion layer does."""

    operation_id: str = ""
    operation_type: str
    feature_id: str | None = None
    feature_type: str | None = None
    feature_subtype: str | None = None
    dimensions: dict[str, float] = Field(default_factory=dict)
    confidence: Confidence | None = Field(
        default=None, description="The operation suggestion's confidence, which caps the time's."
    )
    drilling_steps: list[float] | None = Field(
        default=None,
        description=(
            "Drilling only: the drill diameters the engineer chose, smallest first, ending at the "
            "hole's own diameter. Omit to time the drilling rule's sequence."
        ),
    )
    weld: WeldSpec | None = Field(
        default=None, description="Welding only: the weld as the engineer described it."
    )
    material: str | None = Field(
        default=None,
        description=(
            "Injection moulding and die casting only: the part's material, which picks the "
            "thermal or Chvorinov row."
        ),
    )


class OperationTimeRequest(BaseModel):
    """A batch of operations plus the assumptions to estimate them under."""

    units: str = Field(
        default="mm",
        description=(
            "The units the dimensions are in. Anything but 'mm' yields needs_user_input rather "
            "than a guessed scale."
        ),
    )
    assumptions: TimeAssumptions | None = Field(
        default=None, description="Omit to use the illustrative baseline."
    )
    stock_diameter_mm: float | None = Field(
        default=None,
        gt=0,
        description=(
            "The bar a turned part is cut from. Turning passes are then worked out from the bar "
            "down to each diameter; omitted, a fixed radial allowance is used."
        ),
    )
    operations: list[OperationTimeInput] = Field(default_factory=list)


class OperationTimeResult(BaseModel):
    """One estimate, tied back to the operation and feature it was asked for."""

    operation_id: str
    feature_id: str | None = None
    operation_type: str
    estimate: OperationTimeEstimate


class OperationTimeResponse(BaseModel):
    units: str
    assumptions_used: TimeAssumptions
    time_profile_id: str | None = None
    time_profile_version: str | None = None
    time_profile_name: str | None = None
    estimates: list[OperationTimeResult]
    estimated_count: int = 0
    needs_input_count: int = 0
    warnings: list[str] = Field(default_factory=list)


def estimate_operations(request: OperationTimeRequest, *, profile=None) -> OperationTimeResponse:
    """Estimate a batch of operations. Pure, deterministic, and cheap.

    `profile` is a resolved `TimeProfile` whose assumptions and identity are
    used for every operation. Explicit `request.assumptions` still win, so an
    API caller can estimate against parameters they have not published — the
    result then carries no profile identity, which is the honest record of it.
    """
    assumptions = request.assumptions or _assumptions_of(profile)

    estimates = [
        OperationTimeResult(
            operation_id=operation.operation_id or f"OP-{index:03d}",
            feature_id=operation.feature_id,
            operation_type=operation.operation_type,
            estimate=estimate_operation_time(
                operation_type=operation.operation_type,
                feature_type=operation.feature_type,
                feature_subtype=operation.feature_subtype,
                dimensions=operation.dimensions,
                units=request.units,
                suggestion_confidence=operation.confidence,
                assumptions=request.assumptions,
                profile=profile,
                drilling_steps=operation.drilling_steps,
                stock_diameter_mm=request.stock_diameter_mm,
                weld=operation.weld,
                material=operation.material,
            ),
        )
        for index, operation in enumerate(request.operations, start=1)
    ]

    estimated = sum(1 for result in estimates if result.estimate.estimated)
    needs_input = len(estimates) - estimated

    warnings = [
        "These are estimated times, not measured ones. They come from a generic parameter "
        "baseline and are capped at medium confidence — review every one before costing from it.",
        "Generating an estimate does not adopt it. A time reaches the cost only when you accept "
        "or enter it.",
    ]
    if assumptions.is_illustrative:
        warnings.append(
            "The cutting parameters used are ILLUSTRATIVE PLACEHOLDER VALUES, not your shop's "
            "feeds and speeds. Do not quote from times derived with them."
        )
    if request.assumptions is not None and profile is not None:
        warnings.append(
            "Explicit assumptions were supplied, so the selected time profile was not used and "
            "no profile is recorded against these times."
        )
    if needs_input:
        warnings.append(
            f"{needs_input} operation(s) could not be estimated and are marked needs_user_input. "
            "No time was assumed for them; enter one or they will not be costed."
        )

    return OperationTimeResponse(
        units=request.units,
        assumptions_used=assumptions,
        time_profile_id=None if request.assumptions is not None else getattr(profile, "time_profile_id", None),
        time_profile_version=None if request.assumptions is not None else getattr(profile, "version", None),
        time_profile_name=None if request.assumptions is not None else getattr(profile, "name", None),
        estimates=estimates,
        estimated_count=estimated,
        needs_input_count=needs_input,
        warnings=warnings,
    )


__all__ += [
    "OperationTimeInput",
    "OperationTimeRequest",
    "OperationTimeResponse",
    "OperationTimeResult",
    "estimate_operations",
]
