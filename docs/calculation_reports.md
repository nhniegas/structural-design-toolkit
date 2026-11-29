# The Calculation Reports

`sdt beams`, `sdt columns`, `sdt steel`, `sdt composite`, `sdt wind` and `sdt pilecap` each write a PDF calculation report. All six share one format, described here. What each report holds is in the guide of its command.

Code: `utilities/report_style.py` (the look), `utilities/_calc_report.py` (the beam and column reports).

## The format

**On every page**

| Part | What it shows |
|---|---|
| Header | The ECCRUZ Corporation logo at the left (since v0.21.0). At the right, the title of the report in dark gold, the design code under it, then the model or the section the report is of, the date and "Page x of y". A gold rule closes it |
| Footer | ECCRUZ Corporation, the program version, the command that wrote the report and the file name; and the note that the report is a calculation aid |

**On the first page**

| Part | What it shows |
|---|---|
| Title block | The title, and a ruled block: the model or the section, the date, the design code, and the command and version it was prepared with |
| Design basis | The parameters of the design, as labels and values set two to a line |
| Summary of results | One line for each member, with its ratios and its result |

**In the body**

- A section title sits on a cream band with a dark gold mark at its left. In the beam and column reports each member has its own band.
- A table has its title in bold above it, a cream head and a light rule under each row. Notes are in grey under it.
- A result is a tag: `PASS` or `OK` in green, `FAIL` in red. A ratio is its number; the tag beside it says whether it passes.
- The text and the equations are in one sans typeface, in near-black. Since v0.21.0 the colours are those of the company logo: the dark gold of its lettering (`#776313`) for titles and marks, its gold (`#AD9F33`) for the rules, a cream band (`#F7F3E3`). The logo is `assets/ecc_logo.png`, cut from the company stamp; it is packaged with `sdt.exe` and the source zip. Where the file is missing, the header shows a gold `ECC` mark instead. From v0.18.1 to v0.20.0 the reports had an `SDT` mark and the blue of ETABS.

**Beam and column reports** hold the intermediate and final values of each member in tables, with no equation written out for each member; on a model of a hundred members that would be a report of several hundred pages. The column report keeps the interaction surface of each column, with every combination plotted against it, and its P-M diagrams in the XZ and YZ planes after the tables. Each column starts on a new page and takes two: its forces and checks on the first, and on the second its transverse reinforcement with the interaction surface at its right, then its design status. Set under the tables, the surface was pushed to the next page and left a half empty one. On a large model the figures are drawn in several processes (from 24 columns, as many as the machine allows up to 8); the BOTTOM building's 489 columns, 1,270 pages, take about 2.5 minutes (since v0.16.0; about 25 before).

**Steel, composite, wind and pile cap reports** are for one member or one building, and write their equations with the numbers. The pile cap report also has a plan of the cap and a table of every check with its clause. The steel report is set to fit one page; when it cannot, it runs to a second, numbered like the first.

## Tables that are too wide

A sentence in a cell, such as the reason a check does not apply, is wrapped to several lines. A table that is still wider than the page is scaled down to fit it. Nothing runs off the page.

## LaTeX packages

The reports are compiled with `pdflatex`. Beyond the packages of the earlier format, the new one uses `fancyhdr` (the header), `colortbl` (the grey bands in tables), and `tgheros` and `sansmath` (the typeface).

- **`sdt doctor` installs them.** Its line `LaTeX packages` says whether every package the reports use is installed. When MiKTeX lacks some, it names them and asks whether to install them now; it needs the internet and takes about a minute, once for each machine. With TeX Live it gives the `tlmgr install` command to type.
- **A package that can be done without never stops a report.** Without the typeface the report uses Helvetica; without `fancyhdr` it has plain page numbers; without `colortbl` its tables have no grey bands. When only such packages are missing, the report is compiled with MiKTeX told to install nothing, so no window opens and nothing can fail on it.
- **"Page x of y" needs no package.** The report writes the number of its last page itself. Before version 0.5.2 it used `lastpage`, and on a machine where MiKTeX could not install that package the report was not written.
- The header says "Page x of y", so a report is compiled twice.
- A package the reports cannot do without (`booktabs`, `geometry`, `xcolor` and the like, which come with a basic MiKTeX) is still left to MiKTeX to install when it is missing.

## For the source code

- `report_style.new_document(title, code, source, command, file_name)` gives a PyLaTeX document with the header, the footer and the commands of the format. A new report built on it has the look of the others.
- `report_style.title_block`, `tag` and `ratio` give the pieces. `\section` is redefined to the grey band, and the three rules of `booktabs` to the grey head and the light lines, so a report written with PyLaTeX's `Section` and `Tabular` needs no change.
- The colours are constants at the top of `report_style.py` (`INK`, `ACCENT`, `GOLD`, ...): those of the ECCRUZ logo (since v0.21.0). The windows and the icon keep the blue of ETABS. `report_style.logo_path()` finds the logo in the source tree or in the packaged program. The summary table of each report is set in fixed columns that must fit the 174 mm between the margins; `tests/test_calc_report.py` checks it.

## Not in this format yet

A full report, with the equations of every member of a batch design written out with their numbers, is planned as a choice of the beam and column commands.
