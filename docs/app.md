# The app: upload, compare, explain, download

```bash
python scenario_app.py            # opens http://127.0.0.1:8770/ in your browser
python scenario_app.py --port 9000 --no-browser
```

Everything runs on your computer: the page talks only to this small local server (127.0.0.1), the uploaded files are kept in a temporary folder that is deleted when you stop the app (Ctrl+C), and nothing beyond the Python standard library is used. It is the same engine as `scenario_compare.py` and `impact_explain.py`, so the numbers are the same.

## 1 · Files
Drop or choose the files:
- **Scenario A** (the reference) and **Scenario B**: CSV, TSV or XLSX, any of the layouts in [scenario_compare.md](scenario_compare.md#inputs). Several files per scenario are combined.
- **Equations**: EViews text files. Without them you still get the main differences, but not why.

*More options*: separate equations for A and B (when B changes equations), a descriptions CSV, a list of variables set by the modeller, names for A and B, the window, the XLSX sheet, the add-factor suffix, the geography separator, and "keep only" (a geography code or wildcard: only those variables and what feeds them). Then press **Load**.

## 2 · Main differences
- **Ranking** of every series that differs, by score (largest gap ÷ the series' typical quarter-to-quarter move, so different units compare). Search by name or description, filter by type and geography. *Download CSV* gives every series that matches the filters.
- **Where B starts**: the scenario's own changes (assumptions, add-factors, changed equations). Everything else moves because of these.
- Click a variable: its equation, A and B over time, and **where its gap comes from**: each input's effect if only it moved from A to B, and the add-factor. *Download CSV* gives the paths and the split. **Why did it move?** jumps to tab 3 with this variable as the result and every scenario shock upstream as drivers.

## 3 · Why did it move
Type the drivers and the results (names, wildcards, geography codes; add-factors as `FC$.IUSA_A` or `AF:FC$.IUSA`), or press **Drivers = every scenario shock upstream of these results**. One slide per result: stacked bars per period for each driver, others, and the total B − A line. Downloads: the numbers as CSV, and the slides as an HTML page that opens on its own. The method is in [impact_explain.md](impact_explain.md).

## 4 · Full report
Builds the complete scenario_compare report (summary, decompositions, importance, layers and maps, influence) and downloads it as one HTML file to keep or share. About a minute on a 20,000-series model.
