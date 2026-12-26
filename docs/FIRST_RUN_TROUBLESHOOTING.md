# First-run troubleshooting

When a first run stops, RACT prints one of the messages below. Each entry
gives the message as it is printed, what it means, and the one command that
moves you on. Some messages print wrapped over several lines; the words are
the same. The messages are checked against the source by
`tests/docs/test_first_run_troubleshooting.py`, so this page follows the code.

Words in angle brackets (`<path>`, `<goal>`, `<step>`) are filled in by RACT or
by you.

## The loop made no plan

    no plan was made
    <reason>
    the loop runs without milestones

The loop could not turn the goal into milestones. The reason line says why.
To read the model's reply in the run's trace, inspect the run by its id:

    ract trace inspect <run>

## The plan guard held a change

    the plan guard held step <step>: it would change <file>, and nobody can approve that here

When RACT cannot name the step, the message reads:

    the plan guard held a step: it would change a protected file, and nobody can approve that here

The plan would change a file RACT protects: a test, a CI or build file, or a
control file. A loop with no person at the terminal cannot approve that, so it
stops. Either put the new tests in a new test file, or run the goal again at a
terminal, where you can approve the change:

    ract run --loop "<goal>"

## The model answered with tool calls and no plan

    The model went straight to tools and gave no plan, and the step agent loop is off here, so nothing was run.

The step agent loop is off in `ract.yaml`. Turn it on there by setting
`agent.step_tools: true`, then run the goal again.

## The model's reply was cut off

    the stream was cut off before any text

The model stopped before it wrote any text, usually because the reply ran
into a limit. Check the provider again. The check shows whether the stream
reaches the model:

    ract doctor --check-providers

## The chat check could not decide

    chat unknown: <detail>

The server answered, but the check cannot tell whether the model can chat. This
is not a failure. The detail after the colon says what was seen. Run the check
again:

    ract doctor --check-providers

## No manager provider is set

    manager_provider is not set.

`ract.yaml` names no provider for planning. Add one by running setup again:

    ract setup --reconfigure

## A key variable is not set

    api_key in ract.yaml names ${VAR}, and VAR is not set in this environment; nothing was sent

`ract.yaml` reads the key from an environment variable that is empty in this
shell. Nothing was sent to the provider. Set the variable in this shell, then
check the provider again:

    ract doctor --check-providers
