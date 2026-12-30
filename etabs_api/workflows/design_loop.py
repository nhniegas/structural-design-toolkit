"""Analysis and design loop with automatic member resizing (``python main.py design``).

Each iteration:

1. analysis of the working copy, with the response spectrum scaled to 100 %
   of the static base shear (the scale factors start from their original
   values every time, so they follow the current stiffness);
2. extraction of the forces from the analysis, the service loads for
   deflection, the frame data and the connectivity (kept in memory);
3. beam design, with the deflection checks;
4. in the column phase, column design;
5. resizing of the members that fail, and of those that pass comfortably.

The beams and girders are settled first (their loop runs until no beam
changes), then the columns, because the column checks use the beam bars.
A final check of every member on the final analysis follows; if anything
fails there, another round starts. The loop stops when nothing changes or
after the iteration limits.

Rules (agreed with the office):

* Beams: bars that do not fit, girder steel ratio above 2.5 %, SMRF moment
  ratios and deflection grow the depth first; stirrup spacing below the
  minimum (shear, torsion) grows the width first. Members of one beam line
  share the size unless their lengths differ by more than the similarity
  limit, or they are held differently (a cantilever, a span between supports,
  a gravity beam).
* Columns: joint shear or beam-column strength failing in one direction grows
  the side along that direction; flexure, axial load, bar limits, shear and
  the SMRF dimension go straight to the first larger square size that passes
  on the forces of the current analysis (``column_sizer``), and the next
  analysis confirms it. A column is never smaller than the column above it.
* Downsizing: a member whose ratios are all below the threshold goes one
  size smaller; the next analysis confirms it. A member that grew in this
  run is never made smaller again. Beams never go below the ACI 318-14
  Table 9.3.1.1 minimum depth (L/16, cantilevers L/8).
* Sizes follow the setup ranges, then grow by the increment up to the
  maximum the user gives. Concrete and rebar never change.
"""

from __future__ import annotations

import math
import re
import os
import sys
import time
from dataclasses import dataclass, field

import pandas as pd

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from utilities.output_folders import SCHEDULES, beside, output_path, subfolder  # noqa: E402
from utilities.ordering import natural_key  # noqa: E402
from etabs_api.core.connection import save_model  # noqa: E402
from etabs_api.workflows.sections import (  # noqa: E402
    Limits,
    Section,
    grow_beam,
    grow_column,
    parse_section,
    shrink_beam,
    shrink_column,
)

DEPTH_FAILURES = ("MAX BARS", "SMRF STEEL RATIO", "SMRF MOMENT", "DEFLECTION",
                  "DEPTH BELOW THE BEAM IT CARRIES")
WIDTH_FAILURES = ("SHEAR SPACING", "SHEAR STRENGTH", "SMRF BEAM WIDTH")
BCC_REQUIRED = 1.2
SMRF_RHO_LIMIT = 0.025
COLUMN_RHO_LIMIT = 0.06


@dataclass
class LoopSettings:
    """Everything the loop needs, asked once at the start."""

    combos: list[str]
    force_options: object = None
    gravity_combo: str | None = None
    smrf: bool = True
    beam_bars: dict = field(default_factory=lambda: {"dm": 28, "ds": 12, "dw": 12,
                                                     "fyw": 414, "cc": 40})
    column_bars: dict = field(default_factory=lambda: {"dmain": 25, "dties": 12,
                                                       "cover": 40})
    continuous_bars: bool = True
    bottom_cover: str = "none"
    long_limit: int = 480
    limits: Limits = field(default_factory=Limits)
    ranges: dict = field(default_factory=dict)
    downsize_ratio: float = 0.7
    span_similarity: float = 0.30
    line_max_bend: float = 15.0  # degrees: members of a line share a size up to this bend
    line_demand_share: float = 0.75  # and with at least this share of the governing moment and shear
    share_line_sizes: bool = True    # False: each beam is sized alone (the pieces of one span apart)
    max_rounds: int = 5
    max_inner: int = 10          # beam iterations within a round
    max_inner_columns: int = 10  # column iterations within a round
    zone_factor: float = 0.4
    ct: float = 0.03
    size_on_forces: bool = True  # failing columns jump to the first passing size
    beam_earth_cover_stories: tuple = ()  # levels whose beams get the 75 mm earth cover
    check_top_level: bool | str = True  # BCC, joint shear and Ve at the topmost level;
    # "joints": BCC and joint shear left out there, Ve kept
    check_foundation_level: bool = True  # BCC, joint shear and Ve at the bottom-most story
    base_moment: float | dict | None = None  # kN-m a footing can hold (None: the column's Mpr)
    inner_tie_style: str = "crossties"  # how the column schedule draws the interior ties
    section_scale: float = 20.0  # the column schedule draws every section at 1 : this
    # {standard deflection combination: the model's combination for that role}
    deflection_roles: dict | None = None
    sources: object = None  # model_inputs.Sources: where the inputs of the run came from
    targets: object = None  # dcr_targets.Targets: target ratios by member type and check
    carrier_depth: bool = False  # a beam is at least as deep as the beams it carries
    compatibility_torsion: bool = False  # beam torsion at most phi Tcr (ACI 22.7.3.2)
    office_bar_spacing: bool = False  # beam bars at most 150 mm clear (False: crack control)
    exempt_short_spans: bool = False  # girders under 4d clear span without the SMRF rules
    girder_continuity: bool = False  # girder support bars matched to the next span in line
    deflection_stages: object = None  # deflection.DeflectionStages: when partitions are built
    deflection_flanges: bool = False  # deflection of T- and L-beams with the slab (406.3.2.1)
    resize_for_drift: bool = False  # grow columns and girders until every story passes drift
    design_walls: bool = False      # design the walls and thicken their legs (sdt walls)
    wall_kinds: dict = field(default_factory=dict)   # wall name: special or ordinary
    wall_values: dict = field(default_factory=dict)  # materials and bars (wall_design)
    wall_strength: list = field(default_factory=list)
    wall_max_thickness: float = 400.0
    drift_options: object = None    # drift_check.DriftOptions of the run
    design_group: str = ""          # an ETABS group: only its frames are designed and resized


@dataclass
class Change:
    """One section change."""

    member: str
    old: str
    new: str
    reason: str


# =============================================================================
# BEAM DECISIONS (no ETABS)
# =============================================================================
def _line(name: str, lines: dict[str, str] | None = None) -> str:
    """Beam line of a member: from ``lines`` (the CONNECTIVITY ``Line`` column,
    which covers members with any name) or from the tag in its name."""
    if lines and str(name) in lines:
        return lines[str(name)]
    from design.concrete.beams.deflection import _MARK

    match = _MARK.match(str(name))
    return (match.group(1) + match.group(2) + "-" + match.group(3)).upper() if match else name


# =============================================================================
# SECTIONS OF THE MODEL (any naming)
# =============================================================================
@dataclass
class ModelSections:
    """The section of every beam and column, whatever the model calls it.

    A section named as ``sdt setup`` names it is read from its name. Any other
    rectangular or circular concrete section is read from ETABS: its size
    and materials, and its family from where the member is. New sizes are
    always created under the setup names.
    """

    sections: dict[str, Section] = field(default_factory=dict)   # member -> size
    actual: dict[str, str] = field(default_factory=dict)         # member -> the model's name
    materials: dict[str, str] = field(default_factory=dict)      # grade tag -> model material
    covers: dict[str, float] = field(default_factory=dict)       # member -> cover of its section
    foreign: list[str] = field(default_factory=list)             # names outside the setup naming
    skipped: dict[str, str] = field(default_factory=dict)        # section name -> why not resized
    modified: list[str] = field(default_factory=list)            # sections with stiffness modifiers

    def families(self) -> dict[str, int]:
        """Number of members of each family (G, B, FTB, CR, C)."""
        out: dict[str, int] = {}
        for section in self.sections.values():
            family = "C" if section.circular else section.family
            out[family] = out.get(family, 0) + 1
        return out


def read_model_sections(connector) -> ModelSections:
    """The sections of the open model's beams and columns (see ``ModelSections``)."""
    from etabs_api.core.helpers import as_list
    from etabs_api.workflows.analysis_forces import designed_names
    from etabs_api.workflows.model_inputs import beam_family, grade_tag
    from etabs_api.workflows.model_setup import KSI_TO_MPA, KSI_TO_MPA_CONCRETE

    model = connector.sap_model

    def table(name: str) -> pd.DataFrame:
        tables = model.DatabaseTables
        tables.SetLoadCasesSelectedForDisplay([])
        tables.SetLoadCombinationsSelectedForDisplay([])
        try:
            return connector._read_database_table(name)
        except Exception:
            return pd.DataFrame()

    out = ModelSections()
    assigned = table("Frame Assignments - Section Properties")
    if assigned.empty:
        return out
    members = designed_names(connector, assigned["UniqueName"].astype(str))
    wanted = set(members)
    prop_of = {str(n): str(p) for n, p in zip(assigned["UniqueName"], assigned["SectProp"])
               if str(n) in wanted}
    foreign = sorted({prop for prop in prop_of.values() if parse_section(prop) is None})
    out.foreign = foreign
    for name, prop in prop_of.items():
        section = parse_section(prop)
        if section is not None:
            out.sections[name], out.actual[name] = section, prop
    if not foreign:
        return out

    def by_name(frame: pd.DataFrame) -> dict[str, dict]:
        if frame.empty or "Name" not in frame.columns:
            return {}
        return {str(row["Name"]): row for row in frame.to_dict("records")}

    def number(value) -> float:
        try:
            value = float(value)
        except (TypeError, ValueError):
            return 0.0
        return value if math.isfinite(value) else 0.0

    rectangles = by_name(table("Frame Section Property Definitions - Concrete Rectangular"))
    circles = by_name(table("Frame Section Property Definitions - Concrete Circle"))
    beam_rebar = by_name(table("Frame Section Property Definitions - Concrete Beam Reinforcing"))
    column_rebar = by_name(
        table("Frame Section Property Definitions - Concrete Column Reinforcing"))
    concrete = table("Material Properties - Concrete Data")
    rebar = table("Material Properties - Rebar Data")
    fc_of = dict(zip(concrete.get("Material", pd.Series(dtype=str)).astype(str),
                     pd.to_numeric(concrete.get("Fc"), errors="coerce"))) if not concrete.empty else {}
    fy_of = dict(zip(rebar.get("Material", pd.Series(dtype=str)).astype(str),
                     pd.to_numeric(rebar.get("Fy"), errors="coerce"))) if not rebar.empty else {}
    default_rebar = next(iter(fy_of), "")

    beams = table("Beam Object Connectivity")
    columns = table("Column Object Connectivity")
    column_names = set(columns.get("UniqueName", pd.Series(dtype=str)).astype(str))
    column_joints = set()
    for end in ("UniquePtI", "UniquePtJ"):
        if end in columns.columns:
            column_joints |= set(columns[end].astype(str))
    stories = [str(n) for n in as_list(model.Story.GetStories()[1])]
    bottom_level = stories[1] if len(stories) > 1 else ""
    beam_info = {}
    if not beams.empty:
        for row in beams.to_dict("records"):
            ends = {str(row.get("UniquePtI")), str(row.get("UniquePtJ"))}
            beam_info[str(row["UniqueName"])] = (bool(ends & column_joints),
                                                 str(row.get("Story")) == bottom_level)
    try:
        for prop in foreign:
            modifiers = model.PropFrame.GetModifiers(prop, [])
            values = [float(v) for v in as_list(modifiers[0])]
            if any(abs(v - 1.0) > 1e-6 for v in values):
                out.modified.append(prop)
    except Exception:
        pass

    for name, prop in prop_of.items():
        if name in out.sections:
            continue
        is_column = name in column_names
        if prop in rectangles:
            data = rectangles[prop]
            width, depth = number(data.get("t2")), number(data.get("t3"))
            circular = False
        elif prop in circles:
            data = circles[prop]
            width = depth = number(circles[prop].get("t3"))
            circular = True
        else:
            out.skipped[prop] = "not a rectangular or circular concrete section"
            continue
        if width <= 0 or depth <= 0:
            out.skipped[prop] = "its size could not be read"
            continue
        if circular and not is_column:
            out.skipped[prop] = "a circular section on a beam"
            continue
        material = str(data.get("Material"))
        reinforcing = (column_rebar if is_column else beam_rebar).get(prop, {})
        bar_material = str(reinforcing.get("RebarMatL") or default_rebar)
        concrete_tag = grade_tag("C", number(fc_of.get(material)), KSI_TO_MPA_CONCRETE)
        rebar_tag = grade_tag("G", number(fy_of.get(bar_material)), KSI_TO_MPA)
        out.materials.setdefault(concrete_tag, material)
        if bar_material:
            out.materials.setdefault(rebar_tag, bar_material)
        if is_column:
            family = "C" if circular else "CR"
            cover = number(reinforcing.get("Cover"))
        else:
            family = beam_family(*beam_info.get(name, (True, False)))
            cover = number(reinforcing.get("TopCover"))
        out.sections[name] = Section(family, int(round(width)), int(round(depth)),
                                     concrete_tag, rebar_tag, circular)
        out.actual[name] = prop
        if cover > 0:
            out.covers[name] = cover
    return out


def _beam_rho(row: pd.Series, zone: str) -> float:
    """Tension steel ratio of a face row in one zone."""
    bar = float(row.get("dm", 20) or 20)
    count = sum(float(row.get(f"n_{zone}_L{k}", 0) or 0) for k in (1, 2, 3))
    width = float(row["Width"])
    depth = float(row["Depth"]) - float(row.get("cc", 40) or 40) - float(row.get("ds", 10) or 10) \
        - bar / 2
    return count * math.pi * bar**2 / 4 / (width * depth) if depth > 0 else 0.0


def _tension_controlled_rho(fc: float, fy: float) -> float:
    """Steel ratio at a net tensile strain of 0.005 (NSCP 421.2.2; ACI 21.2.2): 0.85 b1 fc/fy * 3/8."""
    from design.criteria.code_config import CODE

    ecu = CODE.material.concrete_ultimate_strain
    depth_ratio = ecu / (ecu + CODE.strength.tension_controlled_strain)  # c/d = 3/8
    return CODE.material.stress_block_alpha * CODE.beta1(fc) * fc / fy * depth_ratio


def beam_comfortable(rows: pd.DataFrame, ratio: float, seismic: bool) -> bool:
    """A passing beam whose steel, shear and deflection all stay below ``ratio`` of the
    limits. With target ratios, below ``ratio`` of the targets."""
    from design.criteria import dcr_targets
    from design.concrete.beams.supports import smrf_applies

    top = rows.iloc[0]
    kind = dcr_targets.beam_type(top.get("SupportStatus", ""))
    flexure = ratio * dcr_targets.limit(kind, dcr_targets.FLEXURE)
    shear_ratio = ratio * dcr_targets.limit(kind, dcr_targets.SHEAR)
    deflection_ratio = ratio * dcr_targets.limit(kind, dcr_targets.DEFLECTION)
    fc, fy = float(top["f'c"]), float(top["fy"])
    limit = _tension_controlled_rho(fc, fy)
    if seismic and smrf_applies(top):
        limit = min(limit, SMRF_RHO_LIMIT)
    for _, row in rows.iterrows():
        if max(_beam_rho(row, z) for z in ("left", "mid", "right")) > flexure * limit:
            return False
    width = float(top["Width"])
    d = float(top["Depth"]) - float(top.get("cc", 40) or 40) - 30.0
    shear_limit = 0.75 * (0.17 + 0.66) * math.sqrt(fc) * width * d / 1e3  # kN, phi (Vc + Vs,max)
    shear = max(float(top.get(k, 0) or 0) for k in ("Vu_left", "Vu_right", "Vu_mid_2h"))
    if shear > shear_ratio * shear_limit:
        return False
    deflection = top.get("Defl_ratio")
    if deflection is not None and pd.notna(deflection) and float(deflection) > deflection_ratio:
        return False
    return True


def beam_directions(connectivity, points) -> dict[str, tuple[float, float]]:
    """Unit direction in plan of every beam, {member: (dx, dy)}.

    ``connectivity`` has UniqueName, UniquePtI and UniquePtJ; ``points`` has
    UniqueName, X and Y. A beam whose joints are not both there, or that has
    no length in plan, is left out, and so is everything when a table is missing.
    """
    needed = ("UniqueName", "UniquePtI", "UniquePtJ")
    if connectivity is None or points is None or len(connectivity) == 0 or len(points) == 0 \
            or any(c not in connectivity.columns for c in needed) \
            or any(c not in points.columns for c in ("UniqueName", "X", "Y")):
        return {}

    def key(value) -> str:
        text = str(value).strip()
        return text[:-2] if text.endswith(".0") else text

    xy = {key(n): (float(x), float(y)) for n, x, y in zip(
        points["UniqueName"], pd.to_numeric(points["X"], errors="coerce"),
        pd.to_numeric(points["Y"], errors="coerce")) if x == x and y == y}
    rows = connectivity
    if "DesignType" in rows.columns:
        rows = rows[rows["DesignType"].astype(str).str.strip().str.casefold().eq("beam")]
    out = {}
    for name, i, j in zip(rows["UniqueName"], rows["UniquePtI"], rows["UniquePtJ"]):
        start, end = xy.get(key(i)), xy.get(key(j))
        if start is None or end is None:
            continue
        dx, dy = end[0] - start[0], end[1] - start[1]
        length = math.hypot(dx, dy)
        if length > 1e-6:
            out[key(name)] = (dx / length, dy / length)
    return out


CANTILEVER_SUPPORT, GRAVITY_SUPPORT, SPAN_SUPPORT = "cantilever", "gravity beam", "span"


def support_kinds(results: pd.DataFrame) -> dict[str, str]:
    """How each beam of the design table is held, from its ``SupportStatus``:
    a cantilever, a gravity beam (on other beams only) or a span between
    supports. A beam without a status is left out."""
    if results is None or results.empty or "SupportStatus" not in results.columns:
        return {}
    out = {}
    for name, status in zip(results["UniqueName"].astype(str), results["SupportStatus"]):
        text = "" if status is None else str(status).strip()
        if text in ("", "nan", "None"):
            continue
        if "Cantilever" in text:
            out[name] = CANTILEVER_SUPPORT
        elif text.startswith("Beam-Framed"):
            out[name] = GRAVITY_SUPPORT
        else:
            out[name] = SPAN_SUPPORT
    return out


def checked_spans(results: pd.DataFrame) -> tuple[dict[str, str], dict[str, float]]:
    """The span each beam was checked in for deflection: ({member: its label},
    {member: its length in mm}). Empty for results without the deflection check."""
    if results is None or results.empty or "Defl_span" not in results.columns:
        return {}, {}
    labels, spans = {}, {}
    for name, label, length in zip(results["UniqueName"].astype(str), results["Defl_span"],
                                   results.get("Defl_span_mm", [None] * len(results))):
        if label is not None and str(label) not in ("", "nan", "None"):
            labels[name] = str(label)
            value = _number(length)
            if value:
                spans[name] = value
    return labels, spans


def member_demands(results: pd.DataFrame) -> dict[str, tuple[float, float]]:
    """The largest design moment and shear of each beam, {member: (Mu, Vu)}."""
    moments = [c for c in ("Mu_left", "Mu_mid", "Mu_right") if c in results.columns]
    shears = [c for c in ("Vu_left", "Vu_mid_2h", "Vu_right") if c in results.columns]
    if results.empty or not moments or not shears:
        return {}
    table = results[["UniqueName"] + moments + shears].copy()
    for column in moments + shears:
        table[column] = pd.to_numeric(table[column], errors="coerce").abs()
    table["M"], table["V"] = table[moments].max(axis=1), table[shears].max(axis=1)
    grouped = table.groupby(table["UniqueName"].astype(str))[["M", "V"]].max()
    return {name: (float(m), float(v)) for name, m, v in zip(grouped.index, grouped["M"],
                                                             grouped["V"]) if m == m and v == v}


MATCHED_NOTE = ", with the bars matched through the columns"
# the failures the matched bars can cause (reasons as beam_actions writes them)
MATCHED_REASONS = ("max bars", "smrf steel ratio", "smrf moment", "shear spacing", "failed")


def matched_bars(rows: pd.DataFrame) -> bool:
    """Whether a beam took support bars from the next span (``Bars_Through_Columns``,
    girder bars through the columns): its steel ratio, layers and probable-moment
    shear were checked with those bars (v0.18.1)."""
    if "Bars_Through_Columns" not in rows:
        return False
    return rows["Bars_Through_Columns"].astype(str).str.contains("through").any()


def beam_actions(results: pd.DataFrame, sections: dict[str, Section], lengths: dict[str, float],
                 grown: set[str], settings: LoopSettings, seismic: bool = True,
                 allow_shrink: bool = True, lines: dict[str, str] | None = None,
                 directions: dict[str, tuple[float, float]] | None = None
                 ) -> dict[str, tuple[Section, str]]:
    """New sizes for the beams: grow the failing ones, shrink the comfortable ones.

    ``results`` is the beam design table with internal column names (two rows
    per beam). ``directions`` is the unit direction of each beam in plan;
    with it, members of a line share a size only when they bend from each
    other by no more than ``settings.line_max_bend``. Returns
    {member: (new section, reason)}.
    """
    wanted: dict[str, tuple[Section, str]] = {}
    shrinkable: dict[str, Section] = {}
    # the span of a beam is the one its deflection was checked on, between its
    # supports; the length of the ETABS member where there is no such check
    span_of, span_length = checked_spans(results)
    lengths = {**lengths, **span_length}
    for name, rows in results.groupby(results["UniqueName"].astype(str)):
        section = sections.get(name)
        if section is None or not section.is_beam:
            continue
        statuses = " ".join(rows["Design_Status"].astype(str)).upper()
        failing = statuses.replace("OK", "").strip()
        if any(key in statuses for key in DEPTH_FAILURES):
            new = grow_beam(section, "depth", settings.ranges, settings.limits)
            reason = next(k for k in DEPTH_FAILURES if k in statuses).lower()
        elif any(key in statuses for key in WIDTH_FAILURES):
            new = grow_beam(section, "width", settings.ranges, settings.limits)
            reason = ("SMRF beam width" if "SMRF BEAM WIDTH" in statuses
                      else "shear spacing")
        elif failing and "FAIL" in failing:
            new, reason = grow_beam(section, "depth", settings.ranges, settings.limits), "failed"
        else:
            new, reason = None, ""
            if allow_shrink and name not in grown and beam_comfortable(
                    rows, settings.downsize_ratio, seismic):
                span = lengths.get(name, 0.0)
                cantilever = "Cantilever" in str(rows.iloc[0].get("SupportStatus", ""))
                min_depth = span / (8.0 if cantilever else 16.0)
                # a carrier is not made shallower than the beams it carries
                carried = _number(rows.iloc[0].get("Carried_Beam_Depth"))
                if settings.carrier_depth and carried:
                    min_depth = max(min_depth, carried)
                smaller = shrink_beam(section, settings.ranges, min_depth,
                                      settings.limits.beam_min_ratio)
                if smaller is not None:
                    shrinkable[name] = smaller
            continue
        if reason in MATCHED_REASONS and matched_bars(rows):
            # the support bars came from the next span (girder bars through the columns)
            # and were checked again with this section: more bars raise the steel ratio,
            # the layers, the probable moments and so the capacity shear Ve (not the
            # deflection, which they reduce)
            reason += MATCHED_NOTE
        if new is None:
            wanted[name] = (section, f"{reason}: no larger size within the limits")
        else:
            wanted[name] = (new, f"grow ({reason})")

    # members of a beam line share the size, unless their lengths differ too much
    # or they are held differently: a cantilever does not pass its depth to the
    # span next to it, nor a span between columns to a cantilever
    by_line: dict[str, list[str]] = {}
    for name in sections:
        if sections[name].is_beam:
            by_line.setdefault(_line(name, lines), []).append(name)
    support = support_kinds(results)
    demands = member_demands(results)
    share = settings.line_demand_share
    directions = directions or {}
    # the cosine of the largest bend; the direction of a beam has no sign
    straight = math.cos(math.radians(min(max(settings.line_max_bend, 0.0), 90.0))) - 1e-9

    def similar(a: str, b: str) -> bool:
        """Whether ``b`` takes the size of ``a``, the member that governs."""
        if a in span_of and span_of[a] == span_of.get(b):
            return True                          # pieces of one span: one size
        if not settings.share_line_sizes:
            return False                         # the engineer's choice: each span its own size
        if a in support and b in support and support[a] != support[b]:
            return False
        if share > 0 and a in demands and b in demands:
            (moment_a, shear_a), (moment_b, shear_b) = demands[a], demands[b]
            if moment_b < share * moment_a or shear_b < share * shear_a:
                return False                     # much less loaded: it keeps its own size
        if a in directions and b in directions:
            (ax, ay), (bx, by) = directions[a], directions[b]
            if abs(ax * bx + ay * by) < straight:
                return False
        la, lb = lengths.get(a, 0.0), lengths.get(b, 0.0)
        top = max(la, lb)
        return top <= 0 or abs(la - lb) / top <= settings.span_similarity

    out: dict[str, tuple[Section, str]] = {}
    for name, (new, reason) in wanted.items():
        if new == sections[name]:
            out[name] = (new, reason)  # reported, no change
            continue
        for other in by_line.get(_line(name, lines), [name]):
            if other != name and not similar(name, other):
                continue
            current = out.get(other, (sections[other], ""))[0]
            if sections[other].family != new.family:
                continue
            bigger = Section(new.family, max(current.width, new.width),
                             max(current.depth, new.depth), current.concrete, current.rebar)
            if bigger != sections[other]:
                out[other] = (bigger, reason if other == name else f"same beam line as {name}")
    # shrink a group only when all its members can shrink to the same size
    for name, smaller in shrinkable.items():
        if name in out:
            continue
        group = [o for o in by_line.get(_line(name, lines), [name]) if similar(name, o)]
        if all(o in shrinkable and shrinkable[o] == smaller for o in group):
            out[name] = (smaller, "shrink (all ratios below the threshold)")
    return out


# =============================================================================
# COLUMN DECISIONS (no ETABS)
# =============================================================================
def _number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(number) else number


def column_needs(rows: pd.DataFrame, joint_ratios: dict | None = None) -> set[str]:
    """What a column's report rows say it needs: "X", "Y" (a side) or "square".

    ``joint_ratios`` ({(end, axis): ratio}) holds the joint shear ratio with the
    size of this column alone. The report gives the ratio of the joint, which the
    smaller of the columns above and below it sets: the larger one is not made
    larger for it.
    """
    from design.criteria import dcr_targets

    needs: set[str] = set()
    text = lambda column: " ".join(rows.get(column, pd.Series(dtype=str)).astype(str)).upper()
    strong_column = max(BCC_REQUIRED, dcr_targets.limit(dcr_targets.COLUMN,
                                                        dcr_targets.STRONG_COLUMN))
    joint_target = dcr_targets.limit(dcr_targets.COLUMN, dcr_targets.JOINT_SHEAR)
    for axis in ("X", "Y"):
        ratios = [_number(v) for v in rows.get(f"BCC_Ratio_{axis}", [])]
        joints = [_number(v) for v in rows.get(f"Joint_Shear_Utilization_{axis}", [])]
        if joint_ratios and "End" in rows.columns:
            joints = [None if ratio is None else min(ratio, joint_ratios.get((end, axis), ratio))
                      for ratio, end in zip(joints, rows["End"].astype(str))]
        if any(r is not None and r < strong_column for r in ratios) or \
                any(u is not None and u > joint_target + 1e-9 for u in joints):
            needs.add(axis)
    if "FAIL" in text("Flexure_Check") or "FAIL" in text("Axial_Check") \
            or "FAIL" in text("Slenderness_Check") \
            or "FAIL" in text("Shear_Check") or "FAIL" in text("SMRF_Dimension_Check") \
            or "NO PASSING BAR COUNT" in text("Design_Status_Reason"):
        needs.add("square")
    rho = [_number(v) for v in rows.get("Reinforcement_Ratio", [])]
    if any(r is not None and r > COLUMN_RHO_LIMIT for r in rho):
        needs.add("square")
    return needs


def column_comfortable(rows: pd.DataFrame, ratio: float) -> bool:
    """A passing column whose ratios all stay below ``ratio`` of the limits, or of
    the target ratios when the engineer set some."""
    from design.criteria import dcr_targets

    checks = {"Flexure_Utilization": dcr_targets.FLEXURE, "Shear_Utilization": dcr_targets.SHEAR,
              "Joint_Shear_Utilization_X": dcr_targets.JOINT_SHEAR,
              "Joint_Shear_Utilization_Y": dcr_targets.JOINT_SHEAR}
    for column, check in checks.items():
        values = [_number(v) for v in rows.get(column, [])]
        allowed = ratio * dcr_targets.limit(dcr_targets.COLUMN, check)
        if any(v is not None and v > allowed for v in values):
            return False
    rho = [_number(v) for v in rows.get("Reinforcement_Ratio", [])]
    if any(r is not None and r > ratio * COLUMN_RHO_LIMIT for r in rho):
        return False
    for axis in ("X", "Y"):
        values = [_number(v) for v in rows.get(f"BCC_Ratio_{axis}", [])]
        required = max(BCC_REQUIRED, dcr_targets.limit(dcr_targets.COLUMN,
                                                       dcr_targets.STRONG_COLUMN))
        if any(v is not None and v < required / ratio for v in values):
            return False
    status = " ".join(rows.get("Column_Design_Status", pd.Series(dtype=str)).astype(str)).upper()
    return "FAIL" not in status


MAX_SIZE_JUMP = 12  # sizes tried above the current one when sizing on the current forces


def growth_sizes(section: Section, settings: LoopSettings, count: int = MAX_SIZE_JUMP
                 ) -> list[Section]:
    """The next ``count`` "square" sizes above ``section``, smallest first."""
    out: list[Section] = []
    current = section
    while len(out) < count:
        current = grow_column(current, "square", settings.ranges, settings.limits)
        if current is None:
            break
        out.append(current)
    return out


def confirm_sections(found: ModelSections, title: str) -> bool:
    """Show what the loop found for the sections it does not know by name.

    Nothing is shown for a model whose sections all carry the setup names.
    False when the user stops.
    """
    if not found.foreign:
        return True
    from utilities._gui_helpers import select_option

    labels = {"G": "girders (frame into a column)", "B": "beams (on other beams)",
              "FTB": "tie beams (bottom-most level)", "CR": "rectangular columns",
              "C": "circular columns"}
    lines = [f"{len(found.foreign)} sections are not named as sdt setup names them. Their size "
             "and materials are read from ETABS. The members are grouped as:", ""]
    lines += [f"  {count} {labels.get(family, family)}"
              for family, count in sorted(found.families().items())]
    lines += ["", "A new size is created under the setup name (for example "
              "G_300X500_C04_G60), with the materials and cover of the section it replaces and "
              "no stiffness modifiers."]
    if found.skipped:
        lines += ["", "Not resized:"] + [f"  {name}: {why}"
                                         for name, why in sorted(found.skipped.items())[:8]]
    if found.modified:
        lines += ["", "These sections carry stiffness modifiers; a new size has none, so "
                  "resizing such a member changes its stiffness: "
                  + ", ".join(found.modified[:8])]
    return select_option(title, "\n".join(lines), ["Continue", "Stop"]) == "Continue"


def joint_min_side(settings: LoopSettings) -> float:
    """The smallest column side the beam bars through a joint allow: 20 bar
    diameters (NSCP 418.8.2.3; ACI 18.8.2.3). Zero without seismic design."""
    from design.criteria.code_config import CODE

    if not settings.smrf:
        return 0.0
    return CODE.column_seismic.joint_bar_diameter_multiple * float(
        settings.beam_bars.get("dm", 0.0))


def column_actions(report: pd.DataFrame, sections: dict[str, Section], angles: dict[str, float],
                   above: dict[str, str], grown: set[str], settings: LoopSettings,
                   allow_shrink: bool = True, sizer=None, joint_ratios: dict | None = None
                   ) -> dict[str, tuple[Section, str]]:
    """New sizes for the columns, then lower columns at least the size of the one above.

    The joint results are given per column axis: "X" for the beams along the
    column width (local 3) and "Y" for those along its depth (local 2), as the
    column report has them. A joint or beam-column strength failure in Y
    therefore grows the depth, the side the joint is measured along, and in X
    the width, whatever the rotation of the column (``angles`` is not needed).

    A column is not made smaller than 20 bar diameters of the beam bars (ACI
    18.8.2.3): below that the joint fails its dimension rule, the column grows
    again and, having grown, is never made smaller.

    ``sizer(member, sizes)`` (optional) returns the index of the first size of
    ``sizes`` that passes the member checks on the forces of the current analysis,
    or None. With it, a column that fails flexure, axial load, the steel limit or
    shear goes straight to that size in one iteration instead of one size per
    analysis; the next analysis then only confirms it. When no size passes the
    column grows one size and the reason names the check that stopped the
    largest size tried (``sizer.why``, when the sizer keeps it): a check that
    no size passes is often one that a larger section does not help, and the
    largest size would then be the worst answer.

    ``joint_ratios`` (optional, ``{column: {(end, axis): ratio}}``): see ``column_needs``.
    """
    from design.concrete.columns.report import without_attrs

    report = without_attrs(report)      # sliced per column: see without_attrs
    out: dict[str, tuple[Section, str]] = {}
    for name, rows in report.groupby(report["UniqueName"].astype(str)):
        section = sections.get(name)
        if section is None or section.is_beam:
            continue
        needs = column_needs(rows, (joint_ratios or {}).get(name))
        if needs:
            if "square" in needs or needs == {"X", "Y"}:
                new = grow_column(section, "square", settings.ranges, settings.limits)
                reason = "grow (" + ", ".join(sorted(needs)) + ")"
                if sizer is not None and "square" in needs and new is not None:
                    sizes = growth_sizes(section, settings)
                    index = sizer(name, sizes)
                    if index is not None:
                        new = sizes[index]
                        reason += f"; {new.width}x{new.depth} is the first size that passes " \
                                  "on the current forces"
                    elif sizes:
                        why = getattr(sizer, "why", {}).get(name)
                        reason += (f"; no size up to {sizes[-1].width}x{sizes[-1].depth} passes "
                                   "on the current forces" + (f" ({why})" if why else "")
                                   + ": one size larger")
            else:
                axis = next(iter(needs))
                along_depth = axis == "Y"  # Y: the beams run along the depth (local 2)
                new = grow_column(section, "side", settings.ranges, settings.limits, along_depth)
                side = "depth" if along_depth else "width"
                reason = f"grow the {side} (joint / beam-column strength in {axis})"
            out[name] = (new or section,
                         reason if new else reason + ": no larger size within the limits")
        elif allow_shrink and name not in grown and column_comfortable(rows,
                                                                       settings.downsize_ratio):
            smaller = shrink_column(section, settings.ranges, joint_min_side(settings),
                                    settings.limits.column_max_ratio)
            if smaller is not None:
                out[name] = (smaller, "shrink (all ratios below the threshold)")

    # A column is never smaller than the one above it. ``above`` maps each
    # column to the column standing on it; walk down from every top column.
    lower_of = {upper: lower for lower, upper in above.items()}
    for start in [c for c in sections if not sections[c].is_beam and c not in above]:
        current = start
        while current in lower_of:
            lower = lower_of[current]
            upper_size = out.get(current, (sections[current], ""))[0]
            lower_size = out.get(lower, (sections[lower], ""))[0]
            if upper_size.circular != lower_size.circular:
                current = lower
                continue
            width = max(upper_size.width, lower_size.width)
            depth = max(upper_size.depth, lower_size.depth)
            if (width, depth) != (lower_size.width, lower_size.depth):
                bigger = Section(lower_size.family, width, depth, lower_size.concrete,
                                 lower_size.rebar, lower_size.circular)
                own = out.get(lower, (None, ""))[1]
                reason = f"not smaller than {current} above"
                out[lower] = (bigger, f"{own}; {reason}" if own else reason)
            current = lower
    return {name: action for name, action in out.items() if action[0] != sections[name]
            or "no larger size" in action[1]}


# =============================================================================
# THE LOOP (ETABS and the design tables)
# =============================================================================
class Workbench:
    """The working copy in ETABS and its design tables, with the steps of one iteration."""

    def __init__(self, connector, settings: LoopSettings, log_path: str, progress=None):
        self.connector, self.settings = connector, settings
        self.tables: dict[str, pd.DataFrame] = {}
        self.model = connector.sap_model
        self.log_path = log_path
        self.progress = progress or (lambda text: None)
        self.existing_sections: set[str] | None = None
        self.column_geometry: dict = {}      # lu and k per column, from the last column design
        self.foundation_columns: set[str] = set()
        self.verbose = True                  # the log lines are also printed in the terminal
        self.original_spectrum = self._spectrum_loads()
        self.stage = ""      # round, iteration and phase, shown in the loading window
        self.last = ""       # results of the last iteration

    def show(self, step: str, detail: str = "") -> None:
        """Update the loading window: where the loop is, the step and its detail."""
        lines = [self.stage, step] + ([detail] if detail else []) + (
            [self.last] if self.last else [])
        self.progress("\n".join(line for line in lines if line))

    # ---- log ----
    def log(self, text: str = "") -> None:
        """Write a line to the log file and, with ``verbose``, to the terminal."""
        if getattr(self, "verbose", True):
            print(text, flush=True)
        with open(self.log_path, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")

    # ---- model data ----
    def _table(self, name: str) -> pd.DataFrame:
        tables = self.model.DatabaseTables
        tables.SetLoadCasesSelectedForDisplay([])
        tables.SetLoadCombinationsSelectedForDisplay([])
        return self.connector._read_database_table(name)

    def members(self) -> tuple[list[str], list[str]]:
        beams = self._table("Beam Object Connectivity")["UniqueName"].astype(str)
        columns = self._table("Column Object Connectivity")["UniqueName"].astype(str)
        from etabs_api.workflows.analysis_forces import designed_names

        beams, columns = designed_names(self.connector, beams), designed_names(self.connector,
                                                                                columns)
        if self.settings.design_group:      # only the frames of the group are designed
            from design.concrete.workflow import group_frames

            wanted = set(group_frames(self.model, self.settings.design_group))
            beams = [b for b in beams if b in wanted]
            columns = [c for c in columns if c in wanted]
        return beams, columns

    def sections(self) -> dict[str, Section]:
        """The section of every member; read from ETABS where the name does not say it."""
        found = read_model_sections(self.connector)
        self.model_sections = found
        # the materials and covers of the sections being replaced stay known
        # after their members have moved to setup-named sections
        self.materials = {**found.materials, **getattr(self, "materials", {})}
        self.covers = {**getattr(self, "covers", {}), **found.covers}
        return found.sections

    def lines(self) -> dict[str, str]:
        """Beam line of every beam, from the extracted connectivity."""
        table = self.tables.get("CONNECTIVITY")
        if table is None or "Line" not in getattr(table, "columns", ()):
            return {}
        return {str(name): str(line) for name, line in zip(table["UniqueName"], table["Line"])
                if line is not None and str(line) != "nan"}

    def load_path(self) -> dict:
        """What holds each beam end, read from the diagrams of the first analysis
        of the loop and kept: read again after every resizing, a stiffer member
        attracts more load and the classification and the sizes chase each other."""
        if getattr(self, "_load_path", None) is None:
            from design.concrete.beams.design import load_path_pushes

            self._load_path = load_path_pushes(self.tables, self.settings.gravity_combo)
        return self._load_path

    def lengths(self) -> dict[str, float]:
        table = self._table("Beam Object Connectivity")
        return dict(zip(table["UniqueName"].astype(str), pd.to_numeric(table["Length"])))

    def directions(self) -> dict[str, tuple[float, float]]:
        """Unit direction in plan of every beam, from the extracted connectivity
        and joint coordinates. Empty when the coordinates are not there."""
        return beam_directions(self.tables.get("CONNECTIVITY"), self.tables.get("POINTS"))

    def member_stories(self) -> tuple[dict[str, str], dict[str, str]]:
        """The story of every column and of every beam."""
        def stories(table: str) -> dict[str, str]:
            rows = self._table(table)
            return dict(zip(rows["UniqueName"].astype(str), rows["Story"].astype(str)))

        return stories("Column Object Connectivity"), stories("Beam Object Connectivity")

    def story_names(self) -> list[str]:
        """The stories of the model, the lowest first (the base left out)."""
        from etabs_api.core.helpers import as_list

        return [str(n) for n in as_list(self.model.Story.GetStories()[1])][1:]

    def drift_excess(self) -> dict:
        """Run sdt drift on the current sizes (it restores the model) and return the
        stories over their limit: (story, direction) -> (drift / limit, combination,
        level)."""
        from etabs_api.workflows.drift_check import drift_excess, run_drift, stiffness_levels

        options = self.settings.drift_options
        self.show("Drift check", "every stiffness level")
        report = run_drift(self.connector, options.reference, options.wind_denominator,
                           levels=stiffness_levels(options.service_factor),
                           progress=lambda text: self.show("Drift check", text),
                           seismic=options.seismic, combos=options.combos,
                           drift_cases=options.drift_cases, r_factor=options.r_factor,
                           cases=options.cases)
        return drift_excess(report, options.drift_cases)

    # ---- walls ----
    def design_walls(self) -> list:
        """Design every wall on the current analysis (sdt walls, without dialogs)."""
        from etabs_api.workflows import wall_piers
        from etabs_api.workflows.wall_design import design_walls

        panels, stories = wall_piers.read_wall_panels(self.connector)
        walls = wall_piers.plan_walls(panels, stories)
        self.walls = walls
        designs, self.wall_inputs = design_walls(
            self.connector, walls, self.settings.wall_kinds, self.settings.wall_values,
            self.settings.wall_strength, lambda text: self.show("Wall design", text))
        return designs

    def story_heights(self) -> dict[str, float]:
        from etabs_api.core.helpers import as_list

        got = self.model.Story.GetStories()
        return dict(zip((str(n) for n in as_list(got[1])), (float(h) for h in as_list(got[3]))))

    def apply_wall_thickness(self, actions: dict) -> list[Change]:
        """Give the panels of each leg the wall section of its new thickness, made from
        the one it has (same concrete and shell type) when it is not in the model."""
        if self.model.GetModelIsLocked():
            self.model.SetModelIsLocked(False)
        changes = []
        for (label, story), (thickness, reason, panels) in sorted(actions.items()):
            for panel in panels:
                old = str(self.model.AreaObj.GetProperty(panel, "")[0])
                new = wall_section_name(old, thickness)
                ensure_wall_section(self.model, old, new, thickness)
                if self.model.AreaObj.SetProperty(panel, new) == 0:
                    changes.append(Change(panel, old, new, reason))
            self.log(f"  {label} {story}: {thickness:.0f} mm  ({reason})")
        save_model(self.model)
        return changes

    def angles(self, columns: list[str]) -> dict[str, float]:
        return {name: float(self.model.FrameObj.GetLocalAxes(name, 0.0, False)[0])
                for name in columns}

    def above(self) -> dict[str, str]:
        from etabs_api.workflows.analysis_forces import columns_above

        return columns_above(self.connector)

    # ---- response spectrum ----
    def _spectrum_loads(self) -> dict[str, tuple]:
        """The spectrum loads, with every scale factor at its base value g I / R (from the
        model's seismic patterns), so each iteration scales from the unscaled spectrum
        and not from factors an earlier sdt analyze left in the model."""
        from etabs_api.core.helpers import as_list
        from etabs_api.workflows.model_analysis import spectrum_cases

        api = self.model.LoadCases.ResponseSpectrum
        base = self._base_scale()
        out = {}
        for case in spectrum_cases(self.connector):
            count, directions, functions, scales, systems, angles = api.GetLoads(case)[:6]
            if base is not None:
                scales = [base] * len(as_list(scales))
            out[case] = (count, directions, functions, scales, systems, angles)
        return out

    def _base_scale(self) -> float | None:
        """g I / R of the strength seismic patterns, or None when they cannot be read."""
        from etabs_api.workflows.model_analysis import base_spectrum_scale

        return base_spectrum_scale(self.connector)

    def _restore_spectrum(self) -> None:
        from etabs_api.core.helpers import as_list

        api = self.model.LoadCases.ResponseSpectrum
        for case, loads in self.original_spectrum.items():
            count, directions, functions, scales, systems, angles = loads
            api.SetLoads(case, count, as_list(directions), as_list(functions), as_list(scales),
                         as_list(systems), as_list(angles))

    # ---- steps ----
    def analyze(self):
        from etabs_api.workflows.model_analysis import analyze_model

        self.show("Analysis and response spectrum scaling")
        if self.model.GetModelIsLocked():
            self.model.SetModelIsLocked(False)
        self._restore_spectrum()
        report = analyze_model(self.connector, self.settings.zone_factor, self.settings.ct,
                               progress=lambda text: self.show("Analysis", text))
        self.last_analysis = report      # the full project report shows it
        for item in report.scaling:
            self.log(f"  {item.direction}: static {item.static_shear / 1e3:,.0f} kN, "
                     f"{item.spectrum_case} x {item.factor:.3f}")
        for m in report.minimum_scaling:
            if m.factor > 1.0:
                self.log(f"  {m.case}: scaled x {m.factor:.3f} to the zone 4 minimum "
                         f"(V/W {m.minimum:.4f}, Nv {m.nv:g})")
        if report.governing_period:
            self.log("  periods: " + ", ".join(
                f"{d} {t:.3f} s" for d, t in report.governing_period.items()))
        return report

    def extract(self) -> None:
        from design.concrete.workflow import extract

        self.show("Extraction", "forces, service loads, frame data, connectivity")
        beams, columns = self.members()
        self.tables, notes = extract(self.connector, self.settings.combos,
                                     self.settings.force_options, beams + columns,
                                     deflection_roles=self.settings.deflection_roles)
        for note in notes:
            self.log("  " + note)

    def design_beams(self) -> pd.DataFrame:
        from design.concrete.beams.design import design_beams

        def beam_progress(detail: str) -> None:
            self.show("Beam design", str(detail))

        beam_progress("starting")
        return design_beams(self.tables, self.settings.smrf, self.settings.gravity_combo,
                            self.settings.beam_bars, self.settings.long_limit,
                            progress=beam_progress,
                            earth_cover_stories=self.settings.beam_earth_cover_stories,
                            carrier_depth=self.settings.carrier_depth,
                            compatibility_torsion=self.settings.compatibility_torsion,
                            office_bar_spacing=self.settings.office_bar_spacing,
                            exempt_short_spans=self.settings.exempt_short_spans,
                            deflection_stages=self.settings.deflection_stages,
                            load_path=self.load_path(),
                            deflection_flanges=self.settings.deflection_flanges,
                            girder_continuity=self.settings.girder_continuity)

    def design_columns(self, beams: pd.DataFrame) -> pd.DataFrame:
        from design.concrete.columns.design import design_columns

        def column_progress(detail: str) -> None:
            self.show("Column design", str(detail))

        column_progress("starting")
        bars = self.settings.column_bars
        report, self.column_groups, _ = design_columns(
            self.tables, beams, self.settings.smrf, bars["dmain"], bars["dties"],
            bars["cover"], progress=column_progress,
            continuous_vertical_bars=self.settings.continuous_bars,
            bottom_story_cover=self.settings.bottom_cover,
            check_top_level=self.settings.check_top_level,
            check_foundation_level=self.settings.check_foundation_level,
            base_moment=self.settings.base_moment)
        self.column_geometry = report.attrs.get("slenderness_geometry", {})
        self.foundation_columns = set(report.attrs.get("foundation_columns", []))
        # the columns designed for the analysis shear, and what Ve was worked out with
        self.no_capacity_shear = self.foundation_columns | set(report.attrs.get("top_columns", []))
        self.clear_heights = dict(report.attrs.get("clear_heights", {}))
        self.beam_moment_limits = dict(report.attrs.get("beam_moment_limits", {}))
        # the joint shear ratio with each column's own size, where the sizes differ at a joint
        self.joint_ratios = dict(report.attrs.get("joint_ratios", {}))
        return report

    def column_sizer(self):
        """``sizer`` for column_actions: the member checks of each trial size on the
        forces of the last analysis (column_size_passes), without ETABS."""
        from design.concrete.columns.sizing import column_size_passes

        frame = self.tables.get("FRAME DATA")
        loads = self.tables.get("FACTORED LOADS")
        if frame is None or loads is None or frame.empty or loads.empty:
            return None
        rows = {str(name): row for name, row in zip(frame["UniqueName"].astype(str),
                                                     (r for _, r in frame.iterrows()))}
        forces = {str(name): group for name, group in loads.groupby(
            loads["UniqueName"].astype(str))}
        bars = self.settings.column_bars

        why: dict[str, str] = {}      # what stopped the largest size tried, per column

        def sizer(member: str, sizes: list[Section]) -> int | None:
            if member not in rows or member not in forces:
                return None
            for index, size in enumerate(sizes):
                row = rows[member].copy()
                if size.circular:
                    row["Diameter"] = float(size.depth)
                else:
                    row["Width"], row["Depth"] = float(size.width), float(size.depth)
                self.show("Column sizing on the current forces", f"{member}: {size.name}")
                passes, reason = column_size_passes(
                    row, forces[member], bars["dmain"], bars["dties"], bars["cover"],
                    self.settings.smrf, getattr(self, "column_geometry", {}).get(member),
                    capacity_design=member not in (
                        getattr(self, "no_capacity_shear", None)
                        or getattr(self, "foundation_columns", ())),
                    clear_height=getattr(self, "clear_heights", {}).get(member),
                    beam_moment_limits=getattr(self, "beam_moment_limits", {}).get(member))
                if passes:
                    why.pop(member, None)
                    return index
                why[member] = reason
            return None

        sizer.why = why
        return sizer

    def apply(self, actions: dict[str, tuple[Section, str]], current: dict[str, Section],
              grown: set[str]) -> list[Change]:
        from etabs_api.workflows.sections import assign_section, ensure_section

        if self.existing_sections is None:
            table = self._table("Frame Section Property Definitions - Summary")
            self.existing_sections = set(table["Name"].astype(str))
        self.show("Resizing", f"{len(actions)} members to change")
        if self.model.GetModelIsLocked():
            self.model.SetModelIsLocked(False)
        changes = []
        for name, (section, reason) in sorted(actions.items()):
            old = current[name]
            if section == old:
                self.log(f"  {name}: {old.name} - {reason}")
                continue
            if not ensure_section(self.model, section, self.existing_sections,
                                  getattr(self, "materials", {}),
                                  getattr(self, "covers", {}).get(name)):
                self.log(f"  {name}: could not create {section.name}")
                continue
            if assign_section(self.model, name, section):
                found = getattr(self, "model_sections", None)
                was = found.actual.get(name, old.name) if found is not None else old.name
                changes.append(Change(name, was, section.name, reason))
                if section.area > old.area:
                    grown.add(name)
                self.log(f"  {name}: {was} -> {section.name}  ({reason})")
        save_model(self.model)
        return changes


MAX_SHEAR_GROWTHS = 3   # times a beam is made larger for shear before the loop gives up on it
SHEAR_REASONS = ("grow (shear spacing)", "grow (failed)")


def stop_runaway_growth(actions: dict, sections: dict, shear_growths: dict[str, int]) -> list[str]:
    """Stop enlarging beams that keep failing in shear however large they get.

    The capacity shear of a frame beam comes from its own probable moments, so
    a larger beam with more bars can need more shear, not less: a short span
    is the usual cause. After ``MAX_SHEAR_GROWTHS`` enlargements for shear a
    beam keeps its size and is reported; so are the beams that only followed
    it along its line. ``actions`` is changed in place; returns the stopped beams.
    """
    stopped = []
    for name, (new, reason) in list(actions.items()):
        if reason.replace(MATCHED_NOTE, "") not in SHEAR_REASONS or new == sections.get(name):
            continue
        shear_growths[name] = shear_growths.get(name, 0) + 1
        if shear_growths[name] > MAX_SHEAR_GROWTHS:
            actions[name] = (sections[name], f"made larger {MAX_SHEAR_GROWTHS} times for shear "
                             "and still fails: a larger section does not help (the capacity "
                             "shear grows with it); check the span and the bars")
            stopped.append(name)
    for name, (new, reason) in list(actions.items()):
        if any(reason == f"same beam line as {leader}" for leader in stopped):
            del actions[name]
    return stopped


MIN_SHEAR_GAIN = 0.05   # a larger column must bring its shear ratio down by this much


def column_fails_shear_only(rows: pd.DataFrame) -> bool:
    """A column whose only failing member check is its shear (see ``column_needs``)."""
    def text(column: str) -> str:
        return " ".join(rows.get(column, pd.Series(dtype=str)).astype(str)).upper()

    if "FAIL" not in text("Shear_Check"):
        return False
    if any("FAIL" in text(column) for column in ("Flexure_Check", "Axial_Check",
                                                 "Slenderness_Check", "SMRF_Dimension_Check")):
        return False
    if "NO PASSING BAR COUNT" in text("Design_Status_Reason"):
        return False
    rho = [_number(v) for v in rows.get("Reinforcement_Ratio", [])]
    return not any(r is not None and r > COLUMN_RHO_LIMIT for r in rho)


def stop_unhelped_column_growth(actions: dict, sections: dict, report: pd.DataFrame,
                                ratios: dict[str, float]) -> list[str]:
    """Stop enlarging columns whose shear does not come down as they grow.

    The capacity shear Ve of a special moment frame column comes from its own
    probable moments, which grow with the section and its bars: a larger
    column can need more shear, not less (a short clear height is the usual
    cause). A column that fails in shear alone, was made larger for it, and
    whose shear ratio came down by less than ``MIN_SHEAR_GAIN`` keeps its size
    and is reported; a column below it that only followed it keeps its own.
    ``ratios`` holds the ratio each such column had when it was last made
    larger; ``actions`` is changed in place. Returns the stopped columns.
    """
    if report is None or report.empty or "Shear_Utilization" not in report.columns:
        return []
    from design.concrete.columns.report import without_attrs

    report = without_attrs(report)      # sliced per column: see without_attrs
    names = report["UniqueName"].astype(str)
    now = pd.to_numeric(report["Shear_Utilization"], errors="coerce").groupby(names).max()
    groups = dict(tuple(report.groupby(names)))
    stopped = []
    for name, (new, reason) in list(actions.items()):
        current = sections.get(name)
        if current is None or current.is_beam or new == current or new.area <= current.area:
            continue
        if not reason.startswith("grow (") or name not in groups \
                or not column_fails_shear_only(groups[name]):
            continue
        ratio, before = float(now.get(name, float("nan"))), ratios.get(name)
        if before is not None and ratio == ratio and ratio > before * (1.0 - MIN_SHEAR_GAIN):
            actions[name] = (current, f"shear ratio {ratio:.2f} was {before:.2f} before it was "
                             "made larger for shear and still fails: a larger section does not "
                             "help (the capacity shear Ve grows with the section); check the "
                             "clear height and the beams at its joints")
            stopped.append(name)
        elif ratio == ratio:
            ratios[name] = ratio
    for name, (new, reason) in list(actions.items()):
        if any(reason == f"not smaller than {leader} above" for leader in stopped):
            del actions[name]
    return stopped


DEFLECTION_REASON = "grow (deflection)"
MIN_DEFLECTION_GAIN = 0.05   # a larger beam must bring its deflection ratio down by this much


def least_deflection_ratio(ratio: float, support: float, section: Section, limits) -> float:
    """The deflection ratio a beam could reach at the largest size allowed, at best.

    The part that comes from the rotation of its support stays (``support``);
    the rest is the bending of the span, which falls with the stiffness b h^3
    of the section. Cracking, the heavier section and the forces a stiffer
    beam attracts are left out, and all of them make the real value larger:
    a beam whose best value is over its limit cannot pass at any size.
    """
    support = min(max(support, 0.0), ratio)
    largest = max(limits.beam_max_width, section.width) * max(limits.beam_max_depth,
                                                              section.depth) ** 3
    stiffness = section.width * section.depth ** 3
    return support + (ratio - support) * (stiffness / largest if largest > 0 else 1.0)


def stop_unhelped_deflection_growth(actions: dict, sections: dict, results: pd.DataFrame,
                                    ratios: dict[str, float], limits=None) -> list[str]:
    """Stop enlarging beams for a deflection that no size can bring under its limit.

    Asked before a beam is made larger, with ``limits`` (the largest beam
    size): can any size pass? Not when the rotation of its support alone
    gives more than the limit, and not when the bending part, at the largest
    size allowed, still leaves it over (``least_deflection_ratio``). Such a
    beam keeps its size and is reported at once, with the part that comes
    from its support.

    Asked after it was made larger: did it help? A deflection that the beam's
    own stiffness governs falls by a quarter or more for each step of depth.
    One that came down by less than ``MIN_DEFLECTION_GAIN`` comes from
    elsewhere: the movement of what carries the beam.

    The beams that only followed a stopped beam along its line keep their
    size too. ``ratios`` holds the ratio each beam had when it was last made
    larger; ``actions`` is changed in place. Returns the stopped beams.
    """
    if results is None or results.empty or "Defl_ratio" not in results.columns:
        return []
    from design.criteria import dcr_targets

    names = results["UniqueName"].astype(str)
    now = pd.to_numeric(results["Defl_ratio"], errors="coerce").groupby(names).max()
    from_support = (pd.to_numeric(results["Defl_support_ratio"], errors="coerce").groupby(
        names).max() if "Defl_support_ratio" in results.columns else pd.Series(dtype=float))
    status = results.groupby(names)["SupportStatus"].first() \
        if "SupportStatus" in results.columns else pd.Series(dtype=str)
    stopped = []
    for name, (new, reason) in list(actions.items()):
        if reason.replace(MATCHED_NOTE, "") != DEFLECTION_REASON or new == sections.get(name):
            continue
        ratio = float(now.get(name, float("nan")))
        before = ratios.get(name)
        support = float(from_support.get(name, 0.0))
        support = 0.0 if support != support else support
        target = dcr_targets.limit(dcr_targets.beam_type(status.get(name, "")),
                                   dcr_targets.DEFLECTION)
        if limits is not None and ratio == ratio and name in sections:
            best = least_deflection_ratio(ratio, support, sections[name], limits)
            if best > target + 1e-9:
                part = (f", of which {support:.2f} from the rotation of its support alone"
                        if support > 0.005 else "")
                actions[name] = (sections[name], f"deflection ratio {ratio:.2f}{part}: at the "
                                 f"largest size allowed it would still be {best:.2f} at best, "
                                 f"over {target:.2f}: a larger section does not help (no size "
                                 "passes); check the framing and the support, not the size")
                stopped.append(name)
                continue
        if before is not None and ratio == ratio and ratio > before * (1.0 - MIN_DEFLECTION_GAIN):
            actions[name] = (sections[name], f"deflection ratio {ratio:.2f} was {before:.2f} "
                             "before it was made larger: a larger section does not help "
                             "(the rotation or the movement of its support governs); check "
                             "the framing, not the size")
            stopped.append(name)
        elif ratio == ratio:
            ratios[name] = ratio
    for name, (new, reason) in list(actions.items()):
        if any(reason == f"same beam line as {leader}" for leader in stopped):
            del actions[name]
    return stopped


STUCK_KINDS = (
    ("no larger size within the limits", "at the largest size allowed"),
    ("for shear and still fails", "shear: the capacity shear grows with the section"),
    ("a larger section does not help", "deflection: the support rotates or moves"),
)


def not_fixed_by_size(actions: dict, sections: dict) -> dict[str, str]:
    """The members of ``actions`` that keep their size although they fail, with why:
    at the largest size allowed, or stopped because growing did not help."""
    return {name: reason for name, (new, reason) in actions.items()
            if new == sections.get(name) and any(key in reason for key, _ in STUCK_KINDS)}


def stuck_by_kind(stuck: dict[str, str]) -> dict[str, list[str]]:
    """{what stops them: the members}, in the order of ``STUCK_KINDS``."""
    out: dict[str, list[str]] = {}
    for key, kind in STUCK_KINDS:
        names = sorted((name for name, reason in stuck.items() if key in reason
                        and not any(name in found for found in out.values())), key=natural_key)
        if names:
            out[kind] = names
    return out


DRIFT_REASON = "grow for drift"


def along_depth_for(direction: str, angle: float) -> bool:
    """Whether the depth of a column (along its local 2 axis, at ``angle`` degrees
    from global X) is the side along the global ``direction`` X or Y."""
    c, s = abs(math.cos(math.radians(angle))), abs(math.sin(math.radians(angle)))
    return c >= s if direction == "X" else s > c


def runs_along(vector: tuple[float, float] | None, direction: str | None) -> bool:
    """Whether a beam of plan direction ``vector`` runs along global X or Y."""
    if vector is None or direction is None:
        return True
    dx, dy = abs(vector[0]), abs(vector[1])
    return dx >= dy if direction == "X" else dy > dx


def drift_actions(excess: dict, sections: dict[str, Section], column_story: dict[str, str],
                  beam_story: dict[str, str], stories: list[str], angles: dict[str, float],
                  directions: dict[str, tuple[float, float]], settings: LoopSettings
                  ) -> tuple[dict[str, tuple[Section, str]], list[str]]:
    """One size step for the members that carry the drift of each failing story:

    * the columns of the story, the side along the drift direction (both sides
      where the story fails both ways, or the direction is not known);
    * the girders along that direction at the floor above the story and at the
      floor below it, one depth deeper.

    ``excess`` is ``drift_check.drift_excess``: (story, direction) -> (drift /
    limit, combination, level). ``stories`` are the story names, the lowest
    first. Returns the actions and the members that are at their largest size.
    """
    actions: dict[str, tuple[Section, str]] = {}
    at_largest: list[str] = []
    below = {story: stories[i - 1] if i else None for i, story in enumerate(stories)}
    for (story, direction), (over, combo, _) in sorted(excess.items(), key=lambda x: -x[1][0]):
        # a story failing both ways (or a direction not known) grows its columns square
        both = {d for (st, d) in excess if st == story} >= {"X", "Y"} or direction is None
        reason = (f"{DRIFT_REASON} ({story}"
                  + (f" {direction}" if direction else "") + f", {over:.2f} of the limit)")
        column_reason = (f"{DRIFT_REASON} ({story} X and Y, {over:.2f} of the limit)"
                         if both and direction else reason)
        for name, at in column_story.items():
            section = sections.get(name)
            if at != story or section is None or section.is_beam or name in actions:
                continue
            if both or section.circular:
                new = grow_column(section, "square", settings.ranges, settings.limits)
            else:
                new = grow_column(section, "side", settings.ranges, settings.limits,
                                  along_depth_for(direction, angles.get(name, 0.0)))
            if new is None:
                at_largest.append(name)
            else:
                actions[name] = (new, column_reason)
        floors = {story, below.get(story)} - {None}
        for name, at in beam_story.items():
            section = sections.get(name)
            if (at not in floors or section is None or section.family != "G"
                    or name in actions or not runs_along(directions.get(name), direction)):
                continue
            new = grow_beam(section, "depth", settings.ranges, settings.limits)
            if new is None:
                at_largest.append(name)
            else:
                actions[name] = (new, reason)
    return actions, sorted(set(at_largest))


WALL_STEP = 50.0   # mm: a wall leg grows by this much
_WALL_NAME = re.compile(r"^(SW)_(\d+)_(.+)$", re.IGNORECASE)


def wall_section_name(old: str, thickness: float) -> str:
    """The setup name of a wall section of ``thickness`` (SW_<t>_<concrete>_<rebar>),
    from the name it replaces; another name gets the thickness added."""
    match = _WALL_NAME.match(old)
    if match:
        return f"{match.group(1).upper()}_{thickness:.0f}_{match.group(3)}"
    return f"{old}_T{thickness:.0f}"


def ensure_wall_section(model, old: str, new: str, thickness: float) -> None:
    """Create the wall section ``new`` as a copy of ``old`` with another thickness."""
    from etabs_api.core.helpers import as_list

    names = {str(n) for n in as_list(model.PropArea.GetNameList(0, [])[1])}
    if new in names:
        return
    got = model.PropArea.GetWall(old, 0, 0, "", 0.0, 0, "", "")
    wall_type, shell, material = int(got[0]), int(got[1]), str(got[2])
    model.PropArea.SetWall(new, wall_type, shell, material, float(thickness))


def wall_thickness_actions(designs, story_heights: dict[str, float], largest: float
                           ) -> tuple[dict[tuple[str, str], tuple[float, str, list[str]]],
                                      list[str]]:
    """The legs to thicken, (leg label, story) -> (new thickness, reason, its panels),
    and the legs that would go past ``largest``. Walls are never made thinner.

    A leg grows WALL_STEP when its shear is over the limit of 418.10.4.4 / 411.5.4.3,
    and every leg of the wall at that story when axial load and bending fail even
    with the closest bars. Where special boundary elements are needed, the legs are
    at least hu / 16 thick (418.10.6.4(b)), and at least 300 mm when c / lw ≥ 3/8
    in a wall with hw / lw ≥ 2 (418.10.6.4(c)); rounded up to WALL_STEP.
    """
    actions: dict[tuple[str, str], tuple[float, str, list[str]]] = {}
    at_largest: list[str] = []
    for wall, special, legs, d in designs:
        flexure = any(problem.startswith("axial load and bending") for problem in d.problems)
        needed = [b for b in d.boundary if b.get("needed")]
        least = 0.0
        if special and needed:
            least = story_heights.get(d.story, 0.0) / 16.0
            if any(b["lw"] > 0 and b["c"] / b["lw"] >= 3.0 / 8.0 and d.hw / b["lw"] >= 2.0
                   for b in needed):
                least = max(least, 300.0)
        for leg in legs:
            reasons = []
            target = leg.thickness
            if flexure:
                target, reasons = leg.thickness + WALL_STEP, ["axial load and bending"]
            if any(problem.startswith(f"{leg.label}:") for problem in d.problems):
                target = max(target, leg.thickness + WALL_STEP)
                reasons.append("shear limit")
            if least > target:
                target = least
                reasons.append(f"boundary element width {least:.0f} mm (418.10.6.4)")
            target = math.ceil(target / WALL_STEP - 1e-9) * WALL_STEP
            if target <= leg.thickness + 1e-6:
                continue
            if target > largest + 1e-6:
                at_largest.append(f"{leg.label} {d.story}")
                continue
            actions[(leg.label, d.story)] = (target, "grow wall (" + ", ".join(reasons) + ")",
                                             [p.name for p in leg.panels])
    return actions, sorted(set(at_largest))


def run_design_loop(bench: Workbench) -> dict:
    """The loop. Returns a summary: status, iterations, changes and what still fails."""
    settings = bench.settings
    grown: set[str] = set()
    shear_growths: dict[str, int] = {}
    deflection_ratios: dict[str, float] = {}
    column_shear_ratios: dict[str, float] = {}
    stuck: dict[str, str] = {}      # members a larger size does not fix, with the reason
    all_changes: list[Change] = []
    iteration = 0
    status = "not converged"
    seismic = settings.smrf
    beams, report = pd.DataFrame(), None
    # The designs of an iteration that changed no section: the model is still the one
    # they were made on, so the next iteration takes them and does not analyse again.
    unchanged: tuple | None = None

    def step(label: str, columns: bool, allow_shrink: bool):
        nonlocal iteration, unchanged
        iteration += 1
        bench.stage = f"Round {round_number} - Iteration {iteration}: {label}"
        bench.log("")
        bench.log(f"=== Iteration {iteration}: {label} ===")
        start = time.time()
        spent: dict[str, float] = {}     # seconds of each part of the iteration, for the log

        def timed(part: str, work):
            began = time.time()
            result = work()
            spent[part] = spent.get(part, 0.0) + time.time() - began
            return result

        if unchanged is None:
            timed("analysis", bench.analyze)
            timed("reading the results", bench.extract)
            beam_table, column_report = timed("beam design", bench.design_beams), None
        else:
            beam_table, column_report = unchanged
            bench.log("  no section changed in the last iteration: its analysis and its "
                      "design are those of this model, and are used as they are")
        if not columns:
            column_report = None
        elif column_report is None:
            column_report = timed("column design", lambda: bench.design_columns(beam_table))
        sections = bench.sections()
        actions = beam_actions(beam_table, sections, bench.lengths(), grown, settings, seismic,
                               allow_shrink, bench.lines(), bench.directions())
        stop_runaway_growth(actions, sections, shear_growths)
        stop_unhelped_deflection_growth(actions, sections, beam_table, deflection_ratios,
                                        settings.limits)
        if columns:
            _, column_names = bench.members()
            sizer = bench.column_sizer() if settings.size_on_forces else None
            column_changes = column_actions(column_report, sections, bench.angles(column_names),
                                            bench.above(), grown, settings, allow_shrink, sizer,
                                            getattr(bench, "joint_ratios", None))
            stop_unhelped_column_growth(column_changes, sections, column_report,
                                        column_shear_ratios)
            actions.update(column_changes)
        stuck.update(not_fixed_by_size(actions, sections))
        failing = beam_table.groupby("UniqueName")["Design_Status"].apply(
            lambda s: any(v != "OK" for v in s.astype(str))).sum()
        summary = f"beams failing {failing} of {beam_table['UniqueName'].nunique()}"
        bench.log(f"  beams failing: {failing} of {beam_table['UniqueName'].nunique()}")
        if column_report is not None:
            status = column_report["Column_Design_Status"].astype(str).eq("FAIL")
            failing = int(status.groupby(column_report["UniqueName"]).any().sum())
            bench.log(f"  columns failing: {failing} of {column_report['UniqueName'].nunique()}")
            summary += f", columns failing {failing} of {column_report['UniqueName'].nunique()}"
        sizing = time.time() - start - sum(spent.values())
        changes = timed("resizing", lambda: bench.apply(actions, sections, grown))
        all_changes.extend(changes)
        spent["choosing the sizes"] = sizing
        parts = ", ".join(f"{part} {seconds:.0f} s" for part, seconds in spent.items()
                          if seconds >= 0.5)
        bench.log(f"  {len(changes)} section changes, {time.time() - start:.0f} s"
                  + (f" ({parts})" if parts else ""))
        bench.last = f"Last iteration: {summary}; {len(changes)} section changes"
        unchanged = None if changes else (beam_table, column_report)
        return changes, beam_table, column_report

    round_number = 0
    drift_rounds = 0
    drift_stuck: list[str] = []
    drift_note = ""
    wall_rounds = 0
    wall_note = ""
    wall_designs: list = []
    wall_stuck: list[str] = []

    def drift_step() -> str:
        """Grow the columns and girders of the stories over the drift limit:
        "pass", "resized" or "stop"."""
        nonlocal drift_rounds, drift_stuck, drift_note, status
        bench.stage = f"Drift check after round {round_number}"
        excess = bench.drift_excess()
        if not excess:
            drift_note = ("drift passes" + (f" after {drift_rounds} resizing"
                                            f"{'s' if drift_rounds != 1 else ''} for drift"
                                            if drift_rounds else ""))
            bench.log(f"Drift: every story passes ({drift_note}).")
            return "pass"
        if drift_rounds >= settings.max_rounds:
            drift_note = f"drift still fails after {drift_rounds} resizings for drift"
            bench.log(f"Drift: {drift_note} (the limit of rounds).")
            status = "drift not met"
            return "stop"
        drift_rounds += 1
        sections = bench.sections()
        actions, at_largest = drift_actions(
            excess, sections, *bench.member_stories(), bench.story_names(),
            bench.angles(bench.members()[1]), bench.directions(), settings)
        drift_stuck = sorted(set(drift_stuck) | set(at_largest))
        bench.log("")
        bench.log(f"=== Drift resizing {drift_rounds} ===")
        for (story, direction), (over, combo, level) in sorted(excess.items()):
            bench.log(f"  {story} {direction or ''}: {over:.2f} of the limit ({combo}, {level})")
        if at_largest:
            bench.log("  at their largest size: " + ", ".join(at_largest))
        if not actions:
            drift_note = "drift fails and no column or girder there can be made larger"
            bench.log(f"Drift: {drift_note}.")
            status = "drift not met"
            return "stop"
        all_changes.extend(bench.apply(actions, sections, grown))
        return "resized"

    def wall_step() -> str:
        """Design the walls; thicken the legs that need it: "pass" or "resized"."""
        nonlocal wall_rounds, wall_note, wall_designs, wall_stuck
        bench.stage = f"Walls after round {round_number}"
        wall_designs = bench.design_walls()
        actions, at_largest = wall_thickness_actions(wall_designs, bench.story_heights(),
                                                     settings.wall_max_thickness)
        wall_stuck = sorted(set(wall_stuck) | set(at_largest))
        failing = [f"W{w.number} {d.story}" for w, _, _, d in wall_designs if not d.passed]
        if not actions:
            wall_note = ("every wall passes" if not failing else
                         "walls still failing: " + ", ".join(failing))
            bench.log(f"Walls: {wall_note}.")
            return "pass"
        if wall_rounds >= settings.max_rounds:
            wall_note = f"walls still need a thicker leg after {wall_rounds} resizings"
            bench.log(f"Walls: {wall_note} (the limit of rounds).")
            return "pass"
        wall_rounds += 1
        bench.log("")
        bench.log(f"=== Wall resizing {wall_rounds} ===")
        all_changes.extend(bench.apply_wall_thickness(actions))
        return "resized"

    while True:
        status = "not converged"
        for _ in range(settings.max_rounds):
            round_number += 1
            bench.log("")
            bench.log(f"##### Round {round_number} #####")
            for _ in range(settings.max_inner):  # beams and girders
                changes, _, _ = step("beams", False, allow_shrink=True)
                if not any(parse_section(c.new).is_beam for c in changes):
                    break
            for _ in range(settings.max_inner_columns):  # columns
                changes, _, _ = step("columns", True, allow_shrink=True)
                if not changes:
                    break
            changes, beams, report = step("final check of every member", True,
                                          allow_shrink=False)
            if not changes:
                status = "converged"
                break
        if status != "converged":
            break
        if settings.resize_for_drift:
            outcome = drift_step()
            if outcome == "resized":
                unchanged = None
                continue
            if outcome == "stop":
                break
        if settings.design_walls:
            outcome = wall_step()
            if outcome == "resized":
                unchanged = None
                continue
        break
    still_failing = sorted(set(beams.loc[beams["Design_Status"].astype(str) != "OK",
                                         "UniqueName"].astype(str)), key=natural_key)
    if report is not None:
        still_failing += sorted(set(report.loc[report["Column_Design_Status"].astype(str)
                                               == "FAIL", "UniqueName"].astype(str)), key=natural_key)
    bench.log("")
    bench.log(f"Status: {status} after {iteration} iterations; "
              f"{len(all_changes)} section changes.")
    if still_failing:
        bench.log("Still failing: " + ", ".join(still_failing))
    stuck = {name: reason for name, reason in stuck.items() if name in set(still_failing)}
    for kind, names in stuck_by_kind(stuck).items():
        bench.log(f"Not fixed by a larger size ({kind}): " + ", ".join(names))
    return {"status": status, "iterations": iteration, "changes": all_changes,
            "failing": still_failing, "beams": beams, "columns": report, "stuck": stuck,
            "drift_rounds": drift_rounds, "drift_note": drift_note,
            "wall_rounds": wall_rounds, "wall_note": wall_note, "walls": wall_designs,
            "wall_stuck": wall_stuck,
            "drift_stuck": drift_stuck}


# =============================================================================
# TERMINAL WORKFLOW
# =============================================================================
LOOP_FIELDS = {
    "Size increment past the setup ranges (mm)": ("increment", 50),
    "Largest beam width (mm)": ("beam_max_width", 800),
    "Largest beam depth (mm)": ("beam_max_depth", 1200),
    "Beam iterations in a round at most": ("max_inner", 10),
    "Beam line shares one size when lengths differ by at most (%)": ("span_similarity", 30),
    "Beam line shares one size when its members bend by at most (degrees)": ("line_max_bend", 15),
    "Beam line shares one size with at least this share of the moment and shear (%)":
        ("line_demand_share", 75),
    "Smallest beam width as a share of its depth (%)": ("beam_min_ratio", 40),
    "Largest column side (mm)": ("column_max", 1200),
    "Largest column side ratio (long side / short side)": ("column_max_ratio", 2.0),
    "Column iterations in a round at most": ("max_inner_columns", 10),
    "Make smaller when every ratio is below": ("downsize_ratio", 0.7),
    "Rounds (beams, columns, final check) at most": ("max_rounds", 5),
}


LINE_FIELDS = ("span_similarity", "line_max_bend", "line_demand_share")
LINE_SHARING_OPTIONS = {
    "Yes - one size along a line, where the members are alike (the next dialog sets how alike)":
        True,
    "No - every beam and girder takes the size it needs by itself": False,
}


DRIFT_RESIZE_YES = ("Yes - grow the columns and girders of a story that fails drift, then "
                    "size every member again")
DRIFT_RESIZE_NO = "No - check the drift at the end and report it"


def ask_drift_resizing(title: str, last: dict | None = None) -> bool | None:
    """Whether the loop also sizes the members for drift. None when closed."""
    from utilities._gui_helpers import select_option

    chosen = select_option(
        title, "Resize members for drift?\n\nWhen a story fails the seismic drift (NSCP "
        "208.6.5) or the wind drift limit, its columns grow one size along the drift direction, "
        "with the girders along that direction at the floors above and below it. Every member "
        "is then sized again for strength, and the drift checked again, until every story "
        "passes or the members reach their largest sizes. Each drift check takes about as "
        "long as sdt drift.",
        [DRIFT_RESIZE_YES, DRIFT_RESIZE_NO],
        default_index=1 if (last or {}).get("resize_for_drift") is False else 0)
    return None if chosen is None else chosen == DRIFT_RESIZE_YES


WALLS_YES = "Yes - design the walls and thicken a leg (50 mm at a time) that needs it"
WALLS_NO = "No - leave the walls as they are (sdt walls designs them on their own)"


def ask_wall_design(connector, title: str) -> dict | bool | None:
    """On a model with walls: whether the loop also designs the walls and thickens their
    legs, and their inputs (as sdt walls asks them, with the largest thickness).
    False for no walls or No, None when cancelled."""
    from etabs_api.workflows import wall_piers
    from etabs_api.workflows.wall_design import ask_wall_inputs
    from utilities._gui_helpers import select_option

    panels, stories = wall_piers.read_wall_panels(connector)
    if not panels:
        return False
    chosen = select_option(
        title, "The model has walls. Design them in the loop too?\n\nEach story of each wall is "
        "designed as sdt walls does. A leg whose shear is over its limit, whose axial load and "
        "bending fail with the closest bars, or that is thinner than its special boundary "
        "elements need (418.10.6.4), grows 50 mm; walls are not made thinner.",
        [WALLS_YES, WALLS_NO])
    if chosen is None:
        return None
    if chosen == WALLS_NO:
        return False
    walls = wall_piers.plan_walls(panels, stories)
    asked = ask_wall_inputs(title, connector.sap_model, walls,
                            extra={"Largest wall thickness (mm)": ("largest", "400")})
    if asked is None:
        return None
    kinds, values, strength = asked
    return {"kinds": kinds, "values": values, "strength": strength}


def line_sharing_text(settings: LoopSettings) -> str:
    """The engineer's choice for the sizes along a beam line, for the log and the summary."""
    if not settings.share_line_sizes:
        return "every beam and girder takes its own size (the pieces of one span, one size)"
    return ("one size along a line where the members are held alike, their spans differ by "
            f"at most {settings.span_similarity * 100:g} %, they bend by at most "
            f"{settings.line_max_bend:g} degrees and carry at least "
            f"{settings.line_demand_share * 100:g} % of the governing moment and shear")


def ask_line_sharing(title: str, last: dict | None = None) -> bool | None:
    """Ask whether the beams and girders of one line take one size. None when closed."""
    from utilities._gui_helpers import select_option

    chosen = select_option(
        title + ": beam lines",
        "Should the beams and girders of one line take one size?\n\n"
        "Yes: when a member of a line is made larger, the others of that line take its size, "
        "provided they are held the same way (cantilever, span between supports, gravity "
        "beam), have a similar span, run nearly straight on and carry a comparable moment "
        "and shear. The next dialog sets those three limits.\n\n"
        "No: each member is sized on its own results, so a line can change size from one "
        "span to the next. The pieces ETABS cuts one span into still take one size.",
        list(LINE_SHARING_OPTIONS),
        default_index=0 if (last or {}).get("share_line_sizes", True) else 1)
    return None if chosen is None else LINE_SHARING_OPTIONS[chosen]


def _saved(name: str) -> dict:
    import json

    from utilities.user_settings import settings_path as user_settings_path

    path = user_settings_path(f"{name}.json")
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def _save(name: str, values: dict) -> None:
    import json

    from utilities.user_settings import settings_path as user_settings_path

    path = user_settings_path(f"{name}.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(values, handle, indent=2)


def uls_combinations(names: list[str], seismic: str) -> list[str]:
    """The ULS combinations to design for: gravity and wind always, plus the
    static (EQ), response spectrum (RSA) or both seismic ones."""
    import re

    out = []
    for name in names:
        if not str(name).startswith("ULS"):
            continue
        is_eq = re.search(r"\bEQ\d", name) is not None
        is_rsa = re.search(r"\bRSA\d", name) is not None
        if (not is_eq and not is_rsa) or (is_eq and seismic in ("EQ", "Both")) \
                or (is_rsa and seismic in ("RSA", "Both")):
            out.append(name)
    return out


def sizes_in_model(found: ModelSections | None) -> dict[str, dict[str, list[int]]]:
    """Sizes the model has now, per family: {family: {width / depth / diameter / size: [..]}}."""
    out: dict[str, dict[str, set[int]]] = {}
    for section in (found.sections.values() if found is not None else ()):
        if section.circular:
            out.setdefault("C", {}).setdefault("diameter", set()).add(section.width)
        elif section.family == "CR":
            out.setdefault("CR", {}).setdefault("size", set()).update(
                (section.width, section.depth))
        else:
            sizes = out.setdefault(section.family, {})
            sizes.setdefault("width", set()).add(section.width)
            sizes.setdefault("depth", set()).add(section.depth)
    return {family: {key: sorted(values) for key, values in sizes.items()}
            for family, sizes in out.items()}


def suggested_range(current, present: list[int], step: float = 50.0) -> list[float]:
    """The range to show for one dimension: the range there is, widened to hold
    the sizes the model has now; without a range, from the smallest size in
    the model to two steps above the largest."""
    current = [float(v) for v in current or []]
    if len(current) == 3:
        if not present:
            return current
        return [min(current[0], min(present)), max(current[1], max(present)), current[2]]
    if not present:
        return []
    return [float(min(present)), float(max(present)) + 2 * step, step]


def _ask_ranges(families: set[str], settings: dict, title: str,
                model_has_inputs: bool = True, found: ModelSections | None = None) -> bool:
    """Ask the size range of each family; False when cancelled.

    A family that has a range is shown with it, to confirm or change. With
    ``model_has_inputs`` False the model has no setup inputs of its own and
    the ranges shown are the defaults. ``found`` is what the model has now:
    the ranges shown always hold those sizes, and the dialog lists them.
    """
    from etabs_api.workflows.sections import BEAM_FAMILIES
    from utilities._gui_helpers import enter_values, show_warning

    in_model = sizes_in_model(found)
    for family in sorted(families):
        if family in BEAM_FAMILIES:
            labels = {f"{family} widths: from, to, step (mm)": "width",
                      f"{family} depths: from, to, step (mm)": "depth"}
        elif family == "C":
            labels = {f"{family} diameters: from, to, step (mm)": "diameter"}
        else:
            labels = {f"{family} sides: from, to, step (mm)": "size"}
        current = settings["sections"].get(family, {})
        present = in_model.get(family, {})
        shown = {label: ", ".join(f"{float(v):g}" for v in suggested_range(
            current.get(key), present.get(key, []), 100.0 if family == "C" else 50.0))
                 for label, key in labels.items()}
        prompt = (f"{family} sections have no size range in the setup inputs. Sizes to "
                  "iterate on:" if model_has_inputs else
                  f"This model has no setup inputs of its own. Sizes of the {family} sections "
                  "to iterate on (the loop makes members smaller down to the first size and "
                  "larger up to the last):")
        if present:
            prompt += "\n\nIn the model now: " + "; ".join(
                f"{key} " + ", ".join(str(v) for v in values)
                for key, values in present.items()) + " mm. The range shown holds these sizes."
        while True:
            typed = enter_values(title, prompt, list(labels), shown)
            if typed is None:
                return False
            try:
                spans = {}
                for label, key in labels.items():
                    values = [float(v) for v in typed[label].replace(";", ",").split(",")]
                    if len(values) != 3 or values[2] <= 0 or values[1] < values[0]:
                        raise ValueError
                    spans[key] = values
                break
            except ValueError:
                show_warning("Type three numbers: from, to, step.", title=title)
        settings["sections"].setdefault(family, {}).update(spans)
    return True


def final_drift_check(bench: Workbench, options, folder: str, stem: str) -> dict:
    """Drift of the final sizes (sdt drift), saved to ``<stem> - Drift.txt``.

    Without the resizing for drift a failure is reported, and the model is to be
    reconfigured (stiffer members, walls) and designed again. With it, a failure
    here means the resizing stopped (largest sizes, or the limit of rounds).
    """
    from etabs_api.workflows.drift_check import failures, run_drift, save_report

    bench.stage = "Final drift check (final sizes)"
    from etabs_api.workflows.drift_check import stiffness_levels

    report = run_drift(bench.connector, options.reference, options.wind_denominator,
                       stiffness_levels(options.service_factor),
                       progress=lambda text: bench.show(text), seismic=options.seismic,
                       combos=options.combos, drift_cases=options.drift_cases,
                       r_factor=options.r_factor, cases=options.cases)
    path = save_report(report, output_path(folder, f"{stem} - Drift.txt"))
    failed = failures(report)
    bench.log("")
    bench.log("##### Drift of the final sizes #####")
    bench.log(report.text())
    if failed:
        bench.log(f"DRIFT FAILS ({len(failed)} checks). "
                  + ("The resizing for drift stopped before every story passed: "
                     if bench.settings.resize_for_drift
                     else "The sections were not resized for drift: ")
                  + "reconfigure the model (larger columns or beams, walls) and run sdt design "
                  "again.")
        for level, finding in failed:
            bench.log(f"  {level}: {finding.text}")
    else:
        bench.log("Drift: every check passes.")
    bench.log(f"Drift report: {path}")
    return {"report": report, "failed": failed, "path": path}


def run_design_cli() -> dict | None:
    """Entry point: ask everything once, then run the loop on a working copy."""
    from design.concrete.beams.options import ask_deflection_limit, ask_earth_cover_stories
    from design.concrete.columns.options import (
        ask_capacity_check_levels,
        ask_column_design_options,
    )
    from design.concrete.columns.schedule import ask_inner_tie_style, ask_section_scale
    from etabs_api.core.connection import attach_running_etabs
    from etabs_api.workflows.analysis_forces import ask_force_options
    from etabs_api.workflows.model_setup import load_settings, merge_settings, save_settings
    from etabs_api.workflows.model_setup import settings_path
    from etabs_api.workflows.sections import has_range
    from utilities._gui_helpers import LoadingWindow, enter_values, select_option, show_warning

    title = "Design Loop"
    connector = attach_running_etabs(title)
    if connector is None:
        return None
    model = connector.sap_model
    original = os.path.splitext(os.path.normpath(str(model.GetModelFilename())))[0] + ".EDB"
    if not os.path.isfile(original):
        show_warning("Save the ETABS model first: it has no file yet.", title=title)
        return None

    # combinations, forces and the design inputs (as in sdt beams and sdt columns)
    from design.concrete.workflow import (
        confirm_pdelta,
        BEAM_FIELDS,
        COLUMN_FIELDS,
        _ask_numbers,
        _last,
        _remember,
    )
    from utilities._gui_helpers import select_output_directory

    if not confirm_pdelta(connector, title):
        return None
    last = _last()
    from design.concrete.workflow import prepare_model
    from etabs_api.workflows import model_inputs as mi

    ready = prepare_model(connector, original, title, "sdt design", last)
    if ready is None:
        return None
    combos, sources = ready.combos, ready.sources
    seismic = ready.seismic_key or "picked"
    # members to design: the whole model or one group (the forces come from the whole model)
    from design.concrete.workflow import ask_design_group

    design_group = ask_design_group(model, title, last)
    if design_group is None:
        return None
    # sections the loop will resize, whatever the model calls them
    found = read_model_sections(connector)
    if not confirm_sections(found, title):
        return None
    if found.foreign:
        sources.model.append(f"sizes of {len(found.foreign)} sections read from ETABS")
    force_options = ask_force_options()
    if force_options is None:
        return None
    smrf = select_option(title, "SMRF (seismic) design? Gravity beams are designed for "
                         "gravity in any case.", ["Yes", "No"],
                         default_index=0 if last.get("smrf", True) else 1)
    if smrf is None:
        return None
    smrf = smrf == "Yes"
    gravity = None
    if smrf:
        choices = ready.gravity_choices[:24]  # what one choice dialog can show
        from design.concrete.workflow import VE_GRAVITY_PROMPT

        gravity = select_option(title, VE_GRAVITY_PROMPT, choices,
                                default_index=choices.index(ready.gravity_default)
                                if ready.gravity_default in choices else 0)
        if gravity is None:
            return None
    beam_bars = _ask_numbers(title, "Beam bars and cover.", BEAM_FIELDS, last)
    if beam_bars is None:
        return None
    column_bars = _ask_numbers(title, "Column bars and cover.", COLUMN_FIELDS, last)
    if column_bars is None:
        return None
    column_answers = ask_column_design_options(normal_cover=column_bars["cover"])
    if column_answers is None:
        return None
    from design.concrete.workflow import beam_stories

    earth_stories = ask_earth_cover_stories(beam_stories(connector), beam_bars["cc"],
                                            last.get("beam_earth_cover_stories"))
    if earth_stories is None:
        return None
    levels = ask_capacity_check_levels(smrf, last)
    if levels is None:
        return None
    tie_style = ask_inner_tie_style()  # for the column schedule of the final design
    if tie_style is None:
        return None
    section_scale = ask_section_scale(last.get("section_scale"))
    if section_scale is None:
        return None
    long_limit = ask_deflection_limit()
    if long_limit is None:
        return None
    from design.concrete.beams.options import ask_deflection_stages

    deflection_stages = ask_deflection_stages(title)
    if deflection_stages is None:
        return None
    from design.concrete.beams.options import ask_deflection_section, describe_deflection_section

    deflection_flanges = ask_deflection_section(title)
    if deflection_flanges is None:
        return None
    from design.criteria import dcr_targets
    from design.concrete.workflow import ask_carrier_depth, ask_dcr_targets

    all_types = (dcr_targets.GIRDER, dcr_targets.BEAM, dcr_targets.COLUMN)
    targets = ask_dcr_targets(original, title, all_types)
    if targets is None:
        return None
    carrier_depth = ask_carrier_depth(title, last)
    if carrier_depth is None:
        return None
    from design.concrete.workflow import ask_compatibility_torsion

    compatibility_torsion = ask_compatibility_torsion(title, last)
    if compatibility_torsion is None:
        return None
    from design.concrete.workflow import ask_bar_spacing

    office_bar_spacing = ask_bar_spacing(title, last)
    if office_bar_spacing is None:
        return None
    from design.concrete.workflow import ask_girder_continuity, ask_short_span_girders

    exempt_short_spans = ask_short_span_girders(title, last) if smrf else False
    if exempt_short_spans is None:
        return None
    girder_continuity = ask_girder_continuity(title, last)
    if girder_continuity is None:
        return None
    from etabs_api.workflows.drift_check import ask_drift_options, has_standard_combinations

    drift_options = ask_drift_options(title + ": drift of the final sizes",
                                      has_standard_combinations(connector))
    if drift_options is None:
        return None
    from etabs_api.workflows.drift_check import resolve_drift_combinations

    drift_options = resolve_drift_combinations(connector, original,
                                               title + ": drift of the final sizes",
                                               drift_options)
    if drift_options is None:
        return None
    resize_for_drift = ask_drift_resizing(title, last)
    if resize_for_drift is None:
        return None
    walls = ask_wall_design(connector, title)
    if walls is None:
        return None
    folder = select_output_directory("Folder for the final results, calculations and schedules")
    if not folder:
        return None
    from etabs_api.workflows.project_report import ask_project_report

    project_report = ask_project_report(title)     # the front page, or False for no report
    if project_report is None:
        return None
    _remember({"smrf": smrf, "gravity_combo": gravity, **beam_bars, **column_bars,
               "beam_earth_cover_stories": earth_stories, "check_top_level": levels[0],
               "check_foundation_level": levels[1], "base_moment": levels[2],
               # the beam answers, as `sdt beams` remembers them: a later `sdt beams`
               # on the designed model then offers the same choices
               "carrier_depth": carrier_depth,
               "compatibility_torsion": compatibility_torsion,
               "office_bar_spacing": office_bar_spacing,
               "exempt_short_spans": exempt_short_spans,
               "girder_continuity": girder_continuity})

    # loop limits
    last = _saved("design_loop")
    share_lines = ask_line_sharing(title, last)
    if share_lines is None:
        return None
    fields = {label: field for label, field in LOOP_FIELDS.items()
              if share_lines or field[0] not in LINE_FIELDS}
    defaults = {label: f"{last.get(key, value):g}" for label, (key, value) in fields.items()}
    typed = enter_values(title, "How the members are resized.", list(fields), defaults)
    if typed is None:
        return None
    try:
        # a setting that was not asked keeps the value it had
        values = {key: float(typed.get(label, last.get(key, default)))
                  for label, (key, default) in LOOP_FIELDS.items()}
        if values["column_max_ratio"] < 1.0 or min(
                values["max_inner"], values["max_inner_columns"], values["max_rounds"]) < 1 \
                or not 0 <= values["line_max_bend"] <= 90 \
                or not 0 <= values["line_demand_share"] <= 100 \
                or not 30 <= values["beam_min_ratio"] <= 100:
            raise ValueError
    except ValueError:
        show_warning("Every loop setting must be a number; the side ratio at least 1, the "
                     "iterations and rounds at least 1, the bend from 0 to 90 degrees, the "
                     "share of the moment and shear from 0 to 100 % and the beam width from "
                     "30 to 100 % of the depth (30 % is the least for a special moment frame, "
                     "NSCP 418.6.2.1 (ACI 18.6.2.1)).", title=title)
        return None
    _save("design_loop", {**values, "share_line_sizes": share_lines})

    # setup inputs: ranges and seismic values
    settings_file = settings_path(original)
    saved_setup = load_settings(settings_file)
    setup = merge_settings(saved_setup)
    has_inputs = "sections" in (saved_setup or {})  # setup inputs, not only saved answers
    families = set(found.families())
    missing = {f for f in families if not has_range(setup["sections"], f)}
    if not has_inputs:
        # No setup inputs beside this model: the default ranges would be used
        # without the user seeing them, so every family is shown to confirm.
        missing = set(families)
    if missing:
        if not _ask_ranges(missing, setup, title, model_has_inputs=has_inputs, found=found):
            return None
        # a model without setup inputs keeps only what was asked: the ranges
        save_settings(setup if has_inputs else
                      {**(saved_setup or {}), "sections": setup["sections"]}, settings_file)
        sources.answered.append("size ranges of " + ", ".join(sorted(missing)))
    # Z and Ct: from the model's UBC 97 patterns; asked when they differ from
    # what was saved, or when the model has no such pattern
    # (an answer given on this model before stands over the setup inputs)
    answer = mi.ask_seismic_values(
        original, title, mi.read_seismic(connector),
        {**((saved_setup or {}).get("seismic") or {}), **mi.load(original).get("seismic", {})})
    if answer is None:
        return None
    seismic_values, seismic_sources = answer
    for kind in ("model", "answered", "assumed"):
        getattr(sources, kind).extend(getattr(seismic_sources, kind))

    settings = LoopSettings(
        combos=combos, force_options=force_options, gravity_combo=gravity, smrf=smrf,
        beam_bars=beam_bars, column_bars=column_bars,
        continuous_bars=column_answers[0], bottom_cover=column_answers[1],
        long_limit=long_limit,
        limits=Limits(int(values["increment"]), int(values["beam_max_width"]),
                      int(values["beam_max_depth"]), int(values["column_max"]),
                      float(values["column_max_ratio"]),
                      float(values["beam_min_ratio"]) / 100.0),
        ranges=setup["sections"], downsize_ratio=values["downsize_ratio"],
        span_similarity=values["span_similarity"] / 100.0,
        line_max_bend=values["line_max_bend"],
        line_demand_share=values["line_demand_share"] / 100.0,
        share_line_sizes=share_lines,
        max_rounds=int(values["max_rounds"]), max_inner=int(values["max_inner"]),
        max_inner_columns=int(values["max_inner_columns"]),
        zone_factor=seismic_values["zone_factor"], ct=seismic_values["ct"],
        beam_earth_cover_stories=tuple(earth_stories), check_top_level=levels[0],
        check_foundation_level=levels[1], base_moment=levels[2], inner_tie_style=tie_style,
        section_scale=section_scale,
        deflection_roles=ready.deflection_roles, sources=sources,
        targets=targets, carrier_depth=carrier_depth,
        compatibility_torsion=compatibility_torsion,
        office_bar_spacing=office_bar_spacing,
        exempt_short_spans=exempt_short_spans, girder_continuity=girder_continuity,
        deflection_stages=deflection_stages, deflection_flanges=deflection_flanges,
        resize_for_drift=resize_for_drift, drift_options=drift_options,
        design_walls=bool(walls), wall_kinds=(walls or {}).get("kinds", {}),
        wall_values=(walls or {}).get("values", {}),
        wall_strength=(walls or {}).get("strength", []),
        wall_max_thickness=(walls or {}).get("values", {}).get("largest", 400.0),
        design_group=design_group,
    )
    _remember({"resize_for_drift": resize_for_drift, "section_scale": section_scale,
               "design_group": design_group})

    from utilities.form_window import ready_to_run

    ready_to_run()   # the questions end here: the form waits for Run
    # the working copy: the original model is not changed
    stem = os.path.splitext(original)[0]
    working = f"{stem} - DESIGN.EDB"
    save_model(model, working)
    if walls:
        # the working copy gets the pier labels the wall design reads
        from etabs_api.workflows import wall_piers

        panels, stories = wall_piers.read_wall_panels(connector)
        if model.GetModelIsLocked():
            model.SetModelIsLocked(False)
        wall_piers.apply_pier_labels(model, wall_piers.plan_walls(panels, stories))
        save_model(model)
    log_path = beside(original, " - DESIGN log.txt")
    with open(log_path, "w", encoding="utf-8") as handle:
        handle.write(f"Design loop of {original}\nWorking copy: {working}\n"
                     f"Started {time.strftime('%Y-%m-%d %H:%M')}\n")
    with dcr_targets.use(targets), \
            LoadingWindow("Design loop: analysis, design and resizing") as window:
        bench = Workbench(connector, settings, log_path, window.update)
        for line in targets.lines(all_types):
            bench.log(f"Target ratio: {line}")
        if carrier_depth:
            bench.log("A beam is at least as deep as the beams it carries.")
        if compatibility_torsion:
            bench.log("Beam torsion at most phi Tcr (compatibility torsion, NSCP 422.7.3.2; ACI 22.7.3.2).")
        bench.log("Beam bar spacing: " + ("office rule, 150 mm clear." if office_bar_spacing
                                          else "crack control only (NSCP 424.3.2; ACI 24.3.2)."))
        if exempt_short_spans:
            bench.log("Girders with a clear span under 4d are designed without the SMRF rules "
                      "(NSCP 418.6.2.1(a); ACI 18.6.2.1(a)).")
        if girder_continuity:
            bench.log("Girder support bars are matched layer by layer with the next span in "
                      "line (within 1:6), so they run through the columns.")
        bench.log("Deflection stages: " + deflection_stages.describe() + ".")
        bench.log("Deflection section: " + describe_deflection_section(deflection_flanges) + ".")
        bench.log("Beam lines: " + line_sharing_text(settings) + ".")
        bench.log(f"Combinations: {len(combos)} ULS ({seismic})")
        bench.log("The loop sizes the members for strength and deflection, then for drift: "
                  "the columns and girders of a story that fails drift grow one size and the "
                  "members are sized again, until every story passes."
                  if resize_for_drift else
                  "The loop sizes the members for strength and deflection. Drift is checked at "
                  "the end, on the final sizes: the members are not resized for it.")
        bench.log("Size ranges (from, to, step): " + "; ".join(
            f"{family} " + " x ".join(
                "-".join(f"{float(v):g}" for v in span) for span in spans.values() if span)
            for family, spans in sorted(setup["sections"].items()) if family in families))
        bench.log(f"Limits: beams {settings.limits.beam_max_width} x "
                  f"{settings.limits.beam_max_depth}, column side {settings.limits.column_max}, "
                  f"side ratio {settings.limits.column_max_ratio:g}, smallest column side "
                  f"{joint_min_side(settings):g} (20 beam bar diameters, NSCP 418.8.2.3; ACI 18.8.2.3)")
        summary = run_design_loop(bench)
        window.update("Saving the final results, calculations and schedules")
        save_model(model)  # the working copy; Save(path) would drop the analysis results
        save_final_design(bench, summary, working, folder)
        summary["drift"] = final_drift_check(bench, drift_options, folder,
                                             os.path.splitext(os.path.basename(working))[0])
        if project_report:
            from etabs_api.workflows.project_report import write_project_report

            bench.stage = "Full project report"
            written = write_project_report(
                bench.connector, working, folder, summary, settings, project_report,
                getattr(bench, "last_analysis", None), summary["drift"]["report"], bench.tables,
                drift_options.wind_denominator, progress=lambda text: bench.show(text))
            summary["project_report"] = written
            bench.log("Full project report: " + (written or "not written (see the messages "
                                                              "above: LaTeX is needed)"))
    from design.concrete.results_tables import beam_results_report, column_results_report

    if summary.get("beams") is not None and len(summary["beams"]):
        beam_results_report(summary["beams"], "DESIGN LOOP - FINAL BEAMS").show()
    if summary.get("columns") is not None and len(summary["columns"]):
        column_results_report(summary["columns"], "DESIGN LOOP - FINAL COLUMNS").show()
    print(f"Working copy: {working}\nLog: {log_path}\nOutputs: {folder}")
    if summary.get("project_report"):
        print(f"Full project report: {summary['project_report']}")
    if summary["drift"]["failed"]:
        print("DRIFT FAILS" + (": the resizing for drift stopped before every story passed. "
                               if settings.resize_for_drift
                               else ": the sections were not resized for drift. ")
              + "Reconfigure the model "
              f"for drift and run sdt design again. See {summary['drift']['path']}")
    loop_summary(summary, settings, original, working, log_path, folder).show(
        output_path(folder, f"{os.path.splitext(os.path.basename(working))[0]} summary.txt"),
        popup=True, echo=False)
    return summary


def loop_summary(summary: dict, settings: LoopSettings, original: str, working: str,
                 log_path: str, folder: str):
    """The closing summary of the design loop, for its window. Every iteration is
    in the terminal and in the log file."""
    from utilities.run_summary import RunSummary, listed

    out = RunSummary("sdt design", original)
    changes = summary.get("changes", [])
    final: dict[str, tuple[str, str]] = {}
    for change in changes:  # first old size and last new size of every member
        first = final.get(change.member, (change.old, change.new))[0]
        final[change.member] = (first, change.new)
    resized = {member: sizes for member, sizes in final.items() if sizes[0] != sizes[1]}
    out.add("Status", f"{summary.get('status', '')} after {summary.get('iterations', 0)} "
                      "iterations")
    out.add("Combinations", len(settings.combos))
    beams, columns = summary.get("beams"), summary.get("columns")
    if beams is not None and len(beams):
        failing = beams.groupby("UniqueName")["Design_Status"].apply(
            lambda s: any(v != "OK" for v in s.astype(str))).sum()
        out.add("Beams", f"{beams['UniqueName'].nunique()} designed, {int(failing)} failing")
    if columns is not None and len(columns):
        failing = columns.groupby("UniqueName")["Column_Design_Status"].apply(
            lambda s: (s.astype(str) == "FAIL").any()).sum()
        out.add("Columns", f"{columns['UniqueName'].nunique()} designed, {int(failing)} failing")
    out.add("Section changes", f"{len(changes)} in all; {len(resized)} members end with "
                               "another size")
    by_size: dict[tuple[str, str], list[str]] = {}
    for member, sizes in resized.items():
        by_size.setdefault(sizes, []).append(member)
    for (old, new), members in sorted(by_size.items()):
        out.add(f"  {old} -> {new}", listed(sorted(members, key=natural_key), 8))
    drift = summary.get("drift") or {}
    if drift:
        out.add("Drift of the final sizes",
                f"{len(drift.get('failed', []))} checks failing" if drift.get("failed")
                else "every check passes")
    if summary.get("failing"):
        out.fail("Members still failing: " + listed(summary["failing"]))
    for kind, names in stuck_by_kind(summary.get("stuck") or {}).items():
        out.fail(f"Not fixed by a larger size ({kind}): " + listed(names)
                 + ". Change the framing, the span or the support, not the section.")
    if settings.resize_for_drift:
        out.add("Resized for drift", summary.get("drift_note") or "-")
    if settings.design_walls:
        out.add("Walls", (summary.get("wall_note") or "-")
                + (f"; {summary.get('wall_rounds')} thickness resizing(s)"
                   if summary.get("wall_rounds") else ""))
        if summary.get("wall_stuck"):
            out.fail("Wall legs that would need more than the largest thickness: "
                     + listed(summary["wall_stuck"]))
        if summary.get("drift_stuck"):
            out.fail("At their largest size, so drift could not grow them: "
                     + listed(summary["drift_stuck"]) + ". Raise the largest sizes in the loop "
                     "limits, or stiffen the model (walls, more frames).")
    if drift.get("failed"):
        out.fail(("Drift fails after the resizing for drift. " if settings.resize_for_drift
                  else "Drift fails: the sections are not resized for drift. ")
                 + "Reconfigure the model (stiffer members, walls) and run sdt design again.")
    if settings.targets is not None:
        from design.criteria import dcr_targets
        from design.concrete.workflow import add_targets_to

        add_targets_to(out, settings.targets,
                       (dcr_targets.GIRDER, dcr_targets.BEAM, dcr_targets.COLUMN))
    if settings.carrier_depth:
        out.add("Carrier depth", "a beam is at least as deep as the beams it carries")
    if settings.compatibility_torsion:
        from design.concrete.workflow import TORSION_NOTE

        out.add("Beam torsion", "at most phi Tcr (compatibility torsion, NSCP 422.7.3.2; ACI 22.7.3.2)")
        out.note(TORSION_NOTE)
    if settings.design_group:
        out.add("Members designed", f"group {settings.design_group} only (the forces come from "
                "the whole model)")
    out.add("Beam bar spacing", "office rule, 150 mm clear" if settings.office_bar_spacing
            else "crack control only (NSCP 424.3.2; ACI 24.3.2)")
    from design.concrete.workflow import (add_continuity_to, add_short_spans_to,
                                          add_too_shallow_to)

    add_short_spans_to(out, beams, settings.exempt_short_spans)
    add_continuity_to(out, beams, settings.girder_continuity)
    add_too_shallow_to(out, beams)
    if settings.deflection_stages is not None:
        out.add("Deflection stages", settings.deflection_stages.describe())
    from design.concrete.beams.options import describe_deflection_section

    out.add("Deflection section", describe_deflection_section(settings.deflection_flanges))
    out.add("Beam lines", line_sharing_text(settings))
    if settings.sources is not None:
        settings.sources.add_to(out)
    if settings.beam_earth_cover_stories:
        out.note("75 mm beam cover on: " + ", ".join(settings.beam_earth_cover_stories))
    if settings.check_top_level is False:
        out.note("BCC, joint shear and Ve were not checked at the topmost level (your choice).")
    elif settings.check_top_level is not True:
        out.note("BCC and joint shear were not checked at the topmost level (your choice); "
                 "Ve was.")
    if not settings.check_foundation_level:
        out.note("BCC, joint shear and Ve were not checked at the foundation level "
                 "(your choice).")
    from design.concrete.columns.options import base_moment_note, ground_floor_text

    ground = getattr(summary.get("columns"), "attrs", {}).get("ground_floor_columns")
    if ground:
        out.add("Ve at the ground floor", ground_floor_text(ground))
    at_footing = base_moment_note(summary.get("columns"), settings.base_moment)
    if at_footing:
        out.note(at_footing)
    out.file("Working copy", working)
    out.file("Log (every iteration)", log_path)
    out.file("Outputs", folder)
    if drift.get("path"):
        out.file("Drift report", drift["path"])
    return out


def save_final_design(bench: Workbench, summary: dict, working: str, folder: str) -> None:
    """Store the final design for sdt columns and write the result files."""
    say = bench.progress
    from design.concrete.beams.calculations import export_beam_pdf
    from design.concrete.beams.results import write_beam_results_xlsx
    from design.concrete.beams.schedule import export_beam_dxf
    from design.concrete.columns.calculations import export_column_pdf
    from design.concrete.columns.report import write_column_results_xlsx
    from design.concrete.columns.schedule import export_column_cad_drawings
    from design.concrete.workflow import DesignStore
    from utilities.latex_help import missing_pdf_reason

    settings = bench.settings
    stem = os.path.splitext(os.path.basename(working))[0]
    beams, columns = summary.get("beams"), summary.get("columns")
    store = DesignStore(working, os.path.getmtime(working), bench.tables, {
        "combos": settings.combos, "smrf": settings.smrf, "gravity_combo": settings.gravity_combo,
        "exempt_short_spans": settings.exempt_short_spans,
        "girder_continuity": settings.girder_continuity,
        "beam_bars": settings.beam_bars, "column_bars": settings.column_bars,
        "long_limit": settings.long_limit,
        "deflection_stages": (settings.deflection_stages.to_saved()
                              if settings.deflection_stages is not None else None),
        "deflection_flanges": settings.deflection_flanges,
        "beam_earth_cover_stories": list(settings.beam_earth_cover_stories),
        "check_top_level": settings.check_top_level,
        "check_foundation_level": settings.check_foundation_level,
        "base_moment": settings.base_moment,
        "inner_tie_style": settings.inner_tie_style,
        "section_scale": settings.section_scale,
    })
    store.beam_results, store.column_report = beams, columns
    store.column_groups = getattr(bench, "column_groups", None)
    say("Saving the design data for sdt columns")
    store.save()
    if beams is not None and len(beams):
        say("Saving the beams 1 of 3: results workbook (.xlsx)")
        write_beam_results_xlsx(beams, output_path(folder, f"{stem} - Beam Design.xlsx"))
        say("Saving the beams 2 of 3: schedules (.dxf)")
        export_beam_dxf(beams, subfolder(folder, SCHEDULES))
        say("Saving the beams 3 of 3: calculation report (.pdf, LaTeX)")
        if not export_beam_pdf(beams, output_path(folder, f"{stem} - Beam Calculations.pdf"),
                               settings.smrf, settings.gravity_combo):
            bench.log("Beam calculation report " + missing_pdf_reason())
    if columns is not None and len(columns) and store.column_groups:
        bars = settings.column_bars
        say("Saving the columns 1 of 3: results workbook (.xlsx)")
        write_column_results_xlsx(columns, store.column_groups,
                                  output_path(folder, f"{stem} - Column Design.xlsx"))
        say("Saving the columns 2 of 3: schedule (.dxf)")
        export_column_cad_drawings(columns, subfolder(folder, SCHEDULES), bars["dmain"], bars["cover"], settings.smrf,
                                   settings.inner_tie_style, bench.tables["CONNECTIVITY"],
                                   settings.section_scale)
        say("Saving the columns 3 of 3: calculation report (.pdf, LaTeX)")
        if not export_column_pdf(
                columns, output_path(folder, f"{stem} - Column Calculations.pdf"),
                settings.smrf, bars["dmain"], bars["dties"], bars["cover"]):
            bench.log("Column calculation report " + missing_pdf_reason())
    designs = summary.get("walls") or []
    if designs:
        from design.concrete.wall_report import export_wall_pdf
        from etabs_api.workflows.wall_design import results_table, write_schedule

        values = settings.wall_values
        say("Saving the walls: results, schedule, calculation report")
        results_table(designs, values["bar_v"], values["bar_h"]).to_excel(
            output_path(folder, f"{stem} - Wall Design.xlsx"), index=False)
        write_schedule(os.path.join(folder, f"{stem}.EDB"), designs, values["fc"], values["fy"],
                       values["cover"], values["bar_v"], values["bar_h"], values["scale"])
        inputs = getattr(bench, "wall_inputs", {})
        if not export_wall_pdf(designs, lambda w: inputs[w.number],
                               output_path(folder, f"{stem} - Wall Calculations.pdf")):
            bench.log("Wall calculation report " + missing_pdf_reason())


if __name__ == "__main__":
    run_design_cli()
