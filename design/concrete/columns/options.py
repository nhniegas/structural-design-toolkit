"""The questions of the column design: bottom-story cover, vertical bars, levels left out of the capacity checks."""

import numpy as np
import pandas as pd
from design.criteria.code_config import CODE, AciCode
from design.concrete.columns.tables import (
    _story_order_from_stacks,
)


BOTTOM_COVER_MODES = ("none", "enlarge", "bars")


BOTTOM_COVER_QUESTION = {
    "Yes - use {cover:g} mm cover on the bottom-most story": True,
    "No - keep {normal:g} mm cover on every story": False,
}


BOTTOM_COVER_MODE_OPTIONS = {
    "Enlarge the section - add {extra:g} mm on every face, the bars stay where they are": "enlarge",
    "Keep the section size - move the vertical bars inward": "bars",
}


def _apply_bottom_story_cover(
    frame_data: pd.DataFrame,
    connectivity: pd.DataFrame,
    cover: float,
    mode: str,
    code: AciCode = CODE,
) -> tuple[pd.DataFrame, str | None]:
    """Give the columns of the bottom-most story the earth-contact cover.

    ``mode`` is ``"enlarge"`` (each face moves out by the extra cover, so every
    dimension grows by twice that and the bars keep their position) or
    ``"bars"`` (the section is kept and the bars move inward). The bottom-most
    story is read from how the columns stand on each other.

    Returns the frame data and the name of that story (None when nothing changed).
    """
    if mode not in BOTTOM_COVER_MODES:
        raise ValueError(f"bottom_story_cover must be one of {BOTTOM_COVER_MODES}.")
    bottom_cover = code.column_strength.earth_contact_cover
    extra = bottom_cover - cover
    if mode == "none" or extra <= 0:
        return frame_data, None
    is_column = frame_data["DesignType"].astype(str).str.strip().str.casefold().eq("column")
    story_of = dict(zip(
        frame_data.loc[is_column, "UniqueName"].astype(str),
        frame_data.loc[is_column, "Story"].astype(str),
    ))
    order = _story_order_from_stacks(connectivity, story_of)
    if not order:
        return frame_data, None
    frame_data = frame_data.copy()
    rows = is_column & frame_data["Story"].astype(str).eq(order[0])
    if "DesignCover" not in frame_data.columns:
        frame_data["DesignCover"] = np.nan
    frame_data.loc[rows, "DesignCover"] = bottom_cover
    if mode == "enlarge":
        for name in ("Width", "Depth", "Diameter"):
            if name not in frame_data.columns:
                continue
            values = pd.to_numeric(frame_data[name], errors="coerce")
            grow = rows & values.gt(0)
            frame_data[name] = frame_data[name].astype(object)
            frame_data.loc[grow, name] = values[grow] + 2.0 * extra
    return frame_data, order[0]


VERTICAL_BAR_OPTIONS = {
    "Yes - lower levels use at least the bars of the level above": True,
    "No - design every level on its own": False,
}


def ask_column_design_options(
    continuous_vertical_bars: bool | None = None,
    bottom_story_cover: str | None = None,
    normal_cover: float = 40.0,
) -> tuple[bool, str] | None:
    """Ask the column design questions that are not answered yet.

    Returns ``(continuous_vertical_bars, bottom_story_cover)``, or ``None`` when
    a dialog is closed. An automatic resize loop asks once and passes the
    answers to every run.
    """
    from utilities._gui_helpers import select_option

    if bottom_story_cover is None:
        normal = float(normal_cover)
        bottom = CODE.column_strength.earth_contact_cover
        bottom_story_cover = "none"
        if bottom > normal:
            questions = {
                text.format(cover=bottom, normal=normal): value
                for text, value in BOTTOM_COVER_QUESTION.items()
            }
            chosen = select_option(
                "Column Design - Bottom Story Cover",
                f"Use {bottom:g} mm concrete cover for the columns of the bottom-most story?",
                list(questions),
                default_index=1,
            )
            if chosen is None:
                return None
            if questions[chosen]:
                modes = {
                    text.format(extra=bottom - normal): value
                    for text, value in BOTTOM_COVER_MODE_OPTIONS.items()
                }
                chosen = select_option(
                    "Column Design - Bottom Story Cover",
                    f"How should the {bottom:g} mm cover be provided?",
                    list(modes),
                )
                if chosen is None:
                    return None
                bottom_story_cover = modes[chosen]

    if continuous_vertical_bars is None:
        chosen = select_option(
            "Column Design - Vertical Bars",
            "Carry the larger number of vertical bars of an upper level down to the "
            "levels below it?",
            list(VERTICAL_BAR_OPTIONS),
        )
        if chosen is None:
            return None
        continuous_vertical_bars = VERTICAL_BAR_OPTIONS[chosen]
    return continuous_vertical_bars, bottom_story_cover


TOP_JOINTS_ONLY = "joints"   # topmost level: BCC and joint shear left out, Ve kept

TOP_LEVEL_OPTIONS = {
    "Yes - check them (NSCP 418.7.3, 418.8; ACI 18.7.3, 18.8)": True,
    "No - leave them out; design the topmost columns for the analysis shear": False,
    "BCC and joint shear only - leave those out; keep Ve (NSCP 418.7.6; ACI 18.7.6)":
        TOP_JOINTS_ONLY,
}


BASE_MOMENT_GIVEN = "base moment"   # checked, with the moment at the footing given

FOUNDATION_LEVEL_OPTIONS = {
    "Yes - check them (NSCP 418.7.3, 418.7.6, 418.8; ACI 18.7.3, 18.7.6, 18.8)": True,
    "No - leave them out; design these columns for the analysis shear": False,
    "Yes, with a moment at the footing that you give, below the full Mpr (NSCP 418.7.6.1.1; "
    "ACI 18.7.6.1.1)": BASE_MOMENT_GIVEN,
}

BASE_MOMENT_FIELD = "Moment at the footing (kN-m)"


def ask_capacity_check_levels(is_smrf: bool, last: dict | None = None
                              ) -> tuple[bool | str, bool, float | None] | None:
    """Ask whether the capacity-design checks are run at the two levels where
    they usually fail for reasons of geometry.

    Returns ``(check_top_level, check_foundation_level, base_moment)``, or None
    when a dialog is closed. ``check_top_level`` is True, False (BCC, joint
    shear and Ve left out) or ``TOP_JOINTS_ONLY`` (BCC and joint shear left out,
    Ve kept). ``base_moment`` is the largest moment (kN-m) a footing can hold at
    the foot of its column, or None for the full Mpr of the column there.
    Without seismic design there is nothing to ask.
    """
    if not is_smrf:
        return True, True, None
    from utilities._gui_helpers import select_option

    last = last or {}
    chosen = select_option(
        "Column Design - Topmost Level",
        "Run the strong column - weak beam (BCC), joint shear and probable-moment shear "
        "(Ve) checks at the topmost level (the joints on top of the columns with no column "
        "above, and those columns)? One column alone must there be 1.2 times stronger than "
        "the beams, and the check often fails.",
        list(TOP_LEVEL_OPTIONS),
        default_index=list(TOP_LEVEL_OPTIONS.values()).index(last.get("check_top_level", True))
        if last.get("check_top_level", True) in TOP_LEVEL_OPTIONS.values() else 0)
    if chosen is None:
        return None
    top = TOP_LEVEL_OPTIONS[chosen]
    chosen = select_option(
        "Column Design - Foundation Level",
        "Run the BCC, joint shear and probable-moment shear (Ve) checks on the columns of the "
        "bottom-most story (foundation to ground level)? These columns are short, so "
        "Ve = sum of Mpr / clear height becomes very large and a larger section does not "
        "help: the probable moment grows with the section. At a footing the full Mpr of the "
        "column is taken.",
        list(FOUNDATION_LEVEL_OPTIONS),
        default_index=1 if not last.get("check_foundation_level", True)
        else 0 if last.get("base_moment") is None else 2)
    if chosen is None:
        return None
    foundation = FOUNDATION_LEVEL_OPTIONS[chosen]
    if foundation != BASE_MOMENT_GIVEN:
        return top, foundation, None
    base_moment = ask_base_moment(last)
    return None if base_moment is None else (top, True, base_moment)


def ask_base_moment(last: dict | None = None) -> float | None:
    """The largest moment (kN-m, 0 or more) a footing can hold at the foot of its
    column; None when the dialog is closed."""
    from utilities._gui_helpers import enter_values, show_warning

    title = "Column Design - Moment at the Footing"
    saved = (last or {}).get("base_moment")
    defaults = {BASE_MOMENT_FIELD: "" if saved is None else f"{float(saved):g}"}
    while True:
        typed = enter_values(
            title,
            "The largest moment that any footing can hold at the foot of its column. The "
            "probable moment there is then no more than this, in place of the full Mpr that "
            "NSCP 418.7.6.1.1 (ACI 18.7.6.1.1) asks for: a lower value is your judgement, to be "
            "stated in the criteria. 0 is a true pin.",
            [BASE_MOMENT_FIELD], defaults)
        if typed is None:
            return None
        try:
            value = float(typed[BASE_MOMENT_FIELD])
            if not 0.0 <= value < float("inf"):
                raise ValueError
            return value
        except ValueError:
            show_warning("The moment at the footing must be a number, 0 or more (kN-m).",
                         title=title)
            defaults = typed


def base_moment_text(base_moments: dict[str, float]) -> str:
    """How the reports state the moment given at the footings: ``{column: kN-m}``."""
    values = sorted(set(base_moments.values()))
    size = f"{values[0]:g}" if len(values) == 1 else f"{values[0]:g} to {values[-1]:g}"
    count = f"{len(base_moments)} column{'s' if len(base_moments) > 1 else ''}"
    return (f"at most {size} kN-m at the foot of {count}, as given, in place of the full Mpr "
            "(NSCP 418.7.6.1.1; ACI 18.7.6.1.1)")


def ground_floor_text(columns) -> str:
    """How the reports state the columns that take their own Mpr at the ground floor."""
    count = f"{len(columns)} column{'s' if len(columns) > 1 else ''}"
    return (f"own Mpr at the lower end of {count}, not limited by the tie beams "
            "(NSCP 418.7.6.1.1; ACI 18.7.6.1.1, R18.7.6.1.1)")


def base_moment_note(report: pd.DataFrame | None, base_moment) -> str | None:
    """The line of a run summary on the moment given at the footings; None without one."""
    if base_moment is None or report is None:
        return None
    used = report.attrs.get("base_moments") or {}
    if not used:
        return ("The moment given at the footing was not used: no column stands on a support "
                "without beams.")
    return "Moment at the footing for Ve: " + base_moment_text(used) + ". This is your judgement."
