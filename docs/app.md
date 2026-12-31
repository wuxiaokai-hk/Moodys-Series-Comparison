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

## First: the equations are checked

*Files* has a switch, **First check that the results are consistent with the formulas**, on by default. Untick it to load a big model faster; the *Check equations* tab then offers **Check the equations now**. Even without the check, equations that use a function nobody defined are set aside (their values come from the data), so nothing else breaks.

With the check on, every time you load, each equation is computed from the data (its inputs and its own lags as in the files, no add-factor), period by period over the window, and compared with the variable's values, in scenario A and in scenario B. Each equation then either:

- **gives back the data** (within the tolerance, 0.01% of the level by default);
- **does not give back the data:** either the difference is its add-factor (models like Moody's), or the equation is wrong or out of date (models without add-factors, like the loan model). The *Files* tab decides what happens to these:
  - **decide from the model** (default): if most equations need an add-factor, they are all kept; otherwise the ones that do not match are treated as exogenous;
  - **treat as exogenous:** the variable's path is taken from the data, so shocks pass through it unchanged;
  - **keep:** the difference is read as the equation's add-factor.
- **cannot be computed:** a function I do not know, coefficients `C(i)` not filled in, or missing data. Its values are taken as given from the data.

The **Check equations** tab lists them:

- **Functions I do not know:** each unknown function and the equations that use it. Define each one once, in the same formula language: `YOY(X) = X / X(-4) - 1`, `GAP(X) = LOG(X) - LOG(X(-11))`, `NAME(X, N) = ...`. The definition is put into every equation that uses it (lags included: `YOY(BINV(-1))` becomes `BINV(-1) / BINV(-5) - 1`).
- **… or in Python:** type ordinary Python functions in the box below, or read a `.py` file (also possible on the *Files* tab, under *More options*). Each `def NAME(...)` becomes the function NAME in the equations, in any case. Each argument arrives as a whole series, one value per period from the first period of the data (missing = `nan`), and a plain number stays a number; return a series of the same length, or one number. For example:

  ```python
  def YOY(x):
      return x / x.shift(4) - 1            # x.shift(4): four periods earlier, as in pandas

  def GAP(x, n=11):
      return log(x) - log(lag(x, n))

  def CAP(x, top):
      return Series(min(v, top) for v in x)
  ```

  Arithmetic works value by value. Also available: `lag`, `lead`, `diff`, `pct`, `log`, `exp`, `sqrt`, `iif(cond, a, b)`, `math`, and `np` (numpy) when it is installed; numpy arrays and plain lists are accepted as results. A function that fails is reported on the equations that use it, with Python's message. The functions run on your computer, inside the app.
- **Edit any equation:** write it out, press **Test** to see the formula against the data in A and B (a small chart), then **Use this equation**. **Back to the original** undoes it.
- **Treat as exogenous / keep the equation** for any one variable, whatever the setting.
- **Downloads:** the check as CSV, and the equations as used (with your definitions and edits) as a text file.

After a change everything is re-checked, and the other tabs work from the corrected model. If problems are found, the app opens on this tab after loading.

`demos/loan/` is a small loan / deposit system for trying it: the deposits equation has a wrong coefficient (0.30 in the file, 0.45 in the data), and commercial loans use `YOY`, which you define. `python demos/make_demo_loan.py` writes it.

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
