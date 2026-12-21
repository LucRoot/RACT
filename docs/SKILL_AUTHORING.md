# RACT Skill Authoring Guide

Skills are reusable prompt templates that prepend context to an intent. They let you codify recurring styles, constraints, or workflows so every run starts from the same baseline.

## Where skills live

Skills are stored as JSON files under `.ract/skills/` in your project directory. `ract skills install` writes them there and the harness reads them from there, so an installed skill is visible to every run. Each JSON file contains a name, a template string, and an optional list of tools.

Skills an older release left in `skills/` at the project root are copied into `.ract/skills/` once, the first time an install or a run looks, and a one-line notice says so; the old folder is left as it was.

```
my_project/
  ract.yaml
  .ract/
    skills/
      terse.json
      pytest_only.json
```

Reference the skill in `ract.yaml`:

```yaml
skill: terse
```

Now every run prepends the rendered skill template to the intent before planning.

## Skill file format

A skill is a JSON object with three keys:

```json
{
  "name": "terse",
  "description": "Keep generated code terse and explicit.",
  "template": "STYLE GUIDE FOR THIS RUN:\n\n- Keep all generated code under 80 columns.\n- Prefer explicit over implicit.\n- Write one assertion per test case.\n\nIntent: $intent",
  "tools": []
}
```

- `name`: the skill identifier. Must match the filename stem.
- `description`: a one-line summary shown in `ract skills list` after installation.
- `template`: the prompt fragment. RACT renders it with Python's `string.Template` and prepends the result to the user intent.
- `tools`: optional list of tool names the skill may invoke.

## Template variables

RACT passes these variables to `safe_substitute`:

- `$intent`: the user's original intent.
- `$project_name`: the project name from `ract.yaml`.
- `$context`: the curated project context block, if any.

Example template that mentions the project name:

```json
{
  "name": "project_aware",
  "template": "You are working on $project_name.\n\nRelevant project context:\n$context\n\nPlease handle this intent: $intent",
  "tools": []
}
```

Unknown `$variables` are left untouched, so a skill template can safely include literal dollar signs that do not match the supported variables.

## Authoring a skill in the RACT voice

A strong RACT skill encodes the project's style, not just a generic instruction. Use the same conventions you expect in generated code:

```json
{
  "name": "ract_python",
  "description": "Generate Python files that carry Assumed results and Rootknot provenance.",
  "template": "RACT PYTHON SKILL\n\nGenerate Python code for this intent: $intent\n\nRequired style:\n- Functions that depend on unstated assumptions return Assumed[T] with assumption, confidence, and provenance.\n- No bare except blocks. No silent error masks.\n- Include a short comment explaining one non-obvious choice.",
  "tools": []
}
```

## Compose multiple skills

RACT selects one skill per run via the `skill` config key. To combine behaviors, create a composite skill that copies the contents of sub-skills into one template, or write a single skill that bundles the rules you want.

## Install and test a skill

Place the JSON file in `.ract/skills/` or install it with:

```bash
ract skills install my_skill
```

Run a dry-run with the skill active to see how the plan changes:

```bash
ract "add a new module" --config ract.yaml --dry-run
```

Iterate on the skill template until the plan reflects the desired style.

## Built-in skills

RACT ships with signed templates in `src/ract/builtin_skills/`. Inspect them with:

```bash
ract skills list
```

They are ordinary JSON skill files, so you can copy one into your project's `.ract/skills/` directory and customize it.

## Best practices

- Keep skills focused. One behavior per skill is easier to reason about than a large composite.
- Name skills after the behavior they encode.
- Version-control skills with your project so teammates get consistent behavior.
- Do not put secrets in skill templates.
- Include a `description` so `ract skills list` remains useful.

<!-- RACT v0.7.0 - Evidence and Replay -->
