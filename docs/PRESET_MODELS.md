# Preset default models

The model id each cloud preset writes into `ract.yaml`, and the date the
status beside it was written.

"confirmed" means someone asked the provider's model list with a key and
found the id in it. Nobody has made a live call for any row yet. To confirm a
row, ask the provider for its model list with your own key, check that the
id is in it, then write "confirmed" and that day's date in the last column.
A row whose date is more than 90 days old fails the test in
`tests/test_preset_models_doc.py`.

| Preset | Default model | Status and date written |
| --- | --- | --- |
| anthropic | `claude-sonnet-5-5` | unconfirmed (no live call yet) 2026-12-26 |
| glm | `z-ai/glm-5.3` | unconfirmed (no live call yet) 2026-12-16 |
| openai | `gpt-4o-mini` | unconfirmed (no live call yet); setup reads the provider's list and shows the nearest listed id when this one is missing, and changes `ract.yaml` only when a person at a terminal confirms 2026-12-26 |
| openrouter | `openrouter/auto` | unconfirmed (no live call yet) 2026-12-16 |
| zai | `zai-model` | unconfirmed (no live call yet) 2026-12-16 |

The OpenAI default is not confirmed. A default the provider no longer lists
is not fixed by this file. Setup checks the list (`src/ract/setup/wizard.py`
at the cloud model check, which calls `_offer_listed_model`), shows the
nearest listed id (`src/ract/setup/model_check.py`, `nearest_id`), and writes
nothing unless a person at a terminal confirms it.

The local presets (ollama, llamacpp, lmstudio, vllm) name no model: setup
reads the model from your running server.
