# Concrete Beam and Column Design

Beam and column design of an ETABS model from the terminal, NSCP 2015 chapter 4 (which follows ACI 318M-14 clause for clause: ACI clause X is NSCP clause 4X). Every check cites both, NSCP first: "NSCP 418.6.2.1 (ACI 18.6.2.1)". No spreadsheet is used: the commands ask their inputs in dialogs and save the results (`.xlsx`), the calculation reports (`.pdf`) and the schedules (`.dxf`) in the folder you choose.

## How to use it

Open the model in ETABS (saved, analysed or not), then from the project folder:

```powershell
sdt beams      # extract, design the beams, save the beam outputs
sdt deflection # only the deflections of the beams (bars of the last sdt beams)
sdt columns    # design the columns from the stored beam step, save the column outputs
```

(`python main.py beams` and so on does the same). Design the beams first: the SMRF joint checks of the columns use the designed beam bars.

**`sdt beams` asks:**

| Question | Notes |
|---|---|
| Seismic combinations | Static (EQ), response spectrum (RSA) or both. Gravity and wind `ULS` combinations are always included |
| Live load reduction, tributary method, pattern live load | See [Extraction](#extraction) |
| SMRF (seismic) design | One setting for the beams and the columns. Gravity beams (on other beams only) are designed for gravity in any case |
| Gravity combination for the beam seismic shear | Only with SMRF; the combinations without seismic or wind terms are offered. The shear Ve uses the factored gravity load 1.2 D + f1 L (NSCP 418.6.5.1; ACI 18.6.5.1, NSCP 2015 203.3), so the combination closest to it is selected; a combination without live load, such as 1.4 D, leaves the live load out |
| Beam bars and cover | Main bar, stirrup and web bar (mm), web bar fy (MPa), cover (mm) |
| Cover against earth | Whether the beams of any floor level need 75 mm cover (cast against or exposed to earth: footing tie beams, ground beams). If yes, pick the levels; the other beams keep the typed cover. Not asked when the typed cover is 75 mm or more. The levels are remembered and offered again |
| Deflection limit | Partitions likely to be damaged (L/480) or not (L/240) |
| When the partitions are built | Not known (all the long-term deflection is counted after them), or the months from when the beams first carry their dead load and the share of the dead load in place by then. See [Deflection stages](#deflection-stages) |
| Section of the deflection check | Rectangular, the beam alone (the default, the safe side), or T- and L-beams, with the slab beside a beam as its flange (NSCP 406.3.2.1). Remembered. See [T- and L-beams](#t--and-l-beams) |
| Target ratios | Use the code limits (every ratio 1.00), the targets saved for this model, or set them: one dialog for girders and one for beams, with a box for each check. See [Target ratios](#target-ratios) |
| Beam torsion | Design for the analysis torsion, or take it as at most φTcr (compatibility torsion, NSCP 422.7.3.2; ACI 22.7.3.2). See [Beam torsion](#beam-torsion) |
| Beam bar spacing | The code only (crack control, NSCP 424.3.2; ACI 24.3.2; the default), or the office rule (at most 150 mm clear between the bars of a face). See [Beam bar spacing](#beam-bar-spacing) |
| Girders under 4d | Only with SMRF: apply the SMRF rules to girders with a clear span under 4d, as to every girder, or design them without. See [Girders with a clear span under 4d](#girders-with-a-clear-span-under-4d) |
| Depth of a beam that carries others | Whether a girder or beam must be at least as deep as the beams that frame into it. See [Carrier depth](#carrier-depth) |
| Girder bars through the columns (since v0.17.0) | No (the default: each girder keeps its own support bars, which anchor in the column), or yes: the support bars of two girders in line at a column are matched layer by layer so they run through it. Remembered. See [Girder bars through the columns](#girder-bars-through-the-columns) |
| Members to design (since v0.16.0) | Asked only when the model has ETABS groups of frames: the whole model, or one group (for example the new members of an addition). The forces still come from the whole model. `sdt columns` designs the columns of the same run, and a column whose other beams are outside the group is reported (`BLOCKED`), not passed. Remembered |
| Output folder | For the results, the calculations and the schedules |

**`sdt deflection`** checks only the deflections, apart from the strength design: it takes the bars of the last `sdt beams` of the model, reads the service moments again from ETABS (so a re-analysed model is checked with its current moments), asks the limit (L/480 or L/240), when the partitions are built, the section (rectangular, or T- and L-beams; the slab beside each beam is read again from the model) and the folder, and saves `<model> - Deflection.xlsx` with one row per beam: section, Ie, λΔ, the three deflections, their limits, the governing ratio and the check. It stops with a message when the model has no beam design yet (the cracked stiffness needs the bars).

**`sdt columns` asks:** column main bar, tie and cover; the bottom-story cover; the vertical bars carried down; with SMRF on, whether the capacity-design checks are run at the topmost level and at the foundation level, and there with the full Mpr of the column at the footing or with a moment you give (since v0.21.4; see [Levels where the capacity-design checks may be left out](#levels-where-the-capacity-design-checks-may-be-left-out)); how interior ties are drawn; the output folder.

Answers are remembered and offered again next time. Every named member (not a number) is designed.

**Files in the output folder,** sorted into subfolders by kind (the same for every command; see [Output folders](output_folders.md)):

| Subfolder | File | From |
|---|---|---|
| `Results` | `<model> - Beam Design.xlsx` | The beam results, two rows (top, bottom) per beam |
| `Results` | `<model> - Deflection.xlsx` | `sdt deflection`: the deflection checks, one row per beam |
| `Results` | `<model> - Column Design.xlsx` | The column report, one row per column, end and combination |
| `Calculations` | `<model> - Beam Calculations.pdf` | Beam calculation report |
| `Calculations` | `<model> - Column Calculations.pdf` | Column calculation report |
| `Schedules` | `<Story>_Girder_Schedule.dxf`, `<Story>_Beam_Schedule.dxf` | Beam schedules |
| `Schedules` | `Column_Schedule.dxf` | Column schedule with the reinforced sections |
| `Summaries` | `<model> - Beam Design summary.txt`, `<model> - Column Design summary.txt` | The closing summary of the run, as shown in its window |
| (top) | `<model> - design data.pkl` | The data kept between the commands (below) |

**Closing summary.** When a command finishes, a window opens with its summary and stays until you close it (OK, Enter or Escape): the model, the counts, what needs attention grouped by reason and shown in red (for example `Column shear: GF-C1, GF-C2`), any choice that left a check out, and the files written. The text can be selected and copied. The terminal is for the detailed results; `sdt beams` and `sdt columns`, whose detail is in their result files, print the same summary there.

**Numbers and blanks in the workbooks.** Values are rounded to two decimals; the small steel ratios (ρ, the 18.7.5 confinement ratios, Ash/(s bc)) keep four, since two would round them to 0.01. No cell is left empty: a value that does not apply is written as `N/A` with the reason, for example `N/A - rectangular hoops: 18.7.5(a) to (c) apply`, `N/A - circular column` or `N/A - not a roof beam`. The beam workbook leaves out the ETABS column-section fields that are never filled for a beam.

**Members that fail, in the workbooks.** In `Beam Design.xlsx`, `Column Design.xlsx` and `Deflection.xlsx` a member that fails is marked so it is seen while scrolling: every row of the member is filled light red, and its name and the results that fail (`FAIL`, `FAILED: ...`, `ERROR`, `BLOCKED`) are red and bold. A beam has two rows and a column one row for each end and combination; all of them are marked when any one fails. A member that passes is not coloured.

**Order of the members (since v0.16.1).** Marks are read by number, not as text. Columns go by mark, C1, C1A, C2 … C10, then the planted columns PC1, PC2 …, and each mark from the top floor down: in the workbook, in the calculation report and from left to right in the column schedule. Beams go from the bottom floor up by the elevation of the floor, then by type (BX, BY, GX, GY) and number (BX-2 before BX-10), with the TOP row before the BOTTOM row. A letter after the number is read by length first, so C1Z comes before C1AA. Untagged members go by their ETABS number (2 before 10).

**Members that are left out (since v0.16.0).** A beam too shallow for a top and a bottom layer of bars (depth at most 2 × (cover + stirrup + main bar), such as a 400 × 100 member modelled as a beam) is not designed, and the closing summary lists it to check in the model; before, it stopped the whole run. Frames with the section `None` (null frames, rigid links) and steel braces that ETABS classes as beams are not designed, and they do not block the joint checks of the columns; a concrete beam with no design still does. A model where no frame has a local-axis angle assigned (no `Frame Assignments - Local Axes` table) is read with every angle 0.

**Between the two steps** everything is kept next to the model in `<model> - design data.pkl`: the extracted tables (forces, service loads, frame data, connectivity, live load reduction, column orientation), the inputs and the results. It is internal (binary, for speed). Since v0.16.0 `sdt beams` keeps the column design of an earlier run of the same model (`sdt design` or `sdt columns`) when the model file was not saved since, so `sdt columns` and `sdt schedules` still find the columns; the summary says so. `sdt columns` finds it from the model open in ETABS and stops with "No beam design for <model>. Run sdt beams first." when there is none. When the model file was saved after the beam step, it warns that the stored forces may be out of date and lets you stop or continue.

## How the pieces fit

- `design/concrete/workflow.py`: the commands, the dialogs and the store.
- `design/concrete/beams/`: the beam design, one file for each job:
  - `design.py`: the design of every beam from the tables (`design_beams`);
  - `sections.py`: flexure, shear, torsion and the SMRF checks of one beam;
  - `supports.py`: what holds a beam (support status, gravity beams, girders under 4d);
  - `deflection.py`: deflection checks; `flanges.py`: the slab beside a beam, for T- and L-beams; `carriers.py`: the load path and the carrier depth rule; `continuity.py`: girder bars through the columns (pairs in line, layer-by-layer matching);
  - `results.py`: the results workbook; `schedule.py`: the schedule drawings; `calculations.py`: the calculation report;
  - `options.py`: the questions of the beam design.
- `design/concrete/columns/`: the column design, one file for each job:
  - `design.py`: the design of every column from the tables (`design_columns`); `sizing.py`: the size trial of the design loop;
  - `section.py`: the column section and its exact P-M solver; `layouts.py`: the bar layouts that fit it;
  - `flexure.py`: axial load and biaxial bending of a layout; `interaction.py`: the interaction surface; `slenderness.py`: slenderness;
  - `transverse.py`: ties and confinement; `shear.py`: column shear and Ve; `joints.py`: strong column - weak beam and joint shear;
  - `tables.py`: the tables, names, local axes and permutations;
  - `report.py`: the column report and the results workbook; `schedule.py`: the schedule drawing; `calculations.py`: the calculation report;
  - `options.py`: the questions of the column design.
- `design/criteria/`: the design criteria. `code_config.py` has every code value, each with its clause: NSCP 2015 chapter 4 = ACI 318M-14 (`CODE`, used by both designers) and NSCP 2015 chapter 2 (`NSCP`: loads, live load reduction, earthquake).
- `etabs_api/workflows/exporter.py`, `analysis_forces.py`, `tributary.py`: the extraction and the factored forces from the analysis results.
- `utilities/_gui_helpers.py`: dialogs and the loading window; `utilities/_calc_report.py`: the PDF layout.

Defining the materials, sections, loads and combinations of the ETABS model is a separate step, done before: see [ETABS model setup](etabs_model_setup.md). To size the members automatically, see the [design loop](etabs_design_loop.md).

## Optional: automatic tagging

`sdt tag` (or `python main.py tag`) gives every beam and column in the open ETABS model a unique name: beams as `<level><type>-<number><letter>`, for example `2GX-10B`, and columns as `<level>-<type><number><letter>`, for example `3-C5C`. The extraction only reads named members, so tag the model before `sdt beams`.

`sdt tag` asks where the tags go: into a copy saved beside the model as `<model name> - TAGGED.EDB` (the default; the original file is not changed and ETABS has the tagged copy open afterwards), or into the model itself, which is then saved with the new names.

| Part | Rule |
|---|---|
| Level | A story named as a number and `F` drops the `F` (`2F` gives `2`). For every other story a dialog asks for the prefix; a level left blank is skipped |
| Type | `G` if at least one end is on a column, otherwise `B`. `X` if the member is within 45 degrees of the global X axis, otherwise `Y`. Columns are `C`; planted columns are `PC` |
| Beam line | Members that share a joint continue one line while the bend is 45 degrees or less; the straightest pair is joined. A line keeps its number across an opening when the next member is straight ahead of it |
| Beam number | Counted per level and per type. X lines top to bottom, Y lines left to right, by the start of the line |
| Letter | Along the line, left to right for X and bottom to top for Y: none, `A`, `B`, ... without `I` and `O`, then `AA`, `AB`, ... |
| Column number and letter | Counted once over the combined plan of all levels, so a column keeps them on every level. A row is the columns along one X girder line; rows run top to bottom and letters left to right. A column takes the level of its upper joint |

A planted column is a stack that does not reach a supported joint. Planted columns are tagged `PC` by the same rule as `C`, with their own numbers starting at 1 (`PD2-PC1`, `PD2-PC1A`). In the column schedule the mark drops the level, so `2-C5A` is `C5A` and `PD2-PC1A` is `PC1A`. A stack with no column on a tagged level is not counted. A new name already used by a member that is not being tagged is skipped and counted in the closing message.

## Extraction

`sdt beams` attaches to the model open in ETABS and reads every table the design needs.

ETABS concrete design is **not** run. The design forces are built from the analysis results of each load case (`etabs_api/workflows/analysis_forces.py`), so every number can be traced. The analysis is run first if any case needed has no results.

The two questions:

| Question | Yes means |
|---|---|
| Reduce the reducible live load? | Each member's reducible live load (patterns of type Reducible Live) is multiplied by its own factor. Further questions choose the rule (NSCP 2015 205.5 or ASCE 7-10 4.7) and the tributary area method. See below |
| Include pattern live load on the beams (NSCP 406.4.2; ACI 6.4.2)? | Each beam span is also designed with its live load as a simple span (the largest sagging moment) and with fixed ends (the largest hogging moment), times the factor you type (default 0.75). A released end stays pinned. Cantilevers are left as analysed. Columns are not patterned |

What is read:

- **Element forces** of beams and columns for the load cases in the chosen combinations. They are read as numbers straight from the analysis results (`Results.FrameForce`), not from the `Element Forces` display tables: ETABS then builds no table and formats no text, which is about three times faster on a large model. The rows are the same as the tables' rows. The forces are the full numbers, where the tables round them (by 0.005 N at most); the stations are rounded to 0.01 mm as the tables give them. If ETABS does not give the results this way, the tables are read and a note says so. The stations are those ETABS reports: they start and end at the faces of the end offsets.
- **Load Combination Definitions**: each combination is expanded to its load cases with their factors, including combinations used inside combinations. Envelope combinations cannot be picked: they are not one set of forces.
- **Everything else** (frame assignments, section definitions, reinforcing, material properties, connectivity) is read once.

The combination of the case results reproduces the ETABS combination results exactly; this was checked on the test model for gravity, wind, static seismic and response spectrum combinations.

Members with a purely numeric ETABS name are skipped by default; only named members are designed. When members are untagged, the command asks whether to tag them, design them with their ETABS numbers, or leave them out.

**A model with other names.** When no combination is named `ULS`, you pick the strength combinations from the model's own; when the `DEF` deflection combinations are missing, you pick an existing combination for each or let the toolkit add it. A dialog first lists what was found and what is missing. The summary ends with what was read from the model, what you answered and what was assumed. `sdt columns` uses the forces stored by `sdt beams`, so it carries the same list. See [Working on a model the toolkit did not set up](existing_models.md).

Units: every command works in N and mm, whatever units the model was created in. When a command attaches to ETABS it sets the model's units to N-mm, and it puts the model's own units back when it ends (also when it stops with an error). So a model in kN-m gives the same results as the same model in N-mm. These are the units of the API session: the units the ETABS window displays, and the model file, are not affected. Forces are then written to Excel in kN and kN-m, dimensions in mm, strengths in MPa.

### Load-combination permutations

One combination can stand for several sets of forces. `FACTORED LOADS` stores the combination name in `Combo` and the set number in `Permutation`.

| Source | Columns | Beams |
|---|---|---|
| Response spectrum case in the combination | 8 permutations: + and - of the spectrum part on P, M2 and M3 (V2 follows M3, V3 follows M2, T follows P) | 2: the maximum and the minimum of every force |
| Load case with several steps (the ASCE 7 wind cases: one step per wind load case) | One permutation per step (12 for `WX`) | 2: maximum and minimum |
| Pattern live load (when chosen) | none | 2: maximum and minimum over the analysed and patterned live load |
| Otherwise | 1 | 1 |

- **Beams** take the envelope of all rows of a combination, so the maximum and minimum rows carry everything.
- **Columns** are checked against every permutation separately. The report and the loading window show only the plain combination name. For flexure and axial load each report row shows the governing permutation (a failing one if there is one, otherwise the highest utilization). Where permutations have the same utilization, as at a pinned end where every one is 0, the row shown is the one with the largest axial compression. Shear and joint values are the worst across the permutations.

### Live load reduction

A dialog asks for the rule. NSCP 2015 governs; ASCE 7 is the alternate it allows (NSCP 205.6, and 405.2.3).

**NSCP 2015 205.5.** R = 0.86 (A - 14) percent, with A the tributary area in m2. NSCP prints R = 0.08 (A - 15), which is the UBC 97 rate per ft2; 0.86 per m2 above 14 m2 is its metric form. R is at most:

- 40 % for beams and for columns that receive load from one level only, 60 % for other columns;
- 23.1 (1 + D/L) %, with D and L the member's dead and live load from the analysis.

**ASCE 7-10 4.7** (the same in 7-16). L = Lo (0.25 + 4.57 / sqrt(K_LL A_T)), where K_LL is 4 for columns and 2 for beams (interior members, and edge members without cantilever slabs). It applies only when K_LL A_T is at least 37.16 m2. L is at least 0.50 Lo for beams and one-level columns, and 0.40 Lo for other columns.

**Both rules.** A member supporting reducible live load above 4.8 kPa (more than 0.5 m2 of such floor) gets no reduction. The exception is a column receiving load from more than one level, which gets 20 %; under ASCE, never more than its 4.7.2 reduction.

Only the patterns of type Reducible Live are reduced. The `LIVE LOAD REDUCTION` results list the rule used for each member. Every value is in `design/criteria/code_config.py` (`NSCP.live_load_reduction`).

**Tributary area.** When reduction is chosen, a third question asks how to find A:

| Method | What A is | Use |
|---|---|---|
| Geometric (default) | The floor closer to the member than to its neighbours (the halfway lines): for a column, the floor nearest it at each level, summed over the floors it supports; for a beam, the floor nearest it, plus half of every beam that frames into it away from a column. Sampled on a 200 mm grid from the floor objects | The NSCP definition, and the method of ETABS's own live load reduction. Depends on the plan only, so it does not change when members are resized |
| Analysis load share | The load the member takes from a 1 kPa load on every floor, in m2. The first extraction adds the load pattern `TRIBUTARY UNIT` (type Other: in no combination and not in the mass source) | Follows the real load path: continuity, frame action and stiffness. It differs from the geometric area, larger at some interior members and smaller, even near zero, at members that the frame unloads |

On the test model the two agree within about 10 % at most columns; the largest differences were an interior column at 98 m2 geometric against 66 m2 load share, and a corner column at 5.9 m2 geometric against 1.0 m2 load share (the neighbouring spans lift it).

**Floor loads.** The reducible live intensity of each floor is the sum of its uniform loads on Reducible Live patterns, from load sets (`Shell Uniform Load Sets`) and from loads assigned directly by pattern (`Area Load Assignments - Uniform`). The intensity listed for a member is the average over its tributary area. Reducible live load on a frame (a line load) is not part of any floor and is not seen.

**Warning.** When a load set or a floor puts more than 4.8 kPa on a Reducible Live pattern, the extraction prints it: NSCP allows no reduction above 4.8 kPa, so the load probably belongs on a non-reducible live pattern.

The table `LIVE LOAD REDUCTION` (in the store) lists per member the method, the tributary area, the reducible live intensity, the area above 4.8 kPa, the number of levels, the reduction, which limit governs and the factor applied.

## Beam design

The beams of `FRAME DATA` are classified as supported both ends, cantilever, or beam-framed from `CONNECTIVITY`, and get the bar sizes you typed.

Each beam is designed at the left support, midspan and right support:

- flexure by strain compatibility, including compression steel, minimum steel and crack-control spacing
- shear and torsion, with combined transverse steel and longitudinal torsion steel
- SMRF checks when SMRF is on: reinforcement ratio, moment-strength ratios, probable-moment design shear, hoop spacing, and the width: at least the lesser of 0.3h and 250 mm (NSCP 418.6.2.1(b); ACI 18.6.2.1(b), since v0.21.0, column `SMRF beam width check`; a narrower girder fails with `FAILED: SMRF BEAM WIDTH ...`, and `sdt design` makes it wider)
- bar layering (up to three layers), stirrup legs and anchorage of the legs

With SMRF on, the moment-strength ratios of NSCP 418.6.3.2 (ACI 18.6.3.2) are enforced, not only checked: bars are added until the positive strength at each support face is at least half the negative strength there, and every section has at least a quarter of the largest support strength, top and bottom. The result is in `SMRF moment strength ratio check`; `SMRF steel ratio check` reports the 2.5 % limit. Cantilevers are left out of this step.

The seismic design shear is reported at each end as `Vₑ, left` and `Vₑ, right`: the gravity shear from the gravity combination you chose plus the sway shear from the probable moments (`Vₛway,max`), over the clear span between the column faces (the joint-to-joint length less half of the larger side of the column at each end). The sway shear acts along the whole span, so the stirrups beyond 2h carry it too, with the gravity shear there and Vc.

A shear larger than phi (Vc + 0.66 √f'c bw d) (NSCP 422.5.1.2; ACI 22.5.1.2), or a combined shear and torsion stress above NSCP 422.7.7.1 (ACI 22.7.7.1), fails the beam with `FAILED: SHEAR STRENGTH`: the section is too small, and more stirrup legs cannot fix it. Torsion steel uses fy and fyt of at most 420 MPa (NSCP 420.2.2.4; ACI 20.2.2.4).

**Support status.** Each beam is classified by what holds its two ends:

- An end is on a support when a column or a wall is at its joint.
- An end that another beam carries is supported too. Whether a beam carries or is carried follows the **load path**, not only what meets at the joint (see below).
- A beam that only continues in line does not hold an end by itself. The end is as held as the far end of that beam, so a cantilever that ETABS has in two pieces is still a cantilever.

**The load path.** Whether a beam carries or is carried is read from the shear and moment diagrams of the analysis, not from the framing alone. For each beam end, under gravity load:

- **Pushed up:** something carries the beam there. The end is supported.
- **A downward force on it:** the diagrams do not settle it. A free tip that carries a beam and an end that a girder or a column in tension holds down (the back span of a see-saw) have the same shear and moment diagrams. The **deflected shape** of the analysis tells them apart: a free tip drops, an end that is held down stays where it is.

The movement is read from the joint displacements. For the end in question, measured from the other end of the member, the part of its downward movement that is bending is the movement less what the rotation of the other end gives. A free tip moves down by its bending or more; a held end does not, the rotation taking up the bending. The end is free when its movement is at least half of that bending.

So an edge beam with girders ending on it is their carrier when the girder ends are pushed up, even though it reaches no column itself. And a girder whose end drops under a downward force is a cantilever, whatever beam is at its tip.

The diagrams are those of the full service load (`DEF 101`) when the model has the deflection combinations, otherwise those of the factored gravity combination. The sign of the shear is taken from the slope of the moment, so it does not depend on the sign convention of the analysis. An end force below 5 % of the largest shear of the member, or below 0.5 kN, is too small to read.

Where there are no diagrams or movements to read (results made by an earlier version, or a model with no deflection combinations), the framing decides. Every beam line gets a rank: 0 when it rests on a column or a wall, 1 when it rests only on lines of rank 0, and so on. A line nearer to the supports holds the end of one further away; two lines of the same rank hold each other only where one runs through the joint and is itself held at both its ends: the member that holds an end down must be supported on its own two ends. A column counts as a support at the joint on its top; a column that only starts at a joint (a planted column) is a load.

Because the diagrams come from the analysis, the reading can change when the sizes change a great deal. `sdt beams` reads it from the analysis in the model. The design loop reads it once, from its first analysis, and keeps it: read again after every resizing, a member made stiffer attracts more load, and the classification and the sizes would chase each other.

`Supported Both Ends` is a member on a column or wall at one end at least and held at the other. `Cantilever (Free at PtI / PtJ)` is on a column or wall at one end and truly free at the other. Before version 0.3.1 a beam from a column to a girder was taken as a cantilever, with a short clear span and a capacity shear far too large.

A gravity beam, one with neither end on a column or wall (`Beam-Framed / Floating` in `SupportStatus`), is not part of the moment frame. It is designed for gravity only even when SMRF is on: no probable-moment shear, no seismic hoop spacing, no strength-ratio or 2.5 % checks.


### Deflection (NSCP 424.2; ACI 24.2)

The beam design also checks deflection; `sdt beams` asks once whether the beams support partitions or finishes likely to be damaged (L/480, or L/240 when not; remembered for next time).

`SERVICE LOADS` holds, for every beam, M3 and V2 at the stations of the deflection combinations `DEF 100 1.0 DL`, `DEF 101 1.0 DL + 1.0 LL`, `DEF 102 1.0 DL + 0.25 LL` and `DEF 103 1.0 DL + 1.0 Lr` (no live load reduction, no pattern live load). The extraction adds these combinations to a model that does not have them; adding combinations keeps the analysis results. Each row also has the downward tip deflection caused by the rotation of the beam's I end and of its J end, used for cantilevers, and whether the beam is on the roof level (the topmost story with beams).

For each beam, after its bars are chosen:

1. In each zone (left end, midspan, right end): Ec = 4700 √f'c, Ig = b h³/12, fr = 0.62 √f'c, Mcr = fr Ig / (h/2), and Icr of the cracked transformed section with the zone's bars; the tension face follows the sign of the moment. With T- and L-beams chosen, a beam with a slab beside it takes the flanged section instead (see [T- and L-beams](#t--and-l-beams)).
2. Ie (Eq. 24.2.3.5a) at Ma = the largest `DEF 101` moment of the zone. The same Ie is used for every load: cracked under the full service load, the beam stays cracked.
3. The curvature M / (Ec Ie) is integrated twice along the span, with zero deflection at the supports.
4. λΔ = 2.0 / (1 + 50 ρ'), with ρ' the compression steel at midspan (at the support of a cantilever).

| Check | Deflection | Limit |
|---|---|---|
| Immediate live load | Δ(DL + LL) - Δ(DL) | L/360 |
| Immediate roof live load (roof level) | Δ(DL + Lr) - Δ(DL) | L/180 |
| After attachment of the partitions | λΔ Δ(DL + 0.25 LL) + Δ(DL + LL) - Δ(DL + 0.25 LL) | L/480 or L/240 |

**What the after-attachment deflection is.** It is the part of the deflection that can damage partitions (NSCP Table 424.2.2; ACI Table 24.2.2): the long-term deflection of the sustained load, plus the immediate deflection of the live load that is not sustained. It is not the total. The live load deflection above has no long-term effect in it. Two more values are in the results for information; the code sets no limit on them:

| Value | Deflection |
|---|---|
| Long-term part alone (creep and shrinkage) | λΔ Δ(DL + 0.25 LL) |
| Total, immediate + long-term | Δ(DL + LL) + λΔ Δ(DL + 0.25 LL) |

The total is the after-attachment deflection plus the immediate deflection of the sustained load, Δ(DL + 0.25 LL), which is there before the partitions are built. It is what camber, finishes and clearances have to allow for. The sustained live load of 25 % is a common practice value, not a code value.

#### T- and L-beams

A beam cast with the slab bends with part of it. By default the deflection takes the beam alone, a rectangle, which is the safe side. `sdt beams`, `sdt deflection` and `sdt design` ask the section; with **T- and L-beams** the slab beside a beam is its flange (NSCP 406.3.2.1; ACI 6.3.2.1). Only the deflection check changes: the strength design, the bars and the schedules do not.

**The slab beside a beam** is read from the model at the extraction (`SLAB FLANGES` in the design data). For each side of a level beam, three points a quarter, half and three quarters along it, 100 mm beyond its face, are looked up: the side has a slab when two of them are on a floor area with a slab section and not in an opening. Its thickness h is that of the thinnest such slab. sw, the clear distance to the adjacent web, is measured square to the beam from its middle to the nearest other beam of the level within 30 degrees of it, less the two half widths. A side with no web within 50 m has no sw limit.

**The effective flange width** bf = bw + the overhang on each side with a slab (NSCP Table 406.3.2.1), ln the span checked (its stations stop at the faces of the supports):

| Slab | Overhang, each side with a slab |
|---|---|
| On both sides (T-beam) | The least of 8h, sw/2 and ln/8 |
| On one side (L-beam) | The least of 6h, sw/2 and ln/12 |

**The section properties.** The slab top is taken level with the beam top, as ETABS draws a beam at the floor level.

| | Sagging moment (tension at the bottom) | Hogging moment (tension at the top) |
|---|---|---|
| Ig | Of the flanged gross section | Of the flanged gross section |
| Mcr = fr Ig / yt (NSCP 424.2.3.5b) | yt from the centroid to the bottom face | yt from the centroid to the top face |
| Icr | Flange in compression: the neutral axis in the flange, or in the web below it | The web alone with its bars; the flange is cracked and the slab bars are left out (the safe side) |

λΔ keeps ρ' = As' / (bw d). The results have a column `Deflection section` (`T-beam: bf 1,800 mm, hf 150 mm`, `L-beam: ...`, `Rectangular` for a beam with no slab beside it), and the calculation report names the section. A beam that carries no slab, such as a tie beam or a beam beside an opening, stays rectangular.

#### Deflection stages

By default all the long-term deflection is counted after the partitions, with ξ = 2.0 on the whole sustained load. That is the safe side, and needs nothing about the construction. The code allows leaving out the long-term deflection that happens before the partitions are built (footnote of Table 24.2.2). `sdt beams`, `sdt deflection` and `sdt design` ask when they are built:

- **Not known** (the default): nothing is deducted.
- **Enter when they are built**: the months from when the beams first carry their dead load (the forms are removed) to when the partitions are built, and the share of the dead load in place before the partitions (self weight, slab and what else is there by then; not the partitions and what follows them).

The deduction is λ(t) × share × Δ(DL), where λ(t) = ξ(t) / (1 + 50 ρ') and ξ(t) follows NSCP Table 424.2.4.1.3 (ACI Table 24.2.4.1.3), with straight lines between its values:

| Months under load | 0 | 3 | 6 | 12 | 60 or more |
|---|---|---|---|---|---|
| ξ | 0 | 1.0 | 1.2 | 1.4 | 2.0 |

With the stages given the results also show the deflection when the dead load is first carried (share × Δ(DL)), the deflection just before the partitions are built (that plus the deduction), and the deduction itself. The live load deflection, the long-term part and the total do not change.

What the staged values assume:

- The dead load before the partitions is taken as a share of the whole dead load, with the same distribution along the beam. The model is not read stage by stage.
- The same Ie is used at every stage: the beam is taken as cracked under the full service load from the start, which is the safe side for the early stages.
- It is the ACI time-factor method, not a creep analysis in time steps.

**Spans, not segments.** ETABS splits a beam line wherever another member frames into it, and a line can run over several supports. The whole line (`2GX-1`, `2GX-1A`, `2GX-1B`, ...) is taken as one chain and cut where it is supported; each stretch between two supports is checked as one span, and L is that span.

A line is supported:

- at a joint with a column below it or a wall;
- where the shear of the full service load jumps up, at a joint or inside a member. That is a support pushing up, such as a girder that carries the line and that ETABS has not split there;
- at an end that the diagrams show pushed up, or that the deflected shape shows held down (see "The load path" under [Beam design](#beam-design)). An end that drops under a downward force is free.

A planted column and a beam that rests on the line are loads: the span runs on through them. A stretch beyond the last support to a free end is a cantilever: it is fixed at that support, and the deflection from the rotation of the support (from the analysis) is added. A cantilever with an edge beam on its tip is still a cantilever.

For a cantilever the results also give "Δ / limit from the rotation of the support alone": the same checks on the movement that a rigid rotation of its support gives it, with no bending of the cantilever itself. It is the part of the governing ratio that no section of the cantilever reduces. When it is over 1.0 the beam cannot pass at any size, and the answer is in what holds its support. A span between supports has none (0).

The "Span checked" and "Span length checked" columns say which members were checked together, whether as a cantilever, and over what length. Earlier versions counted the members at a joint to decide whether an end was supported, and joined the pieces of a line through every joint without a column. That read a line ending on an unsplit girder as a cantilever, joined an edge beam resting on several girders into one very long span, and called a cantilever supported when an edge beam sat on its tip.

Two things the check does not do. It measures a span from its own supports, so the movement of a girder is not added to the beam it carries. And where a cantilever is cut inside a member, away from a joint, the rotation of its support is not known and is taken as zero.


The results file has Ie of each zone, λΔ, the three deflections, their limits, the long-term part, the total, the stage values when the stages are given, the governing ratio and `Deflection check`. A beam that fails the deflection and nothing else gets `FAILED: DEFLECTION (NSCP 424.2.2; ACI 24.2.2)`. The calculation report has the same values in a Deflection table for each beam.

### Target ratios

The code passes a check when demand / capacity is at most 1.00. A target ratio below that is a margin you choose, as engineering judgement, by member type and check:

| Member type | Checks with a target |
|---|---|
| Girders (frame into a column) | Flexure Mu / φMn; shear and torsion Vu / φVn; deflection / limit |
| Beams (carried by other beams) | Flexure; shear and torsion; deflection |
| Columns | Axial load and bending (P-M) Mu / φMn; shear Vu / φVn; joint shear Vj / φVn; strong column - weak beam, as a minimum ΣMnc / ΣMnb of at least 1.2 |

How a target is applied:

- **The members are designed to it.** With a flexure target of 0.85 the bars are chosen for Mu / 0.85, so Mu / φMn is at most 0.85; with a shear target the stirrups or ties are chosen the same way. The demands in the results are the real ones, not the divided ones.
- **A check passes at or below its target**, and fails above it even when it is below 1.00. The failure text says it is the target that is exceeded.
- A target is between 0.30 and 1.00. It cannot be looser than the code. The strong column ratio cannot be below 1.2.
- Detailing rules (bar spacing, minimum steel, bar fit, SMRF steel limits) have no ratio and are not changed.
- The targets are saved with the model, offered again the next time, and listed in the summary, in the result workbook (beams) and in the calculation reports.

A flexure target below 1 on girders adds beam bars. More beam steel raises the probable moments, so the column capacity shear Ve and the joint shear demand rise with it; the summary says so when such a target is set.

`sdt columns` asks the column targets; `sdt deflection` uses the targets of the beam design.

### Beam torsion

ETABS gives the torsion the elastic model attracts. With the full torsional stiffness of the beams (J modifier 1), beams that frame into each other pick up compatibility torsion several times their cracking torsion, and the section check of NSCP 422.7.7.1 (ACI 22.7.7.1) fails on beams that a real design would accept. There are two ways to deal with it:

- **In the model:** reduce the torsional stiffness of the beams (a J modifier such as 0.01, as `sdt setup` assigns). The analysis then redistributes the torsion into bending of the slab and the adjoining beams. `sdt check` warns when beams keep the full J.
- **In the design:** answer "At most φTcr" to the torsion question. NSCP 422.7.3.2 (ACI 22.7.3.2) allows it where the torsion can redistribute after cracking. The torsion in the results stays the analysis value; the "Torsion designed for" column and the calculation report say which was used. NSCP 422.7.3.3 (ACI 22.7.3.3) then requires the adjoining members to be designed for the redistributed moments and shears, which this option does not give you: only a model with reduced J does.

A cantilever keeps its analysis torsion with either choice, since nothing else can take it. The default is the analysis torsion.

### Beam bar spacing

A beam face needs enough bars to keep them close together. There are two rules for how close:

- **Code only (the default since v0.7.0):** the crack control spacing of NSCP 424.3.2 (ACI 24.3.2), about 250 mm centre to centre for Grade 414 bars with 40 mm cover.
- **Office rule (an option):** at most 150 mm clear between the bars of a face. A wide beam then gets more bars than its strength needs.

The dialog offers your last choice first; the first time, it offers the code spacing.

The least clear spacing of the bars in a layer is the greatest of 25 mm, the bar diameter and 4/3 of the aggregate (NSCP 425.2.1; ACI 25.2.1). The NSCP 2015 print reads 50 mm there; that is a misprint, and sdt applies 25 mm (since v0.21.2 this is stated; the value has not changed).

The choice matters for seismic design. The extra bars of the office rule raise the probable moments of the beam, and with them the capacity shear Ve of the beam and the joint shear and capacity shear of the columns. On a wide beam with a short span this can be the whole reason the shear check fails. The summary and the calculation report say which rule was used.

### Girders with a clear span under 4d

A beam of a special moment frame must have a clear span of at least 4 times its effective depth (NSCP 418.6.2.1(a); ACI 18.6.2.1(a)). A shorter girder does not qualify. Designed with the SMRF rules anyway, it gets a very large capacity shear, because Ve = (Mpr1 + Mpr2) / ln divides by a short span, and a larger section makes it worse: this is the usual cause of a girder that fails in shear at every size.

With SMRF on, `sdt beams` and `sdt design` ask what to do with these girders:

- **Apply the SMRF rules to them, as to every girder** (the default, and what earlier versions did).
- **Design them without the SMRF rules.** They are designed for the forces of the analysis only: no strength ratios along the span (NSCP 418.6.3.2; ACI 18.6.3.2), no 2.5 % steel limit (18.6.3.1), no probable-moment shear (18.6.5.1) and no hoop spacing of 18.6.4.

What to know before choosing the second:

- **It is your judgement, not a code exemption.** The code does not say such a girder may be designed as an ordinary beam; it says it is not a beam of a special moment frame. Confirm how each one is meant to resist the earthquake.
- **Each is also a deep beam.** A clear span under 4d is under 4h, so NSCP 409.9.1.1 (ACI 9.9.1.1) applies: design by strut-and-tie or by a nonlinear strain distribution, with distributed steel on both faces (NSCP 409.9.3 and 409.9.4; ACI 9.9.3 and 9.9.4). This toolkit does not do that. It designs the girder as an ordinary beam.
- **The columns are not relieved.** Joint shear, strong column - weak beam and the column capacity shear still count the strength of these girders, since the columns remain part of the special moment frame.
- **Cantilevers and gravity beams are not affected.** A cantilever keeps its treatment; a gravity beam never had the SMRF rules.

The effective depth is taken to the centre of one layer of bars: d = h - cover - stirrup - half a bar. When the option is on, the results have a "Seismic rules" column that says for every beam whether the SMRF rules were applied and why not, the summary lists the girders left out, and their calculation sheets say so.

### Girder bars through the columns

Since v0.17.0, `sdt beams` and `sdt design` can match the support bars of girders that meet in line at a column, so the bars run through the column into the next span instead of anchoring in it. The option is off by default.

- **Girders only.** Members on columns (including cantilevers on a column). Gravity beams keep their own bars.
- **In line.** The two girders meet at the column with their axes within 1 in 6 of a straight line, in plan. At a column with more girders, each is paired with the one most in line with it; a girder end has at most one partner.
- **Layer by layer.** Each layer of the top and of the bottom face takes the larger count of the two spans, so every bar has its partner in the same place: girder A with 4 + 2 top bars and girder B with 5 + 0 both get 5 + 2.
- **Narrower girder.** A layer holds what fits in the width of its girder. The narrower girder takes the most bars that fit; the extra bars of the wider girder anchor in the column, as before.
- **Bottom bars at a depth step.** With the tops flush, the bottom bars of girders of different depth are at different heights. They are matched only when the step bends at 1 in 6 or flatter over the smaller side of the column (a 600 mm column takes a step of up to 100 mm). Otherwise the bottom bars anchor as before and only the top bars are matched.
- **Designed again.** The matched girders are designed again with these bars as the least they may have: more bars raise the probable moments, the capacity shear Ve of the girder and the joint shear and capacity shear of the columns, and the SMRF strength ratios (NSCP 418.6.3.2; ACI 18.6.3.2) may add bottom bars. Every check is made again with the matched bars: the 2.5 % steel limit (NSCP 418.6.3.1; ACI 18.6.3.1), shear and torsion with the new Ve, the stirrup legs and spacing, and deflection. In `sdt design` this happens at every iteration, so a girder that fails with its matched bars is resized as any other: deeper for the 2.5 % limit or more than three layers, wider for the shear of the larger Ve. Since v0.18.2 the loop log adds "with the bars matched through the columns" to the reason of such a girder. The pairs are matched again until no count changes (at most 10 rounds; the summary says if they still changed).
- **Effective depth from the real layers.** A matched end can have its bars in two layers where the girder alone would have one (4 + 2 instead of 6 + 0); its capacity is computed with the bars where they are.

The results have a column "Support bars through the columns" that says for each girder end what runs through and what anchors, for example `right (to 2GX-2): top 5+2 through; bottom 3 through` or `top 4 through, 2 anchored`. The calculation report repeats it. In the girder schedule the Remarks cell reads `THRU L`, `THRU R` or `THRU L,R` for the ends whose bars run through, with a note under the table. The 1 in 6 is the office tolerance for "in line"; the anchorage of the bars that do not run through is not designed by the toolkit.

### Carrier depth

Where a girder is shallower than a beam it carries, the bottom bars of that beam pass below the girder's bottom bars and cannot rest on them. When you answer yes to "should a girder or beam be at least as deep as the beams that frame into it", every carrier is checked:

- The carrier follows the load path, read from the shear and moment diagrams: a beam end that is pushed up is carried by the beam running through its joint, and an end with a downward force on it is not carried there. An edge beam can therefore be the carrier of the girders that end on it.
- The carrier of a beam end is the beam whose centre line passes through it, whether ETABS has that girder as one member from column to column or as pieces that meet at the joint. Beams that only continue each other are not carriers.
- A carrier shallower than a beam it carries gets `FAILED: DEPTH BELOW THE BEAM IT CARRIES`, with both depths in the "Depth against the beams it carries" column.
- It is a detailing rule of your own, not a code clause, so it is off unless you ask for it. It needs the joint coordinates, which the extraction provides.

### Cover against earth

Beams cast against or permanently exposed to earth need 75 mm cover (NSCP Table 420.6.1.3.1; ACI Table 20.6.1.3.1; `earth_contact_cover` in `BeamDetailingConfig`). `sdt beams` asks which floor levels have such beams and designs them with 75 mm, the others with the typed cover. The cover of each beam is in its `cc` value and in the report. `sdt design` asks the same question once and uses the answer in every iteration.

The beam schedules are two files per story: `<Story>_Girder_Schedule.dxf` for the members on columns (including cantilevers) and `<Story>_Beam_Schedule.dxf` for the gravity beams. A file is left out when a story has no member of that kind.

## Column design

For each column the designer:

1. lists the bar layouts that fit the section, including bundled bars, in increasing order of steel. Bars keep a clear spacing of at least 40 mm, 1.5 db and 4/3 of the aggregate (NSCP 425.2.3; a bundle counts as one bar of the same area). A square column only gets layouts with the same bars on all four faces
2. picks the first layout that passes axial and flexure for every load set and both ends, and the transverse detailing rules. The moments are first magnified for slenderness along the column (see [Slenderness](#slenderness))
3. with SMRF on, checks strong column-weak beam and joint shear at each joint, and moves a column to a heavier layout if the 6/5 ratio is not met. The 6/5 rule is waived where the column stops at the joint and Pu < 0.1 Ag f'c (NSCP 418.7.3.1; ACI 18.7.3.1). The joint also needs a column side of at least 20 db of the beam bars passing through it (18.8.2.3) and a depth of at least half the deepest beam (18.8.2.4), and (since v0.21.0) no beam wider than the column across it plus, on each side, the lesser of that width and 0.75 of the column along the beam, c2 + 2 min(c2, 0.75 c1) (NSCP 418.6.2.1(c); ACI 18.6.2.1(c)); a violation fails the joint shear check and shows in its utilization. The check names everything it fails: before v0.21.4 a column too narrow for the bars hid a shear above the joint strength. **Joint shear strength** is 0.85 γ √f'c Aj (NSCP 418.8.4.1, φ by NSCP 421.2.4.3). γ is 1.7 with all four faces confined, 1.2 with three faces or two opposite faces, 1.0 otherwise; a face counts as confined only when its beam is at least 3/4 of the effective joint width (NSCP 418.8.4.2), the beams in the frame direction as much as the transverse ones (since v0.21.0; before, the beams in the frame direction always counted). The effective joint width is the column width, at most the beam width plus the joint depth and at most twice the smaller distance from the beam axis to a column side (NSCP 418.8.4.3(a) and (b)); the beam axis lies off the column centre by its ETABS insertion point (a left or right cardinal point: half the beam width, plus any offset of the line), read from `Frame Assignments - Insertion Point` (since v0.21.0; a design stored before has none, and its beams are taken on their lines). **Columns of different size above and below the joint:** NSCP 418.8.4.3 speaks of one column. The strength is worked out with each of them and the least is taken, and a failing check names the column (since v0.21.4; before, the first one in the tables). A round column, and one turned against the beams, counts as a square of the same area, so that Aj is never more than the area of the column (ACI 318M-14 R18.8.4; since v0.21.4)
4. checks column shear in both directions. Ordinary columns use the analysis shear and Vc of NSCP 422.5.6.1 / 422.5.7.1 (ACI 22.5.6.1 / 22.5.7.1) with the axial load of each end (tension lowers it), with no upper cap (the 0.29 √f'c b d limit belongs to the detailed method of Table 422.5.6.1; v0.20.0 and earlier capped Vc at it). SMRF columns take Vc = 0 only where NSCP 418.7.6.2.1 (ACI 18.7.6.2.1) says so: the earthquake shear Ve is at least half the required shear **and** Pu with the earthquake is under Ag f'c / 20, for each combination and end; otherwise Vc is counted as for an ordinary column (since v0.21.0; before, every SMRF column had Vc = 0). Where Ve is not calculated (the levels left out of capacity design below), the first condition is taken as met, on the safe side. The `Vc_Assumption` column says which applies. SMRF columns use the larger of the analysis shear and the capacity-design shear Ve = (Mpr,top + Mpr,bottom) / lu, with lu the clear height: the joint-to-joint length less the deepest beam at the top joint (never more than the span of the ETABS force stations, which stop at the rigid end zones), and each Mpr no more than the beams' Mpr at that joint shared among its columns (NSCP 418.7.6.1.1; ACI 18.7.6.1.1). At a footing it is the full Mpr of the column, or the moment you give there, and at the ground floor a first story column takes its own Mpr too (both since v0.21.4; see [The column at the ground floor](#the-column-at-the-ground-floor)). The workbook and the calculation report show the Mpr at the bottom and at the top and the lu that Ve was taken from, for the direction with the larger Ve, so Ve can be checked by hand (since v0.7.0). Vs is limited to 0.66 √f'c b d: beyond it the column fails shear instead of getting more legs. **A circular column has a spiral, not ties:** it has two legs across any shear plane and none can be added (NSCP 422.5.10.5.3; ACI 22.5.10.5.3), with bw = D and d = 0.8 D (NSCP 422.5.2.2; ACI 22.5.2.2). The shear two legs cannot carry is answered with a closer pitch, down to 25 mm clear between the turns (NSCP 425.7.3.1; ACI 25.7.3.1); under that the column fails shear, and needs a larger spiral bar or section. A pitch is taken down to 5 mm, never up. Ties are at most d/2 apart (d/4 for a large Vs) once shear steel is needed, with at least Av,min

### Slenderness

Second-order effects have two parts, and both are covered:

| Effect | Where it comes from |
|---|---|
| Sway of the storeys (P-Δ) | The ETABS analysis. `sdt setup` defines iterative P-delta on the gravity loads and the frames carry cracked stiffness, which is an elastic second-order analysis (NSCP 406.7; ACI 6.7). The forces read from ETABS already hold it, so no sway magnifier is added. `sdt check` reports when P-delta is off |
| Bow of the column between its ends (P-δ) | Added by `sdt columns`, by the moment magnification of NSCP 406.6.4.5 (ACI 6.6.4.5) (`design/concrete/columns/slenderness.py`). ETABS does not capture it unless every column is subdivided |

For each column, each bending axis and each combination:

1. **k lu / r.** `lu` is the clear height in that direction: from brace to brace less the beam at the top. A joint braces a direction when a beam frames in along it, or (since v0.16.0) a horizontal member with no concrete section runs along it, such as a rigid link to a wall or a null frame: it supports the column laterally (NSCP 406.2.5) but adds no stiffness to ψ. A joint with nothing that way is passed over, so a footing stub, a double-height space or a level with beams one way only gets the longer length. `r` is 0.30 h (0.25 D for a circular column). `k` comes from the alignment chart of a braced column in the form of ACI R6.2.5, the smaller of 0.7 + 0.05 (ψA + ψB) and 0.85 + 0.05 ψmin, at most 1.0, with ψ = Σ(EI/l) of the columns over Σ(EI/l) of the beams along that direction, on cracked stiffness (0.70 Ig columns, 0.35 Ig beams). A beam that ETABS split at a secondary beam counts as one span up to the next column. A footing takes the support of the ETABS model at that joint: ψ = 1.0 when the rotation in the bending direction is restrained (fixed base), ψ = 10 when it is not (pinned base, ACI R6.2.5), read for each axis from the joint restraints. A footing joint with no support in the model is taken as pinned. The results and the calculation report state the base of each column that stands on a support. Without joint coordinates, `lu` is the joint to joint length less the top beam and k = 1.0.
2. **Neglected** when k lu / r ≤ 34 + 12 (M1/M2), at most 40. M1/M2 is negative in single curvature; end moments of the same sign in the ETABS moment diagram are single curvature.
3. **Otherwise** Pc = π² (EI)eff / (k lu)², with (EI)eff = 0.4 Ec Ig / (1 + βdns), Cm = 0.6 − 0.4 (M1/M2), δns = Cm / (1 − Pu / 0.75 Pc) ≥ 1 and Mc = δns M2, with M2 at least Pu (15 + 0.03 h). The larger end moment of the combination is replaced by Mc before the layout is checked on the interaction surface.
4. **Fails** when Pu ≥ 0.75 Pc or δns > 1.4 (NSCP 406.2.6; ACI 6.2.6): the column is too slender for its load, which bars cannot fix. `sdt design` then enlarges it.

- **βdns** is the dead-load share of Pu in each combination, taken from the load cases when the forces are extracted. Forces extracted before this was added use 0.6, and the report says `assumed`.
- **Response spectrum combinations** have end moments without sign, so single curvature is taken (Cm = 1.0, limit 22).
- **The minimum moment** is applied about both axes at once when both need it. ACI applies it about each axis separately, so this is on the safe side.

The results have a SLENDERNESS group per end: `lu`, `k`, `k lu/r`, the limit, Cm, Pc, δns and M2,min about each axis, βdns, the moments from the analysis, and the check. `Mu2 design` and `Mu3 design` in the flexure group are the magnified moments. A column that is not slender shows `Not slender` in the cells that do not apply and δns = 1. For a building with ordinary storey heights most columns are not slender and their design does not change.

### Levels where the capacity-design checks may be left out

With SMRF on, `sdt columns` asks two questions. Both default to running every check.

| Level | What may be left out | Why it tends to fail |
|---|---|---|
| Topmost level (joints with no column above, and the columns under them) | Strong column-weak beam (BCC) and joint shear at those joints, and the probable-moment shear Ve of those columns, which are then designed for the analysis shear (Vc = 0 when Pu < Ag f'c / 20, NSCP 418.7.6.2.1, the earthquake share taken as met) | One column alone must be 1.2 times stronger than the beams. The code already waives the 6/5 rule where the column stops at the joint and Pu < 0.1 Ag f'c (NSCP 418.7.3.1; ACI 18.7.3.1); this choice also leaves out the joint shear there, and Ve, which the column's own probable moment drives where no column above shares the joint |
| Foundation level (the bottom-most story columns) | BCC and joint shear at their joints, and the probable-moment shear Ve of those columns, which are then designed for the analysis shear (Vc = 0 when Pu < Ag f'c / 20, NSCP 418.7.6.2.1, the earthquake share taken as met) | The columns are short. Ve = ΣMpr / lu, and with a clear height of a few hundred millimetres it is several times what the section can carry. A larger section does not help: Mpr grows with the section about as fast as the shear strength does, so the utilization stays the same |

At the topmost level a third answer, **BCC and joint shear only**, leaves out the strong column-weak beam and joint shear checks at those joints but keeps Ve: the topmost columns are still designed for the probable-moment shear (NSCP 418.7.6; ACI 18.7.6). It suits a one-story frame, whose columns are both the topmost and the bottom-most ones.

At the foundation level a third answer, **with a moment at the footing that you give** (since v0.21.4), runs every check and takes the probable moment at the foot of a column as no more than the value you type, in kN-m (0 is a true pin):

- NSCP 418.7.6.1.1 (ACI 18.7.6.1.1) asks for the probable moment strength at each end of the column, so the first answer, with the full Mpr at the footing, is the reading of the code. A lower moment is your judgement: state it in the design criteria and agree it with the reviewer. A pin in the ETABS model does not make the foot a pin.
- Type the largest moment that any of the footings can hold: a larger moment gives a larger Ve. It is, for example, the moment at which the footing turns on the soil under the largest axial load, or the strength of the footing when that is less.
- It is used at the columns that stand on a support of the model with no beam at that joint. The others keep their full Mpr. The closing summary and the calculation report state the value and the number of columns.
- A longer column helps more than a larger one: with the footing lower, lu grows and Ve = ΣMpr / lu comes down.

What is left out is written in the cells (`Not checked - topmost level (user choice)`, `Not used - topmost level (user choice): analysis shear`, `Not used - foundation level (user choice): analysis shear`), in the closing summary, and is never counted as a failure. Leaving a check out is an engineering decision: the short column between a footing and a tie beam is closer to a pedestal than to a flexural column, and its shear should then be judged on the forces it really takes. `sdt design` asks the same two questions and applies them in every iteration, so those levels stop driving the column sizes.

### The column at the ground floor

The beams may limit the end moment of a column **above the ground floor** (ACI 318M-14 R18.7.6.1.1; NSCP 418.7.6.1.1 is silent on the level). At the ground floor a footing that holds the column adds its moment, through the short column on it, to what the tie beams give. Since v0.21.4 Ve of a first story column therefore takes the column's own Mpr at its lower end; earlier versions took half of the tie beams' Mpr. The upper end, the floors above and the short columns under the tie beams keep the limit by the beams.

The ground floor is at a joint with beams that is

- on a support (tie beams at the footings), or
- within 0.5 m of elevation 0 in a model that starts below 0, or
- on top of a column that stands on a footing and is under 2.5 m high, joint to joint: too low for a story.

The summary and the calculation report give the number of columns. **Check it:** in a model with its base at 0 and a basement or a footing column of 2.5 m or more, the ground floor is not found and the limit by the tie beams stays. Put the ground floor at elevation 0 there.

In pushovers of a three-story test building the shear of the first story columns came to 1.4 to 3.3 times the earlier Ve, and to at most 1.06 times the present one. At the floor above it came to as much as 1.27 times Ve, whose share of the beams' Mpr is still taken as equal above and below the joint.

### Cover on the bottom-most story

`sdt columns` first asks whether the columns of the bottom-most story get 75 mm concrete cover (`earth_contact_cover` in the configuration). The bottom-most story is read from how the columns stand on each other in `CONNECTIVITY`. If yes, a second dialog asks how:

| Choice | Result |
|---|---|
| Enlarge the section | Every face moves out by the extra cover (75 minus the column cover), so each dimension grows by twice that: 800 x 600 with 40 mm cover becomes 870 x 670. The bars keep their position |
| Keep the section size | The bars move inward to the 75 mm cover |

The cover used is reported in `Concrete Cover (mm)` and drawn in the schedule. The ETABS forces are not changed by an enlarged section.

### Vertical bars from level to level

It then asks how to treat the vertical bars between levels:

| Choice | Result |
|---|---|
| No - design every level on its own | Every column gets the lightest layout that passes |
| Yes - lower levels use at least the bars of the level above | Working from the top level down, a column gets at least as many vertical bars as the column standing on it. A heavier level higher up therefore sets the minimum for every level below it |

Columns are stacked by their shared joints in `CONNECTIVITY`. A column that is changed gets the first passing layout with at least the required number of bars, and every check is run again on it. The `Vertical Bar Continuity` column of the report states what was changed. Closing the dialog cancels the design.

SMRF design reads column local axes and joint coordinates from ETABS, so ETABS must be open with the model.

The column results file has one row per column, end and combination, with the top end (`Top (J)`) listed before the bottom end (`Bottom (I)`), grouped as identification, section and bars, flexure and axial, slenderness, shear, beam-column capacity, joint shear, transverse detailing and overall status. Statuses are `PASS`, `FAIL`, `ERROR` or `BLOCKED` (a check that could not run because data for a framing member is missing); the reason is in the last column.

Values that depend on direction are reported for each section axis, X along the width and Y along the depth:

- `Bars on X Edge` and `Bars on Y Edge`: bars on one face, corner bars counted on both
- `Tie Legs along X Edge` and `Tie Legs along Y Edge`, each with its own alternate-bar support check (`N/A - spiral` on a circular column). Shear along the width is resisted by the legs counted along the Y edge, and the reverse
- strong column-weak beam: beam bars, column strength, beam strength and ratio for the beams framing in along X and along Y. Each axis shows the case with the lowest ratio
- joint shear: demand, capacity and utilization along X and along Y. Each axis shows the case with the highest utilization. A joint has one result, shown at the column above and at the one below; where they differ in size, a failing check names the column that is too small

A cell without a value states the reason, for example that no beam frames in along that axis, that the joint is checked in the combinations that govern it (only those are evaluated, so the other combination rows of that end point to them), or that the check was left out at that level.

The loading window shows the column mark, level, end, load combination and current check while the design runs.

Units inside the column designer are N, mm and MPa. ETABS reports compression as negative; the designer converts to compression-positive once, when the forces are read.

## Column schedule

Asks for the output folder, the interior tie style and the scale of the sections, then writes `Column_Schedule.dxf` with one cell per column mark and story: the section drawn with bars, hoops and interior ties, and rows for size, vertical bars, joint ties, confinement ties and general ties. Bars are written as `18-25mmØ` and ties as `12mmØ @ 100mm`. Joint and confinement ties are shown at 100 mm and general ties at 150 mm (set in the configuration); the confinement row shows the designed spacing instead when the design needs less than 100 mm. Circular columns are drawn with a circular outline and spiral.

**One scale for every section** (since v0.8.1). The schedule is drawn in millimetres on paper, and every section is drawn at the scale you pick, 1 : 20 by default (1 : 10 to 1 : 50 offered; remembered): at 1 : 20 a 600 mm column is 30 mm wide and a 900 mm column 45 mm, so the sizes compare at a glance. The scale is written above the schedule. The section cells keep their size (90 x 88 mm) and grow only when the largest section at that scale needs it. Before v0.8.1 each section was enlarged to fill its cell, so every column looked the same size.

**Drawing the schedules again: `sdt schedules`.** It reads the design data of `sdt beams`, `sdt columns` or `sdt design` (`<model> - design data.pkl`, or `<model> - DESIGN - design data.pkl`, beside the model) and draws the beam and girder schedules, the column schedule or both again, with the tie style and the scale you choose now, into the `Schedules` folder of the folder you pick. Nothing is designed again and ETABS is not needed. The design commands still write their schedules as before. The curved corners of hoops and ties are drawn with as few points as keep them within 0.05 mm of the true outline, which keeps the file of a large model about a third of the size it had.

The drawing uses the exact bar layout the design selected. The report stores it in the `Bar Layout Data (x, y, n)` column as `x,y,count` per bar position (mm from the bottom-left corner of the section; from the centre for circular columns). A report written before that column existed is drawn from the bundle summary instead, which cannot always tell two similar layouts apart, so run the column design again before exporting.

Interior tie style:

| Choice | What is drawn |
|---|---|
| Crossties | One tie per pair of opposite face bars, with a 135-degree hook at each end |
| Closed inner hoops | Closed hoops, each enclosing two neighbouring bar positions on opposite faces. An odd position left over keeps a crosstie |

**Bends** (since v0.21.3). Hoops, inner hoops and crossties are drawn with the least inside bend diameter of NSCP Table 425.3.2 (ACI 25.3.2): 4 tie diameters for 10 to 16 mm ties, 6 for 20 to 25 mm, or the diameter of the main bar when that is larger. Hook extensions are 6 tie diameters, at least 75 mm. The bend is usually wider than the bar in it: the bar touches the tie at the face, the leg beside it runs clear of the bar, and a corner bar rests on the bend, a little in from both faces (3.4 mm for a 25 mm bar in a 12 mm hoop). Only the drawing moves that bar; the design keeps its position against both legs. Before v0.21.3 the ties were bent tight around the bar.

### Bundled bars

A layout position holds one to four bars. The position is the bar that sits against the tie; the others are placed so the bars touch:

| Bars | At a corner | On a face |
|---|---|---|
| 2 | Second bar on the diagonal, toward the core | Second bar directly behind the first, toward the core |
| 3 | L-shape: one bar along each face | Two along the face, the third behind the bar on the tie's shaft side |
| 4 | 2 x 2 square | 2 x 2 square |

On a circular column, bundles follow the face rules with "toward the core" meaning toward the centre, except that the third bar of a 3-bar bundle sits centred behind the other two, forming a triangle.

Hooks at bundles:

- **One bar, a face pair at a crosstie, or a corner pair on the diagonal:** the normal 135-degree bend around the bar.
- **Bundle of three or four, or a second bar stacked behind the bar a hoop closes on:** no bend around the first bar. The tie turns the corner, runs flat past two bars, then bends 45 degrees toward the core. The hook extension leaves the bundle diagonally into the core, 135 degrees from the leg the tie arrived on, and clears every bar of the bundle.

Where bar positions are closer than about 110 mm, a hook extension leaving a corner bundle can reach the bundle at the next position. The drawing shows that overlap as it is; check such sections for congestion.

The design calculation places each bundle as one equivalent bar at the layout position. The drawn bars are offset from that point by up to one bar diameter, which changes the capacity only slightly and is not fed back into the design.

## Column strength: the biaxial interaction surface

Axial load and biaxial bending are checked on the design interaction surface of NSCP 422.4 (ACI 22.4) (phi Pn, phi Mnx, phi Mny) of each layout, in `design/concrete/columns/interaction.py`:

- **The surface.** It is computed once per layout (shape, size, bars, cover, materials) and reused by every column, combination and iteration with that layout. The grid is 72 neutral-axis angles × 120 depths, using strain compatibility, the Whitney block and elastic-plastic bars (the same model as the exact solver it replaced). phi at each point comes from that point's steel strain, and the axial cap is phi 0.80 Po (tied) or phi 0.85 Po (spiral). The values match the exact solver; where they differ (at most about 0.1 %), the surface is on the safe side.
- **A demand (Pu, Mu2, Mu3).** The surface is cut where phi Pn = Pu, and the capacity is read along the demand's moment direction. Utilization is |Mu| / phi Mn. Before October 2026, phi was applied to Mn at Pn = Pu, which overstated the capacity above the balance point.
- **An end with no moment.** At a pinned end the analysis leaves a moment of about 1e-13 kN-m, in a direction that changes from one analysis to the next. A moment under 1e-6 kN-m (1 N-mm) is taken as no moment: the utilization is 0 and phi Mn is read about the section's first axis. Before version 0.4.0 phi Mn followed the direction of that leftover, so the value shown at a pinned base changed from run to run. No check was affected: the utilization was 1e-16.
- **Bar search and the convex hull.** The demands of a column are checked first at the vertices of their convex hull, so a layout that cannot work is rejected after a few checks. The other demands are then confirmed, because the phi-scaled surface is not strictly convex where phi changes from 0.65 to 0.90. The final layout is reported for every combination at both ends.
- **Strong column - weak beam.** It uses the nominal surface (phi = 1) at the factored axial load. Each column's Mn(P) along a fixed direction is concave, so the lowest sum of column strengths at a joint occurs at a vertex of the convex hull of the columns' axial loads over the combinations. Only those combinations are evaluated; the result is the same. The beam strengths and the joint shear do not depend on the combination.
- **Capacity-design shear.** Mpr (1.25 fy) is read from the probable-strength surface along the principal axis, through a (P, Mn) table built once per direction.
- **Speed.** The compression zone of every grid point is the section clipped by a half-plane; it is computed in closed form for all 8,640 points at once (Green's theorem over the kept edges of the outline and of each bar hole), with the same result as polygon clipping. The surface is built from the bar layout directly, without meshing a concreteproperties section, and every demand of a column is looked up in one vectorized call. A surface takes about 40 ms instead of 0.65 s; a 48-column SMRF model with 20 combinations is designed in about 5 s.

A provided confinement ratio meets the required one within a relative 1e-9: the tie spacing is often the very spacing at which the two are equal, and the last digit of the arithmetic must not decide. SMRF confinement (NSCP 418.7.5.4; ACI 18.7.5.4) uses bc and Ach measured to the outside of the hoops (Dc to the outside of the spiral, rho_s = 4 Asp / (Dc s)), and kn counts bar positions, a bundle once. Ties are at least 10 mm, and 12 mm for bars over 32 mm or bundled bars (NSCP 425.7.2.2).

## Calculation reports (PDF)

`sdt beams` and `sdt columns` write an A4 PDF from the design results to the output folder. The report is one column wide and starts with the design basis and a summary table of all members; each member then has its own section of value tables. Equations are not written out.

Beam report, per beam:

- section and materials
- flexure at the left support, midspan and right support, top and bottom: Mu, bars per layer, As, d, a, strain, phi, Mn, phi Mn and Mu / phi Mn
- shear and torsion per zone: Vu, Ve, design Vu, Tu, d, Vc, legs, spacing, Vs, phi Vn, Vu / phi Vn, At/s and Al
- with SMRF on: nominal moment strengths at each location and the seismic design shear
- deflection (NSCP 424.2; ACI 24.2): the live, roof live and after-attachment deflections with their limits and ratios, the long-term part and the total for information, the stage values when given, Ie at the three zones, the long-term factor and the check
- detailing and design status

The design results hold the bars, legs and spacings; depths, strengths and ratios in the report are worked out again from them with the same design classes.

Column report, per column: section and vertical bars, then the governing combination at each end for axial load and flexure, slenderness about each axis (lu, k, k lu/r, the limit, Cm, Pc and the largest δns), column shear, strong column-weak beam (per axis), then joint shear per axis (it does not depend on the load combination, so none is named), the transverse reinforcement values and the design status. Each column ends with a 3D figure of its layout's design interaction surface, with every combination at both ends, the hull vertices and the governing demand. The strong column-weak beam check is not drawn there: it uses the nominal surface and belongs to the joint, not to one column. The caption under the figure gives its lowest ratio along X and Y and the result. A second figure follows with the two sections of the same surface: the P-M diagram in the XZ plane (φPn against φMnx, My = 0) and in the YZ plane (φPn against φMny, Mx = 0), each with the Pu and the Mx or My of every demand.

The figures are compressed images at 110 dpi, so the report of a large model stays small enough to open and send: about 24 MB of figures for 497 columns, where it was 107 MB.

The reports need a LaTeX install with `pdflatex` (MiKTeX or TeX Live), like the wind and composite reports. It is not part of the toolkit or of the packaged program. When it is missing, the results and schedules are still written and the summary gives the command to install it (`winget install MiKTeX.MiKTeX`); `sdt doctor` shows whether it is found.

## Column local axes

ETABS places the section depth (`t3`, `Depth` in `FRAME DATA`) along local axis 2 and the width (`t2`, `Width`) along local axis 3. The column designer follows that:

| ETABS force | Acts on the section as |
|---|---|
| M3 | bending with the depth as the lever |
| M2 | bending with the width as the lever |
| V2 | shear along the depth, resisted by the tie legs counted along the X edge |
| V3 | shear along the width, resisted by the tie legs counted along the Y edge |

In the report, X is the width direction (local 3) and Y the depth direction (local 2).

## Limitations

- Sections other than rectangles and circles with the rectangular stress block and lumped bars (L, T, walls) fall back to the per-demand exact solver.
- Slenderness: the member effect is calculated (NSCP 406.6.4.5; ACI 6.6.4.5); the sway effect must be in the ETABS forces (the P-delta analysis that `sdt setup` defines). A footing is fixed (ψ = 1.0) or pinned (ψ = 10) as the support in the ETABS model has it; a spring support is not read and counts as pinned unless the rotation is also restrained. Design data stored by a version before 0.1.1 has no supports: the base is then assumed fixed and the report says so, until `sdt beams` is run again. A slab without beams is not counted as a brace or as a restraint, which is on the safe side. The minimum moment acts about both axes at once.
- Joint checks ignore slab reinforcement. NSCP 418.7.3.2 (ACI 18.7.3.2) counts the slab bars within the effective slab width in ΣMnb where the slab is in tension; leaving them out is on the unsafe side for the strong column - weak beam ratio (left out by Nhel's decision, 2026-11-29). Beams use local-axis angle 0 unless ETABS supplies one.
- Crosstie spacing uses an assumed `hx` from the configuration, not the drawn layout.
- Beam design assumes rectangular sections and uses one bar diameter per beam.
- SMRF confinement, joint classification and anchorage details need an independent check against NSCP Section 418 (ACI Chapter 18) before use.

## Tests

`tests/test_beam_designer_aci318.py`, `tests/test_column_designer_aci318.py`, `tests/test_column_slenderness.py` (hand calculations of the magnifier, the limits, k and the unbraced lengths), `tests/test_design_outputs.py` (workbook cells, the optional levels, the earth cover, the summaries), `tests/test_etabs_api_services.py`, `tests/test_frame_tagger.py` and `tests/test_calc_report.py` cover the design engines, the extraction logic, the tagging rules and the report text against published examples, hand calculations and behaviour rules. They run without Excel or ETABS.
