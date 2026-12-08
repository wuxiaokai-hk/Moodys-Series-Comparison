# impact_explain: why did these results move?

The report compares two scenarios in general. `impact_explain.py` answers a narrower question: how much of each result's change comes from each of the drivers you choose. It sits next to scenario_compare.py, uses the same data and equation options, and needs nothing beyond the Python standard library.

```
python3 impact_explain.py serve --a baseline.csv --b alt_scenario.xlsx --eq equations/
```

This opens a local page with two tabs:

1. **Variables.** Type the drivers (assumptions, add-factors, or any variable in the model) and the results. You can give names, comma or new-line lists, wildcards (`FHPI.*`), or a geography code (`ICAN`). Give an add-factor as its series (`FC$.IUSA_A`) or as `AF:FC$.IUSA`. Then press **Explain**.
2. **Contributions.** One slide per result: stacked bars per period for each driver, plus **others** (everything not in your list), and a line for the total B − A. Above the chart, a sentence gives the end-of-window split and the biggest part over the window; below it, a table gives each part at the end, its share, its average and its largest value. You can use ◀ ▶ or the arrow keys, switch between level and % of A, view all results as small charts, or download a CSV.

For a saved page instead of a live one, use `report`:

```
python3 impact_explain.py report --a ... --b ... --eq ... \
    --drivers "FOIL, FRFED, FC$.IUSA_A" --results "FGDP$.IUSA, FHPI.*" -o why.html --csv why.csv
```

**How it is computed.** The equations are re-solved over the window, so the numbers are exact rather than linear approximations:

- **base:** everything at scenario A.
- **one run per driver:** that driver at its B path (for an add-factor, its B value), with the other listed drivers held at A.
- **joint:** all listed drivers at B together.

From these runs:

- contribution of a driver = its run − base
- others = (B − A) − joint
- interaction = joint − sum of the contributions (shown only when it is not negligible)

Because the other drivers are held at A, a chain is not counted twice. If both oil and GDP are drivers, oil's effect that passes through GDP is credited to GDP, and oil keeps the rest. Untick the box (or pass `--no-hold`) to get each driver's full effect instead; the leftover is then labelled "overlap (counted twice)".

The cost is one run per driver for all results together. On a 20,000-series model, 6 drivers and 10 results take about 1 s after loading. The demo page is `demos/pages/impact_macro.html`.
