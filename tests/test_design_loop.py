"""
tests/test_design_loop.py
=========================
Checks for the resizing decisions of etabs_api/workflows/design_loop.py.
No ETABS or Excel is needed.
"""

import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from etabs_api.workflows.design_loop import (  # noqa: E402
    LoopSettings,
    beam_actions,
    column_actions,
    joint_min_side,
    column_needs,
    uls_combinations,
)
from etabs_api.workflows.sections import Limits, Section  # noqa: E402

RANGES = {
    "G": {"width": [300, 600, 100], "depth": [500, 1000, 100]},
    "B": {"width": [200, 400, 100], "depth": [400, 800, 100]},
    "CR": {"size": [400, 1000, 100]},
}
SETTINGS = LoopSettings(combos=[], limits=Limits(), ranges=RANGES)


def g(width, depth):
    return Section("G", width, depth, "C05", "G60")


def cr(width, depth):
    return Section("CR", width, depth, "C05", "G60")


def beam_rows(name, status="OK", top=(2, 0, 0), bottom=(0, 0, 2), width=300, depth=500,
              support="Supported Both Ends", vu=50.0, defl=0.2):
    rows = []
    for face, counts in (("TOP", top), ("BOTTOM", bottom)):
        row = {"UniqueName": name, "Face": face, "Design_Status": status, "Width": width,
               "Depth": depth, "f'c": 34.47, "fy": 413.69, "cc": 40, "ds": 10, "dm": 20,
               "SupportStatus": support, "Vu_left": vu, "Vu_right": vu, "Vu_mid_2h": vu / 2,
               "Defl_ratio": defl}
        for zone in ("left", "mid", "right"):
            for k, n in zip((1, 2, 3), counts):
                row[f"n_{zone}_L{k}"] = n
        rows.append(row)
    return rows


def test_failing_beams_grow_by_their_failure():
    results = pd.DataFrame(
        beam_rows("2GX-1", "FAILED: MAX BARS EXCEEDED (>3 LAYERS)")
        + beam_rows("2GY-1", "FAILED: SHEAR SPACING < 75mm")
        + beam_rows("2GX-5", "FAILED: DEFLECTION (ACI 24.2.2)"))
    sections = {n: g(300, 500) for n in ("2GX-1", "2GY-1", "2GX-5")}
    lengths = {n: 6000.0 for n in sections}
    actions = beam_actions(results, sections, lengths, set(), SETTINGS)
    assert actions["2GX-1"][0] == g(300, 600)
    assert actions["2GY-1"][0] == g(400, 500)
    assert actions["2GX-5"][0] == g(300, 600)


def test_a_beam_line_shares_the_size_unless_the_lengths_differ():
    results = pd.DataFrame(beam_rows("2GX-3", "FAILED: MAX BARS EXCEEDED (>3 LAYERS)")
                           + beam_rows("2GX-3A") + beam_rows("2GX-3B"))
    sections = {n: g(300, 500) for n in ("2GX-3", "2GX-3A", "2GX-3B")}
    lengths = {"2GX-3": 6000.0, "2GX-3A": 6500.0, "2GX-3B": 3000.0}
    actions = beam_actions(results, sections, lengths, set(), SETTINGS, allow_shrink=False)
    assert actions["2GX-3"][0] == g(300, 600)
    assert actions["2GX-3A"][0] == g(300, 600)  # within 30 %
    assert "2GX-3B" not in actions              # half the length: sized on its own


def test_a_cantilever_and_the_span_next_to_it_do_not_pass_their_size_to_each_other():
    cantilever = "Cantilever (Free at PtJ)"
    lengths = {"2GX-4": 3000.0, "2GX-4A": 3200.0, "2GX-4B": 3100.0}   # all within 30 %
    sections = {n: g(300, 500) for n in lengths}

    # the cantilever fails: the spans between columns keep their size
    results = pd.DataFrame(
        beam_rows("2GX-4", "FAILED: DEFLECTION (ACI 24.2.2)", support=cantilever)
        + beam_rows("2GX-4A") + beam_rows("2GX-4B"))
    actions = beam_actions(results, sections, lengths, set(), SETTINGS, allow_shrink=False)
    assert actions["2GX-4"][0] == g(300, 600)
    assert "2GX-4A" not in actions and "2GX-4B" not in actions

    # a span fails: the other span follows it, the cantilever does not
    results = pd.DataFrame(
        beam_rows("2GX-4", support=cantilever)
        + beam_rows("2GX-4A", "FAILED: DEFLECTION (ACI 24.2.2)") + beam_rows("2GX-4B"))
    actions = beam_actions(results, sections, lengths, set(), SETTINGS, allow_shrink=False)
    assert actions["2GX-4A"][0] == g(300, 600) and actions["2GX-4B"][0] == g(300, 600)
    assert "2GX-4" not in actions


def test_a_comfortable_span_can_shrink_whatever_the_cantilever_of_its_line_needs():
    from etabs_api.workflows.design_loop import support_kinds

    cantilever = "Cantilever (Free at PtJ)"
    results = pd.DataFrame(beam_rows("2GX-6", support=cantilever, depth=700, vu=400.0, defl=0.95)
                           + beam_rows("2GX-6A", depth=700, vu=20.0, defl=0.1))
    assert support_kinds(results) == {"2GX-6": "cantilever", "2GX-6A": "span"}
    sections = {"2GX-6": g(300, 700), "2GX-6A": g(300, 700)}
    actions = beam_actions(results, sections, {"2GX-6": 3000.0, "2GX-6A": 3000.0}, set(), SETTINGS)
    assert "2GX-6" not in actions                 # the cantilever is not comfortable: it stays
    assert actions["2GX-6A"][0].depth < 700       # the span shrinks without waiting for it


def test_members_of_a_line_share_a_size_only_up_to_the_largest_bend():
    import math
    from dataclasses import replace

    import pytest

    from etabs_api.workflows.design_loop import beam_directions

    # 2GX-5 runs along X; 2GX-5A bends 10 degrees from it, 2GX-5B bends 30 degrees
    points = pd.DataFrame({
        "UniqueName": ["1", "2", "3", "4"],
        "X": [0.0, 6000.0, 6000.0 + 6000.0 * math.cos(math.radians(10)),
              6000.0 - 6000.0 * math.cos(math.radians(30))],
        "Y": [0.0, 0.0, 6000.0 * math.sin(math.radians(10)), 6000.0 * math.sin(math.radians(30))],
    })
    connectivity = pd.DataFrame({
        "UniqueName": ["2GX-5", "2GX-5A", "2GX-5B", "C1"],
        "DesignType": ["Beam", "Beam", "Beam", "Column"],
        "UniquePtI": ["1", "2", "2", "1"], "UniquePtJ": ["2", "3", "4", "1"]})
    directions = beam_directions(connectivity, points)
    assert set(directions) == {"2GX-5", "2GX-5A", "2GX-5B"}     # the column is left out
    assert directions["2GX-5"] == pytest.approx((1.0, 0.0))

    results = pd.DataFrame(beam_rows("2GX-5", "FAILED: DEFLECTION (ACI 24.2.2)")
                           + beam_rows("2GX-5A") + beam_rows("2GX-5B"))
    sections = {n: g(300, 500) for n in ("2GX-5", "2GX-5A", "2GX-5B")}
    lengths = {n: 6000.0 for n in sections}

    def followers(limit):
        actions = beam_actions(results, sections, lengths, set(),
                               replace(SETTINGS, line_max_bend=limit), allow_shrink=False,
                               directions=directions)
        return sorted(n for n in actions if n != "2GX-5")

    assert followers(15.0) == ["2GX-5A"]               # 10 degrees follows, 30 does not
    assert followers(45.0) == ["2GX-5A", "2GX-5B"]     # the bend the tags allow
    assert followers(5.0) == []                        # each on its own
    # 2GX-5B runs the other way along its line: the direction of a beam has no sign
    assert followers(31.0) == ["2GX-5A", "2GX-5B"]

    # without the coordinates the bend is not checked
    actions = beam_actions(results, sections, lengths, set(), SETTINGS, allow_shrink=False)
    assert sorted(actions) == ["2GX-5", "2GX-5A", "2GX-5B"]
    assert beam_directions(connectivity, None) == {} and beam_directions(None, points) == {}


def test_beams_without_a_support_status_share_their_line_as_before():
    results = pd.DataFrame(beam_rows("2GX-9", "FAILED: DEFLECTION (ACI 24.2.2)")
                           + beam_rows("2GX-9A")).drop(columns="SupportStatus")
    sections = {n: g(300, 500) for n in ("2GX-9", "2GX-9A")}
    actions = beam_actions(results, sections, {"2GX-9": 6000.0, "2GX-9A": 6000.0}, set(),
                           SETTINGS, allow_shrink=False)
    assert actions["2GX-9A"][0] == g(300, 600)


def test_a_comfortable_beam_shrinks_but_not_below_l_over_16():
    results = pd.DataFrame(beam_rows("2GX-7", width=300, depth=700))
    sections = {"2GX-7": g(300, 700)}
    shrunk = beam_actions(results, sections, {"2GX-7": 6000.0}, set(), SETTINGS)
    assert shrunk["2GX-7"][0] == g(300, 600)
    limited = beam_actions(results, sections, {"2GX-7": 11000.0}, set(), SETTINGS)
    assert "2GX-7" not in limited  # 600 < 11000 / 16


def test_a_beam_that_grew_is_not_shrunk_again():
    results = pd.DataFrame(beam_rows("2GX-7", width=300, depth=700))
    actions = beam_actions(results, {"2GX-7": g(300, 700)}, {"2GX-7": 6000.0}, {"2GX-7"},
                           SETTINGS)
    assert actions == {}


def test_a_busy_beam_is_not_shrunk():
    results = pd.DataFrame(beam_rows("2GX-8", bottom=(0, 3, 5), depth=500))
    assert beam_actions(results, {"2GX-8": g(300, 500)}, {"2GX-8": 6000.0}, set(),
                        SETTINGS) == {}


def column_rows(name, **values):
    base = {"UniqueName": name, "Flexure_Check": "PASS", "Axial_Check": "PASS",
            "Shear_Check": "PASS", "SMRF_Dimension_Check": "PASS",
            "Design_Status_Reason": "All applicable checks passed.",
            "Column_Design_Status": "PASS", "Reinforcement_Ratio": 0.02,
            "Flexure_Utilization": 0.9, "Shear_Utilization": 0.5,
            "BCC_Ratio_X": 1.5, "BCC_Ratio_Y": 1.5,
            "Joint_Shear_Utilization_X": 0.6, "Joint_Shear_Utilization_Y": 0.6}
    base.update(values)
    return [base]


def test_column_needs():
    assert column_needs(pd.DataFrame(column_rows("C", Joint_Shear_Utilization_X=1.2))) == {"X"}
    assert column_needs(pd.DataFrame(column_rows("C", BCC_Ratio_Y=1.1))) == {"Y"}
    assert column_needs(pd.DataFrame(column_rows("C", Flexure_Check="FAIL"))) == {"square"}
    assert column_needs(pd.DataFrame(column_rows("C", Reinforcement_Ratio=0.065))) == {"square"}
    assert column_needs(pd.DataFrame(column_rows("C"))) == set()


def test_column_grows_the_side_the_failing_joint_is_measured_along():
    """The report's X and Y are the column's own axes: X the beams along its width
    (local 3), Y those along its depth (local 2). The joint depth is the column
    side along the beams, so that side grows, whatever the column's rotation."""
    sections = {"2-C1": cr(500, 500)}
    in_x = pd.DataFrame(column_rows("2-C1", Joint_Shear_Utilization_X=1.3))
    in_y = pd.DataFrame(column_rows("2-C1", Joint_Shear_Utilization_Y=1.3))
    for angle in (0.0, 90.0, 30.0):
        grown_x = column_actions(in_x, sections, {"2-C1": angle}, {}, set(), SETTINGS)
        grown_y = column_actions(in_y, sections, {"2-C1": angle}, {}, set(), SETTINGS)
        assert grown_x["2-C1"][0] == cr(600, 500)      # the width
        assert grown_y["2-C1"][0] == cr(500, 600)      # the depth
    assert "grow the depth" in grown_y["2-C1"][1]


def test_a_column_is_not_made_smaller_than_the_joint_needs():
    """20 bar diameters of the beam bars (ACI 18.8.2.3): 25 mm bars need 500 mm.

    Shrinking to 400 would fail the joint, grow the column again and, having
    grown, keep it from ever being made smaller."""
    comfortable = column_rows("2-C1", Flexure_Utilization=0.2, Shear_Utilization=0.2,
                              BCC_Ratio_X=5.0, BCC_Ratio_Y=5.0,
                              Joint_Shear_Utilization_X=0.3, Joint_Shear_Utilization_Y=0.3,
                              Reinforcement_Ratio=0.011)
    report = pd.DataFrame(comfortable)
    smrf = LoopSettings(combos=[], limits=Limits(), ranges=RANGES, smrf=True,
                        beam_bars={"dm": 25.0})
    assert joint_min_side(smrf) == 500.0
    assert column_actions(report, {"2-C1": cr(600, 600)}, {}, {}, set(), smrf)["2-C1"][0]         in (cr(500, 600), cr(600, 500))
    assert "2-C1" not in column_actions(report, {"2-C1": cr(500, 500)}, {}, {}, set(), smrf)
    gravity = LoopSettings(combos=[], limits=Limits(), ranges=RANGES, smrf=False)
    assert joint_min_side(gravity) == 0.0
    assert column_actions(report, {"2-C1": cr(500, 500)}, {}, {}, set(), gravity)["2-C1"][0]         in (cr(400, 500), cr(500, 400))


def test_the_loop_dialog_has_boxes_for_the_columns_and_the_iterations():
    from etabs_api.workflows.design_loop import LOOP_FIELDS

    keys = [key for key, _ in LOOP_FIELDS.values()]
    for key in ("column_max", "column_max_ratio", "max_inner", "max_inner_columns"):
        assert key in keys
    assert dict(LOOP_FIELDS.values())["column_max_ratio"] == 2.0


def test_a_lower_column_is_never_smaller_than_the_one_above():
    report = pd.DataFrame(column_rows("2-C1", Flexure_Check="FAIL") + column_rows("GF-C1"))
    sections = {"2-C1": cr(500, 500), "GF-C1": cr(500, 500)}
    above = {"GF-C1": "2-C1"}  # 2-C1 stands on GF-C1
    actions = column_actions(report, sections, {}, above, set(), SETTINGS, allow_shrink=False)
    assert actions["2-C1"][0] == cr(600, 600)
    assert actions["GF-C1"][0] == cr(600, 600)
    assert actions["GF-C1"][1] == "not smaller than 2-C1 above"


def test_a_column_that_grew_itself_keeps_its_own_reason():
    report = pd.DataFrame(column_rows("2-C1", Flexure_Check="FAIL")
                          + column_rows("GF-C1", Flexure_Check="FAIL"))
    sections = {"2-C1": cr(600, 600), "GF-C1": cr(500, 500)}
    actions = column_actions(report, sections, {}, {"GF-C1": "2-C1"}, set(), SETTINGS,
                             allow_shrink=False)
    assert actions["GF-C1"][0] == cr(700, 700)
    assert actions["GF-C1"][1].startswith("grow (square)")


def test_uls_combinations_by_seismic_choice():
    names = ["ULS 100 1.4 DL", "ULS 105 1.2 DL + f LL + 0.5 Lr + 1.0 WX",
             "ULS 107 (1.2 + Ev) DL + f LL + 1.0 EQ3", "ULS 107 (1.2 + Ev) DL + f LL + 1.0 RSA3",
             "SLS 100 1.0 DL + 1.0 LL + 1.0 Lr", "DEF 100 1.0 DL"]
    assert uls_combinations(names, "EQ") == names[:3]
    assert uls_combinations(names, "RSA") == names[:2] + [names[3]]
    assert uls_combinations(names, "Both") == names[:4]


def test_a_failing_column_jumps_to_the_first_size_that_passes_on_the_forces():
    """With a sizer, one analysis moves the column straight to the size that works."""
    report = pd.DataFrame(column_rows("2-C1", Flexure_Check="FAIL"))
    sections = {"2-C1": cr(400, 400)}
    tried = []

    def sizer(member, sizes):
        tried.extend(sizes)
        return next(i for i, size in enumerate(sizes) if size.width >= 700)

    actions = column_actions(report, sections, {}, {}, set(), SETTINGS, allow_shrink=False,
                             sizer=sizer)
    assert actions["2-C1"][0] == cr(700, 700)
    assert tried[:3] == [cr(500, 500), cr(600, 600), cr(700, 700)]
    assert "first size that passes" in actions["2-C1"][1]


def test_without_a_passing_size_the_column_grows_one_size_not_to_the_largest():
    """A check that no size passes is often one a larger section does not help: on a real
    model 42 columns went to 2000 mm this way, and 160 more below them."""
    report = pd.DataFrame(column_rows("2-C1", Flexure_Check="FAIL"))

    def sizer(member, sizes):
        return None

    sizer.why = {"2-C1": "column shear (section too small for the shear steel)"}
    actions = column_actions(report, {"2-C1": cr(500, 500)}, {}, {}, set(), SETTINGS,
                             allow_shrink=False, sizer=sizer)
    new, reason = actions["2-C1"]
    assert new == cr(600, 600)                               # one step, with many sizes above it
    assert "no size up to" in reason and "one size larger" in reason
    assert "column shear" in reason                          # the check that stopped the trials
    plain = column_actions(report, {"2-C1": cr(500, 500)}, {}, {}, set(), SETTINGS,
                           allow_shrink=False, sizer=lambda member, sizes: None)
    assert plain["2-C1"][0] == cr(600, 600)                  # a sizer that keeps no reason


def test_a_column_whose_shear_does_not_come_down_is_not_made_larger_again():
    from etabs_api.workflows.design_loop import (
        column_fails_shear_only,
        stop_unhelped_column_growth,
        stuck_by_kind,
        not_fixed_by_size,
    )

    failing = pd.DataFrame(column_rows("2-C1", Shear_Check="FAIL", Shear_Utilization=1.30)
                           + column_rows("2-C2", Shear_Check="FAIL", Flexure_Check="FAIL",
                                         Shear_Utilization=1.30))
    rows = dict(tuple(failing.groupby("UniqueName")))
    assert column_fails_shear_only(rows["2-C1"]) and not column_fails_shear_only(rows["2-C2"])
    sections = {"2-C1": cr(600, 600), "2-C2": cr(600, 600), "1-C1": cr(600, 600)}
    ratios: dict[str, float] = {}

    def actions():
        return {"2-C1": (cr(700, 700), "grow (square)"), "2-C2": (cr(700, 700), "grow (square)"),
                "1-C1": (cr(700, 700), "not smaller than 2-C1 above")}

    first = actions()
    assert stop_unhelped_column_growth(first, sections, failing, ratios) == []   # first growth
    assert ratios == {"2-C1": 1.30} and first["2-C1"][0] == cr(700, 700)
    sections = {"2-C1": cr(700, 700), "2-C2": cr(700, 700), "1-C1": cr(700, 700)}
    worse = failing.assign(Shear_Utilization=1.28)             # 1.5 % better: not helped
    again = {"2-C1": (cr(800, 800), "grow (square)"), "2-C2": (cr(800, 800), "grow (square)"),
             "1-C1": (cr(800, 800), "not smaller than 2-C1 above")}
    assert stop_unhelped_column_growth(again, sections, worse, ratios) == ["2-C1"]
    assert again["2-C1"][0] == cr(700, 700) and "capacity shear" in again["2-C1"][1]
    assert again["2-C2"][0] == cr(800, 800)                    # it fails flexure too: it grows
    assert "1-C1" not in again                                 # it only followed the stopped one
    kinds = stuck_by_kind(not_fixed_by_size(again, sections))
    assert kinds == {"shear: the capacity shear grows with the section": ["2-C1"]}
    helped = failing.assign(Shear_Utilization=1.05)            # 19 % better: it may grow
    more = {"2-C1": (cr(800, 800), "grow (square)")}
    assert stop_unhelped_column_growth(more, sections, helped, ratios) == []
    assert more["2-C1"][0] == cr(800, 800) and ratios["2-C1"] == 1.05


def test_joint_failures_still_grow_one_side_one_step():
    report = pd.DataFrame(column_rows("2-C1", Joint_Shear_Utilization_X=1.3))
    actions = column_actions(report, {"2-C1": cr(400, 400)}, {"2-C1": 0.0}, {}, set(),
                             SETTINGS, sizer=lambda member, sizes: 3)
    assert actions["2-C1"][0] == cr(500, 400)  # X: the width, one step


def test_column_size_passes_on_real_forces():
    """A 300 mm column cannot carry 4000 kN; an 600 mm column can."""
    import numpy as np

    from design.concrete.columns.sizing import column_size_passes

    def row(side):
        return pd.Series({"UniqueName": "2-C1", "Story": "2F", "DesignType": "Column",
                          "Width": side, "Depth": side, "Diameter": np.nan,
                          "f'c": 28.0, "fy": 415.0, "fys": 415.0})

    forces = pd.DataFrame([{"UniqueName": "2-C1", "Combo": "ULS1", "Station": st, "P": -4000.0,
                            "V2": 50.0, "V3": 20.0, "M2": 60.0, "M3": 150.0}
                           for st in (0.0, 3000.0)])
    small, reason = column_size_passes(row(300.0), forces, 25.0, 10.0, 40.0, False)
    large, _ = column_size_passes(row(600.0), forces, 25.0, 10.0, 40.0, False)
    assert not small and "flexure" in reason
    assert large
    smrf_small, reason = column_size_passes(row(250.0), forces, 25.0, 10.0, 40.0, True)
    assert not smrf_small and "18.7.2.1" in reason


def test_a_size_trial_uses_the_capacity_shear_of_the_design():
    """Ve from the column's own probable moments over its whole length grows faster than
    the shear strength of the section: no size passes. The design takes the clear height
    and stops Ve at what the beams deliver (ACI 18.7.6.1.1); so must the trial."""
    import numpy as np

    from design.concrete.columns.sizing import column_size_passes

    def row(side):
        return pd.Series({"UniqueName": "2-C1", "Story": "2F", "DesignType": "Column",
                          "Width": side, "Depth": side, "Diameter": np.nan,
                          "f'c": 28.0, "fy": 415.0, "fys": 415.0})

    forces = pd.DataFrame([{"UniqueName": "2-C1", "Combo": "ULS1", "Station": st, "P": -1500.0,
                            "V2": 50.0, "V3": 20.0, "M2": 60.0, "M3": 150.0}
                           for st in (0.0, 1500.0)])
    beams = {(direction, end): 250.0 for direction in ("V2", "V3") for end in ("I", "J")}
    for side in (500.0, 900.0, 1200.0):
        alone, reason = column_size_passes(row(side), forces, 25.0, 10.0, 40.0, True)
        assert not alone and "column shear" in reason        # at every size: the old trial
        as_designed, _ = column_size_passes(row(side), forces, 25.0, 10.0, 40.0, True,
                                            clear_height=1500.0, beam_moment_limits=beams)
        assert as_designed
        analysis_shear, _ = column_size_passes(row(side), forces, 25.0, 10.0, 40.0, True,
                                               capacity_design=False)
        assert analysis_shear                                # a level left out of Ve


def test_workbench_sizer_tries_the_sizes_on_the_extracted_forces():
    import numpy as np

    from etabs_api.workflows.design_loop import Workbench

    bench = Workbench.__new__(Workbench)
    bench.settings = LoopSettings(combos=[], smrf=False,
                                  column_bars={"dmain": 25, "dties": 10, "cover": 40})
    bench.progress, bench.stage, bench.last = (lambda text: None), "", ""
    bench.tables = {
        "FRAME DATA": pd.DataFrame([{"UniqueName": "2-C1", "Story": "2F", "DesignType": "Column",
                                     "Width": 300.0, "Depth": 300.0, "Diameter": np.nan,
                                     "f'c": 28.0, "fy": 415.0, "fys": 415.0}]),
        "FACTORED LOADS": pd.DataFrame([{"UniqueName": "2-C1", "Combo": "ULS1", "Station": st,
                                         "P": -4000.0, "V2": 50.0, "V3": 20.0, "M2": 60.0,
                                         "M3": 150.0} for st in (0.0, 3000.0)]),
    }
    sizer = bench.column_sizer()
    index = sizer("2-C1", [cr(350, 350), cr(400, 400), cr(500, 500), cr(600, 600)])
    assert index in (1, 2)  # 400 or 500: the first that carries 4000 kN
    assert sizer("missing", [cr(400, 400)]) is None
    assert sizer.why == {}                                   # a size passed: nothing to explain
    assert sizer("2-C1", [cr(300, 300), cr(320, 320)]) is None
    assert "flexure and axial load" in sizer.why["2-C1"]     # what stopped the largest tried


def test_the_range_shown_holds_the_sizes_the_model_has():
    from etabs_api.workflows.design_loop import ModelSections, sizes_in_model, suggested_range
    from etabs_api.workflows.sections import Section

    found = ModelSections(sections={
        "1": Section("G", 500, 500, "C04", "G60"), "2": Section("G", 300, 700, "C04", "G60"),
        "3": Section("CR", 600, 800, "C04", "G60"),
        "4": Section("C", 600, 600, "C04", "G60", True),
        "5": Section("C", 700, 700, "C04", "G60", True)})
    present = sizes_in_model(found)
    assert present == {"G": {"width": [300, 500], "depth": [500, 700]},
                       "CR": {"size": [600, 800]}, "C": {"diameter": [600, 700]}}
    # a default range is widened to hold the model's sizes, and otherwise kept
    assert suggested_range([250, 400, 50], [300, 500]) == [250, 500, 50]
    assert suggested_range([250, 400, 50], []) == [250, 400, 50]
    # no default range (circular columns): from the model's sizes
    assert suggested_range(None, [600, 700], 100) == [600, 900, 100]
    assert suggested_range(None, []) == []


# ----------------------------------------------------------------- who follows whom in a line
def with_demands(name, moment, shear, **kwargs):
    rows = beam_rows(name, vu=shear, **kwargs)
    for row in rows:
        row["Mu_left"], row["Mu_mid"], row["Mu_right"] = moment, moment / 2, moment
    return rows


def test_a_member_much_less_loaded_than_the_one_that_governs_keeps_its_size():
    failing = "FAILED: MAX BARS EXCEEDED (>3 LAYERS)"
    results = pd.DataFrame(with_demands("2GX-2", 800.0, 400.0, status=failing)
                           + with_demands("2GX-2A", 700.0, 380.0)      # 88 % and 95 %: follows
                           + with_demands("2GX-2B", 500.0, 380.0)      # 63 % of the moment: no
                           + with_demands("2GX-2C", 790.0, 200.0))     # half the shear: no
    sections = {n: g(300, 500) for n in ("2GX-2", "2GX-2A", "2GX-2B", "2GX-2C")}
    lengths = {n: 6000.0 for n in sections}
    actions = beam_actions(results, sections, lengths, set(), SETTINGS, allow_shrink=False)
    assert sorted(actions) == ["2GX-2", "2GX-2A"]

    from dataclasses import replace

    everyone = beam_actions(results, sections, lengths, set(),
                            replace(SETTINGS, line_demand_share=0.0), allow_shrink=False)
    assert sorted(everyone) == sorted(sections)                 # 0 switches the condition off


def test_the_pieces_of_one_span_take_one_size_whatever_their_lengths_and_demands():
    failing = "FAILED: DEFLECTION (ACI 24.2.2)"
    rows = (with_demands("2GX-3", 900.0, 400.0, status=failing) + with_demands("2GX-3A", 100.0, 50.0)
            + with_demands("2GX-3B", 850.0, 390.0))
    for row in rows:      # 3 and 3A were checked as one span of 9 m; 3B is the next span
        row["Defl_span"] = "2GX-3 to 2GX-3A" if row["UniqueName"] != "2GX-3B" else "2GX-3B"
        row["Defl_span_mm"] = 9000.0 if row["UniqueName"] != "2GX-3B" else 4000.0
    results = pd.DataFrame(rows)
    sections = {n: g(300, 500) for n in ("2GX-3", "2GX-3A", "2GX-3B")}
    lengths = {"2GX-3": 7000.0, "2GX-3A": 2000.0, "2GX-3B": 4000.0}     # the ETABS members
    actions = beam_actions(results, sections, lengths, set(), SETTINGS, allow_shrink=False)
    assert actions["2GX-3A"][0] == g(300, 600)      # a short, lightly loaded piece of the same span
    assert "2GX-3B" not in actions                  # the next span is under half as long


def test_a_beam_whose_deflection_does_not_come_down_is_not_made_larger_again():
    from etabs_api.workflows.design_loop import stop_unhelped_deflection_growth

    small, big = g(300, 500), g(300, 600)
    sections = {"2GX-8": small, "2GX-8A": small, "2GX-9": small}
    ratios: dict[str, float] = {}

    def results(a, b):
        return pd.DataFrame(beam_rows("2GX-8", defl=a) + beam_rows("2GX-8A", defl=0.2)
                            + beam_rows("2GX-9", defl=b))

    def actions():
        return {"2GX-8": (big, "grow (deflection)"), "2GX-8A": (big, "same beam line as 2GX-8"),
                "2GX-9": (big, "grow (deflection)")}

    first = actions()
    assert stop_unhelped_deflection_growth(first, sections, results(5.0, 2.0), ratios) == []
    assert first == actions() and ratios == {"2GX-8": 5.0, "2GX-9": 2.0}
    # 2GX-8 hardly moved (the rotation of its support governs); 2GX-9 came down by a third
    second = actions()
    stopped = stop_unhelped_deflection_growth(second, sections, results(4.9, 1.3), ratios)
    assert stopped == ["2GX-8"]
    assert second["2GX-8"][0] == small and "does not help" in second["2GX-8"][1]
    assert "2GX-8A" not in second                    # the member that only followed it stays
    assert second["2GX-9"] == (big, "grow (deflection)") and ratios["2GX-9"] == 1.3
    # and it stays stopped on the next pass
    third = actions()
    assert stop_unhelped_deflection_growth(third, sections, results(4.9, 0.9), ratios) == ["2GX-8"]


def test_the_members_a_larger_size_does_not_fix_are_named_with_the_reason():
    from etabs_api.workflows.design_loop import not_fixed_by_size, stuck_by_kind

    small, big = g(300, 500), g(300, 600)
    sections = {n: small for n in ("2GX-1", "2GX-2", "2GX-3", "2GX-4")}
    actions = {
        "2GX-1": (small, "deflection: no larger size within the limits"),
        "2GX-2": (small, "made larger 3 times for shear and still fails: a larger section does "
                         "not help (the capacity shear grows with it); check the span"),
        "2GX-3": (small, "deflection ratio 4.90 was 5.00 before it was made larger: a larger "
                         "section does not help (the rotation or the movement of its support "
                         "governs); check the framing, not the size"),
        "2GX-4": (big, "grow (deflection)"),                       # this one is being fixed
    }
    stuck = not_fixed_by_size(actions, sections)
    assert sorted(stuck) == ["2GX-1", "2GX-2", "2GX-3"]
    kinds = stuck_by_kind(stuck)
    assert list(kinds.values()) == [["2GX-1"], ["2GX-2"], ["2GX-3"]]
    assert any("support rotates" in kind for kind in kinds)


class _CountingBench:
    """A workbench that counts its analyses and designs; the sizes come from a script."""

    def __init__(self, script, **settings):
        self.settings = LoopSettings(combos=[], **settings)
        self.script = list(script)       # the section changes of each iteration, in order
        self.calls = {"analyze": 0, "extract": 0, "beams": 0, "columns": 0}
        self.lines_logged = []

    def log(self, text=""):
        self.lines_logged.append(text)

    def analyze(self):
        self.calls["analyze"] += 1

    def extract(self):
        self.calls["extract"] += 1

    def design_beams(self):
        self.calls["beams"] += 1
        return pd.DataFrame({"UniqueName": ["B1"], "Design_Status": ["OK"]})

    def design_columns(self, beams):
        self.calls["columns"] += 1
        return pd.DataFrame({"UniqueName": ["C1"], "Column_Design_Status": ["OK"]})

    def sections(self):
        return {}

    def lengths(self):
        return {}

    lines = directions = above = lengths

    def angles(self, columns):
        return {}

    def members(self):
        return ["B1"], ["C1"]

    def column_sizer(self):
        return None

    def apply(self, actions, current, grown):
        return self.script.pop(0) if self.script else []


def _loop_without_actions(monkeypatch, script, **settings):
    from etabs_api.workflows import design_loop as dl

    monkeypatch.setattr(dl, "beam_actions", lambda *a, **k: {})
    monkeypatch.setattr(dl, "column_actions", lambda *a, **k: {})
    bench = _CountingBench(script, **settings)
    return bench, dl.run_design_loop(bench)


def test_an_iteration_after_one_that_changed_nothing_does_not_analyse_again(monkeypatch):
    """Beams, columns and the final check of an unchanged model are one analysis and one
    design of each kind, where they were three analyses."""
    bench, summary = _loop_without_actions(monkeypatch, [])
    assert summary["status"] == "converged" and summary["iterations"] == 3
    assert bench.calls == {"analyze": 1, "extract": 1, "beams": 1, "columns": 1}
    assert len(summary["beams"]) == 1 and len(summary["columns"]) == 1   # the final results
    assert sum("are used as they are" in line for line in bench.lines_logged) == 2


def test_an_iteration_after_a_section_change_analyses_again(monkeypatch):
    from etabs_api.workflows.design_loop import Change

    beam = [Change("B1", "G_300X500_C05_G60", "G_300X600_C05_G60", "grow (failed)")]
    column = [Change("C1", "CR_500X500_C05_G60", "CR_600X600_C05_G60", "grow (failed)")]
    # beams: change, none | columns: change, none | final check: none
    bench, summary = _loop_without_actions(monkeypatch, [beam, [], column, [], []])
    assert summary["status"] == "converged" and summary["iterations"] == 5
    # analysed for iterations 1, 2 and 4; iteration 3 (columns) and 5 (final) reuse
    assert bench.calls["analyze"] == 3 and bench.calls["beams"] == 3
    assert bench.calls["columns"] == 2      # iterations 3 and 4; the final check reuses the last


def test_the_engineer_can_have_every_beam_sized_alone():
    """Yes keeps the sharing with its conditions; No leaves each member to its own results,
    but the pieces of one span still take one size."""
    from etabs_api.workflows.design_loop import line_sharing_text

    rows = pd.DataFrame(beam_rows("2GX-1", status="FAILED: DEFLECTION (ACI 24.2.2)")
                        + beam_rows("2GX-1A") + beam_rows("2GX-1B"))
    sections = {name: g(300, 500) for name in ("2GX-1", "2GX-1A", "2GX-1B")}
    lengths = {name: 6000.0 for name in sections}
    shared = beam_actions(rows, sections, lengths, set(), SETTINGS, allow_shrink=False)
    assert set(shared) == {"2GX-1", "2GX-1A", "2GX-1B"}
    alone_settings = LoopSettings(combos=[], limits=Limits(), ranges=RANGES,
                                  share_line_sizes=False)
    alone = beam_actions(rows, sections, lengths, set(), alone_settings, allow_shrink=False)
    assert set(alone) == {"2GX-1"}
    one_span = rows.assign(Defl_span="2GX-1 to 2GX-1A", Defl_span_mm=12000.0)
    one_span.loc[one_span["UniqueName"] == "2GX-1B", ["Defl_span", "Defl_span_mm"]] = [
        "2GX-1B", 6000.0]
    pieces = beam_actions(one_span, sections, lengths, set(), alone_settings, allow_shrink=False)
    assert set(pieces) == {"2GX-1", "2GX-1A"}                # the two pieces of one span
    assert "its own size" in line_sharing_text(alone_settings)
    assert "30 %" in line_sharing_text(SETTINGS) and "75 %" in line_sharing_text(SETTINGS)


def test_a_beam_no_size_can_bring_under_its_deflection_limit_is_stopped_at_once():
    """A cantilever whose support rotates gained 6 to 8 % a step and grew to the largest
    size, still failing. The question is whether any size can pass."""
    import pytest

    from etabs_api.workflows.design_loop import (
        DEFLECTION_REASON,
        least_deflection_ratio,
        not_fixed_by_size,
        stop_unhelped_deflection_growth,
        stuck_by_kind,
    )

    limits = Limits(beam_max_width=800, beam_max_depth=1200)
    section = g(400, 600)
    # all of it bending: at 800 x 1200 the stiffness is 16 times larger
    assert least_deflection_ratio(4.0, 0.0, section, limits) == pytest.approx(0.25)
    # 1.3 of it from the support: that part stays
    assert least_deflection_ratio(4.0, 1.3, section, limits) == pytest.approx(1.3 + 2.7 / 16)
    assert least_deflection_ratio(2.0, 5.0, section, limits) == pytest.approx(2.0)   # never above

    def results(ratio, support):
        rows = pd.DataFrame(beam_rows("2BX-2", status="FAILED: DEFLECTION (ACI 24.2.2)",
                                      support="Cantilever (Free at PtJ)")
                            + beam_rows("2BX-3", status="FAILED: DEFLECTION (ACI 24.2.2)"))
        rows["Defl_ratio"] = rows["UniqueName"].map({"2BX-2": ratio, "2BX-3": 4.0})
        rows["Defl_support_ratio"] = rows["UniqueName"].map({"2BX-2": support, "2BX-3": 0.0})
        return rows

    sections = {"2BX-2": g(400, 600), "2BX-3": g(400, 600), "2BX-2A": g(400, 600)}

    def actions():
        return {"2BX-2": (g(400, 700), DEFLECTION_REASON),
                "2BX-3": (g(400, 700), DEFLECTION_REASON),
                "2BX-2A": (g(400, 700), "same beam line as 2BX-2")}

    first = actions()
    stopped = stop_unhelped_deflection_growth(first, sections, results(2.6, 1.3), {}, limits)
    assert stopped == ["2BX-2"]                              # at the first iteration, no history
    assert first["2BX-2"][0] == g(400, 600) and "1.30 from the rotation" in first["2BX-2"][1]
    assert "2BX-2A" not in first                             # it only followed
    assert first["2BX-3"][0] == g(400, 700)                  # bending only: 4.0 / 16 passes
    kinds = stuck_by_kind(not_fixed_by_size(first, sections))
    assert list(kinds) == ["deflection: the support rotates or moves"]
    # the support part is small: the beam may grow
    again = actions()
    assert stop_unhelped_deflection_growth(again, sections, results(2.6, 0.3), {}, limits) == []
    # without the limits the question is not asked (the older behaviour)
    plain = actions()
    assert stop_unhelped_deflection_growth(plain, sections, results(2.6, 1.3), {}) == []


# --------------------------------------------------------------------------- #
# v0.8.0: resizing for drift
# --------------------------------------------------------------------------- #
def test_drift_excess_by_story_and_direction():
    from etabs_api.workflows import drift_check as dc

    report = dc.DriftReport(wind_denominator=400.0)
    report.story_drifts["Strength level"] = {
        # 0.7 x 8.5 x 0.0045 = 0.0268 > 0.020 (T 0.9 s): 1.34 of the limit
        ("DRIFT 100 (1.2 + Ev) DL + f LL + 1.0 EQXSD", "2F"): (0.0045, False),
        ("DRIFT 100 (1.2 + Ev) DL + f LL + 1.0 EQYSD", "2F"): (0.0020, False),  # 0.60
        ("WDRIFT 101 1.2 DL + f LL + 0.5 Lr + 1.0 WY", "3F"): (0.0030, True),   # 1.20
    }
    report.level_periods["Strength level"] = {"EQXSD": 0.9, "EQYSD": 0.9}
    report.level_r["Strength level"] = 8.5
    excess = dc.drift_excess(report)
    assert set(excess) == {("2F", "X"), ("3F", "Y")}
    assert excess[("2F", "X")][0] == pytest.approx(0.7 * 8.5 * 0.0045 / 0.020)
    assert excess[("3F", "Y")][0] == pytest.approx(1.2)
    assert dc.combo_direction("WDRIFT 101 1.2 DL + 1.0 WX reversed") == "X"
    assert dc.combo_direction("MY DRIFT", {"MY DRIFT": ("RSAYD", False)}) == "Y"


def test_drift_grows_the_story_columns_and_the_girders_along_it():
    from etabs_api.workflows.design_loop import drift_actions

    sections = {"C1": cr(500, 500), "C2": cr(500, 500), "C3": cr(500, 500),
                "GX1": g(300, 500), "GY1": g(300, 500), "GX9": g(300, 500), "B1":
                Section("B", 250, 400, "C05", "G60")}
    column_story = {"C1": "2F", "C2": "2F", "C3": "3F"}
    beam_story = {"GX1": "2F", "GY1": "2F", "GX9": "RD", "B1": "2F"}
    directions = {"GX1": (1.0, 0.0), "GY1": (0.0, 1.0), "GX9": (1.0, 0.0), "B1": (1.0, 0.0)}
    angles = {"C1": 0.0, "C2": 90.0}
    excess = {("2F", "X"): (1.3, "DRIFT ... EQXSD", "Strength level")}
    actions, largest = drift_actions(excess, sections, column_story, beam_story,
                                     ["GF", "2F", "3F", "RD"], angles, directions, SETTINGS)
    # C1 at 0 degrees: its depth (local 2) is along X; C2 turned 90: its width is
    assert actions["C1"][0].depth > 500 and actions["C1"][0].width == 500
    assert actions["C2"][0].width > 500 and actions["C2"][0].depth == 500
    assert "C3" not in actions                      # another story
    assert actions["GX1"][0].depth > 500            # girder along X at the floor of 2F
    assert "GY1" not in actions and "B1" not in actions and "GX9" not in actions
    assert "grow for drift (2F X, 1.30 of the limit)" in actions["C1"][1]
    assert largest == []


def test_the_loop_resizes_for_drift_until_every_story_passes(monkeypatch):
    from etabs_api.workflows import design_loop as dl
    from etabs_api.workflows.design_loop import Change

    checks = [{("2F", "X"): (1.2, "DRIFT EQXSD", "Strength level")}, {}]
    grew = [Change("C1", "CR_500X500_C05_G60", "CR_500X600_C05_G60", "grow for drift")]
    monkeypatch.setattr(dl, "beam_actions", lambda *a, **k: {})
    monkeypatch.setattr(dl, "column_actions", lambda *a, **k: {})
    monkeypatch.setattr(dl, "drift_actions",
                        lambda *a, **k: ({"C1": (cr(500, 600), "grow for drift")}, []))
    bench = _CountingBench([], resize_for_drift=True)
    bench.script = []
    applied = []

    def apply(actions, current, grown):
        applied.append(actions)
        return grew if len(applied) == 1 else []

    bench.apply = apply
    bench.drift_excess = lambda: checks.pop(0)
    bench.member_stories = lambda: ({"C1": "2F"}, {})
    bench.story_names = lambda: ["GF", "2F"]
    summary = dl.run_design_loop(bench)
    assert summary["status"] == "converged" and summary["drift_rounds"] == 1
    assert "drift passes after 1 resizing for drift" == summary["drift_note"]
    assert any("C1" in a for a in applied) and checks == []
    # without the resizing, the drift is not checked in the loop
    bench2 = _CountingBench([])
    bench2.drift_excess = lambda: (_ for _ in ()).throw(AssertionError("not called"))
    assert dl.run_design_loop(bench2)["drift_rounds"] == 0


def test_the_loop_stops_when_nothing_can_grow_for_drift(monkeypatch):
    from etabs_api.workflows import design_loop as dl

    monkeypatch.setattr(dl, "beam_actions", lambda *a, **k: {})
    monkeypatch.setattr(dl, "column_actions", lambda *a, **k: {})
    monkeypatch.setattr(dl, "drift_actions", lambda *a, **k: ({}, ["C1"]))
    bench = _CountingBench([], resize_for_drift=True)
    bench.drift_excess = lambda: {("2F", "X"): (1.2, "DRIFT EQXSD", "Strength level")}
    bench.member_stories = lambda: ({"C1": "2F"}, {})
    bench.story_names = lambda: ["GF", "2F"]
    summary = dl.run_design_loop(bench)
    assert summary["status"] == "drift not met" and summary["drift_stuck"] == ["C1"]


def test_a_story_failing_both_ways_grows_its_columns_square():
    from etabs_api.workflows.design_loop import drift_actions

    excess = {("2F", "X"): (1.4, "WX", "As modelled"), ("2F", "Y"): (1.4, "WY", "As modelled")}
    actions, _ = drift_actions(excess, {"C1": cr(500, 500)}, {"C1": "2F"}, {}, ["GF", "2F"],
                               {"C1": 0.0}, {}, SETTINGS)
    new = actions["C1"][0]
    assert new.width > 500 and new.depth > 500


# --------------------------------------------------------------------------- #
# v0.11.0: walls in the design loop
# --------------------------------------------------------------------------- #
def test_wall_legs_grow_for_shear_flexure_and_boundary_width():
    from types import SimpleNamespace

    from etabs_api.workflows.design_loop import wall_section_name, wall_thickness_actions

    leg_a = SimpleNamespace(label="W1A", thickness=200.0, panels=[SimpleNamespace(name="P1")])
    leg_b = SimpleNamespace(label="W1B", thickness=250.0, panels=[SimpleNamespace(name="P2")])
    wall = SimpleNamespace(number=1)
    shear = SimpleNamespace(story="2F", problems=["W1A: Vu 900 kN needs Vn ..."], boundary=[],
                            hw=12000.0)
    actions, _ = wall_thickness_actions([(wall, True, [leg_a, leg_b], shear)],
                                        {"2F": 3500.0}, 400.0)
    assert actions == {("W1A", "2F"): (250.0, "grow wall (shear limit)", ["P1"])}
    # a boundary element on a 4 m story needs 4000 / 16 = 250 mm
    boundary = SimpleNamespace(story="GF", problems=[], hw=12000.0,
                               boundary=[{"needed": True, "c": 500.0, "lw": 5000.0}])
    actions, _ = wall_thickness_actions([(wall, True, [leg_a, leg_b], boundary)],
                                        {"GF": 4000.0}, 400.0)
    assert set(actions) == {("W1A", "GF")} and actions[("W1A", "GF")][0] == 250.0
    # c / lw at least 3/8 with hw / lw >= 2: at least 300 mm; past the largest is reported
    deep = SimpleNamespace(story="GF", problems=[], hw=12000.0,
                           boundary=[{"needed": True, "c": 2000.0, "lw": 5000.0}])
    actions, largest = wall_thickness_actions([(wall, True, [leg_a, leg_b], deep)],
                                              {"GF": 4000.0}, 280.0)
    assert actions == {} and largest == ["W1A GF", "W1B GF"]
    assert wall_section_name("SW_250_C04_G60", 300) == "SW_300_C04_G60"
    assert wall_section_name("Wall1", 300) == "Wall1_T300"


def test_only_the_column_that_is_too_small_grows_for_a_joint():
    """400 x 400 stands on 700 x 700 and the joint between them fails: the report gives both the
    ratio of the joint, 1.3, but with the size of the lower column alone it is 0.42."""
    report = pd.DataFrame(
        column_rows("2-C1", End="I", Joint_Shear_Utilization_X=1.3)
        + column_rows("GF-C1", End="J", Joint_Shear_Utilization_X=1.3))
    sections = {"2-C1": cr(400, 400), "GF-C1": cr(700, 700)}
    own = {"2-C1": {("I", "X"): 1.3}, "GF-C1": {("J", "X"): 0.42}}
    above = {"GF-C1": "2-C1"}
    actions = column_actions(report, sections, {}, above, set(), SETTINGS, allow_shrink=False,
                             joint_ratios=own)
    assert actions["2-C1"][0] == cr(500, 400) and "GF-C1" not in actions
    # without the ratios, and where both are too small, both grow
    both = column_actions(report, sections, {}, above, set(), SETTINGS, allow_shrink=False)
    assert both["GF-C1"][0] == cr(800, 700)
    own["GF-C1"]["J", "X"] = 1.05
    assert "GF-C1" in column_actions(report, sections, {}, above, set(), SETTINGS,
                                     allow_shrink=False, joint_ratios=own)


def test_the_joint_ratio_of_each_column_is_kept_by_end_and_axis():
    from design.concrete.columns.design import joint_ratios_of_columns

    joints = pd.DataFrame({
        "Column_End_Members": ["GF-C1:J:X, 2-C1:I:X", "GF-C1:J:X, 2-C1:I:X", "2-C1:J:Y"],
        "Column_Joint_Utilizations": [(0.42, 1.3), (0.5, 1.1), None]})   # the last: blocked
    assert joint_ratios_of_columns(joints) == {
        "GF-C1": {("J", "X"): 0.5}, "2-C1": {("I", "X"): 1.3}}
    assert joint_ratios_of_columns(pd.DataFrame()) == {}
