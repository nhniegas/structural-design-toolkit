"""Concrete beam and column design from the terminal (``python main.py beams`` / ``columns``).

``sdt beams``
    Attaches to the model open in ETABS, asks the inputs, reads the forces
    from the analysis results (with the service loads for deflection), designs
    every beam, and saves the results (.xlsx), the calculation report (.pdf)
    and the beam schedules (.dxf) in the folder you choose.

``sdt deflection``
    Checks only the deflection of the beams and girders: the bars of the
    last ``sdt beams`` of the model with the service moments read again from
    ETABS, and a results file of the deflections.

``sdt columns``
    Reads what ``sdt beams`` stored for the model, asks the column inputs,
    designs every column (the SMRF joint checks use the beam bars), and saves
    the results, the calculation report and the column schedule.

Between the two steps everything is kept in a binary store next to the model,
``<model> - design data.pkl``: the extracted tables, the inputs and the
results. It is internal; the files you save are made from it.
"""

from __future__ import annotations

import json
import os
import pickle
import re
import sys
from dataclasses import dataclass, field

import pandas as pd

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))))

from design.criteria import dcr_targets  # noqa: E402
from utilities.latex_help import missing_pdf_reason  # noqa: E402
from utilities.output_folders import SCHEDULES, output_path, subfolder  # noqa: E402
from utilities.ordering import natural_key  # noqa: E402

STORE_SUFFIX = " - design data.pkl"
# Where the classes of a stored design were before the design folders (v0.3.8 and earlier).
MOVED_MODULES = {
    "design.concrete_workflow": "design.concrete.workflow",
    "design.beam_deflection": "design.concrete.beams.deflection",
    "design.beam_carriers": "design.concrete.beams.carriers",
    "design.column_slenderness": "design.concrete.columns.slenderness",
    "design.column_interaction": "design.concrete.columns.interaction",
    "design.dcr_targets": "design.criteria.dcr_targets",
    "design.code_config": "design.criteria.code_config",
}


class StoreReader(pickle.Unpickler):
    """Reads a stored design, also one saved before the modules were moved (a column
    report keeps the slenderness geometry of its columns, which is such a class)."""

    def find_class(self, module, name):
        return super().find_class(MOVED_MODULES.get(module, module), name)
# Columns that hold names: kept as text (everything else that looks like a
# number becomes one, as the old workbook did).
TEXT_COLUMNS = {
    "UniqueName", "Label", "Story", "Combo", "SectProp", "Name", "GUID", "Element",
    "UniquePtI", "UniquePtJ", "UniquePt1", "UniquePt2", "UniquePt3", "UniquePt4",
    "BeamBay", "ColumnBay", "WallBay", "PointBay", "Beam", "Column", "DesignType",
    "Shape", "Material", "Tributary method", "Governed by",
}


def numeric_like(table: pd.DataFrame) -> pd.DataFrame:
    """Number-like text as numbers, except in the name columns."""
    table = table.copy()
    for column in table.columns:
        if column in TEXT_COLUMNS or table[column].dtype != object:
            continue
        values = table[column].replace({"None": None, "": None})
        converted = pd.to_numeric(values, errors="coerce")
        if converted.notna().sum() == values.notna().sum():
            table[column] = converted
        else:
            table[column] = values
    return table


@dataclass
class DesignStore:
    """What the beam and column steps share for one model."""

    model_path: str
    model_saved: float                      # model file time when extracted
    tables: dict[str, pd.DataFrame] = field(default_factory=dict)
    inputs: dict = field(default_factory=dict)
    beam_results: pd.DataFrame | None = None
    column_report: pd.DataFrame | None = None
    column_groups: list | None = None
    joint_results: pd.DataFrame | None = None

    @staticmethod
    def path_for(model_path: str) -> str:
        return os.path.splitext(os.path.normpath(model_path))[0] + STORE_SUFFIX

    @property
    def path(self) -> str:
        return self.path_for(self.model_path)

    def save(self) -> str:
        with open(self.path, "wb") as handle:
            pickle.dump(self, handle, protocol=pickle.HIGHEST_PROTOCOL)
        return self.path

    @classmethod
    def load(cls, model_path: str) -> "DesignStore | None":
        try:
            with open(cls.path_for(model_path), "rb") as handle:
                return StoreReader(handle).load()
        except (OSError, pickle.UnpicklingError, EOFError, AttributeError, ImportError):
            return None

    def keep_columns_of(self, previous: "DesignStore | None") -> bool:
        """Carry the column design of an earlier store of the same model over.

        ``sdt beams`` writes a new store. Without this, a beam run on a model the
        design loop (or ``sdt columns``) had designed dropped the column report,
        and ``sdt columns`` / ``sdt schedules`` then found beams only. The column
        results are kept only while the model file is the one they were read from
        (not saved since); the inputs of the earlier run fill in what this run
        does not set. True when column results were carried over.
        """
        if previous is None or previous.column_report is None or previous.is_stale():
            return False
        self.column_report = previous.column_report
        self.column_groups = previous.column_groups
        self.joint_results = previous.joint_results
        for key, value in previous.inputs.items():
            self.inputs.setdefault(key, value)
        return True

    def is_stale(self) -> bool:
        """True when the model file was saved after the extraction."""
        try:
            return os.path.getmtime(self.model_path) > self.model_saved + 1.0
        except OSError:
            return False


def extract(connector, combos: list[str], options, members: list[str] | None = None,
            progress=None, deflection_roles: dict[str, str] | None = None
            ) -> tuple[dict[str, pd.DataFrame], list[str]]:
    """Every table the beam and column design need, from the open model.

    ``deflection_roles`` maps each standard deflection combination to the
    model's own combination for that role (``model_inputs.ask_deflection_roles``).
    """
    from etabs_api.workflows.exporter import ETABSDataExporter

    exporter = ETABSDataExporter(connector)
    exporter.deflection_roles = deflection_roles
    if members is None:
        members = exporter.get_available_members()
    if progress:
        progress("Reading the analysis results and building the factored forces")
    notes = exporter.extract_all(combos, members, options)
    return {name: numeric_like(table) for name, table in exporter.tables.items()}, notes


# =============================================================================
# DIALOGS
# =============================================================================
BEAM_FIELDS = {
    "Beam main bar (mm)": ("dm", 28),
    "Beam stirrup (mm)": ("ds", 12),
    "Beam web (side) bar (mm)": ("dw", 12),
    "Web bar fy (MPa)": ("fyw", 414),
    "Beam cover (mm)": ("cc", 40),
}
COLUMN_FIELDS = {
    "Column main bar (mm)": ("dmain", 25),
    "Column tie (mm)": ("dties", 12),
    "Column cover (mm)": ("cover", 40),
}


def _settings_file() -> str:
    from utilities.user_settings import settings_path as user_settings_path

    return user_settings_path("concrete_design.json")


def _last() -> dict:
    try:
        with open(_settings_file(), encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def _remember(values: dict) -> None:
    saved = _last()
    saved.update(values)
    os.makedirs(os.path.dirname(_settings_file()), exist_ok=True)
    with open(_settings_file(), "w", encoding="utf-8") as handle:
        json.dump(saved, handle, indent=2)


def _ask_numbers(title: str, prompt: str, fields: dict, last: dict) -> dict | None:
    from utilities._gui_helpers import enter_values, show_warning

    defaults = {label: f"{float(last.get(key, value)):g}" for label, (key, value) in fields.items()}
    while True:
        typed = enter_values(title, prompt, list(fields), defaults)
        if typed is None:
            return None
        try:
            values = {key: float(typed[label]) for label, (key, _) in fields.items()}
            if min(values.values()) <= 0:
                raise ValueError
            return values
        except ValueError:
            show_warning("Every value must be a positive number.", title=title)
            defaults = typed


def attach_etabs():
    """The ETABS session that is running, as a connector; None with a message."""
    from etabs_api.core.connection import attach_running_etabs

    return attach_running_etabs("Design")


def pdelta_method(connector) -> str:
    """The P-delta option of the open model ("None" when it is off, "" when it
    cannot be read)."""
    try:
        table = connector.get_data("P-Delta Option Definition")
    except RuntimeError:
        return ""
    if table is None or "AutoMethod" not in getattr(table, "columns", ()):
        return ""
    methods = table["AutoMethod"].dropna().astype(str)
    return methods.iloc[0] if len(methods) else "None"


def confirm_pdelta(connector, title: str) -> bool:
    """False when the user stops because P-delta is off in the model.

    The column slenderness adds only the member effect; the sway effect must
    be in the analysis forces (NSCP 406.7; ACI 6.7).
    """
    from utilities._gui_helpers import select_option

    method = pdelta_method(connector)
    if not method or "iterative" in method.lower():
        return True
    chosen = select_option(
        title, f"P-delta is off in this model (P-Delta option: {method}). The column "
        "slenderness adds the member effect only; the sway of the storeys must come from a "
        "P-delta analysis, or the second-order moments are understated. sdt setup defines it.",
        ["Stop (turn P-delta on, analyse and run sdt beams again)",
         "Continue without the sway effect"])
    return bool(chosen) and chosen.startswith("Continue")


def model_path_of(connector) -> str | None:
    path = os.path.splitext(os.path.normpath(str(connector.sap_model.GetModelFilename())))[0]
    path += ".EDB"
    return path if os.path.isfile(path) else None


def _gravity_options(combos: list[str]) -> list[str]:
    """Combinations offered for the beam seismic shear: no seismic or wind term."""
    plain = [c for c in combos if not re.search(r"\b(EQ|RSA)\d|\bW[XY]\b", c)]
    return plain or combos


# =============================================================================
# BEAMS
# =============================================================================
def run_beams() -> DesignStore | None:
    """Extract, design the beams and save the results, the calculations and the schedules."""
    from design.concrete.beams.calculations import export_beam_pdf
    from design.concrete.beams.design import design_beams
    from design.concrete.beams.options import ask_deflection_limit, ask_earth_cover_stories
    from design.concrete.beams.results import write_beam_results_xlsx
    from design.concrete.beams.schedule import export_beam_dxf
    from etabs_api.workflows.analysis_forces import ask_force_options
    from utilities._gui_helpers import (
        LoadingWindow,
        select_option,
        select_output_directory,
        show_warning,
    )

    title = "Beam Design"
    connector = attach_etabs()
    if connector is None:
        return None
    model_path = model_path_of(connector)
    if model_path is None:
        show_warning("Save the ETABS model first: it has no file yet.", title=title)
        return None
    last = _last()

    ready = prepare_model(connector, model_path, title, "sdt beams", last)
    if ready is None:
        return None
    combos, seismic_key = ready.combos, ready.seismic_key
    options = ask_force_options()
    if options is None:
        return None
    smrf = select_option(title, "SMRF (seismic) design? Gravity beams (on other beams only) "
                         "are designed for gravity in any case.", ["Yes", "No"],
                         default_index=0 if last.get("smrf", True) else 1)
    if smrf is None:
        return None
    smrf = smrf == "Yes"
    gravity = None
    if smrf:
        choices = ready.gravity_choices[:24]  # what one choice dialog can show
        gravity = select_option(title, VE_GRAVITY_PROMPT, choices,
                                default_index=choices.index(ready.gravity_default)
                                if ready.gravity_default in choices else 0)
        if gravity is None:
            return None
    bars = _ask_numbers(title, "Beam bars and cover.", BEAM_FIELDS, last)
    if bars is None:
        return None
    earth_stories = ask_earth_cover_stories(beam_stories(connector), bars["cc"],
                                            last.get("beam_earth_cover_stories"))
    if earth_stories is None:
        return None
    divisor = ask_deflection_limit()
    if divisor is None:
        return None
    from design.concrete.beams.options import ask_deflection_stages

    stages = ask_deflection_stages()
    if stages is None:
        return None
    from design.concrete.beams.options import ask_deflection_section, describe_deflection_section

    flanged = ask_deflection_section()
    if flanged is None:
        return None
    beam_types = (dcr_targets.GIRDER, dcr_targets.BEAM)
    targets = ask_dcr_targets(model_path, title, beam_types)
    if targets is None:
        return None
    carrier_depth = ask_carrier_depth(title, last)
    if carrier_depth is None:
        return None
    compatibility_torsion = ask_compatibility_torsion(title, last)
    if compatibility_torsion is None:
        return None
    office_bar_spacing = ask_bar_spacing(title, last)
    if office_bar_spacing is None:
        return None
    exempt_short_spans = ask_short_span_girders(title, last) if smrf else False
    if exempt_short_spans is None:
        return None
    girder_continuity = ask_girder_continuity(title, last)
    if girder_continuity is None:
        return None
    group = ask_design_group(connector.sap_model, title, last)
    if group is None:
        return None
    folder = select_output_directory("Folder for the beam results, calculations and schedules")
    if not folder:
        return None
    _remember({**({"seismic": seismic_key} if seismic_key else {}), "smrf": smrf,
               "gravity_combo": gravity, **bars, "beam_earth_cover_stories": earth_stories,
               "carrier_depth": carrier_depth,
               "compatibility_torsion": compatibility_torsion,
               "office_bar_spacing": office_bar_spacing,
               "exempt_short_spans": exempt_short_spans,
               "girder_continuity": girder_continuity, "design_group": group})

    from utilities.form_window import ready_to_run

    ready_to_run()   # the questions end here: the form waits for Run
    stem = os.path.splitext(os.path.basename(model_path))[0]
    members = None
    if group:
        from etabs_api.workflows.exporter import ETABSDataExporter

        wanted = set(group_frames(connector.sap_model, group))
        members = [m for m in ETABSDataExporter(connector).get_available_members() if m in wanted]
        if not members:
            show_warning(f"The group {group} has no beam or column to design.", title=title)
            return None
    with dcr_targets.use(targets), LoadingWindow("Beam design") as window:
        tables, notes = extract(connector, combos, options, members=members,
                                progress=window.update,
                                deflection_roles=ready.deflection_roles)
        store = DesignStore(model_path, os.path.getmtime(model_path), tables, {
            "combos": combos, "seismic": seismic_key, "smrf": smrf, "gravity_combo": gravity,
            "beam_bars": bars, "long_limit": divisor,
            "deflection_stages": stages.to_saved(),
            "deflection_flanges": flanged,
            "beam_earth_cover_stories": earth_stories,
            "deflection_roles": ready.deflection_roles,
            "dcr_targets": targets.to_saved(), "carrier_depth": carrier_depth,
            "compatibility_torsion": compatibility_torsion,
            "office_bar_spacing": office_bar_spacing,
            "exempt_short_spans": exempt_short_spans,
            "girder_continuity": girder_continuity,
            "design_group": group,
            "sources": {"model": list(ready.sources.model),
                        "answered": list(ready.sources.answered),
                        "assumed": list(ready.sources.assumed)},
        })
        results = design_beams(tables, smrf, gravity, bars, divisor, progress=window.update,
                               earth_cover_stories=earth_stories, carrier_depth=carrier_depth,
                               compatibility_torsion=compatibility_torsion,
                               office_bar_spacing=office_bar_spacing,
                               exempt_short_spans=exempt_short_spans,
                               deflection_stages=stages, deflection_flanges=flanged,
                               girder_continuity=girder_continuity)
        store.beam_results = results
        kept_columns = store.keep_columns_of(DesignStore.load(model_path))
        store.save()
        window.update("Saving 1 of 3: the results workbook (.xlsx)")
        xlsx = write_beam_results_xlsx(results, output_path(folder, f"{stem} - Beam Design.xlsx"))
        window.update("Saving 2 of 3: the beam schedules (.dxf)")
        dxf = export_beam_dxf(results, subfolder(folder, SCHEDULES))
        window.update("Saving 3 of 3: the calculation report (.pdf, LaTeX)")
        pdf = export_beam_pdf(results, output_path(folder, f"{stem} - Beam Calculations.pdf"),
                              smrf, gravity)
    from design.concrete.results_tables import beam_results_report

    beam_results_report(results).show()
    summary = beam_summary(results, "sdt beams", model_path, len(combos), earth_stories)
    add_targets_to(summary, targets, beam_types)
    if carrier_depth:
        summary.add("Carrier depth", "a beam is at least as deep as the beams it carries")
    if compatibility_torsion:
        summary.add("Beam torsion", "at most phi Tcr (compatibility torsion, NSCP 422.7.3.2; ACI 22.7.3.2)")
        summary.note(TORSION_NOTE)
    summary.add("Beam bar spacing", "office rule, 150 mm clear" if office_bar_spacing
                else "crack control only (NSCP 424.3.2; ACI 24.3.2)")
    add_short_spans_to(summary, results, exempt_short_spans)
    add_continuity_to(summary, results, girder_continuity)
    add_too_shallow_to(summary, results)
    summary.add("Deflection stages", stages.describe())
    summary.add("Deflection section", describe_deflection_section(flanged))
    ready.sources.add_to(summary)
    for note in notes:
        summary.note(note)
    summary.file("Results", xlsx)
    summary.file("Schedules", ", ".join(os.path.basename(p) for p in dxf))
    summary.file("Calculations", pdf or missing_pdf_reason())
    summary.file("Design data", store.path)
    if group:
        summary.add("Members designed", f"group {group} ({len(members)} frames); columns "
                    "next to them whose other beams are outside it are reported, not passed")
    if kept_columns:
        summary.note("The column design of the earlier run of this model was kept in the "
                     "design data (the model was not saved since). Run sdt columns again "
                     "if the beams changed.")
    summary.show(output_path(folder, f"{stem} - Beam Design summary.txt"), popup=True)
    return store


@dataclass
class ModelReady:
    """What a design command settled about the model before its own questions."""

    combos: list[str]
    seismic_key: str | None          # EQ / RSA / Both for the ULS names; None when picked
    gravity_choices: list[str]
    gravity_default: str | None      # the choice closest to 1.2 D + f1 L, for Ve
    deflection_roles: dict[str, str]
    sources: object                  # model_inputs.Sources


VE_GRAVITY_PROMPT = (
    "Gravity combination for the beam seismic shear Ve. It is the factored gravity load on "
    "the span, 1.2 D + f1 L (NSCP 418.6.5.1; ACI 18.6.5.1, NSCP 2015 203.3); the closest combination "
    "is selected. A combination without live load, such as 1.4 D, leaves the live load out.")
SEISMIC_CHOICES = {"Static (EQ)": "EQ", "Response spectrum (RSA)": "RSA", "Both": "Both"}
# The first choice changes nothing in the model. Tagging renames the members of
# the open model, unlocks it and drops its results.
UNNAMED_OPTIONS = {
    "Design them as they are, with their ETABS numbers": "numbers",
    "Tag them now, in this model (it renames the members and drops the results)": "tag",
    "Leave the unnamed members out": "skip",
}


def member_names(connector) -> list[str]:
    """Every beam and column of the open model, named or not."""
    names = []
    for table_name in ("Beam Object Connectivity", "Column Object Connectivity"):
        try:
            table = connector.get_data(table_name)
        except RuntimeError:
            continue
        if table is not None and "UniqueName" in getattr(table, "columns", ()):
            names += table["UniqueName"].astype(str).tolist()
    return list(dict.fromkeys(names))


def prepare_model(connector, model_path: str, title: str, command: str,
                  last: dict | None = None) -> ModelReady | None:
    """Settle what the design needs from the model before the command's own questions.

    On a model set up by ``sdt setup`` and tagged this only asks which seismic
    combinations to design for, as before. On any other model it first shows
    what was found and what is missing, then asks for it: the strength
    combinations, the deflection combinations, and what to do with members
    that still have their ETABS number. The answers are saved with the model.
    None when a dialog is closed or the user stops.
    """
    from etabs_api.workflows import model_inputs as mi
    from utilities._gui_helpers import select_option

    last = last or {}
    combinations = mi.read_combinations(connector)
    names = combinations.names
    standard = mi.standard_strength(names)
    saved = mi.load(model_path)
    roles_now = mi.deflection_roles(names, saved.get("deflection"))
    members = member_names(connector)
    unnamed = mi.unnamed_members(members)
    walls = mi.wall_count(connector)
    sources = mi.Sources()

    ready = mi.Readiness(command)
    if standard:
        ready.found.append(f"{len(standard)} strength combinations named ULS")
    else:
        ready.missing.append(
            "strength combinations: none is named ULS. You pick them from the model's "
            f"{len(combinations.linear)} linear combinations"
            + (f" ({len(combinations.envelopes)} envelopes cannot be designed for)"
               if combinations.envelopes else ""))
    absent = [mi.DEFLECTION_ROLES[role] for role, name in roles_now.items() if name is None]
    if absent:
        ready.missing.append("deflection combinations for: " + ", ".join(absent)
                             + ". You pick an existing one for each, or let the toolkit add it")
    else:
        ready.found.append("the four deflection combinations")
    if unnamed:
        ready.missing.append(
            f"names: {len(unnamed)} of {len(members)} beams and columns still have their "
            "ETABS number. You choose to tag them, design them as they are, or leave them out")
    else:
        ready.found.append(f"{len(members)} named beams and columns")
    if walls:
        ready.warnings.append(f"{walls} wall panels are in the model: walls are not designed")
    method = pdelta_method(connector)
    if method and "iterative" not in method.lower():
        ready.warnings.append(f"P-delta is off (option: {method}): the column slenderness "
                              "needs the sway effect from a P-delta analysis")
    if not ready.confirm(title):
        return None

    # ---- members without a name ----
    if unnamed:
        options = [text for text, key in UNNAMED_OPTIONS.items()
                   if key != "skip" or len(unnamed) < len(members)]
        chosen = select_option(
            title, f"{len(unnamed)} of {len(members)} beams and columns still have the number "
            "ETABS gave them. Tagging gives each its level, type and number (2GX-1, 3-C5), "
            "which the schedules use. Without tags the design still runs: beam lines are then "
            "found from the geometry.", options)
        if chosen is None:
            return None
        choice = UNNAMED_OPTIONS[chosen]
        if choice == "tag":
            from etabs_api.workflows.frame_tagger import auto_tag_frames

            if auto_tag_frames(in_place=True, connector=connector) is None:
                return None
            sources.answered.append("members tagged now")
        elif choice == "numbers":
            connector.include_numeric_members = True
            sources.answered.append(f"{len(unnamed)} members designed with their ETABS numbers")
        else:
            sources.answered.append(f"{len(unnamed)} unnamed members left out")

    # ---- strength combinations ----
    seismic_key = None
    if standard:
        default = ["EQ", "RSA", "Both"].index(last.get("seismic", "RSA")) \
            if last.get("seismic", "RSA") in ("EQ", "RSA", "Both") else 1
        seismic = select_option(title, "Seismic combinations to design for (gravity and wind "
                                "ULS combinations are always included):",
                                list(SEISMIC_CHOICES), default_index=default)
        if seismic is None:
            return None
        seismic_key = SEISMIC_CHOICES[seismic]
        combos = mi.standard_strength(names, seismic_key)
        sources.model.append(f"{len(combos)} strength combinations (ULS names)")
    else:
        picked = mi.ask_strength_combinations(connector, model_path, title, combinations)
        if picked is None:
            return None
        combos, origin = picked
        sources.answered.append(f"{len(combos)} strength combinations ({origin})")
    if not combos:
        return None

    # ---- deflection combinations ----
    roles = mi.ask_deflection_roles(connector, model_path, title, combinations)
    if roles is None:
        return None
    own = [role for role, name in roles.items() if name != role]
    added = [role for role, name in roles.items() if name == role and role not in names]
    if own:
        sources.answered.append(
            "deflection: " + ", ".join(f"{mi.DEFLECTION_ROLES[r]} = {roles[r]}" for r in own))
    if added:
        sources.assumed.append("deflection combinations added by the toolkit from the pattern "
                               "types: " + ", ".join(added))
    if not own and not added:
        sources.model.append("deflection combinations (DEF names)")
    gravity_choices = mi.gravity_options(combinations, combos)
    return ModelReady(combos, seismic_key, gravity_choices,
                      mi.ve_gravity_default(combinations, gravity_choices[:24]), roles, sources)


CODE_LIMITS = "Use the code limits (every ratio 1.00)"
SET_TARGETS = "Set target ratios"
CARRIER_NO = "No - the depths are as modelled"
CARRIER_YES = "Yes - a beam is at least as deep as the beams it carries"


def ask_dcr_targets(model_path: str, title: str, members: tuple[str, ...]
                    ) -> dcr_targets.Targets | None:
    """The target ratios of these member types; None when a dialog is closed.

    The code passes a check at a ratio of 1.00. A target below it is a margin
    the engineer chooses, by member type and check. The targets are saved
    with the model and offered again.
    """
    from etabs_api.workflows import model_inputs as mi
    from utilities._gui_helpers import enter_values, select_option, show_warning

    saved = dcr_targets.Targets.from_saved(mi.load(model_path).get("dcr"))
    mine = saved.lines(members)
    options = [CODE_LIMITS] + (["Use the targets saved for this model"] if mine else []) \
        + [SET_TARGETS]
    chosen = select_option(
        title, "Target ratios (demand / capacity). The code passes a check at 1.00; a lower "
        "target is a margin of your own, by member type and check. The members are designed "
        "to stay at or below it."
        + ("\n\nSaved for this model:\n  " + "\n  ".join(mine) if mine else ""),
        options, default_index=1 if mine else 0)
    if chosen is None:
        return None
    if chosen == CODE_LIMITS:
        return dcr_targets.Targets()
    if chosen != SET_TARGETS:
        return saved
    targets = dcr_targets.Targets(dict(saved.values))
    for member in members:
        checks = dcr_targets.CHECKS[member]
        labels = {words: check for check, words in checks.items()}
        defaults = {words: f"{targets.get(member, check):g}" for words, check in labels.items()}
        while True:
            typed = enter_values(
                title, f"{dcr_targets.TYPE_NAMES[member]}: target ratio of each check. Leave "
                "1 for the code limit; the strong column ratio is at least "
                f"{dcr_targets.code_limit(dcr_targets.STRONG_COLUMN):g}.",
                list(labels), defaults)
            if typed is None:
                return None
            try:
                for words, check in labels.items():
                    targets.set(member, check, float(typed[words]))
                break
            except ValueError as error:
                defaults = dict(typed)
                show_warning(f"{dcr_targets.TYPE_NAMES[member]}: {error} Type a number in "
                             "every box.", title=title)
    mi.save(model_path, dcr=targets.to_saved())
    return targets


def ask_carrier_depth(title: str, last: dict | None = None) -> bool | None:
    """Whether a beam must be at least as deep as the beams it carries."""
    from utilities._gui_helpers import select_option

    chosen = select_option(
        title, "Should a girder or beam be at least as deep as the beams that frame into it? "
        "With a shallower carrier, the bottom bars of the carried beam pass below the "
        "carrier's bottom bars and cannot rest on them. This is a detailing rule of your "
        "own, not a code clause: a carrier that is shallower fails.",
        [CARRIER_NO, CARRIER_YES],
        default_index=1 if (last or {}).get("carrier_depth") else 0)
    return None if chosen is None else chosen == CARRIER_YES


TORSION_ANALYSIS = "The analysis torsion (as ETABS gives it)"
TORSION_COMPATIBILITY = "At most phi Tcr: compatibility torsion (NSCP 422.7.3.2; ACI 22.7.3.2)"
TORSION_NOTE = (
    "Beam torsion was limited to phi Tcr (NSCP 422.7.3.2; ACI 22.7.3.2), which holds where the torsion can "
    "redistribute after cracking. NSCP 422.7.3.3 (ACI 22.7.3.3) then requires the adjoining members to be "
    "designed for the redistributed moments and shears: an analysis with the torsional "
    "stiffness of the beams reduced (a small J modifier) gives them. Cantilevers keep their "
    "analysis torsion.")


def ask_compatibility_torsion(title: str, last: dict | None = None) -> bool | None:
    """Whether the beam torsion is designed as compatibility torsion."""
    from utilities._gui_helpers import select_option

    chosen = select_option(
        title, "Which torsion are the beams designed for?\n\nThe analysis torsion is right "
        "for equilibrium torsion, and for a model whose beams have a reduced torsional "
        "stiffness (J modifier). In a model with the full torsional stiffness, beams that "
        "frame into each other pick up large compatibility torsion; NSCP 422.7.3.2 (ACI 22.7.3.2) lets that be "
        "taken as at most phi Tcr, because it redistributes when the beam cracks. Cantilevers "
        "keep the analysis torsion either way.",
        [TORSION_ANALYSIS, TORSION_COMPATIBILITY],
        default_index=1 if (last or {}).get("compatibility_torsion") else 0)
    return None if chosen is None else chosen == TORSION_COMPATIBILITY


SPACING_OFFICE = "Office rule: at most 150 mm clear between the bars of a face"
SPACING_CODE = "Code only: crack control spacing (NSCP 424.3.2; ACI 24.3.2)"


def ask_bar_spacing(title: str, last: dict | None = None) -> bool | None:
    """Whether the beams follow the office rule of 150 mm clear between bars.
    True for the office rule, False for the code spacing, None when closed."""
    from utilities._gui_helpers import select_option

    chosen = select_option(
        title, "How many bars does a beam face need for spacing?\n\nThe office rule keeps "
        "the clear spacing at 150 mm or less, so a wide beam gets more bars than its strength "
        "needs. The code limits the spacing for crack control only (NSCP 424.3.2; ACI 24.3.2, about 250 mm "
        "centre to centre). The extra bars of the office rule raise the probable moments of "
        "the beam, and with them the capacity shear of the beam and the joint shear and "
        "capacity shear of the columns.",
        [SPACING_OFFICE, SPACING_CODE],
        default_index=0 if (last or {}).get("office_bar_spacing") is True else 1)
    return None if chosen is None else chosen == SPACING_OFFICE


SHORT_SPAN_KEEP = "Apply the SMRF rules to them, as to every girder"
SHORT_SPAN_EXEMPT = "Design them without the SMRF rules"
SHORT_SPAN_NOTE = ("Girders with a clear span under 4d were designed without the SMRF rules of "
                   "NSCP 418.6 (ACI 18.6) (strength ratios, 2.5 % steel limit, probable-moment shear, hoops), "
                   "because they do not qualify as beams of a special moment frame (ACI "
                   "18.6.2.1(a)). They are listed in the 'Seismic rules' column. The columns "
                   "still count their strength in the joint shear and strong column - weak "
                   "beam checks. Each of them is also a deep beam by NSCP 409.9.1.1 (ACI 9.9.1.1) (clear span at "
                   "most 4h) and is designed here as an ordinary beam: the strut-and-tie or "
                   "nonlinear strain design and the distributed steel of NSCP 409.9 (ACI 9.9) are not "
                   "covered. Confirm how each is meant to resist the earthquake.")


ALL_MEMBERS = "All beams and columns of the model"


def model_groups(model) -> list[str]:
    """The ETABS groups that hold frame objects (the group "All" left out)."""
    from etabs_api.core.helpers import as_list

    try:
        names = [str(n) for n in as_list(model.GroupDef.GetNameList(0, [])[1])]
    except Exception:  # noqa: BLE001
        return []
    return [n for n in names if n.upper() != "ALL" and group_frames(model, n)]


def group_frames(model, group: str) -> list[str]:
    """The frame objects of an ETABS group; empty when there is none."""
    from etabs_api.core.helpers import as_list, return_code

    try:
        got = model.GroupDef.GetAssignments(group, 0, [], [])
    except Exception:  # noqa: BLE001
        return []
    if return_code(got) != 0:
        return []
    return [str(n) for t, n in zip(as_list(got[1]), as_list(got[2])) if int(t) == 2]


def ask_design_group(model, title: str, last: dict | None = None) -> str | None:
    """Which members to design: the whole model or one ETABS group. Returns "" for
    the whole model, the group name, or None when closed. Only offered when the
    model has groups of frames."""
    from utilities._gui_helpers import select_option

    groups = model_groups(model)
    if not groups:
        return ""
    choices = [ALL_MEMBERS] + groups
    before = (last or {}).get("design_group") or ""
    chosen = select_option(
        title, "Members to design. Pick an ETABS group to design only its frames (for "
        "example the new members of an addition); the forces still come from the whole "
        "model. Columns designed later from these results take the same members.",
        choices, default_index=choices.index(before) if before in choices else 0)
    if chosen is None:
        return None
    return "" if chosen == ALL_MEMBERS else chosen


def ask_short_span_girders(title: str, last: dict | None = None) -> bool | None:
    """Whether the girders with a clear span under 4d are designed without the
    SMRF rules. True to leave them out, False to keep them, None when closed."""
    from utilities._gui_helpers import select_option

    chosen = select_option(
        title, "Girders with a clear span under 4d.\n\nA beam of a special moment frame "
        "must have a clear span of at least 4 times its effective depth (NSCP 418.6.2.1(a); ACI 18.6.2.1(a)). A "
        "shorter girder does not qualify, and the SMRF rules give it a very large probable-"
        "moment shear that a larger section does not solve. You can design such girders "
        "without the SMRF rules (strength ratios, 2.5 % steel limit, probable-moment shear, "
        "hoops): for the forces of the analysis only. Such a girder is also a deep beam "
        "by NSCP 409.9.1.1 (ACI 9.9.1.1), which this design does not cover: it is designed as an ordinary "
        "beam. The results say which girders this was applied to.",
        [SHORT_SPAN_KEEP, SHORT_SPAN_EXEMPT],
        default_index=1 if (last or {}).get("exempt_short_spans") else 0)
    return None if chosen is None else chosen == SHORT_SPAN_EXEMPT


CONTINUITY_ANCHOR = "No - each girder keeps its own support bars (they anchor in the column)"
CONTINUITY_THROUGH = ("Yes - match the support bars of girders in line, so they run "
                      "through the column")


def ask_girder_continuity(title: str, last: dict | None = None) -> bool | None:
    """Whether the support bars of girders that meet in line at a column are
    matched so they run through it. None when the dialog is closed."""
    from utilities._gui_helpers import select_option

    chosen = select_option(
        title, "Girder bars through the columns.\n\nAt an interior column, the top and "
        "bottom bars at the supports of two girders in line (axes within 1 in 6, in plan) "
        "can be made the same, layer by layer, so they run through the column instead of "
        "anchoring in it. Each layer takes the larger count of the two spans; a narrower "
        "girder takes the most bars that fit and the extra bars of the wider one anchor. "
        "Bottom bars are matched only when the depth step bends at 1 in 6 or flatter "
        "within the column. The girders are designed again with these bars (the probable-"
        "moment shear rises with them). Gravity beams keep their own bars.",
        [CONTINUITY_ANCHOR, CONTINUITY_THROUGH],
        default_index=1 if (last or {}).get("girder_continuity") else 0)
    return None if chosen is None else chosen == CONTINUITY_THROUGH


def add_continuity_to(summary, results, girder_continuity: bool) -> None:
    """Say in the summary what the girder bar matching did."""
    from design.concrete.beams.design import CONTINUITY_NOTE

    if not girder_continuity:
        return
    note = getattr(results, "attrs", {}).get(CONTINUITY_NOTE)
    summary.add("Girder bars through columns", note or "on")


def add_too_shallow_to(summary, results) -> None:
    """List the members left out of the beam design for their small depth."""
    from design.concrete.beams.design import TOO_SHALLOW

    shallow = list(getattr(results, "attrs", {}).get(TOO_SHALLOW, []))
    if shallow:
        summary.note(f"{len(shallow)} members were not designed: too shallow for a top and a "
                     "bottom layer of bars (depth at most 2 x (cover + stirrup + bar)). Check "
                     "them in the model: " + ", ".join(shallow[:20])
                     + (" ..." if len(shallow) > 20 else ""))


def short_span_members(results) -> list[str]:
    """The girders the SMRF rules were not applied to for their short span."""
    from design.concrete.beams.supports import SMRF_SHORT_SPAN

    if results is None or getattr(results, "empty", True) or "Seismic_Rules" not in results:
        return []
    rows = results[results["Seismic_Rules"].astype(str).str.startswith(SMRF_SHORT_SPAN)]
    return sorted(set(rows["UniqueName"].astype(str)), key=natural_key)


def add_short_spans_to(summary, results, exempt_short_spans: bool) -> None:
    """The summary line and note of the short-span choice (nothing when it is off)."""
    if not exempt_short_spans:
        return
    members = short_span_members(results)
    shown = ", ".join(members[:8]) + (f", ... ({len(members)} in all)" if len(members) > 8 else "")
    summary.add("Girders under 4d", f"designed without the SMRF rules: {shown}" if members
                else "none found (the SMRF rules apply to every girder)")
    if members:
        summary.note(SHORT_SPAN_NOTE)


def add_targets_to(summary, targets: dcr_targets.Targets, members: tuple[str, ...]) -> None:
    """List the target ratios in a summary, with what a beam target does to the columns."""
    lines = targets.lines(members)
    for line in lines:
        summary.add("Target ratio", line)
    beams = {dcr_targets.GIRDER, dcr_targets.BEAM} & set(members)
    if any((member, dcr_targets.FLEXURE) in targets.values for member in beams):
        summary.note("A flexure target below 1 adds beam bars. More beam steel raises the "
                     "probable moments, so the column shear Ve and the joint shear demand "
                     "rise with it.")


def beam_stories(connector) -> list[str]:
    """The story of every beam of the open model, in the order ETABS lists them."""
    table = connector.get_data("Beam Object Connectivity")
    if table is None or "Story" not in getattr(table, "columns", ()):
        return []
    return list(dict.fromkeys(table["Story"].dropna().astype(str)))


def beam_summary(results: pd.DataFrame, command: str, model_path: str | None = None,
                 combos: int | None = None, earth_stories=()):
    """The closing summary of a beam design: counts and what fails, by reason."""
    from utilities.run_summary import RunSummary, listed

    summary = RunSummary(command, model_path)
    status = results.groupby(results["UniqueName"].astype(str))["Design_Status"].apply(
        lambda s: next((v for v in s.astype(str) if v != "OK"), "OK"))
    failed = status[status != "OK"]
    summary.add("Beams designed", len(status))
    if combos is not None:
        summary.add("Combinations", combos)
    summary.add("Passing", int((status == "OK").sum()))
    summary.add("Failing", len(failed))
    if earth_stories:
        summary.add("75 mm cover on", ", ".join(map(str, earth_stories)))
    if "Deflection_Check" in results.columns:
        checks = results.drop_duplicates("UniqueName")["Deflection_Check"].astype(str)
        summary.add("Deflection", f"{int(checks.str.startswith('FAIL').sum())} failing of "
                                  f"{len(checks)}")
    for reason, names in failed.groupby(failed).groups.items():
        summary.fail(f"{reason}: {listed(names)}")
    return summary


# =============================================================================
# DEFLECTION ONLY
# =============================================================================
DEFLECTION_REPORT_COLUMNS = ["Story", "UniqueName", "SectProp", "SupportStatus", "Width",
                             "Depth"]


def deflection_table(results: pd.DataFrame) -> pd.DataFrame:
    """One row per beam: the section and its deflection results."""
    from design.concrete.beams.deflection import DEFLECTION_COLUMNS

    top = results[results["Face"].astype(str).eq("TOP")] if "Face" in results.columns \
        else results.drop_duplicates("UniqueName")
    keep = [c for c in DEFLECTION_REPORT_COLUMNS if c in top.columns]
    keep += [c for c in DEFLECTION_COLUMNS if c in top.columns]
    table = top[keep].reset_index(drop=True)
    return table.rename(columns=DEFLECTION_COLUMNS)


def write_deflection_xlsx(table: pd.DataFrame, path: str) -> str:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    book = Workbook()
    sheet = book.active
    sheet.title = "DEFLECTION"
    sheet.append(table.columns.tolist())
    for row in table.astype(object).where(pd.notna(table), None).itertuples(index=False):
        sheet.append(list(row))
    for index, name in enumerate(table.columns, start=1):
        cell = sheet.cell(row=1, column=index)
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="DEEBF7")
        sheet.column_dimensions[get_column_letter(index)].width = min(max(len(str(name)) + 2,
                                                                         10), 32)
    if "UniqueName" in table.columns:
        from utilities._xlsx_values import mark_failures

        mark_failures(sheet, 2, table.columns.get_loc("UniqueName") + 1)
    sheet.freeze_panes = "C2"
    book.save(path)
    return path


SCHEDULE_CHOICES = {
    "Beams and columns": (True, True),
    "Beams and girders only": (True, False),
    "Columns only": (False, True),
}


def write_schedules(store: DesignStore, folder: str, beams: bool, columns: bool,
                    tie_style: str = "crossties", section_scale: float = 20.0) -> list[str]:
    """The beam and girder schedules and the column schedule of a stored design, in
    the Schedules subfolder of ``folder``. Returns the files written."""
    from design.concrete.beams.schedule import export_beam_dxf
    from design.concrete.columns.schedule import export_column_cad_drawings

    target = subfolder(folder, SCHEDULES)
    written: list[str] = []
    if beams and store.beam_results is not None and not store.beam_results.empty:
        written += export_beam_dxf(store.beam_results, target)
    if columns and store.column_report is not None and not store.column_report.empty:
        bars = store.inputs.get("column_bars") or {}
        written += export_column_cad_drawings(
            store.column_report, target, float(bars.get("dmain", 25)),
            float(bars.get("cover", 40)), bool(store.inputs.get("smrf", True)), tie_style,
            store.tables["CONNECTIVITY"], section_scale)
    return written


def run_schedules() -> list[str] | None:
    """sdt schedules: draw the beam and column schedules (DXF) again from a stored
    design (``<model> - design data.pkl`` of sdt beams, sdt columns or sdt design),
    without designing again. No ETABS is needed."""
    from design.concrete.columns.schedule import ask_inner_tie_style, ask_section_scale
    from utilities._gui_helpers import (
        select_open_path,
        select_option,
        select_output_directory,
        show_warning,
    )
    from utilities.run_summary import RunSummary

    title = "Schedules"
    path = select_open_path("Select the design data (<model> - design data.pkl)", ".pkl",
                            "Design data")
    if not path:
        return None
    try:
        with open(path, "rb") as handle:
            store = StoreReader(handle).load()
    except (OSError, pickle.UnpicklingError, EOFError, AttributeError, ImportError) as error:
        show_warning(f"The design data could not be read ({error}).", title=title)
        return None
    has_beams = store.beam_results is not None and not store.beam_results.empty
    has_columns = store.column_report is not None and not store.column_report.empty
    if not (has_beams or has_columns):
        show_warning("This design data holds no designed beams or columns: run sdt beams "
                     "(and sdt columns) or sdt design first.", title=title)
        return None
    choices = [label for label, (b, c) in SCHEDULE_CHOICES.items()
               if (not b or has_beams) and (not c or has_columns)]
    chosen = select_option(title, "Which schedules should be drawn?", choices)
    if chosen is None:
        return None
    beams, columns = SCHEDULE_CHOICES[chosen]
    last = _last()
    tie_style, section_scale = "crossties", 20.0
    if columns:
        tie_style = ask_inner_tie_style()
        if tie_style is None:
            return None
        section_scale = ask_section_scale(last.get("section_scale"))
        if section_scale is None:
            return None
        _remember({"section_scale": section_scale})
    folder = select_output_directory("Folder for the schedules")
    if not folder:
        return None
    from utilities.form_window import ready_to_run

    ready_to_run()   # the questions end here: the form waits for Run
    written = write_schedules(store, folder, beams, columns, tie_style, section_scale)
    summary = RunSummary("sdt schedules", store.model_path)
    summary.add("Design data", os.path.basename(path))
    if columns:
        summary.add("Column sections", f"at 1 : {section_scale:g}, interior ties as "
                                       f"{'crossties' if tie_style == 'crossties' else 'hoops'}")
    summary.add("Schedules written", len(written))
    for file in written:
        summary.file("Schedule", file)
    summary.show(popup=True)
    return written


def run_deflection() -> pd.DataFrame | None:
    """Deflection checks only, with the bars of the last beam design of the model."""
    from design.concrete.beams.deflection import DEFLECTION_COLUMNS, add_deflection_columns
    from design.concrete.beams.options import ask_deflection_limit
    from etabs_api.workflows.exporter import ETABSDataExporter
    from utilities._gui_helpers import LoadingWindow, select_output_directory, show_warning

    title = "Deflection Check"
    connector = attach_etabs()
    if connector is None:
        return None
    model_path = model_path_of(connector)
    if model_path is None:
        show_warning("Save the ETABS model first: it has no file yet.", title=title)
        return None
    store = DesignStore.load(model_path)
    stem = os.path.splitext(os.path.basename(model_path))[0]
    if store is None or store.beam_results is None or store.beam_results.empty:
        show_warning(f"No beam design for {stem}: the deflection needs the beam bars. "
                     "Run sdt beams first.", title=title)
        return None
    from etabs_api.workflows import model_inputs as mi

    roles = mi.ask_deflection_roles(connector, model_path, title)
    if roles is None:
        return None
    if any(str(name).isnumeric() for name in store.beam_results["UniqueName"].astype(str)):
        connector.include_numeric_members = True  # the beams were designed with their numbers
    divisor = ask_deflection_limit()
    if divisor is None:
        return None
    from design.concrete.beams.options import ask_deflection_stages

    stages = ask_deflection_stages("Deflection check")
    if stages is None:
        return None
    from design.concrete.beams.options import ask_deflection_section, describe_deflection_section

    flanged = ask_deflection_section("Deflection check")
    if flanged is None:
        return None
    folder = select_output_directory("Folder for the deflection results")
    if not folder:
        return None
    from utilities.form_window import ready_to_run

    ready_to_run()   # the questions end here: the form waits for Run
    targets = dcr_targets.Targets.from_saved(store.inputs.get("dcr_targets"))
    with dcr_targets.use(targets), LoadingWindow("Deflection check") as window:
        window.update("Reading the service moments of the deflection combinations from ETABS")
        exporter = ETABSDataExporter(connector)
        exporter.deflection_roles = roles
        beams = list(store.beam_results["UniqueName"].astype(str).unique())
        service = exporter.display_service_loads(beams)
        exporter.display_connectivity_data()
        if service is None:
            show_warning("The model has no deflection combinations or no beam results.",
                         title=title)
            return None
        service = numeric_like(service)
        connectivity = numeric_like(exporter.tables["CONNECTIVITY"])
        flanges = None
        if flanged:
            from design.concrete.beams.flanges import flanges_from_table

            window.update("Reading the slab beside each beam (T- and L-beams)")
            flanges = flanges_from_table(exporter.display_slab_flanges(beams))
        results = store.beam_results.drop(columns=[c for c in DEFLECTION_COLUMNS
                                                   if c in store.beam_results.columns])
        checked = add_deflection_columns(results, service, divisor, connectivity,
                                         progress=window.update, stages=stages,
                                         points=(store.tables or {}).get("POINTS"),
                                         flanges=flanges)
        table = deflection_table(checked)
        window.update("Saving the deflection workbook (.xlsx)")
        path = write_deflection_xlsx(table, output_path(folder, f"{stem} - Deflection.xlsx"))
    from utilities.run_summary import RunSummary, listed

    from design.concrete.results_tables import deflection_results_report

    deflection_results_report(table).show()
    status = table["Deflection check"].astype(str)
    failing = table.loc[status.str.startswith("FAIL"), "UniqueName"].astype(str).tolist() \
        if "UniqueName" in table.columns else []
    summary = RunSummary("sdt deflection", model_path)
    summary.add("Beams checked", len(table))
    summary.add("Limits", f"L/360 live, L/{divisor} after attachment of partitions")
    summary.add("Deflection stages", stages.describe())
    summary.add("Deflection section", describe_deflection_section(flanged))
    summary.add("Failing", int(status.str.startswith("FAIL").sum()))
    own = [f"{mi.DEFLECTION_ROLES[role]} = {name}" for role, name in roles.items()
           if name != role]
    summary.add("Combinations", "; ".join(own) if own else "the DEF names of the model")
    add_targets_to(summary, targets, (dcr_targets.GIRDER, dcr_targets.BEAM))
    if failing:
        summary.fail("Deflection (NSCP 424.2.2; ACI 24.2.2): " + listed(failing))
    summary.file("Results", path)
    summary.show(popup=True)
    return table


# =============================================================================
# COLUMNS
# =============================================================================
def run_columns() -> DesignStore | None:
    """Design the columns from the stored beam step and save the outputs."""
    from design.concrete.columns.calculations import export_column_pdf
    from design.concrete.columns.design import design_columns
    from design.concrete.columns.options import (
        ask_capacity_check_levels,
        ask_column_design_options,
    )
    from design.concrete.columns.report import write_column_results_xlsx
    from design.concrete.columns.schedule import (
        ask_inner_tie_style,
        ask_section_scale,
        export_column_cad_drawings,
    )
    from utilities._gui_helpers import (
        LoadingWindow,
        select_option,
        select_output_directory,
        show_warning,
    )

    title = "Column Design"
    connector = attach_etabs()
    if connector is None:
        return None
    model_path = model_path_of(connector)
    if model_path is None:
        show_warning("Save the ETABS model first: it has no file yet.", title=title)
        return None
    store = DesignStore.load(model_path)
    stem = os.path.splitext(os.path.basename(model_path))[0]
    if store is None or store.beam_results is None or store.beam_results.empty:
        show_warning(f"No beam design for {stem}. Run sdt beams first.", title=title)
        return None
    if not confirm_pdelta(connector, title):
        return None
    if store.is_stale():
        go_on = select_option(title, f"The model was saved after the beam design of {stem}. "
                              "The stored forces may be out of date.",
                              ["Stop (run sdt beams again)", "Continue with the stored data"])
        if go_on is None or go_on.startswith("Stop"):
            return None
    last = _last()
    bars = _ask_numbers(title, "Column bars and cover.", COLUMN_FIELDS, last)
    if bars is None:
        return None
    answers = ask_column_design_options(normal_cover=bars["cover"])
    if answers is None:
        return None
    smrf = bool(store.inputs.get("smrf", True))
    levels = ask_capacity_check_levels(smrf, last)
    if levels is None:
        return None
    tie_style = ask_inner_tie_style()
    if tie_style is None:
        return None
    section_scale = ask_section_scale(last.get("section_scale"))
    if section_scale is None:
        return None
    targets = ask_dcr_targets(model_path, title, (dcr_targets.COLUMN,))
    if targets is None:
        return None
    folder = select_output_directory("Folder for the column results, calculations and schedule")
    if not folder:
        return None
    _remember({**bars, "check_top_level": levels[0], "check_foundation_level": levels[1],
               "base_moment": levels[2], "section_scale": section_scale})

    from utilities.form_window import ready_to_run

    ready_to_run()   # the questions end here: the form waits for Run
    with dcr_targets.use(targets), LoadingWindow("Column design") as window:
        report, groups, joints = design_columns(
            store.tables, store.beam_results, smrf, bars["dmain"], bars["dties"], bars["cover"],
            progress=window.update, continuous_vertical_bars=answers[0],
            bottom_story_cover=answers[1], check_top_level=levels[0],
            check_foundation_level=levels[1], base_moment=levels[2])
        store.column_report, store.column_groups, store.joint_results = report, groups, joints
        store.inputs.update({"column_bars": bars, "continuous_bars": answers[0],
                             "bottom_cover": answers[1], "check_top_level": levels[0],
                             "check_foundation_level": levels[1],
                             "base_moment": levels[2],
                             "column_dcr_targets": targets.to_saved()})
        store.save()
        window.update("Saving 1 of 3: the results workbook (.xlsx)")
        xlsx = write_column_results_xlsx(report, groups,
                                         output_path(folder, f"{stem} - Column Design.xlsx"))
        window.update("Saving 2 of 3: the column schedule (.dxf)")
        dxf = export_column_cad_drawings(report, subfolder(folder, SCHEDULES), bars["dmain"], bars["cover"], smrf,
                                         tie_style, store.tables["CONNECTIVITY"],
                                         section_scale)
        window.update("Saving 3 of 3: the calculation report (.pdf, LaTeX)")
        pdf = export_column_pdf(report, output_path(folder, f"{stem} - Column Calculations.pdf"),
                                smrf, bars["dmain"], bars["dties"], bars["cover"])
    from design.concrete.results_tables import column_results_report

    column_results_report(report).show()
    summary = column_summary(report, "sdt columns", model_path, *levels)
    add_targets_to(summary, targets, (dcr_targets.COLUMN,))
    from etabs_api.workflows import model_inputs as mi

    # the forces are those of the beam step: so are the inputs they came from
    mi.Sources(**(store.inputs.get("sources") or {})).add_to(summary)
    walls = mi.wall_count(connector)
    if walls:
        summary.note(f"{walls} wall panels are in the model: walls are not designed.")
    summary.file("Results", xlsx)
    summary.file("Schedule", ", ".join(os.path.basename(p) for p in dxf))
    summary.file("Calculations", pdf or missing_pdf_reason())
    summary.show(output_path(folder, f"{stem} - Column Design summary.txt"), popup=True)
    return store


# What a failing column fails in, from its report rows: (label, column, text that fails).
_COLUMN_FAILURES = (
    ("Flexure / axial", "Flexure_Check", "FAIL"),
    ("Flexure / axial", "Axial_Check", "FAIL"),
    ("Slenderness (NSCP 406.2.6; ACI 6.2.6)", "Slenderness_Check", "FAIL"),
    ("Column shear", "Shear_Check", "FAIL"),
    ("Strong column - weak beam (BCC)", "BCC_Status", "FAIL"),
    ("Joint shear", "Joint_Shear_Status", "FAIL"),
    ("Transverse detailing", "Transverse_Reinforcement_Check", "FAIL"),
    ("SMRF dimensions", "SMRF_Dimension_Check", "FAIL"),
)


def column_summary(report: pd.DataFrame, command: str, model_path: str | None = None,
                   check_top_level: bool = True, check_foundation_level: bool = True,
                   base_moment: float | None = None):
    """The closing summary of a column design: counts and what fails, by check."""
    from design.concrete.columns.options import base_moment_note, ground_floor_text
    from utilities.run_summary import RunSummary, listed

    summary = RunSummary(command, model_path)
    names = report["UniqueName"].astype(str)
    failing = report.loc[report["Column_Design_Status"].astype(str) == "FAIL"]
    failed_names = sorted(set(failing["UniqueName"].astype(str)), key=natural_key)
    summary.add("Columns designed", names.nunique())
    summary.add("Combinations", report["Combo"].astype(str).nunique())
    summary.add("Passing", names.nunique() - len(failed_names))
    summary.add("Failing", len(failed_names))
    if "Slenderness_Check" in report.columns:
        slender = report.loc[report["Slenderness_Check"].astype(str).str.contains(
            "slender, moments magnified|FAIL", regex=True), "UniqueName"].astype(str).nunique()
        summary.add("Slender columns", f"{slender} (member effects, NSCP 406.6.4.5; ACI 6.6.4.5; sway effects "
                                       "from the ETABS P-delta analysis)")
    if report.attrs.get("ground_floor_columns"):
        summary.add("Ve at the ground floor",
                    ground_floor_text(report.attrs["ground_floor_columns"]))
    if check_top_level is False:
        summary.note("BCC, joint shear and Ve were not checked at the topmost level "
                     "(your choice).")
    elif check_top_level is not True:
        summary.note("BCC and joint shear were not checked at the topmost level (your "
                     "choice); Ve was.")
    if not check_foundation_level:
        summary.note("BCC, joint shear and the probable-moment shear Ve were not checked at "
                     "the foundation level (your choice): those columns use the analysis shear.")
    at_footing = base_moment_note(report, base_moment)
    if at_footing:
        summary.note(at_footing)
    seen: dict[str, set[str]] = {}
    for label, column, text in _COLUMN_FAILURES:
        if column not in failing.columns:
            continue
        hit = failing.loc[failing[column].astype(str).str.upper().str.startswith(text),
                          "UniqueName"].astype(str)
        if len(hit):
            seen.setdefault(label, set()).update(hit)
    for label, members in seen.items():
        summary.fail(f"{label}: {listed(sorted(members, key=natural_key))}")
    other = [name for name in failed_names if not any(name in m for m in seen.values())]
    if other:
        summary.fail(f"Other (see the Design Status Reason column): {listed(other)}")
    return summary


if __name__ == "__main__":
    run_beams()
