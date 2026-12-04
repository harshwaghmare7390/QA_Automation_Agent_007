# AutoGen QA

Human-in-the-loop generator for reusable Playwright + pytest automation.
Answer a questionnaire, paste test data JSON and test cases, approve each AI stage,
and see token usage per stage and in total.

## Quick start

```bash
git clone <this-repo> && cd autogen-qa
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # then put your real ANTHROPIC_API_KEY in .env
uvicorn server:app --port 8000
```

Open http://localhost:8000

In VS Code: open the folder, accept the recommended extensions, run the task
**Setup: create venv + install**, then press **F5** ("Run AutoGen QA server").

## The 5 automation examples (required)

The questionnaire asks for 5 manual test cases together with the automated code your team already wrote for each.
The AI copies their style, naming, locators and assertions when it writes page objects, tests and fixes.

- Pick short, varied examples: a positive test, a negative test, a form, an API call and a table check.
- They go into the cached system prompt, so after the first call they cost about 10% of the normal input price.
  They are not sent to the plan stage, which doesn't need them.
- Use **Export examples** to save them, and **Import** to reuse them in the next project.
  A starter file is in `samples/automation_examples.template.json`.
- Approved examples are also saved to `generated/<project>/examples/automation_examples.json`.
- The AI copies bad habits too, so only use examples that follow your current standards.

## Flow (each stage needs human approval)

1. Questionnaire + 5 examples: local validation only, 0 tokens
2. Test plan: Haiku
3. Page objects: Sonnet
4. Test scripts: Sonnet
5. Run & fix: Sonnet, only when tests fail
6. Summary: total tokens and estimated cost, downloadable JSON report

Approved output is written to `generated/<project>/`, which is a complete pytest project:

```bash
cd generated/<project>
pip install -r requirements.txt && playwright install
pytest
```

Commit each generated project to its own repo (or a `tests/` folder in the app repo) through a pull request.

## Configuration

| What | Where |
|---|---|
| Model and max tokens per stage | `STAGES` in `server.py` |
| Framework conventions (cached prompt) | `FRAMEWORK_RULES` in `server.py` |
| Reusable framework code | `FRAMEWORK_CORE` in `server.py` |
| Price per million tokens for the cost estimate | `PRICES` in `index.html` |

## Repo layout

```
autogen-qa/
├── .vscode/          VS Code settings, F5 launch config, tasks, recommended extensions
├── server.py         Backend: AI stages, save endpoint, framework core
├── index.html        UI: questionnaire, approval gates, token panel
├── samples/          Template for the 5 automation examples (import in the UI)
├── CLAUDE.md         Instructions for Claude when editing this repo in VS Code
├── requirements.txt
├── .env.example      Copy to .env (git-ignored)
└── .gitignore
```
