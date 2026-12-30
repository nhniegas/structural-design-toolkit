"""Checks for the result files, the optional checks and the closing summaries.

Rounded numbers and stated blanks in the workbooks, the levels where the
capacity-design checks may be left out, the 75 mm cover of beams against
earth, the deflection table of the beam report, and the summary every
command prints. None of these tests needs ETABS.
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from design.concrete.beams import calculations as beam_calculations  # noqa: E402
from design.concrete.beams import design as beam_design  # noqa: E402
from design.concrete.beams import options as beam_options  # noqa: E402
from design.concrete.beams import results as beam_results  # noqa: E402
from design.concrete.columns import calculations as col_calculations  # noqa: E402
from design.concrete.columns import options as col_options  # noqa: E402
from design.concrete.columns import report as col_report  # noqa: E402
from design.concrete.columns import schedule as col_schedule  # noqa: E402
from design.concrete.columns import tables as col_tables  # noqa: E402
from design.concrete import workflow as cw  # noqa: E402
from etabs_api.workflows import analysis_forces as af  # noqa: E402
from etabs_api.workflows import design_loop as dl  # noqa: E402
from utilities._xlsx_values import cell_value, is_blank  # noqa: E402
from utilities.run_summary import RunSummary, listed  # noqa: E402


# --------------------------------------------------------------------------
# WORKBOOK CELLS
# --------------------------------------------------------------------------
@pytest.mark.parametrize("value, shown", [
    (0.006002320578210737, 0.01), (112.80456, 112.8), (600.0, 600), (12, 12),
    (0.4, 0.4), ("PASS", "PASS"), (True, True), (np.float64(3.14159), 3.14),
])
def test_numbers_are_rounded_to_two_decimals(value, shown):
    assert cell_value(value) == shown


def test_small_ratios_keep_four_decimals_when_asked():
    assert cell_value(0.006002320578210737, 4) == 0.006


@pytest.mark.parametrize("blank", [None, float("nan"), "", "  ", pd.NA, pd.NaT])
def test_a_blank_is_written_with_its_reason(blank):
    assert is_blank(blank)
    assert cell_value(blank, blank="N/A - circular column") == "N/A - circular column"


def test_an_infinite_ratio_is_written_as_text():
    assert cell_value(float("inf")) == "Infinite"


def test_column_blanks_say_why_they_do_not_apply():
    rectangular = {"Shape": "Rectangular", "Confinement_Check": "PASS"}
    circular = {"Shape": "Circular", "Confinement_Check": "PASS"}
    assert col_report.column_blank_reason("Diameter_mm", rectangular) == "N/A - rectangular column"
    assert col_report.column_blank_reason("Width_mm", circular) == "N/A - circular column"
    assert "rectangular hoops" in col_report.column_blank_reason("Confinement_18_7_5_d", rectangular)
    assert "0.3 Ag" in col_report.column_blank_reason("Confinement_18_7_5_c", rectangular)
    assert "spiral column" in col_report.column_blank_reason("Confinement_18_7_5_a", circular)
    assert "0.3 Ag" in col_report.column_blank_reason("Kf", rectangular)
    off = {"Shape": "Rectangular", "Confinement_Check": "N/A - non-SMRF detailing"}
    assert col_report.column_blank_reason("Kn", off) == "N/A - seismic design is off"


def _column_report(**extra) -> tuple[pd.DataFrame, list]:
    result = {"UniqueName": "C1", "Story": "2F", "Shape": "Rectangular", "Width_mm": 500.0,
              "Depth_mm": 500.0, "Diameter_mm": np.nan, "Longitudinal_Bars": 12,
              "Longitudinal_Bar_Layout": "12 single bars", "Design_Status": "PASS",
              "Reinforcement_Ratio": 0.023561944, "Confinement_18_7_5_b": 0.006002320578,
              "Confinement_18_7_5_d": np.nan, "Confinement_Check": "PASS", **extra}
    checks = [{"UniqueName": "C1", "Combo": "ULS 1", "End": end, "Pu_kN": 112.80456,
               "Mu2_kNm": 1.0, "Mu3_kNm": 66.1649, "phi_Mn_kNm": 420.0,
               "Flexure_Utilization": 0.157535, "Axial_Check": "PASS", "Flexure_Check": "PASS",
               "Strength_Check": "PASS"} for end in ("I", "J")]
    return col_report._build_consolidated_column_report(
        pd.DataFrame([result]), pd.DataFrame(checks), pd.DataFrame(), pd.DataFrame(),
        joint_na_reason="N/A - no beam frames into this end")


def test_column_workbook_has_no_empty_cell_and_no_long_decimal(tmp_path):
    from openpyxl import load_workbook

    report, groups = _column_report()
    path = col_report.write_column_results_xlsx(report, groups, str(tmp_path / "columns.xlsx"))
    sheet = load_workbook(path).active
    headers = [cell.value for cell in sheet[3]]
    row = dict(zip(headers, [cell.value for cell in sheet[4]]))
    assert all(value not in (None, "") for value in row.values())
    assert row["Pᵤ (kN)"] == 112.8
    assert row["ρ Longitudinal"] == 0.0236                        # four decimals for a ratio
    assert row["ρₛ,req from 18.7.5(b)"] == 0.006
    assert row["Diameter (mm)"] == "N/A - rectangular column"
    assert row["ρₛ,req from 18.7.5(d)"].startswith("N/A - rectangular hoops")
    assert row["Slenderness Check"] == col_report.SLENDERNESS_NOT_RUN     # stated, not blank


def test_beam_workbook_drops_the_unused_etabs_fields_and_states_its_blanks(tmp_path):
    from openpyxl import load_workbook

    results = pd.DataFrame({
        "Story": ["2F", "2F"], "UniqueName": ["2GX-1", "2GX-1"], "Face": ["TOP", "BOTTOM"],
        "Mu_left": [123.456789, 61.5], "Diameter": [np.nan, np.nan],
        "NumCBars2": [None, None], "Defl_roof_mm": [None, None],
        "Defl_ratio": [0.4884, 0.4884], "Deflection_Check": ["PASS", "PASS"],
        "Design_Status": ["OK", "OK"],
    })
    path = beam_results.write_beam_results_xlsx(results, str(tmp_path / "beams.xlsx"))
    sheet = load_workbook(path).active
    headers = [cell.value for cell in sheet[1]]
    assert "Diameter" not in headers and "NumCBars2" not in headers
    row = dict(zip(headers, [cell.value for cell in sheet[2]]))
    assert row["Mᵤ, left"] == 123.46
    assert row["Δ roof live (mm)"] == "N/A - not a roof beam"
    assert row["Δ / limit (governing)"] == 0.488


# --------------------------------------------------------------------------
# THE MEMBERS THAT FAIL ARE MARKED IN THE WORKBOOKS
# --------------------------------------------------------------------------
def _fill(cell) -> str:
    return str(cell.fill.fgColor.rgb)[-6:] if cell.fill.fill_type == "solid" else ""


def test_beam_workbook_marks_the_rows_the_name_and_the_results_of_a_failing_beam(tmp_path):
    from openpyxl import load_workbook

    from utilities import _xlsx_values as xv

    results = pd.DataFrame({
        "Story": ["2F"] * 4, "UniqueName": ["2GX-1", "2GX-1", "2GX-2", "2GX-2"],
        "Face": ["TOP", "BOTTOM"] * 2, "Mu_left": [100.0, 50.0, 90.0, 40.0],
        "Deflection_Check": ["PASS", "PASS", "FAIL", "FAIL"],
        "Design_Status": ["OK", "OK", "FAILED: DEFLECTION (ACI 24.2.2)", "OK"],
    })
    path = beam_results.write_beam_results_xlsx(results, str(tmp_path / "beams.xlsx"))
    sheet = load_workbook(path).active
    headers = [cell.value for cell in sheet[1]]
    name, moment = headers.index("UniqueName"), headers.index("Mᵤ, left")
    status = [i for i, cell in enumerate(sheet[4]) if str(cell.value).startswith("FAILED")][0]
    for row in (4, 5):                               # both rows of the beam that fails
        assert _fill(sheet[row][moment]) == xv.FAIL_ROW_FILL
        assert _fill(sheet[row][name]) == xv.FAIL_CELL_FILL
        assert sheet[row][name].font.bold
        assert str(sheet[row][name].font.color.rgb)[-6:] == xv.FAIL_FONT
    assert _fill(sheet[4][status]) == xv.FAIL_CELL_FILL and sheet[4][status].font.bold
    assert _fill(sheet[5][status]) == xv.FAIL_ROW_FILL          # "OK" on the bottom row
    for row in (2, 3):                               # the beam that passes is not marked
        assert all(_fill(cell) not in (xv.FAIL_ROW_FILL, xv.FAIL_CELL_FILL)
                   for cell in sheet[row])
        assert not sheet[row][name].font.bold


def test_column_workbook_marks_every_row_of_a_failing_column(tmp_path):
    from openpyxl import load_workbook

    from utilities import _xlsx_values as xv

    report, groups = _column_report()
    other = report.copy()
    other["UniqueName"] = "2-C2"
    other.loc[other.index[0], "Flexure_Check"] = "FAIL"
    both = pd.concat([report, other], ignore_index=True)
    path = col_report.write_column_results_xlsx(both, groups, str(tmp_path / "columns.xlsx"))
    sheet = load_workbook(path).active
    headers = [cell.value for cell in sheet[3]]
    name = headers.index("Unique Name")
    rows: dict = {}
    for r in range(4, sheet.max_row + 1):
        rows.setdefault(sheet.cell(row=r, column=name + 1).value, []).append(r)
    assert len(rows) == 2
    for label, numbers in rows.items():
        failing = label == "2-C2"
        for r in numbers:
            fills = {_fill(cell) for cell in sheet[r]}
            assert (xv.FAIL_ROW_FILL in fills) == failing
            assert (_fill(sheet[r][name]) == xv.FAIL_CELL_FILL) == failing
    marked = [cell.value for r in rows["2-C2"] for cell in sheet[r]
              if _fill(cell) == xv.FAIL_CELL_FILL and cell.value != "2-C2"]
    assert marked and all(str(value).upper().startswith(xv.FAILING) for value in marked)


def test_deflection_workbook_marks_the_beam_that_fails(tmp_path):
    from openpyxl import load_workbook

    from design.concrete import workflow
    from utilities import _xlsx_values as xv

    table = pd.DataFrame({"Story": ["2F", "2F"], "UniqueName": ["2B-1", "2B-2"],
                          "Deflection check": ["PASS", "FAIL: above the target ratio 0.9"]})
    sheet = load_workbook(workflow.write_deflection_xlsx(table, str(tmp_path / "d.xlsx"))).active
    assert [_fill(cell) for cell in sheet[2]] == ["", "", ""]
    assert [_fill(cell) for cell in sheet[3]] == [xv.FAIL_ROW_FILL, xv.FAIL_CELL_FILL,
                                                  xv.FAIL_CELL_FILL]


def test_a_failing_result_is_told_from_the_rest():
    from utilities._xlsx_values import is_failure

    for text in ("FAIL", "FAILED: SHEAR STRENGTH", "fail: above the target ratio 0.9", "ERROR",
                 "BLOCKED at joint 12", " NOT OK"):
        assert is_failure(text)
    for value in ("PASS", "OK", "N/A - not a roof beam", "Not checked - topmost level", 1.2,
                  None):
        assert not is_failure(value)


# --------------------------------------------------------------------------
# LEVELS WHERE THE CAPACITY-DESIGN CHECKS MAY BE LEFT OUT
# --------------------------------------------------------------------------
def _joint_rows() -> pd.DataFrame:
    row = {"Load_Combo": "ULS 1", "Column_End_Members": "C1:J:X", "Column_Beam_Ratio": 0.9,
           "Strong_Column_Check": "FAIL", "Joint_Shear_Utilization": 1.3,
           "Joint_Shear_Check": "FAIL", "Joint_Check_Reason": "", "BCC_Exempt": False,
           "Sum_Column_Mn_kNm": 90.0, "Sum_Beam_Mn_kNm": 100.0}
    return pd.DataFrame([{**row, "Joint_Point": "top"}, {**row, "Joint_Point": "mid"}])


def test_joints_the_user_left_out_are_marked_and_no_longer_fail():
    joints = col_report._skip_joint_checks(_joint_rows(), {"top": col_report.TOP_LEVEL_SKIPPED})
    top, mid = joints.iloc[0], joints.iloc[1]
    assert top["Strong_Column_Check"] == col_report.TOP_LEVEL_SKIPPED
    assert top["Joint_Shear_Check"] == col_report.TOP_LEVEL_SKIPPED
    assert bool(top["BCC_Exempt"]) and pd.isna(top["Column_Beam_Ratio"])
    assert pd.isna(top["Joint_Shear_Utilization"])
    assert mid["Strong_Column_Check"] == "FAIL" and mid["Column_Beam_Ratio"] == 0.9


def test_nothing_changes_when_every_level_is_checked():
    joints = _joint_rows()
    pd.testing.assert_frame_equal(col_report._skip_joint_checks(joints, {}), joints)


def test_the_report_states_the_level_that_was_left_out():
    joint = {"Joint_Point": "top", "Load_Combo": "ULS 1", "Column_End_Members": "C1:J:X",
             "Column_Beam_Ratio": np.nan, "Strong_Column_Check": col_report.TOP_LEVEL_SKIPPED,
             "Joint_Shear_Utilization": np.nan, "Joint_Shear_Check": col_report.TOP_LEVEL_SKIPPED,
             "Joint_Check_Reason": col_report.TOP_LEVEL_SKIPPED}
    result = {"UniqueName": "C1", "Story": "RD", "Width_mm": 500.0, "Depth_mm": 500.0,
              "Longitudinal_Bars": 12, "Design_Status": "PASS"}
    checks = [{"UniqueName": "C1", "Combo": "ULS 1", "End": end, "Pu_kN": 100.0,
               "Mu2_kNm": 1.0, "Mu3_kNm": 2.0, "phi_Mn_kNm": 50.0, "Flexure_Utilization": 0.1,
               "Axial_Check": "PASS", "Flexure_Check": "PASS", "Strength_Check": "PASS"}
              for end in ("I", "J")]
    report, _ = col_report._build_consolidated_column_report(
        pd.DataFrame([result]), pd.DataFrame(checks), pd.DataFrame(), pd.DataFrame([joint]))
    top = report[report["End"] == "J"].iloc[0]
    assert top["BCC_Ratio_X"] == col_report.TOP_LEVEL_SKIPPED
    assert top["BCC_Status"] == col_report.TOP_LEVEL_SKIPPED
    assert top["Joint_Shear_Status"] == col_report.TOP_LEVEL_SKIPPED
    assert top["Column_Design_Status"] == "PASS"


def test_a_combination_without_a_joint_check_says_where_to_look():
    """Only the governing combinations are evaluated at a joint."""
    joint = {"Joint_Point": "j", "Load_Combo": "ULS 2", "Column_End_Members": "C1:J:X",
             "Column_Beam_Ratio": 1.5, "Strong_Column_Check": "PASS",
             "Joint_Shear_Utilization": 0.5, "Joint_Shear_Check": "PASS"}
    result = {"UniqueName": "C1", "Story": "2F", "Design_Status": "PASS"}
    checks = [{"UniqueName": "C1", "Combo": combo, "End": end, "Pu_kN": 1.0, "Mu2_kNm": 1.0,
               "Mu3_kNm": 1.0, "phi_Mn_kNm": 5.0, "Flexure_Utilization": 0.2,
               "Axial_Check": "PASS", "Flexure_Check": "PASS", "Strength_Check": "PASS"}
              for combo in ("ULS 1", "ULS 2") for end in ("I", "J")]
    report, _ = col_report._build_consolidated_column_report(
        pd.DataFrame([result]), pd.DataFrame(checks), pd.DataFrame(), pd.DataFrame([joint]),
        joint_na_reason="N/A - no beam frames into this end")
    top = report[report["End"] == "J"].set_index("Combo")
    assert top.loc["ULS 2", "BCC_Status"] == "PASS"
    assert top.loc["ULS 1", "BCC_Status"] == col_report.JOINT_OTHER_COMBINATION
    bottom = report[report["End"] == "I"].set_index("Combo")
    assert bottom.loc["ULS 1", "BCC_Status"] == "N/A - no beam frames into this end"


def test_no_seismic_design_asks_nothing_about_the_levels():
    assert col_options.ask_capacity_check_levels(False) == (True, True, None)


def _ask_levels(monkeypatch, foundation, moments=(), last=None):
    """The answers to the two questions and to the dialog of the moment, and what was offered."""
    offered, warned, typed = {}, [], list(moments)

    def choose(title, prompt, options, default_index=0):
        offered[title] = options[default_index]
        return options[0] if "Topmost" in title else foundation and options[foundation - 1]

    def enter(title, prompt, labels, defaults=None):
        offered[title] = defaults[labels[0]]
        return None if not typed else {labels[0]: typed.pop(0)}

    monkeypatch.setattr("utilities._gui_helpers.select_option", choose)
    monkeypatch.setattr("utilities._gui_helpers.enter_values", enter)
    monkeypatch.setattr("utilities._gui_helpers.show_warning",
                        lambda text, title="": warned.append(text))
    return col_options.ask_capacity_check_levels(True, last), offered, warned


def test_the_foundation_level_can_take_a_moment_at_the_footing(monkeypatch):
    assert _ask_levels(monkeypatch, 1)[0] == (True, True, None)
    assert _ask_levels(monkeypatch, 2)[0] == (True, False, None)
    assert _ask_levels(monkeypatch, 3, ["120"])[0] == (True, True, 120.0)
    assert _ask_levels(monkeypatch, 3, ["0"])[0] == (True, True, 0.0)          # a true pin
    levels, _, warned = _ask_levels(monkeypatch, 3, ["", "-5", "nan", "85.5"])
    assert levels == (True, True, 85.5) and len(warned) == 3
    assert _ask_levels(monkeypatch, None)[0] is None                          # closed
    assert _ask_levels(monkeypatch, 3, [])[0] is None                         # closed at the moment


def test_the_foundation_question_offers_the_last_answer_again(monkeypatch):
    title = "Column Design - Foundation Level"
    first, no, given = col_options.FOUNDATION_LEVEL_OPTIONS
    assert _ask_levels(monkeypatch, 1, last={})[1][title] == first
    assert _ask_levels(monkeypatch, 1, last={"base_moment": None})[1][title] == first
    assert _ask_levels(monkeypatch, 1, last={"check_foundation_level": False})[1][title] == no
    _, offered, _ = _ask_levels(monkeypatch, 3, ["90"], last={"base_moment": 90.0})
    assert offered[title] == given and offered["Column Design - Moment at the Footing"] == "90"


def test_a_slenderness_failure_asks_the_loop_for_a_larger_column():
    rows = pd.DataFrame({"Flexure_Check": ["PASS"], "Axial_Check": ["PASS"],
                         "Shear_Check": ["PASS"], "SMRF_Dimension_Check": ["PASS"],
                         "Slenderness_Check": ["FAIL: SLENDERNESS - axis 3: magnifier 1.6"]})
    assert dl.column_needs(rows) == {"square"}
    rows["Slenderness_Check"] = "PASS - not slender"
    assert dl.column_needs(rows) == set()


# --------------------------------------------------------------------------
# BEAMS: 75 mm COVER AGAINST EARTH, DEFLECTION TABLE
# --------------------------------------------------------------------------
def _beam_tables():
    frame = pd.DataFrame({
        "Story": ["GF", "2F", "2F"], "UniqueName": ["GFTB-1", "2GX-1", "2-C1"],
        "SectProp": ["FTB", "G", "C"], "DesignType": ["Beam", "Beam", "Column"],
        "Width": [300, 300, 400], "Depth": [500, 500, 400],
    })
    conn = pd.DataFrame({
        "UniqueName": ["GFTB-1", "2GX-1", "2-C1"], "DesignType": ["Beam", "Beam", "Column"],
        "UniquePtI": ["a", "b", "z"], "UniquePtJ": ["b", "c", "a"],
    })
    return frame, conn


def test_beams_of_the_chosen_levels_get_the_earth_contact_cover():
    frame, conn = _beam_tables()
    bars = {"dm": 20, "ds": 10, "dw": 12, "fyw": 275, "cc": 40}
    table = beam_design.prepare_beam_table(frame, conn, bars, earth_cover_stories=["GF"])
    cover = dict(zip(table["UniqueName"], table["cc"]))
    assert cover == {"GFTB-1": 75.0, "2GX-1": 40.0}
    plain = beam_design.prepare_beam_table(frame, conn, bars)
    assert set(plain["cc"]) == {40.0}


def test_a_typed_cover_above_75_is_kept():
    frame, conn = _beam_tables()
    bars = {"dm": 20, "ds": 10, "dw": 12, "fyw": 275, "cc": 90}
    table = beam_design.prepare_beam_table(frame, conn, bars, earth_cover_stories=["GF"])
    assert set(table["cc"]) == {90.0}
    assert beam_options.ask_earth_cover_stories(["GF", "2F"], 90.0) == []   # nothing to ask


def test_the_beam_report_has_a_deflection_table():
    top = pd.Series({
        "Defl_Ie_left": 3.125e9, "Defl_Ie_mid": 2.039e9, "Defl_Ie_right": 3.125e9,
        "Defl_lambda": 1.454, "Defl_live_mm": 2.05, "Defl_live_limit_mm": 27.78,
        "Defl_roof_mm": None, "Defl_roof_limit_mm": None, "Defl_long_mm": 10.16,
        "Defl_long_limit_mm": 20.83, "Defl_ratio": 0.488, "Deflection_Check": "PASS"})
    table = beam_calculations._beam_deflection_table(top)
    assert table.title == "Deflection (NSCP 424.2; ACI 24.2)"
    live, roof, long_term = table.rows
    assert live[1:] == ["2.05", "27.78", "0.07"]
    assert roof[1] == "N/A - not a roof beam"
    assert long_term[1:] == ["10.16", "20.83", "0.49"]
    assert "Deflection check: PASS" in table.note and "1.454" in table.note


def test_a_beam_without_deflection_data_says_why_and_old_results_get_no_table():
    none = beam_calculations._beam_deflection_table(pd.Series({"Deflection_Check": "NO DEF COMBOS",
                                                  "Defl_ratio": None}))
    assert none.rows == [["Deflection check", "NO DEF COMBOS"]]
    assert beam_calculations._beam_deflection_table(pd.Series({"Design_Status": "OK"})) is None


def test_the_column_plot_caption_reports_bcc_without_drawing_it():
    rows = pd.DataFrame({"BCC_Ratio_X": [1.50, 1.31, "N/A"], "BCC_Ratio_Y": [2.2, 2.0, "N/A"],
                         "BCC_Status": ["PASS", "PASS", "N/A"]})
    text = col_calculations._bcc_caption(rows)
    assert "along X 1.31, along Y 2.00" in text and "PASS" in text and "not drawn" in text
    rows["BCC_Status"] = ["PASS", "FAIL", "N/A"]
    assert "FAIL" in col_calculations._bcc_caption(rows)
    skipped = pd.DataFrame({"BCC_Ratio_X": [col_report.TOP_LEVEL_SKIPPED],
                            "BCC_Status": [col_report.TOP_LEVEL_SKIPPED]})
    assert col_report.TOP_LEVEL_SKIPPED in col_calculations._bcc_caption(skipped)


# --------------------------------------------------------------------------
# FORCES: THE DEAD LOAD SHARE AND THE SPECTRUM FLAG
# --------------------------------------------------------------------------
def _column_table(cases: dict[str, np.ndarray]) -> pd.DataFrame:
    rows = []
    for case, values in cases.items():
        for station, forces in zip((0.0, 3000.0), values):
            row = {"Story": "2F", "Column": "C1", "UniqueName": "C1", "OutputCase": case,
                   "CaseType": "LinRespSpec" if case.startswith("RSA") else "LinStatic",
                   "StepType": "Max" if case.startswith("RSA") else None, "StepNumber": None,
                   "Station": station, "Element": "C1", "ElemStation": station}
            row.update(dict(zip(af.FORCES, forces)))
            rows.append(row)
    return pd.DataFrame(rows)


def test_columns_carry_the_sustained_axial_force_and_the_spectrum_flag():
    dead = np.tile([-1000e3, 0.0, 0.0, 0.0, 0.0, 50e6], (2, 1))
    live = np.tile([-400e3, 0.0, 0.0, 0.0, 0.0, 20e6], (2, 1))
    rsa = np.tile([100e3, 0.0, 0.0, 0.0, 0.0, 80e6], (2, 1))
    forces = af.case_forces(_column_table({"DEAD": dead, "LIVE": live, "RSAX": rsa}), "Column")
    combos = [af.ComboTerms("G", {"DEAD": 1.2, "LIVE": 1.6}),
              af.ComboTerms("E", {"DEAD": 1.2, "LIVE": 0.5}, {"RSAX": 1.0})]
    out = af.combine(forces, combos, "column", sustained_cases=["DEAD"])
    gravity = out[out["Combo"] == "G"]
    np.testing.assert_allclose(gravity["P"], -1.2 * 1000e3 - 1.6 * 400e3)
    np.testing.assert_allclose(gravity["P_sustained"], -1.2 * 1000e3)
    assert not gravity["Spectral"].any()
    seismic = out[out["Combo"] == "E"]
    assert seismic["Spectral"].all() and seismic["Permutation"].nunique() == 8
    np.testing.assert_allclose(seismic["P_sustained"], -1.2 * 1000e3)


def test_beams_keep_the_same_columns_as_before():
    dead = np.tile([0.0, 10e3, 0.0, 0.0, 0.0, 50e6], (2, 1))
    table = _column_table({"DEAD": dead}).rename(columns={"Column": "Beam"})
    out = af.combine(af.case_forces(table, "Beam"), [af.ComboTerms("G", {"DEAD": 1.2})], "beam",
                     sustained_cases=["DEAD"])
    assert "P_sustained" not in out.columns and "Spectral" not in out.columns


def test_the_sustained_force_follows_the_compression_positive_convention():
    table = pd.DataFrame({"P": [-900.0], "P_sustained": [-600.0]})
    converted = col_tables._to_compression_positive(table)
    assert converted["P"].iloc[0] == 900.0 and converted["P_sustained"].iloc[0] == 600.0


# --------------------------------------------------------------------------
# SUMMARIES
# --------------------------------------------------------------------------
def test_a_summary_lists_counts_failures_and_files(tmp_path, capsys):
    summary = RunSummary("sdt columns", r"C:\models\rev01.EDB")
    summary.add("Columns designed", 47).add("Failing", 2)
    summary.fail("Column shear: GF-C1, GF-C2").note("The model was not changed.")
    summary.file("Results", "rev01 - Column Design.xlsx")
    saved = tmp_path / "summary.txt"
    text = summary.show(str(saved))
    printed = capsys.readouterr().out
    for expected in ("SUMMARY - sdt columns", "Model: rev01.EDB", "Columns designed  47",
                     "Needs attention (1):", "Column shear: GF-C1, GF-C2",
                     "Note: The model was not changed.", "rev01 - Column Design.xlsx"):
        assert expected in text and expected in printed
    assert saved.read_text(encoding="utf-8").startswith("=" * 72)
    assert not summary.passed


def test_a_clean_run_says_nothing_needs_attention():
    assert "Nothing needs attention." in RunSummary("sdt beams").add("Beams", 3).text()


def test_long_lists_are_cut_with_the_total():
    assert listed(["a", "b", "c"]) == "a, b, c"
    assert listed([str(n) for n in range(20)], 3) == "0, 1, 2, ... (20 in all)"


def test_the_column_summary_groups_the_failing_columns_by_check():
    report = pd.DataFrame({
        "UniqueName": ["C1", "C1", "C2", "C3"], "Combo": ["U1", "U2", "U1", "U1"],
        "Column_Design_Status": ["FAIL", "PASS", "FAIL", "PASS"],
        "Flexure_Check": ["PASS"] * 4, "Axial_Check": ["PASS"] * 4,
        "Slenderness_Check": ["PASS - not slender", "PASS - not slender",
                              "FAIL: SLENDERNESS - axis 3", "PASS - slender, moments magnified"],
        "Shear_Check": ["FAIL", "PASS", "PASS", "PASS"],
        "BCC_Status": ["PASS"] * 4, "Joint_Shear_Status": ["PASS"] * 4,
        "Transverse_Reinforcement_Check": ["PASS"] * 4, "SMRF_Dimension_Check": ["PASS"] * 4,
    })
    text = cw.column_summary(report, "sdt columns", check_top_level=False).text()
    assert "Columns designed  3" in text and "Failing           2" in text
    assert "Column shear: C1" in text and "Slenderness (NSCP 406.2.6; ACI 6.2.6): C2" in text
    assert "Slender columns   2" in text
    assert "not checked at the topmost level" in text


def test_the_column_summary_says_when_only_bcc_and_joint_shear_are_left_out():
    from design.concrete.columns.options import TOP_JOINTS_ONLY, TOP_LEVEL_OPTIONS

    report = pd.DataFrame({"UniqueName": ["C1"], "Combo": ["U1"],
                           "Column_Design_Status": ["PASS"]})
    text = cw.column_summary(report, "sdt columns", check_top_level=TOP_JOINTS_ONLY).text()
    assert "BCC and joint shear were not checked at the topmost level" in text
    assert "Ve was" in text
    assert list(TOP_LEVEL_OPTIONS.values()) == [True, False, TOP_JOINTS_ONLY]


def test_the_summaries_state_the_moment_given_at_the_footing():
    report = pd.DataFrame({"UniqueName": ["C1"], "Combo": ["U1"],
                           "Column_Design_Status": ["PASS"]})
    assert "footing" not in cw.column_summary(report, "sdt columns").text()
    unused = cw.column_summary(report, "sdt columns", base_moment=80.0).text()
    assert "moment given at the footing was not used" in unused
    report.attrs["base_moments"] = {"C1": 80.0, "C2": 120.0}
    text = " ".join(cw.column_summary(report, "sdt columns", base_moment=report.attrs[
        "base_moments"]).text().split())
    assert "at most 80 to 120 kN-m at the foot of 2 columns, as given" in text
    assert "NSCP 418.7.6.1.1" in text and "your judgement" in text
    settings = dl.LoopSettings(combos=["U1"], base_moment=80.0)
    summary = {"status": "converged", "iterations": 1, "changes": [], "failing": [],
               "beams": None, "columns": report, "drift": {"failed": [], "path": None}}
    loop = " ".join(dl.loop_summary(summary, settings, "m.EDB", "w.EDB", "log", "out").text().split())
    assert "Moment at the footing for Ve" in loop


def test_the_beam_summary_groups_the_failing_beams_by_reason():
    results = pd.DataFrame({
        "UniqueName": ["B1", "B1", "B2", "B2", "B3", "B3"],
        "Design_Status": ["OK", "OK", "FAILED: DEFLECTION (ACI 24.2.2)", "OK", "OK", "OK"],
        "Deflection_Check": ["PASS", "PASS", "FAIL", "FAIL", "PASS", "PASS"]})
    text = cw.beam_summary(results, "sdt beams", combos=25, earth_stories=["GF"]).text()
    assert "Beams designed  3" in text and "Failing         1" in text
    assert "FAILED: DEFLECTION (ACI 24.2.2): B2" in text
    assert "75 mm cover on  GF" in text and "Deflection      1 failing of 3" in text


def test_the_loop_summary_reports_the_net_size_changes_not_every_step():
    changes = [dl.Change("2-C1", "CR_500X500_C04_G60", "CR_600X600_C04_G60", "grow"),
               dl.Change("2-C1", "CR_600X600_C04_G60", "CR_700X700_C04_G60", "grow"),
               dl.Change("2GX-1", "G_300X500_C04_G60", "G_300X600_C04_G60", "grow"),
               dl.Change("2GX-1", "G_300X600_C04_G60", "G_300X500_C04_G60", "shrink")]
    summary = {"status": "converged", "iterations": 7, "changes": changes,
               "failing": ["GF-C1"], "beams": None, "columns": None,
               "drift": {"failed": [], "path": "drift.txt"}}
    settings = dl.LoopSettings(combos=["U1", "U2"], check_foundation_level=False,
                               beam_earth_cover_stories=("GF",))
    text = dl.loop_summary(summary, settings, "m.EDB", "m - DESIGN.EDB", "log.txt", "out").text()
    assert "converged after 7 iterations" in text
    assert "4 in all; 1 members end with another size" in text
    assert "CR_500X500_C04_G60 -> CR_700X700_C04_G60" in text and "2-C1" in text
    assert "G_300X600" not in text                      # back to its first size: not listed
    assert "Members still failing: GF-C1" in text
    assert "every check passes" in text and "foundation level" in text
    assert "75 mm beam cover on: GF" in text


# --------------------------------------------------------------------------
# P-DELTA MUST BE ON FOR THE SWAY EFFECT
# --------------------------------------------------------------------------
class _Connector:
    def __init__(self, table):
        self.table = table

    def get_data(self, name):
        assert name == "P-Delta Option Definition"
        if isinstance(self.table, Exception):
            raise self.table
        return self.table


@pytest.mark.parametrize("method, expected", [
    ("Iterative Based on Loads", "Iterative Based on Loads"), ("None", "None")])
def test_the_pdelta_option_is_read_from_the_model(method, expected):
    table = pd.DataFrame({"AutoMethod": [method, None], "LoadPattern": ["SELFWEIGHT", "SIDL"]})
    assert cw.pdelta_method(_Connector(table)) == expected


def test_columns_go_on_without_asking_when_pdelta_is_on_or_unknown():
    on = pd.DataFrame({"AutoMethod": ["Iterative Based on Loads"]})
    assert cw.confirm_pdelta(_Connector(on), "Column Design") is True
    assert cw.confirm_pdelta(_Connector(RuntimeError("no table")), "Column Design") is True


def test_columns_ask_before_going_on_with_pdelta_off(monkeypatch):
    off = pd.DataFrame({"AutoMethod": ["None"]})
    asked = []

    def choose(title, prompt, options, default_index=0):
        asked.append(prompt)
        return options[choice]

    monkeypatch.setattr("utilities._gui_helpers.select_option", choose)
    choice = 0
    assert cw.confirm_pdelta(_Connector(off), "Column Design") is False
    choice = 1
    assert cw.confirm_pdelta(_Connector(off), "Column Design") is True
    assert "P-delta is off" in asked[0]


def test_a_command_opens_its_summary_in_a_window_and_tests_do_not(monkeypatch, capsys):
    opened = []
    monkeypatch.setattr("utilities._gui_helpers.show_summary",
                        lambda text, title="": opened.append((title, text)))
    summary = RunSummary("sdt design").add("Status", "converged").fail("GF-C1 still fails")
    summary.show()                                    # the default: terminal only
    assert opened == []
    summary.show(popup=True)
    assert opened[0][0] == "Summary - sdt design"
    assert "Needs attention (1):" in opened[0][1] and "GF-C1 still fails" in opened[0][1]
    assert capsys.readouterr().out.count("SUMMARY - sdt design") == 2   # still printed


def test_the_terminal_keeps_the_detail_and_the_window_gets_the_summary(monkeypatch, capsys):
    """A command that printed its detailed results shows the summary in the window only."""
    opened = []
    monkeypatch.setattr("utilities._gui_helpers.show_summary",
                        lambda text, title="": opened.append(text))
    print("=== Iteration 1: beams ===")                    # the command's own detail
    RunSummary("sdt design").add("Status", "converged").show(popup=True, echo=False)
    out = capsys.readouterr().out
    assert "=== Iteration 1: beams ===" in out and "SUMMARY - sdt design" not in out
    assert "SUMMARY - sdt design" in opened[0]


def test_the_design_loop_prints_every_log_line_again(tmp_path, capsys):
    bench = dl.Workbench.__new__(dl.Workbench)
    bench.log_path = str(tmp_path / "log.txt")
    bench.log("=== Iteration 3: columns ===")
    assert "=== Iteration 3: columns ===" in capsys.readouterr().out
    assert "Iteration 3" in (tmp_path / "log.txt").read_text(encoding="utf-8")


def test_a_summary_window_that_cannot_open_does_not_stop_the_command(monkeypatch):
    def broken(text, title=""):
        raise RuntimeError("no display")

    monkeypatch.setattr("utilities._gui_helpers.show_summary", broken)
    assert "SUMMARY - sdt beams" in RunSummary("sdt beams").show(popup=True)


def test_a_summary_that_cannot_open_its_window_falls_back_to_the_terminal(monkeypatch, capsys):
    def broken(text, title=""):
        raise RuntimeError("no display")

    monkeypatch.setattr("utilities._gui_helpers.show_summary", broken)
    RunSummary("sdt check").show(popup=True, echo=False)
    assert "SUMMARY - sdt check" in capsys.readouterr().out


def test_the_loop_draws_the_column_schedule_with_the_chosen_tie_style(tmp_path, monkeypatch):
    """sdt design asks the interior tie style, like sdt columns, and uses it."""
    drawn = []
    monkeypatch.setattr(col_schedule, "export_column_cad_drawings",
                        lambda report, folder, dmain, cover, smrf, style, connectivity, scale=None:
                        drawn.append(style) or [])
    monkeypatch.setattr(col_report, "write_column_results_xlsx", lambda *a, **k: "x")
    monkeypatch.setattr(col_calculations, "export_column_pdf", lambda *a, **k: None)
    working = tmp_path / "m - DESIGN.EDB"
    working.write_text("")
    bench = dl.Workbench.__new__(dl.Workbench)
    bench.progress = lambda text: None
    bench.log_path, bench.verbose = str(tmp_path / "log.txt"), False
    bench.settings = dl.LoopSettings(combos=["U1"], inner_tie_style="hoops")
    bench.tables = {"CONNECTIVITY": pd.DataFrame()}
    bench.column_groups = [("G", ["UniqueName"])]
    columns = pd.DataFrame({"UniqueName": ["C1"]})
    dl.save_final_design(bench, {"beams": None, "columns": columns}, str(working), str(tmp_path))
    assert drawn == ["hoops"]
    # the stubbed PDF was not written: the log says so
    assert "Column calculation report not written" in (tmp_path / "log.txt").read_text()
    assert dl.LoopSettings(combos=[]).inner_tie_style == "crossties"   # the default
