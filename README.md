# pqview

A fully dynamic desktop viewer for parquet files and dataframes.

Load **one** file to explore it, **two** to diff them, or **eight** to watch a metric
move across them. Files are queried in place — nothing is copied into memory — so a
40 GB directory of parquet opens as fast as a 40 KB CSV.

![Browsing a dataset](docs/images/01-browse.png)

---

## Why it works this way

Every view in the app is one SQL query built from a declarative spec, executed by
[DuckDB](https://duckdb.org) against the files on disk, and paged into a virtualised
grid. That single decision is what makes the rest possible:

- **Size stops mattering.** The grid holds a row count and a handful of 500-row pages,
  never the dataset. Scrolling 200 million rows costs the same as scrolling 200.
- **Filters are free.** A filter is a `WHERE` clause, not a pass over an in-memory frame.
- **Schema drift is absorbed.** Files are stacked with `UNION ALL BY NAME`, so a column
  that only appears in later snapshots reads as `NULL` in the earlier ones.
- **Nothing blocks the UI.** Queries run on worker threads over their own DuckDB cursors,
  and a superseded query is interrupted rather than waited on.

## The three ways in

### One source — explore

Drop a file, a glob, or a whole directory on the window. Directories and globs load as a
single table; hive-partitioned layouts (`region=west/date=2024-01-01/…`) are detected
automatically.

- Type-aware **filter chips**: ranges and comparisons for numbers, date pickers for
  timestamps, contains/starts/regex plus a checklist of real values for text.
- Right-click any cell to filter by its value; click a histogram bar or a value in the
  inspector to filter to it.
- The **inspector** profiles the selected column *over the rows currently showing*, so the
  distribution always describes what you are looking at.
- Sort by clicking a header, Shift-click for a second key.
- The generated SQL is always visible, editable via an extra `WHERE`, and one click from
  the SQL console.

### Two sources — compare

![Comparing two datasets](docs/images/06-compare-summary.png)

Pick the columns that identify a record, and the **Rows** tab shows a key-aligned diff —
every row labelled `added` / `removed` / `changed` / `same`, tinted, with a `△ changed`
column naming exactly which fields differ and the two sides shown next to each other.
The **Summary** tab covers schema differences and per-column statistics side by side.

The join runs inside DuckDB, so comparing two files larger than memory is unremarkable.

### Many sources — stack

![Eight snapshots stacked with a trend](docs/images/08-stacked-trend.png)

Stack N sources into one table tagged with a `__source` column, and chart one aggregate
per source above the grid: row count, sum, average, median, distinct count, null
percentage — optionally split by a second column. Drag to reorder the sources; filter the
grid and the chart narrows with it; click a point to filter to that source.

## Install

Requires Python 3.10+ and pip 21.3+.

```bash
git clone https://github.com/TreySchneider95/Parquete-viewer.git
cd Parquete-viewer
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
python -m pip install --upgrade pip                 # see note below
pip install -e .
```

> **The pip upgrade is not optional on older systems.** This project has no
> `setup.py` — it is packaged with `pyproject.toml` alone. Editable installs from
> `pyproject.toml` need [PEP 660](https://peps.python.org/pep-0660/) support, which
> arrived in pip 21.3. Older pip fails with:
>
> ```
> ERROR: File "setup.py" not found. Directory cannot be installed in editable mode
> (A "pyproject.toml" file was found, but editable mode currently requires a setup.py based build.)
> ```
>
> Upgrading pip is the fix. A venv created by an older Python often seeds an old
> pip even when the system pip is current.

On Linux, Qt also needs a few system libraries:

```bash
sudo apt install libegl1 libgl1 libxkbcommon-x11-0 libfontconfig1 libdbus-1-3 libxcb-cursor0
```

`pqview` is a desktop app, so it needs a display. Over SSH use `ssh -X`; in a
remote container use an X server, VNC, or a desktop session. To check that the
install itself is sound without a display:

```bash
QT_QPA_PLATFORM=offscreen python -c "from pqview.ui.app import create_app; create_app([]); print('ok')"
```

## Run

```bash
pqview                                    # empty window; drag files in
pqview data.parquet                       # open one file
pqview a.parquet b.parquet --compare      # straight into compare mode
pqview 'snapshots/*.parquet' --stack      # one source per file, with a trend chart
pqview --as-one 'snapshots/*.parquet'     # all files as a single table
pqview warehouse/                         # every data file under a folder
```

Formats: parquet, CSV/TSV, and JSON/NDJSON (all gzip/zstd aware). Remote paths
(`s3://`, `https://`, …) work if DuckDB's `httpfs` extension can be loaded.

Want data to try it on:

```bash
python scripts/gen_sample_data.py sample_data
pqview sample_data/customers_v1.parquet sample_data/customers_v2.parquet --compare
```

## Shortcuts

| | |
|---|---|
| `Ctrl+O` / `Ctrl+Shift+O` | open files / folder |
| `Ctrl+D` | compare two sources |
| `Ctrl+Shift+K` | stack several sources |
| `Ctrl+T` | new SQL tab |
| `Ctrl+Return` | run SQL |
| `F5` | re-run the current view |
| `Ctrl+1` / `Ctrl+2` | toggle the side panels |
| `Ctrl+J` | switch light / dark |
| `Ctrl+C` | copy selected cells |

![Light theme with the SQL console](docs/images/12-light-theme.png)

## Other things it does

- **Workspaces.** `Ctrl+S` saves which sources are loaded and what every tab was showing.
  Only the description is stored, never the data, so the file stays a few kilobytes.
- **Export.** Any view — filters, sorting and all — writes straight to parquet, CSV or
  JSON via `COPY`, without passing through memory.
- **Wide tables.** 300+ columns stay smooth: cells are formatted only when painted, and
  the column chooser searches, hides and reorders.
- **Nested data.** Structs, lists and maps render as compact JSON in the grid and
  pretty-printed in the row inspector.

## Layout

```
src/pqview/
  core/          no Qt imports — usable from a REPL or tests
    engine.py    DuckDB connection, source registration, cursors for worker threads
    sources.py   path/glob/directory resolution, reader options
    filters.py   the filter tree and its SQL compiler
    query.py     QuerySpec: columns, filters, sort, search -> SQL
    profile.py   column statistics and histograms
    diff.py      schema diff, stat comparison, key-aligned row diff
    combine.py   UNION ALL BY NAME stacking and trend queries
  ui/
    async_query.py  worker threads, job supersede/interrupt
    table_model.py  windowed model with an LRU of pages
    dataset_tab.py / compare_tab.py / stacked_tab.py / sql_console.py
```

`core` is deliberately Qt-free — it is the part worth reusing, and it is where most of the
tests point.

## Tests

```bash
pip install -e ".[dev]"
pytest
```

154 tests. The core tests run against real parquet files written by the fixtures; the UI
tests drive the actual widgets on an offscreen display, so filtering, paging, profiling,
comparing and stacking are all exercised end to end.

To regenerate the screenshots in this README:

```bash
python scripts/gen_sample_data.py sample_data
QT_QPA_PLATFORM=offscreen python scripts/screenshots.py sample_data screenshots
```

## Built with

[DuckDB](https://duckdb.org) · [Apache Arrow](https://arrow.apache.org) ·
[Qt for Python](https://doc.qt.io/qtforpython/)
