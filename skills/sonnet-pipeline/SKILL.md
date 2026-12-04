---
name: sonnet-pipeline
description: Run and diagnose the Sonnet Stock Pipeline in an authorized cloud workspace.
---

From the repository root, read README.md and docs/progress.md for the commands implemented at the current stage. Keep API keys in the cloud secret store or the ignored .env file. Never print them.

To verify the cloud environment, run make test and make smoke-render. The MP4 and voice probes go into runs/environment-check/. Use make smoke-voices PROVIDER=edge, gemini, or mms to check a real voice provider. These commands verify the environment and do not contact Telegram or publish results.

For a new run, use `pipeline run --brief PATH` or `pipeline quick --agency "Demo Agency" --task "…"`. Quick accepts a text file via `--facts PATH` and a source via `--url URL`. Use `--lang uz` or `--lang ru` for one language. Save the run ID from stdout. To continue a run, use `pipeline run --resume ID` with the same data directory. Inspect `run.json`, `progress.jsonl`, and `cost.json` in the run folder. Stage 1 prepares the brief and writes its checkpoint.
