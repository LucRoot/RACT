# Novelty budget and memory indexes

If a run stops with `Novelty budget exhausted`, the run would add more new files or
public names than the budget allows: set `novelty_budget: {budget: <n>}` in
`ract.yaml`, or pass `--allow-novelty-overrun` for that run. Under `--loop`
the loop then stops with the budget cause (outcome budget, exit 4) and says
"stopped by the novelty guard".

`ract memory init` builds three indexes. The semantic one needs the embedding
model's files on this machine: set `RACT_EMBED_MODEL_ROOT` to the folder that
holds them, or `RACT_EMBED_ONLINE=1` to let RACT download them. Without either,
the other two indexes still build and the command still succeeds.
