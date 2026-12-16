# Preset default models

The model id each cloud preset writes into `ract.yaml`, and the date the
status beside it was written.

Nobody has made a live call yet, so every row is unconfirmed. To confirm
a row, ask the provider for its model list with your own key, check that
the id is in it, then write "confirmed" and that day's date in the last
column. A row older than 90 days fails the test in
`tests/test_preset_models_doc.py`.

| Preset | Default model | Status and date written |
| --- | --- | --- |
| anthropic | `claude-sonnet-5-5` | unconfirmed (no live call yet) 2026-12-16 |
| glm | `z-ai/glm-5.3` | unconfirmed (no live call yet) 2026-12-16 |
| openai | `gpt-4o-mini` | unconfirmed (no live call yet) 2026-12-16 |
| openrouter | `openrouter/auto` | unconfirmed (no live call yet) 2026-12-16 |
| zai | `zai-model` | unconfirmed (no live call yet) 2026-12-16 |

The local presets (ollama, llamacpp, lmstudio, vllm) name no model: setup
reads the model from your running server.
