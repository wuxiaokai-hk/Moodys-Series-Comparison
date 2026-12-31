# Scenario tools: compare two macro scenarios and explain what moved

Two tools for EViews-style macro models (any vendor or in-house), working on ~20,000 series. **Standard library only** (no pip, no pandas/openpyxl). Python 3.8+.

| Tool | Question it answers | Guide |
|---|---|---|
| `scenario_app.py` | All of it in one page: upload A, B and the equations in your browser, the equations are checked against the data first (wrong ones treated as exogenous, unknown functions reported for you to define, any equation editable); then choose: compare, look up a variable, why results moved, what a driver moves, or the full report. Everything downloads. | [docs/app.md](docs/app.md) |
| `scenario_compare.py` | What changed between scenario A and B, where does each variable's gap come from, which shocks matter? Interactive report, local server, terminal commands. | [docs/scenario_compare.md](docs/scenario_compare.md) |
| `impact_explain.py` | For the results I choose, how much of the change comes from each driver I choose? One slide per result. | [docs/impact_explain.md](docs/impact_explain.md) |

## Quick start

```bash
# the app: upload the files in your browser, then compare, explain and download
python scenario_app.py

# compare two scenarios: one self-contained HTML report
python scenario_compare.py report --a baseline.csv --b s3.csv --eq model_equations.txt -o s3.html

# the same report in your browser, plus exact impact / attribution on demand
python scenario_compare.py serve --a baseline.csv --b s3.csv --eq model_equations.txt

# why did these results move? type drivers and results in the page, one slide per result
python impact_explain.py serve --a baseline.csv --b s3.csv --eq model_equations.txt

# what % of the change in Y1, Y2 comes from X1, X2, X3 (fair split, adds up to 100%)
python impact_explain.py report --a a.csv --b b.csv --eq-a eq_a.txt --eq-b eq_b.txt \
    --drivers "X1, X2, X3" --results "Y1, Y2" --csv shares.csv
```

Use `py` instead of `python` on Windows, and quote names that contain `$` in bash (`'FGDP$.IUSA'`). The app and both `serve` modes run only on your own machine (127.0.0.1).

## What is where

```
scenario_app.py  scenario_compare.py  impact_explain.py   <- run these (small launchers)
engine/               shared by both tools
  files.py              periods; reading CSV / TSV / XLSX
  data.py               one scenario's series
  formulas.py           EViews formulas: parser, evaluator (@functions), compiler
  equations.py          reading equation files
  check.py              checking each equation against the data
  graph.py              loops, layers, groups on the equation network
  model.py              the Model: gaps, contributions, add-factors, the solver
  fmt.py, build.py      formatting; building a Model from the options
compare/              scenario_compare: cli, commands, report data, importance, summary, report (+ report.html)
impact/               impact_explain: cli, explain (the calculation), page (+ page.html)
app/                  the app: server (what each button asks the engine) + page.html
demos/                demo models, their generators, and the demo pages (demos/pages/)
docs/                 the guides
tests/                checks that the numbers stay the same
```

Copy or pull the whole folder: the launchers need `engine/` and their tool's folder next to them.

## Demo pages

- [demos/pages/macro_report.html](demos/pages/macro_report.html): scenario_compare on a toy national + 50-state model (oil +30%, policy rate +100bp, two add-factors)
- [demos/pages/impact_macro.html](demos/pages/impact_macro.html): impact_explain on the same model, 4 drivers and 52 results
- `demos/loan/`: a small loan / deposit system with one wrong equation and one unknown function, for trying the equation check in the app
- [demos/pages/bank_report.html](demos/pages/bank_report.html): a bank stress model without geographies, with equations that differ between A and B

### More on the demos

Two demos with the same model and numbers, in the two naming styles:
- `demos/macro/` and `demos/pages/macro_report.html`: names like `FGDP$.IUSA` (default `--geo-sep .`)
- `demos/macro_underscore/` and `demos/pages/macro_underscore_report.html`: names like `FGDP$_IUSA`, run with `--geo-sep _`

Build either with `python demos/make_demo.py 50 800 demos/macro` or `python demos/make_demo.py 50 800 demos/macro_underscore underscore`.

`make_demo.py` builds a toy vendor-style regional model (national block + 50 states, 1,162 series): a baseline CSV, an alternative XLSX (oil +30% fading, policy rate +100bp, add-factors `FC$.IUSA_A` and `FHPI.ICA_A`) and the equations. `demos/pages/macro_report.html` is the output. The tool recovers exactly the four planted shocks as *Where B starts*.

**Large test model.** `python demos/make_demo_large.py demos/large` writes a made-up vendor-style regional model: a US national block plus 51 states, about 20,000 series and 18,870 equations; scenario B raises oil 35% and Fed funds 0.5 from 2023Q1. A full `report` on it takes about 50 seconds, makes a 19 MB page, and the page opens in under a second.

## Tests

```bash
python -m unittest discover -s tests
```

They also include a short run of `tests/fuzz_inputs.py`, which writes the demos out in hundreds of messy ways (layouts, date and number formats, separators, encodings, junk rows, mismatched scenarios, broken equations) and checks that the app still runs and, for cosmetic mess, gives the same numbers: `python tests/fuzz_inputs.py 400` for the long run. They run both tools on the demos and check the key numbers (for example that US GDP's gap at the end is 99% the consumption add-factor, and that the drivers plus "others" add up to the gap).

## License

MIT, see [LICENSE](LICENSE). Free to use, change and share. Data downloaded from public sources stay under their providers' terms. Independent open-source project, not affiliated with or endorsed by any employer, regulator or data vendor.
