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

## The simplest use: two tables, maybe two equation files

Give scenario A and scenario B as two tables (one column per variable, one row per period, or the other way round), plus the equations. If B uses different equations, give them as `--eq-a` and `--eq-b`. Then list the drivers x1, x2, x3 and the results y1, y2:

```
python3 impact_explain.py report --a a.csv --b b.csv --eq-a eq_a.txt --eq-b eq_b.txt \
    --drivers "X1, X2, X3, EQ:Y4" --results "Y1, Y2" --csv shares.csv -o why.html
```

For each result and each period, you get the share of B − A that comes from each driver. In the app this is the **Share of the difference** table on the Why tab (one period, or the whole window). The CSV has the column `share of the difference (%)` and rows for `whole window`.

- **Drivers** can be variables (their B path), add-factors (`AF:NAME` or the add-factor series), or a changed equation (`EQ:NAME`): B's formula and add-factor for NAME, everything else as in A.
- **Others** is what does not come through your drivers, such as a variable you did not list or data that has no equation.
- Shares are left blank when B − A is zero (or tiny next to A) in that period, because there is nothing to split. The whole-window share is given only when B − A keeps one sign over the window; otherwise the shares would be misleading, and the table says so.

## How the difference is split

`--method shapley` (the default, and **Fair split** in the app). Every driver's part is the average of what it adds over every order in which the drivers could be switched from A to B. This is the Shapley value. The parts plus "others" add up **exactly** to B − A in every period, also when the model is non-linear (products, ratios, logs, loops). For example, with Y = X1·X2, X1 from 10 to 17 and X2 from 5 to 8, B − A = 86 splits into X1 45.5 and X2 40.5.

- Up to 8 drivers, every combination is run (2ⁿ runs, shared by all results).
- With more than 8, a fixed set of random orders is used (the seed is fixed, so the numbers come out the same each time). The parts still add up exactly; each one is an estimate, and the page says so.

`--method one` (**Each alone** in the app) runs each driver on its own. With Y = X1·X2 this gives X1 35 and X2 30. The 21 left over is shown as **interaction**. In a linear model both methods give the same numbers.

## Robustness

- A driver with gaps in B: A's value is used in those periods, with a note.
- A B equation whose add-factor cannot be worked out in some periods (a B input is missing there): A's add-factor is used there, so B's formula still runs.
- A result with no equation: all of its change goes to "others", with a note.
- A result that is also a driver: its own column is left empty.
- Listing a variable and its equation (`Y2` and `EQ:Y2`): they move the same thing, so they share it; a note says so.
- Tested on hand-checked models and on random models (linear, products, ratios, logs, growth rates with lags, loops, max/min, holes, different equations in B): `python3 tests/fuzz_attribution.py 150 1`. It checks that the parts add up, that a driver that does not feed a result gets nothing, and that a linear model gives the same split both ways.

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
