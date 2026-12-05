# Running the experiments on Kaggle

All code is implemented; `python -m pytest tests -q` passes offline (public smoke tests plus `tests/test_contracts.py`).
The notebooks clone this private repo, so a code change only needs a `git push`, not a new dataset upload.

## One-time setup

1. Kaggle account phone-verified (Settings -> Phone verification).
2. A **read-only GitHub token** for this repo: GitHub -> Settings -> Developer settings -> Fine-grained tokens ->
   Generate; Repository access: *Only select repositories* -> `cs5326-pa4`; Permissions -> Contents: *Read-only*.
3. In each Kaggle notebook: Add-ons -> Secrets -> Add secret named `GITHUB_TOKEN` with that token, and tick it for the
   notebook. Settings: Accelerator **GPU T4 x2**, Internet **On**.
4. Import a notebook: Kaggle -> Create -> Notebook -> File -> Import Notebook -> pick the `.ipynb` from `notebooks/`.

## Run order

| # | Notebook | Experiments | GPU time | Feeds |
|---|---|---|---|---|
| 1 | `run1_pipeline_check.ipynb` | `solo`, `solo_mcp`, `team` on 3 tasks x 1 try | ~45 min | sanity check only, not submitted |
| 2 | `run2_main.ipynb` | `solo`, `team`, `solo_matched`, `solo_noverify` on 10 tasks x 3 tries | ~5 h | B2 (R4), A4 (R2) |
| 3 | `run3_ablations_faults.ipynb` | `solo_naive_tools`, `solo_mcp`, `team_starter` on 10 x 3; five fault configs on 3 x 1 | ~5 h | A3 (R1), A2 (R1), B1 (R3), B3 (R5) |

Runs 2 and 3 are **commits** (Save Version -> Save & Run All (Commit)): they keep going after you close the tab.
Before committing run 3, attach run 2's output (Add Input -> Your Work -> Notebooks -> run 2): run 3 picks up its
`results.jsonl` automatically, so run 3's `results.jsonl` and `summary.json` hold every row of both runs.

Afterwards: download `pa4_outputs.zip` from run 2's Output tab and unzip it into `artifacts/`, then do the same for run 3
(run 3 second, so its `results.jsonl` / `summary.json` win). Team transcripts for the MAST audit are in
`artifacts/transcripts/`.

`pa4_kaggle.ipynb` is the starter notebook with the same clone cell: use it in an interactive session with `TRY_TASK`
set (e.g. `"roman"`) to watch the real model on one task. Click **Stop Session** when done.

## Design levers in this repo

- `TeamConfig.starter_context` (default `False`). Our design (a) tags every report the supervisor sees with the round it
  comes from and marks the newest one, and (b) gives the Coder its own report from its previous turn. Motivation from
  the pipeline check: in `team/retry` the supervisor re-sent a round-1 Tester FAIL list to the Coder for 7 rounds while
  the Coder reported all tests passing. `team_starter` (`starter_context=True`) restores the starter's supervisor
  prompt and worker context: the before/after measurement for R3.
