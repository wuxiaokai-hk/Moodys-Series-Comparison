"""The shared engine: reading scenario files, EViews-style equations, the Model and its solver.

  files.py      periods and reading CSV / TSV / XLSX
  data.py       one scenario's series
  formulas.py   formula parser, evaluator (EViews @functions) and compiler
  equations.py  reading equation files
  graph.py      loops, layers, groups on the equation network
  model.py      the Model: gaps, contributions, add-factors, re-solving
  fmt.py        number formatting
  build.py      a Model from command-line options

Standard library only.
"""
