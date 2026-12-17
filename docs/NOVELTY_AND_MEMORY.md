# Novelty budget and memory indexes

If a run stops with `Novelty budget exhausted`, the run would add more new files or
public names than the budget allows: set `novelty_budget: {budget: <n>}` in
`ract.yaml`, or pass `--allow-novelty-overrun` for that run. Under `--loop`
the loop then stops with the budget cause (outcome budget, exit 4) and says
"stopped by the novelty guard".

Each step is judged alone against what is left of the budget: the check runs
before the write, and the points for a step's new files, public names and
dependencies are not added up from one step to the next
(`src/ract/executor/steps.py`). The budget is per run, not per project. Every
run starts with a fresh budget and nothing spent. Under `--loop` every
iteration is its own run, so each milestone, and each retry of one, starts
fresh too (`LOOP_MILESTONE_BUDGET` in `src/ract/harness.py`). What an earlier
run spent is never read back from `.ract/novelty_budget.json`, which only
records the run's own spending.

The budget is 15 for a single run and 40 for each loop iteration (a milestone
that adds four public functions costs 24). A positive
`novelty_budget: {budget: <n>}` in `ract.yaml` wins over both, and over any
value in the state file. A value that is not a positive whole number (0, a
negative or fractional number, text) is said in one line and the default for
that run is used.
A state file that cannot be read is reported in one line and treated as fresh.
The model cannot raise, declare or reset the budget.

`ract memory init` builds three indexes. The semantic one needs the embedding
model's files on this machine: set `RACT_EMBED_MODEL_ROOT` to the folder that
holds them, or `RACT_EMBED_ONLINE=1` to let RACT download them. Without either,
the other two indexes still build and the command still succeeds.
