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

## After loading: choose what to do

Loading only reads the files. Then a start page asks what you want, and only that is worked out:

| Choice | What you get |
|---|---|
| **Compare the scenarios** | The ranking of every series that differs (score = largest gap ÷ the series' typical quarter-to-quarter move, so different units compare), with search and filters by type and geography, and **where B starts**: the scenario's own changes (assumptions, add-factors, changed equations). Click any row for its details. *Download CSV* gives every series that matches the filters. |
| **Look up a variable** | One variable: its equation, A and B over time, and where its gap comes from (each input's effect if only it moved from A to B, and the add-factor). *Download CSV*. **Why did it move?** jumps to the next choice with this variable as the result and every scenario shock upstream as drivers. |
| **Why did these results move?** | Type the drivers and the results (names, wildcards, geography codes; add-factors as `FC$.IUSA_A` or `AF:FC$.IUSA`), or press **Drivers = every scenario shock upstream of these results**. One slide per result: each driver's contribution per period, others, and the total B − A. Downloads: CSV, and the slides as a page that opens on its own. Method: [impact_explain.md](impact_explain.md). |
| **What does a driver move?** | One variable or add-factor, changed as in scenario B or by a shock (+1%, −1%, +1 unit, or any other): everything downstream is re-solved, and you get how many variables move and the ones that move most, by how much and when. *Download CSV*. |
| **The full report** | The complete scenario_compare report (summary, decompositions, importance, layers and maps, influence) as one HTML file to keep or share. About a minute on a 20,000-series model. |

The tabs at the top go to any of these at any time; **⌂ Start** brings the choices back. Without equations you can still compare and look up variables.
