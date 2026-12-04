# Instructions for Claude working in this repo

- This repo is a human-in-the-loop test automation generator: `server.py` (FastAPI backend) + `index.html` (UI).
- `FRAMEWORK_CORE` in server.py is the reusable framework. Change it carefully: every new project copies it.
- `FRAMEWORK_RULES` is the cached system prompt. Keep it stable and short; edits invalidate the cache.
- Never send full test data to the model; use `schema_of()`.
- Never write generated files to disk without the UI approval step (`/api/save`).
- Do not commit `.env` or anything under `generated/`.
- Every code-writing stage must keep sending the team's 5 examples via system_blocks(); don't move them into the user message (that breaks caching).
