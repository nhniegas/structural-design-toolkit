"""Beam-column joints of a special moment frame: strong column - weak beam and joint shear (NSCP 418.7.3, 418.8; ACI 18.7.3, 18.8).

Since v0.21.0 a face counts as confined only with a beam at least 3/4 of the effective
joint width, in either direction (418.8.4.2); the effective width takes rule (b) of
418.8.4.3 with the beams' insertion-point offsets; and a beam wider than
c2 + 2 min(c2, 0.75 c1) fails the joint (418.6.2.1(c)).
"""

import math
import numpy as np
import pandas as pd
from design.criteria.code_config import CODE
from design.criteria import dcr_targets
from design.concrete.columns.section import (
    ColumnFlexureDesign,
)
from design.concrete.columns.tables import (
    _frame_local_axes,
    _normalize_names,
    _normalize_object_name,
    _numeric,
    _require_columns,
    _section_bending_angle,
    _unit_vector,
)
from design.concrete.columns.layouts import (
    _build_column_section,
)
from design.concrete.columns.flexure import (
    USE_INTERACTION_SURFACE,
    _column_force_at_end,
    _strong_column_hull_combos,
)
from design.concrete.columns.shear import (
    _beam_end_reinforcement,
)
from design.concrete.columns.report import (
    BCC_EXEMPT_TEXT,
)



def _has_concrete_section(design_by_name, member) -> bool:
    """Whether the frame has a concrete section in FRAME DATA (a width and depth, or
    a diameter). Steel braces and null frames have none."""
    if member not in design_by_name.index:
        return False
    row = design_by_name.loc[member]
    if isinstance(row, pd.DataFrame):
        row = row.iloc[0]
    for key in ("Width", "Depth", "Diameter"):
        value = pd.to_numeric(row.get(key), errors="coerce") if key in row else float("nan")
        if pd.notna(value) and value > 0:
            return True
    return False

def _evaluate_smrf_joints(
    column_results: pd.DataFrame,
    connectivity: pd.DataFrame,
    frame_data: pd.DataFrame,
    factored_loads: pd.DataFrame,
    beam_design: pd.DataFrame,
    point_coordinates: dict[str, np.ndarray],
    frame_angles: dict[str, float],
    is_smrf: bool,
    dmain: float,
    dties: float,
    cover: float,
    column_layouts: dict[str, list[tuple[float, float, int]]],
    progress=None,
    beam_offsets: dict[str, float] | None = None,
) -> pd.DataFrame:
    """Evaluate SMRF column/beam ratio, panel shear, and continuity at each joint.

    Beam reinforcement comes from BEAM DESIGN and is held constant across
    combinations; column nominal strength uses the combination-specific axial
    force. The local beam basis uses beta=0 when the ETABS table supplies no beam
    angle (the current Local Axes table contains columns only).
    ``beam_offsets`` (mm, by beam) is how far each beam axis lies off its frame
    line in plan, from the ETABS insertion points, for the effective joint width
    of NSCP 418.8.4.3(b); a beam not in it is on its line.
    """
    if not is_smrf:
        return pd.DataFrame()

    from design.concrete.beams.results import restore_beam_result_labels

    connectivity = connectivity.copy()
    frame_data = frame_data.copy()
    factored_loads = factored_loads.copy()
    # The design export labels its first/second/third bar layers per beam end.
    # Restore those stable names before mapping I/J-end steel into joint checks.
    beam_design = restore_beam_result_labels(beam_design)
    for frame in (connectivity, frame_data, factored_loads, beam_design, column_results):
        if "UniqueName" in frame.columns:
            frame["UniqueName"] = _normalize_names(frame["UniqueName"])
    for point_column in ("UniquePtI", "UniquePtJ"):
        connectivity[point_column] = connectivity[point_column].map(
            _normalize_object_name
        )
    _require_columns(
        beam_design,
        {"UniqueName", "Face", "Width", "Depth", "f'c", "fy", "dm"},
        "BEAM DESIGN",
    )

    connection_by_name = connectivity.drop_duplicates("UniqueName").set_index(
        "UniqueName"
    )
    ends_of = {
        str(member): (_normalize_object_name(i), _normalize_object_name(j))
        for member, i, j in zip(connection_by_name.index, connection_by_name["UniquePtI"],
                                connection_by_name["UniquePtJ"])
    }
    design_by_name = frame_data.drop_duplicates("UniqueName").set_index("UniqueName")
    result_by_name = column_results.drop_duplicates("UniqueName").set_index("UniqueName")
    result_rows = {
        str(name): row for name, row in zip(result_by_name.index,
                                             result_by_name.to_dict("records"))
    }
    beam_result_groups = {
        name: rows.copy()
        for name, rows in beam_design.groupby("UniqueName", dropna=True)
    }
    force_groups = {
        _normalize_object_name(name): rows.copy()
        for name, rows in factored_loads.groupby("UniqueName", dropna=True)
    }
    # The checks vary only with the column axial load, so they run over the
    # column combinations (with their permutations). Beams may have other
    # permutations (their force envelope); their bars are used, not their forces.
    is_column = connectivity["DesignType"].astype(str).str.strip().str.casefold().eq("column")
    column_names = set(connectivity.loc[is_column, "UniqueName"])
    column_loads = factored_loads[factored_loads["UniqueName"].isin(column_names)]
    all_combos = sorted(
        (column_loads if not column_loads.empty else factored_loads)["Combo"]
        .dropna().astype(str).unique()
    )

    columns_at_point: dict[str, list[str]] = {}
    beams_at_point: dict[str, list[str]] = {}
    for member, row in connection_by_name.iterrows():
        point_i = _normalize_object_name(row["UniquePtI"])
        point_j = _normalize_object_name(row["UniquePtJ"])
        kind = str(row["DesignType"]).strip().casefold()
        point_map = columns_at_point if kind == "column" else beams_at_point
        if kind not in {"column", "beam"}:
            continue
        # a "beam" with no concrete section (a steel brace ETABS classes as a beam
        # because it is nearly flat, a null frame) is not part of the RC joint; a
        # concrete beam without its design still blocks the check (it is reported)
        if kind == "beam" and str(member) not in beam_result_groups \
                and not _has_concrete_section(design_by_name, member):
            continue
        point_map.setdefault(point_i, []).append(member)
        point_map.setdefault(point_j, []).append(member)

    column_sections: dict[tuple[str, float], tuple[ColumnFlexureDesign, object]] = {}
    beam_end_strengths: dict[tuple[str, str, float], dict] = {}

    def beam_end_strength(beam: str, end_name: str, fy_multiplier: float) -> dict:
        """Return a beam end's strength, calculated once (it does not depend on the combo)."""
        key = (beam, end_name, fy_multiplier)
        if key not in beam_end_strengths:
            beam_end_strengths[key] = _beam_end_reinforcement(
                beam_result_groups[beam].iloc[0],
                beam_result_groups[beam],
                end_name,
                fy_multiplier,
            )
        return dict(beam_end_strengths[key])

    frame_rows: dict[str, pd.Series] = {}

    def frame_data_row(member: str) -> pd.Series:
        """Return the unique properties row for a member or explain what is missing."""
        if member not in frame_rows:
            if member not in design_by_name.index:
                raise ValueError(f"FRAME DATA is missing framing member {member}.")
            frame_rows[member] = design_by_name.loc[member]
        return frame_rows[member]

    beam_geometry_rows: dict[str, pd.Series] = {}

    def beam_geometry_row(member: str) -> pd.Series:
        """Return beam geometry from BEAM DESIGN, falling back to FRAME DATA (read once
        for each beam: the joint checks ask for it tens of thousands of times)."""
        if member not in beam_geometry_rows:
            beam_geometry_rows[member] = (beam_result_groups[member].iloc[0]
                                          if member in beam_result_groups
                                          else frame_data_row(member))
        return beam_geometry_rows[member]

    def joint_column_reinforcement(joint: str, members: list[str]) -> str:
        """Summarize reinforcement for every designed column framing into a joint."""
        summaries = []
        for member in members:
            if member not in result_by_name.index:
                summaries.append(f"{member}: MISSING column design")
                continue
            column_result = result_rows[member]
            end = get_end_info(member, joint, require_force_data=False)[0]
            summaries.append(
                f"{member} ({end}): "
                f"{int(column_result['Longitudinal_Bars'])} bars "
                f"D{float(column_result['Main_Bar_mm']):g}; "
                f"{column_result['Longitudinal_Bar_Layout']}"
            )
        return "; ".join(summaries) if summaries else "N/A"

    end_info_cache: dict[tuple[str, str, bool], tuple[str, str, np.ndarray, float]] = {}

    def get_end_info(
        member: str, joint: str, require_force_data: bool = True
    ) -> tuple[str, str, np.ndarray, float]:
        """Return joint end, far endpoint, outward vector, and member length.

        It depends only on the member and the joint, so it is worked out once:
        the joint checks ask for it hundreds of thousands of times.
        """
        key = (member, joint, require_force_data)
        if key not in end_info_cache:
            end_info_cache[key] = _end_info(member, joint, require_force_data)
        end, far_point, outward, length = end_info_cache[key]
        return end, far_point, outward.copy(), length

    def _end_info(
        member: str, joint: str, require_force_data: bool
    ) -> tuple[str, str, np.ndarray, float]:
        point_i, point_j = ends_of[member]
        if point_i == joint:
            end, far_point = "I", point_j
        elif point_j == joint:
            end, far_point = "J", point_i
        else:
            raise ValueError(f"Member {member} is not connected to joint {joint}.")
        if joint not in point_coordinates or far_point not in point_coordinates:
            raise ValueError(f"Point coordinates are missing for member {member}.")
        outward = point_coordinates[far_point] - point_coordinates[joint]
        force_data = force_groups.get(member)
        if force_data is None:
            if require_force_data:
                raise ValueError(f"FACTORED LOADS is missing member {member}.")
            length = float(np.linalg.norm(outward))
        else:
            length = float(
                pd.to_numeric(force_data["Station"], errors="coerce").max()
                - pd.to_numeric(force_data["Station"], errors="coerce").min()
            )
        if not math.isfinite(length) or length <= 0:
            length = float(np.linalg.norm(outward))
        return end, far_point, outward, max(length, 1e-6)

    def column_nominal_capacity(
        member: str, joint: str, combo: str, moment_axis: np.ndarray, fy_factor: float = 1.0
    ) -> tuple[float, float]:
        """Return nominal column moment and axial force at a joint for one combo."""
        end, _, _, _ = get_end_info(member, joint)
        row = frame_data_row(member)
        if member not in frame_angles:
            raise ValueError(f"Local-axis angle is missing for column {member}.")
        _, local_2, local_3 = member_axes(member, frame_angles[member])
        m2_direction = float(np.dot(moment_axis, local_2))
        m3_direction = float(np.dot(moment_axis, local_3))
        theta = _section_bending_angle(m2_direction, m3_direction)
        forces = force_groups[member]
        force = _column_force_at_end(forces, combo, at_i_end=end == "I")
        axial = _numeric(force["P"], "P", member) * 1000.0
        # A column keeps one bar layout for the whole evaluation, so its section
        # is built once per strength factor and reused for every joint and combo.
        section_key = (member, fy_factor)
        if section_key not in column_sections:
            bars = int(result_rows[member]["Longitudinal_Bars"])
            capacity_row = row.copy()
            capacity_row["UniqueName"] = member
            capacity_row["fy"] = _numeric(row["fy"], "fy", member) * fy_factor
            column_sections[section_key] = _build_column_section(
                capacity_row,
                bars,
                dmain,
                dties,
                cover,
                is_smrf,
                bundle_layout=column_layouts.get(member),
            )
        engine, section = column_sections[section_key]
        if USE_INTERACTION_SURFACE:
            from design.concrete.columns.interaction import demand_moments, surface_for

            surface = surface_for(engine, section, column_layouts.get(member))
            if surface is not None:
                nominal = surface.nominal_capacity_fast(
                    axial, *demand_moments(m2_direction, m3_direction))
                return float(nominal) / 1e6, axial
        nominal, _, _, _, _ = engine.solve_moment_capacity(
            section, axial_load=axial, bending_angle=theta
        )
        return float(nominal) / 1e6, axial

    low_axial_cache: dict[str, bool] = {}

    def column_low_axial(column: str) -> bool:
        """Pu < 0.1 Ag fc' in every combination (NSCP 418.7.3.1; ACI 18.7.3.1)."""
        if column not in low_axial_cache:
            row = frame_data_row(column)
            diameter = pd.to_numeric(pd.Series([row.get("Diameter")]), errors="coerce").iloc[0]
            if pd.notna(diameter) and diameter > 0:
                area = math.pi * float(diameter) ** 2 / 4.0
            else:
                area = _numeric(row["Width"], "Width", column) * _numeric(
                    row["Depth"], "Depth", column)
            fc = _numeric(row["f'c"], "f'c", column)
            axial = pd.to_numeric(force_groups[column]["P"], errors="coerce").max()
            low_axial_cache[column] = bool(
                pd.notna(axial) and axial * 1000.0
                < CODE.column_seismic.bcc_exempt_axial_fraction * area * fc)
        return low_axial_cache[column]

    def column_continuity(joint: str, members: list[str]) -> tuple[str, float]:
        """Check adjacent upper/lower column alignment against the 1:6 limit."""
        above: list[tuple[str, str, float]] = []
        below: list[tuple[str, str, float]] = []
        z_joint = point_coordinates[joint][2]
        for member in members:
            _, far_point, _, length = get_end_info(member, joint)
            delta_z = point_coordinates[far_point][2] - z_joint
            if delta_z > 1e-6:
                above.append((member, far_point, length))
            elif delta_z < -1e-6:
                below.append((member, far_point, length))
        if not above or not below:
            return "N/A - terminal column joint", np.nan
        _, upper_far, _ = min(
            above, key=lambda item: abs(point_coordinates[item[1]][2] - z_joint)
        )
        _, lower_far, _ = min(
            below, key=lambda item: abs(point_coordinates[item[1]][2] - z_joint)
        )
        lower_point = point_coordinates[lower_far]
        upper_point = point_coordinates[upper_far]
        vertical_run = abs(upper_point[2] - lower_point[2])
        if vertical_run <= 1e-6:
            return "FAIL - no vertical continuation", math.inf
        lateral_offset = float(np.linalg.norm(upper_point[:2] - lower_point[:2]))
        offset_ratio = lateral_offset / vertical_run
        return (
            "PASS"
            if offset_ratio <= CODE.column_seismic.column_offset_limit
            else "FAIL - offset exceeds 1:6",
            offset_ratio,
        )

    def column_frame_axis(column: str, frame_direction: np.ndarray) -> str:
        """Column axis a beam line runs along: 'X' (width, local 3) or 'Y' (depth, local 2).

        Empty when the column's orientation is not known.
        """
        if column not in frame_angles or column not in connection_by_name.index:
            return ""
        point_i, point_j = ends_of[column]
        if point_i not in point_coordinates or point_j not in point_coordinates:
            return ""
        _, axis_2, axis_3 = member_axes(column, frame_angles[column])
        along_2 = abs(float(np.dot(frame_direction, axis_2)))
        along_3 = abs(float(np.dot(frame_direction, axis_3)))
        return "Y" if along_2 >= along_3 else "X"

    axes_cache: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}

    def member_axes(member: str, angle: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """ETABS local axes of a member, worked out once."""
        if member not in axes_cache:
            point_i, point_j = ends_of[member]
            axes_cache[member] = _frame_local_axes(
                point_coordinates[point_i], point_coordinates[point_j], angle)
        return axes_cache[member]

    def column_sides(column: str, joint: str, along: np.ndarray
                     ) -> tuple[float, float, float, float]:
        """(depth along the beams, width across them, f'c, side that beam bars run through)
        of a column at the joint, mm and MPa.

        A round column, and one turned against the beams, counts as a square of the same
        area: Aj is never more than the area of the column (ACI 318M-14 R18.8.4).
        """
        row = frame_data_row(column)
        fc = _numeric(row["f'c"], "f'c", joint)
        if pd.notna(row.get("Diameter")) and float(row.get("Diameter")) > 0:
            side = float(row["Diameter"]) * math.sqrt(math.pi / 4.0)
            return side, side, fc, side
        width = _numeric(row["Width"], "Width", joint)
        depth = _numeric(row["Depth"], "Depth", joint)
        if column not in frame_angles:
            raise ValueError(f"Local-axis angle is missing for column {column}.")
        # Column depth lies along local 2 and width along local 3.
        _, axis_2, axis_3 = member_axes(column, frame_angles[column])
        along_2, along_3 = (abs(float(np.dot(along, axis))) for axis in (axis_2, axis_3))
        nearest, other = (depth, width) if along_2 >= along_3 else (width, depth)
        if max(along_2, along_3) >= math.cos(math.radians(1.0)):
            return nearest, other, fc, nearest
        side = math.sqrt(width * depth)
        return side, side, fc, min(side, nearest)

    def joint_strength(column: str, joint: str, group: list, transverse: list,
                       beam_widths: dict[str, float]) -> dict:
        """The joint strength phi Vn (kN) of one beam direction with the size of ``column``.

        ``group`` holds the beams of the direction, ``transverse`` those across it.
        """
        depth, width, fc, bar_side = column_sides(column, joint, group[0][1])
        # NSCP 418.8.4.3 (ACI 18.8.4.3): the overall column width, at most
        # (a) the beam width plus the joint depth and (b) twice the smaller
        # distance from the beam axis to a column side. The beam axis lies
        # off the column centre by its insertion-point offset (0 when the
        # model has none); the largest offset of the beams in line governs.
        largest_offset = max(
            (abs(float((beam_offsets or {}).get(item[0], 0.0))) for item in group),
            default=0.0,
        )
        effective_width = min(
            width,
            max(beam_widths.values()) + depth,
            max(width - 2.0 * largest_offset, 0.0),
        )
        # NSCP 418.8.4.2 (ACI 18.8.4.2): a face is confined by a beam only
        # when the beam is at least 3/4 of the effective joint width, the
        # beams in the frame direction as much as the transverse ones.
        joint_cfg = CODE.column_seismic
        least_width = joint_cfg.transverse_beam_width_fraction * effective_width
        transverse_sides: set[int] = set()
        for beam, direction, _, _ in transverse:
            if beam not in beam_result_groups and beam not in design_by_name.index:
                continue        # its geometry is missing: the check is blocked
            beam_row = beam_geometry_row(beam)
            beam_width = _numeric(beam_row["Width"], "Width", beam)
            beam_depth = _numeric(
                beam_row.get("Depth", beam_row.get("Height")), "Depth", beam)
            _, _, outward, extension_length = get_end_info(
                beam, joint, require_force_data=False)
            if beam_width >= least_width and extension_length >= 0.5 * depth + beam_depth:
                transverse_sides.add(1 if np.dot(outward[:2], direction[:2]) >= 0 else -1)
        in_plane_sides = {
            1 if item[3] > 0 else -1
            for item in group
            if beam_widths[item[0]] >= least_width - 1e-6
        }
        faces = len(in_plane_sides) + len(transverse_sides)
        # Table 418.8.4.1: four faces 1.7; three faces or two opposite
        # faces 1.2; other cases 1.0
        coefficient = (
            joint_cfg.joint_shear_coeff_4_faces
            if faces >= 4
            else (
                joint_cfg.joint_shear_coeff_3_faces
                if faces >= 3 or len(in_plane_sides) == 2 or len(transverse_sides) == 2
                else joint_cfg.joint_shear_coeff_other
            )
        )
        area = depth * effective_width
        return {
            "depth": depth,
            "width": width,
            "bar_side": bar_side,
            "area": area,
            "faces": faces,
            "coefficient": coefficient,
            "phi_vn_kN": CODE.strength.joint_shear * coefficient * math.sqrt(fc) * area / 1000.0,
        }

    rows: list[dict] = []
    for joint, connected_beams in beams_at_point.items():
        connected_columns = list(dict.fromkeys(columns_at_point.get(joint, [])))
        if not connected_columns:
            continue
        undesigned = [
            column
            for column in connected_columns
            if column not in result_by_name.index
        ]
        if joint not in point_coordinates:
            raise ValueError(f"Point coordinates are missing for joint {joint}.")
        beam_vectors: list[tuple[str, np.ndarray, str, float]] = []
        for beam in dict.fromkeys(connected_beams):
            end, _, outward, _ = get_end_info(
                beam, joint, require_force_data=False
            )
            horizontal = np.array([outward[0], outward[1], 0.0])
            direction = _unit_vector(horizontal, f"plan direction of beam {beam}")
            canonical = direction if (direction[0] > 1e-8 or (
                abs(direction[0]) <= 1e-8 and direction[1] >= 0
            )) else -direction
            beam_vectors.append(
                (
                    beam,
                    canonical,
                    end,
                    1.0 if np.dot(direction, canonical) >= 0 else -1.0,
                )
            )

        direction_groups: list[list[tuple[str, np.ndarray, str, float]]] = []
        for item in beam_vectors:
            for group in direction_groups:
                if abs(float(np.dot(item[1], group[0][1]))) >= 1.0 - 1e-8:
                    group.append(item)
                    break
            else:
                direction_groups.append([item])

        for group in direction_groups:
            representative = group[0][1]
            moment_axis = np.array([-representative[1], representative[0], 0.0])
            members = [item[0] for item in group]
            combo_names = all_combos
            if not combo_names:
                raise ValueError(
                    f"No load combinations are available for beams at joint {joint}."
                )

            transverse_beams = [
                item
                for other_group in direction_groups
                if other_group is not group
                for item in other_group
            ]
            if USE_INTERACTION_SURFACE:
                combo_names = _strong_column_hull_combos(
                    combo_names, connected_columns, joint, force_groups, get_end_info)
            joint_strengths: dict[str, dict] | None = None   # the same for every combination
            for combo in combo_names:
                missing_column_forces = sorted(
                    column
                    for column in connected_columns
                    if column not in force_groups
                    or not force_groups[column]["Combo"]
                    .astype(str)
                    .eq(str(combo))
                    .any()
                )
                missing_column_angles = sorted(
                    column
                    for column in connected_columns
                    if column not in frame_angles
                )
                missing_beams = sorted(
                    beam
                    for beam in members
                    if beam not in beam_result_groups or beam not in force_groups
                )
                if (
                    missing_beams
                    or undesigned
                    or missing_column_forces
                    or missing_column_angles
                    or not connected_columns
                ):
                    missing_parts = []
                    if missing_beams:
                        missing_parts.append(
                            "beam input missing: " + ", ".join(missing_beams)
                        )
                    if undesigned:
                        missing_parts.append(
                            "column design missing: " + ", ".join(undesigned)
                        )
                    if missing_column_forces:
                        missing_parts.append(
                            "column forces missing: "
                            + ", ".join(missing_column_forces)
                        )
                    if missing_column_angles:
                        missing_parts.append(
                            "column local-axis angle missing: "
                            + ", ".join(missing_column_angles)
                        )
                    if not connected_columns:
                        missing_parts.append("no column connected at joint")
                    missing_reason = "; ".join(missing_parts)
                    blocked_reason = (
                        f"BLOCKED at joint {joint}, combo {combo}: "
                        f"{missing_reason}"
                    )
                    for sway_direction in (-1.0, 1.0):
                        rows.append(
                            {
                                "Joint_Point": joint,
                                "Load_Combo": combo,
                                "Frame_Direction_deg": math.degrees(
                                    math.atan2(
                                        representative[1], representative[0]
                                    )
                                )
                                % 180.0,
                                "Sway_Direction": (
                                    "Positive"
                                    if sway_direction > 0
                                    else "Negative"
                                ),
                                "Framing_Beams": ", ".join(members),
                                "Framing_Beam_Reinforcement": (
                                    "MISSING: " + missing_reason
                                ),
                                "Columns_At_Joint": ", ".join(connected_columns),
                                "Column_Reinforcement_At_Joint": (
                                    joint_column_reinforcement(
                                        joint, connected_columns
                                    )
                                ),
                                "Column_End_Members": ", ".join(
                                    f"{column}:{get_end_info(column, joint, False)[0]}"
                                    f":{column_frame_axis(column, representative)}"
                                    for column in connected_columns
                                    if column in connection_by_name.index
                                ),
                                "Strong_Column_Check": blocked_reason,
                                "Joint_Shear_Check": blocked_reason,
                                "Joint_Check_Reason": blocked_reason,
                            }
                        )
                    continue

                beam_strengths = {}
                for beam, _, end, side_sign in group:
                    if beam not in beam_result_groups:
                        raise ValueError(
                            f"Framing beam {beam} at joint {joint} is missing from "
                            "BEAM DESIGN; include and design it before column design."
                        )
                    beam_strengths[beam] = beam_end_strength(beam, end, 1.0)
                    # The queried ETABS Local Axes table is column-only; horizontal
                    # beams therefore use the explicit default beta=0 basis.
                    local_1, _, local_3 = member_axes(beam, frame_angles.get(beam, 0.0))
                    beam_strengths[beam]["Moment_Projection"] = abs(
                        float(np.dot(local_3, moment_axis))
                    )
                    beam_strengths[beam]["Force_Projection"] = abs(
                        float(np.dot(local_1, representative))
                    )

                column_capacity = 0.0
                # Half-height sum of the connected columns (inflection at mid-height).
                column_shear_denominator = 0.0
                axial_values = []
                column_reinforcement_summary = []
                for column in connected_columns:
                    column_result = result_rows[column]
                    if progress is not None:
                        progress(
                            column,
                            get_end_info(column, joint, False)[0],
                            "Strong column - weak beam and joint shear",
                            combo,
                        )
                    capacity, axial = column_nominal_capacity(
                        column, joint, combo, moment_axis
                    )
                    column_capacity += capacity
                    axial_values.append(axial / 1000.0)
                    _, _, _, length = get_end_info(column, joint)
                    column_shear_denominator += 0.5 * length
                    column_end = get_end_info(column, joint, False)[0]
                    column_reinforcement_summary.append(
                        f"{column} ({column_end}): "
                        f"{int(column_result['Longitudinal_Bars'])} bars "
                        f"D{float(column_result['Main_Bar_mm']):g}; "
                        f"{column_result['Longitudinal_Bar_Layout']}"
                    )

                # ACI 18.7.3.1: no strong column - weak beam check where the column
                # stops at this joint (none above) and its Pu < 0.1 Ag fc' (every
                # combination is used, which covers those with earthquake).
                bcc_exempt = False
                above_columns = [
                    column for column in connected_columns
                    if point_coordinates[get_end_info(column, joint, False)[1]][2]
                    > point_coordinates[joint][2] + 1e-6
                ]
                if not above_columns:
                    bcc_exempt = all(
                        column_low_axial(column) for column in connected_columns)

                for sway_direction in (-1.0, 1.0):
                    beam_nominal = 0.0
                    beam_tension = 0.0
                    beam_probable_sum = 0.0
                    for beam, _, _, side_sign in group:
                        beam_info = beam_strengths[beam]
                        top_controls = side_sign * sway_direction > 0
                        beam_nominal += beam_info[
                            "Mn_top_kNm" if top_controls else "Mn_bottom_kNm"
                        ] * beam_info["Moment_Projection"]
                        probable = beam_end_strength(
                            beam,
                            get_end_info(beam, joint)[0],
                            CODE.column_seismic.probable_stress_factor,
                        )
                        beam_tension += probable[
                            "T_top_kN" if top_controls else "T_bottom_kN"
                        ] * beam_info["Force_Projection"]
                        beam_probable_sum += probable[
                            "Mn_top_kNm" if top_controls else "Mn_bottom_kNm"
                        ] * beam_info["Moment_Projection"]

                    # ACI 18.8.2.1 / R18.8.2: the column shear in the joint free body is
                    # the joint moment divided by the mid-height-to-mid-height distance.
                    # The joint moment is what the BEAMS deliver at their probable
                    # strength (sum of Mpr), not the capacity of the columns.
                    column_shear = (
                        beam_probable_sum * 1000.0 / column_shear_denominator
                        if column_shear_denominator > 0
                        else 0.0
                    )

                    ratio = (
                        column_capacity / beam_nominal
                        if beam_nominal > 0
                        else math.inf
                    )
                    required_ratio = dcr_targets.limit(dcr_targets.COLUMN,
                                                       dcr_targets.STRONG_COLUMN)
                    b_c_check = "PASS" if ratio >= required_ratio else "FAIL"
                    if bcc_exempt:
                        b_c_check = BCC_EXEMPT_TEXT

                    # NSCP 418.8.4.3 says "the column" and is silent where its size changes at
                    # the joint: the strength is worked out with each column there and the least
                    # is taken (Moehle 2015, 9.6.3: the smaller depth), whichever of them the
                    # tables list first.
                    missing_transverse_geometry = [
                        beam
                        for beam, _, _, _ in transverse_beams
                        if beam not in beam_result_groups
                        and beam not in design_by_name.index
                    ]
                    if joint_strengths is None:
                        joint_strengths = {
                            column: joint_strength(
                                column, joint, group, transverse_beams,
                                {beam: beam_strengths[beam]["Beam_Width_mm"]
                                 for beam in members})
                            for column in connected_columns
                        }
                    sizing_column = min(
                        joint_strengths,
                        key=lambda column: joint_strengths[column]["phi_vn_kN"],
                    )
                    sized = joint_strengths[sizing_column]
                    several_sizes = len({
                        (size["depth"], size["width"], size["phi_vn_kN"])
                        for size in joint_strengths.values()
                    }) > 1

                    def of_column(column: str) -> str:
                        """Names the column in a message where the columns differ in size."""
                        return f" of column {column}" if several_sizes else ""

                    phi_vn_kN = sized["phi_vn_kN"]
                    joint_shear_demand = abs(beam_tension - column_shear)
                    column_ratios = {
                        column: (joint_shear_demand / size["phi_vn_kN"]
                                 if size["phi_vn_kN"] > 0 else math.inf)
                        for column, size in joint_strengths.items()
                    }
                    shear_ratio = column_ratios[sizing_column]
                    joint_target = dcr_targets.limit(dcr_targets.COLUMN,
                                                     dcr_targets.JOINT_SHEAR)
                    joint_problems = []
                    if joint_shear_demand > phi_vn_kN:
                        size_of = f" with the size{of_column(sizing_column)}" if several_sizes else ""
                        joint_problems.append(
                            f"joint shear above its strength{size_of} (NSCP 418.8.4; ACI 18.8.4)")
                    elif joint_shear_demand > phi_vn_kN * joint_target:
                        joint_problems.append(
                            f"joint shear above the target ratio {joint_target:g}")
                    # Joint dimensions (NSCP 418.8.2.3, 418.8.2.4): where the beam bars
                    # run through the joint (beams on both sides), the column side along
                    # them is at least 20 db; the joint is at least half the beam depth.
                    joint_cfg = CODE.column_seismic
                    largest_bar = max(beam_strengths[beam]["Largest_Beam_Bar_mm"]
                                      for beam in members)
                    deepest_beam = max(beam_strengths[beam]["Beam_Depth_mm"]
                                       for beam in members)
                    widest_beam = max(beam_strengths[beam]["Beam_Width_mm"] for beam in members)
                    through_bars = len({1 if item[3] > 0 else -1 for item in group}) == 2
                    least_side = joint_cfg.joint_bar_diameter_multiple * largest_bar
                    dimension_problems = []
                    narrowest = min(joint_strengths,
                                    key=lambda column: joint_strengths[column]["bar_side"])
                    bar_side = joint_strengths[narrowest]["bar_side"]
                    if through_bars and bar_side < least_side - 1e-6:
                        dimension_problems.append(
                            f"NSCP 418.8.2.3 (ACI 18.8.2.3): column side {bar_side:.0f} mm"
                            f"{of_column(narrowest)} < 20 x {largest_bar:g} mm beam bar")
                    if deepest_beam > joint_cfg.joint_beam_depth_limit * bar_side + 1e-6:
                        dimension_problems.append(
                            f"NSCP 418.8.2.4 (ACI 18.8.2.4): joint depth {bar_side:.0f} mm"
                            f"{of_column(narrowest)} < half of the {deepest_beam:.0f} mm beam")
                    # NSCP 418.6.2.1(c) (ACI 18.6.2.1(c)): a beam is no wider than the
                    # supporting column (c2, across the beam) plus, on each side, the lesser
                    # of c2 and 0.75 c1 (c1, the column along the beam).
                    supporting = [column for column in connected_columns
                                  if column not in above_columns] or connected_columns
                    width_limits = {
                        column: joint_strengths[column]["width"] + 2.0 * min(
                            joint_strengths[column]["width"],
                            0.75 * joint_strengths[column]["depth"])
                        for column in supporting
                    }
                    support = min(width_limits, key=width_limits.get)
                    if widest_beam > width_limits[support] + 1e-6:
                        dimension_problems.append(
                            f"NSCP 418.6.2.1(c) (ACI 18.6.2.1(c)): beam {widest_beam:.0f} mm wider "
                            f"than {f'column {support}' if several_sizes else 'the column'} allows, "
                            f"c2 + 2 min(c2, 0.75 c1) = {width_limits[support]:.0f} mm")
                    if dimension_problems:
                        # the loop grows the column side through the joint utilization, and only
                        # of the columns whose own size fails
                        for column, size in joint_strengths.items():
                            dimension_ratio = max(
                                least_side / size["bar_side"] if through_bars else 0.0,
                                deepest_beam
                                / (joint_cfg.joint_beam_depth_limit * size["bar_side"]),
                                widest_beam / width_limits[column]
                                if column in width_limits else 0.0,
                            )
                            if dimension_ratio > 1.0:
                                column_ratios[column] = max(column_ratios[column],
                                                            dimension_ratio)
                        shear_ratio = max(column_ratios.values())
                    # every check that fails is named: a narrow column must not hide the shear
                    joint_problems += dimension_problems
                    joint_shear_check = (
                        "FAIL: " + "; ".join(joint_problems) if joint_problems else "PASS")
                    if missing_transverse_geometry:
                        joint_shear_check = (
                            "BLOCKED: transverse beam geometry missing for "
                            + ", ".join(missing_transverse_geometry)
                        )
                    continuity_status, column_offset_ratio = column_continuity(
                        joint, connected_columns
                    )
                    beam_reinforcement_summary = "; ".join(
                        (
                            f"{beam} ({get_end_info(beam, joint)[0]}): "
                            f"top {beam_strengths[beam]['n_top']}D"
                            f"{beam_strengths[beam]['Largest_Beam_Bar_mm']:g}, "
                            f"bottom {beam_strengths[beam]['n_bottom']}D"
                            f"{beam_strengths[beam]['Largest_Beam_Bar_mm']:g}"
                        )
                        for beam in members
                    )

                    rows.append(
                        {
                            "Joint_Point": joint,
                            "Load_Combo": combo,
                            "Frame_Direction_deg": math.degrees(
                                math.atan2(representative[1], representative[0])
                            )
                            % 180.0,
                            "Sway_Direction": "Positive" if sway_direction > 0 else "Negative",
                            "Framing_Beams": ", ".join(members),
                            "Framing_Beam_Reinforcement": beam_reinforcement_summary,
                            "Beam_Local_Axis_Assumption": (
                                "beta=0 deg; beam angle absent from column-only ETABS table"
                                if any(beam not in frame_angles for beam in members)
                                else "ETABS beta angle"
                            ),
                            "Columns_At_Joint": ", ".join(connected_columns),
                            "Column_Reinforcement_At_Joint": "; ".join(
                                column_reinforcement_summary
                            ),
                            "Column_End_Members": ", ".join(
                                f"{column}:{get_end_info(column, joint, False)[0]}"
                                f":{column_frame_axis(column, representative)}"
                                for column in connected_columns
                            ),
                            "Column_Axial_Loads_kN": ", ".join(
                                f"{value:.2f}" for value in axial_values
                            ),
                            "Sum_Column_Mn_kNm": column_capacity,
                            "Sum_Beam_Mn_kNm": beam_nominal,
                            "Column_Beam_Ratio": np.nan if bcc_exempt else ratio,
                            "Required_Ratio": required_ratio,
                            "Strong_Column_Check": b_c_check,
                            "Joint_Check_Reason": BCC_EXEMPT_TEXT if bcc_exempt else "",
                            "Beam_Probable_Mn_kNm": beam_probable_sum,
                            "Beam_Tension_Force_kN": beam_tension,
                            "Capacity_Based_Column_Shear_kN": column_shear,
                            "Joint_Shear_Demand_kN": joint_shear_demand,
                            "Joint_Area_mm2": sized["area"],
                            "Joint_Confined_Faces": sized["faces"],
                            "Joint_Sized_By": sizing_column,
                            "Column_Joint_Utilizations": tuple(column_ratios.values()),
                            "Column_Continuity_Check": continuity_status,
                            "Column_Offset_Ratio": column_offset_ratio,
                            "Nominal_Joint_Shear_Coefficient": sized["coefficient"],
                            "phi_Vn_kN": phi_vn_kN,
                            "Joint_Shear_Utilization": shear_ratio,
                            "Joint_Shear_Check": joint_shear_check,
                            "Slab_Steel_Included": False,
                            "Joint_Dimension_Check": (
                                "; ".join(dimension_problems) or "PASS"
                            ),
                            "BCC_Exempt": bcc_exempt,
                        }
                    )
    return pd.DataFrame(rows)
