# Novelty budget and memory indexes

If a run stops with `Novelty budget exhausted`, the run would add more new files or
public names than the budget allows: set `novelty_budget: {budget: <n>}` in
`ract.yaml`, or pass `--allow-novelty-overrun` for that run. Under `--loop`
the loop then stops with the budget cause (outcome budget, exit 4) and says
"stopped by the novelty guard".

Today each step is checked on its own against the budget: the check runs
before the write, and the points of a written step are not added up, so
nothing builds up from one step or one milestone to the next
(`src/ract/executor/steps.py`). Under `--loop` with a milestone backlog the loop
also sets the spent count in `.ract/novelty_budget.json` back to zero when it
moves to a new milestone (`LoopController._start_milestone_budget` in
`src/ract/loop_controller.py`, which calls `NoveltyBudget.start_milestone` in
`src/ract/novelty_budget.py`), so that points charged in future cannot carry
over from one milestone to the next. The limit stays what you configured, a
retry of the same milestone keeps its count, and a loop without milestones, or
a single run, never resets. The reset happens at most once per milestone, so
the loop's iteration limit bounds it. The model cannot raise, declare or reset
the budget.

`ract memory init` builds three indexes. The semantic one needs the embedding
model's files on this machine: set `RACT_EMBED_MODEL_ROOT` to the folder that
holds them, or `RACT_EMBED_ONLINE=1` to let RACT download them. Without either,
the other two indexes still build and the command still succeeds.
