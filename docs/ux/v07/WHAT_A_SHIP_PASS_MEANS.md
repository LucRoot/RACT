# What a ship pass means

This page says, in plain words, what `ract ship check` tells you when it passes.

## The short answer

A pass means these checks ran and found nothing they look for. It does not mean the project is secure, correct
or ready for production. The report says so in its last line.

## What `ract ship check` does

It runs the gates in your manifest (`ract.ship.yaml`), in a fixed order. Each gate looks for one kind of problem:
pinned workflows, lockfiles, hidden text in tracked files, secret-shaped values, and so on. Each gate prints one
word: `pass`, `fail`, `not_run` or `warn`.

## What the words mean

- **pass:** the gate ran and found nothing it looks for.
- **fail:** the gate ran and found a problem. The line names the file and the line.
- **not_run:** the gate could not run, for example because a tool is missing. A required gate that did not run
  makes the whole check fail. Nothing is assumed to pass.
- **warn:** the gate ran and something needs a look, or it could not read every file. On a required
  (blocking) gate, `warn` fails the check; on any other gate it does not.

The full guide, with what each gate checks and every reason a gate says `not_run`, is
[Ship checks](../../SHIP.md).

## What a pass does not cover

- Problems the gates do not look for. A gate list is a list of checks, not a promise of coverage.
- Code that is wrong in ways no test or gate describes.
- Whether a person should approve a release. `ract ship approve` records that a person did. When an operator key
  exists, the record is signed by that key, which is what makes it a person's yes. With no key the record is a note,
  and `ract ship verify --require-approval` does not accept it (as ADR-0052 proposes).
- Anything outside the repository: the machine, the network, the hosting service.

## How to read a report

A report ends with one of two sentences, and the words do not change. When every blocking gate passed, it ends:
**These checks passed. This is a record of the checks listed, not a security audit.** When any blocking gate failed or
did not run, it ends: **These checks did not all pass. This is a record of the checks listed, not a security audit.**

Read the list of gates before you read the result. A report that lists four gates and passes three of them and
records one `not_run` has not passed the fourth.
