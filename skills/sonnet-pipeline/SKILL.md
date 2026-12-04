---
name: sonnet-pipeline
description: Run and diagnose the Sonnet Stock Pipeline in an authorized cloud workspace.
---

From the repository root, read README.md and docs/progress.md for the commands implemented at the current stage. Keep API keys in the cloud secret store or the ignored .env file. Never print them.

To verify the cloud environment, run make test and make smoke-render. The MP4 and voice probes go into runs/environment-check/. Use make smoke-voices PROVIDER=edge, gemini, or mms to check a real voice provider. These commands verify the environment and do not contact Telegram or publish results.
