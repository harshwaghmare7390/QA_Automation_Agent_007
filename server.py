"""
AutoGen QA - human-in-the-loop test automation generator.

Run (see README.md):
    pip install fastapi uvicorn anthropic
    export ANTHROPIC_API_KEY=sk-ant-...
    uvicorn server:app --port 8000
    open http://localhost:8000

Design principles
- The reusable framework core (FRAMEWORK_CORE below) is static code: it costs 0 tokens.
- Claude only generates project-specific parts: test plan, page objects, test files.
- Only a SCHEMA + 1 sample of the data JSON is sent to Claude, never the full file.
- Cheap model for parsing/planning, stronger model for code.
- Nothing is written to disk until a human approves it in the UI.
"""
import json
import re
from pathlib import Path

import anthropic
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

load_dotenv()  # reads ANTHROPIC_API_KEY from .env (never commit .env)
client = anthropic.Anthropic()
app = FastAPI()
OUT_DIR = Path("generated")

# Stage -> (model, max_tokens). Change models here in one place.
STAGES = {
    "plan":  ("claude-haiku-5-5", 2000),   # parse TCs into a structured plan
    "pages": ("claude-sonnet-5-5", 4000),  # page objects / API clients
    "tests": ("claude-sonnet-5-5", 6000),  # data-driven pytest files
    "fix":   ("claude-sonnet-5-5", 3000),  # fix failures from a run log
}

# Stable conventions. Sent as a cached system prompt so repeat calls are cheap
# (caching kicks in once the cached block passes the model's minimum length).
FRAMEWORK_RULES = """You generate code for an existing reusable automation framework.
Stack: Python 3.11, pytest, Playwright (sync API) for UI, requests for API.
Framework core ALREADY EXISTS, never regenerate it:
- core/base_page.py: class BasePage(page) with goto(path), click(locator), fill(locator, value),
  text(locator), expect_visible(locator), screenshot(name). Uses config base_url.
- core/api_client.py: class ApiClient(base_url, headers) with get/post/put/delete returning requests.Response.
- core/data_loader.py: load_data(key) -> list[dict] from data/test_data.json[key].
- conftest.py: fixtures `page` (Playwright), `api` (ApiClient), `config` (dict from config.json).
Rules:
- Page objects go in pages/<name>_page.py and subclass BasePage. Locators are class constants.
  Prefer get_by_role / get_by_test_id / data-testid over CSS/XPath.
- Tests go in tests/test_<feature>.py, use @pytest.mark.parametrize with load_data(...),
  carry the TC id in the test name and a docstring, one assert per verified expectation.
- Never hardcode test data or URLs; read from data JSON / config.
- Output ONLY files, each preceded by a line `=== FILE: <relative/path> ===`. No prose.
- If something in the test case is ambiguous, add `# TODO(human): <question>` instead of guessing."""

STAGE_PROMPTS = {
    "plan": """Convert these manual test cases into a JSON test plan. Output ONLY JSON:
{{"features":[{{"name":"","page_or_endpoint":"","test_cases":[{{"id":"","title":"","steps":[],"expected":[],"data_key":"","priority":"","automatable":true,"notes":""}}]}}],"open_questions":[]}}
Map each TC to a data_key from the data schema when possible. Put anything unclear in open_questions.

Project answers: {answers}
Data JSON schema (sample only): {schema}
Test cases: {tcs}""",
    "pages": """Generate page object / API client files for this APPROVED test plan.
Project answers: {answers}
Approved plan: {plan}
Known locators / notes from human: {notes}""",
    "tests": """Generate data-driven pytest files for this APPROVED plan using the APPROVED page objects.
Also output data/test_data.json keys mapping ONLY if a data_key is missing (else skip).
Project answers: {answers}
Approved plan: {plan}
Approved page objects: {pages}
Data JSON schema (sample only): {schema}""",
    "fix": """These generated tests failed. Return ONLY the changed files (full content) to fix them.
Do not change assertions unless the failure shows the test itself is wrong; flag that with TODO(human).
Run log (trimmed): {log}
Current files: {files}""",
}


def schema_of(value, depth=0):
    """Shrink a JSON document to its shape plus one sample: big token saver."""
    if depth > 6:
        return "..."
    if isinstance(value, dict):
        return {k: schema_of(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [schema_of(value[0], depth + 1), f"... {len(value)} items"] if value else []
    if isinstance(value, str):
        return value[:40]
    return value


class StageRequest(BaseModel):
    stage: str
    answers: dict = {}
    data_json: object = None
    test_cases: object = None
    plan: str = ""
    pages: str = ""
    notes: str = ""
    log: str = ""
    files: str = ""
    feedback: str = ""  # human feedback on regenerate
    examples: list = []  # 5 x {"manual": "...", "code": "..."} written by the team


class SaveRequest(BaseModel):
    project: str
    content: str        # "=== FILE: path ===" blocks, or raw JSON for the plan
    plan_json: str = ""
    data_json: object = None
    answers: dict = {}
    examples: list = []


# Stages that write code get the team's examples; the plan stage does not need them.
EXAMPLE_STAGES = {"pages", "tests", "fix"}


def system_blocks(stage: str, examples: list) -> list:
    """Framework rules + the team's 5 examples, cached as one stable prefix.
    The examples are identical on every call of a session, so after the first call
    they are read from the cache at a fraction of the normal input price."""
    blocks = [{"type": "text", "text": FRAMEWORK_RULES}]
    usable = [e for e in examples if e.get("manual") and e.get("code")]
    if stage in EXAMPLE_STAGES and usable:
        parts = [f"<example id=\"{i}\">\n<manual_test_case>\n{e['manual']}\n</manual_test_case>\n"
                 f"<automated_code>\n{e['code']}\n</automated_code>\n</example>"
                 for i, e in enumerate(usable, 1)]
        blocks.append({"type": "text", "text":
            "The team's own automation examples. Match their coding style, naming, locator strategy, "
            "assertion style and structure. Where an example conflicts with the framework rules above, "
            "follow the rules. Never copy example test data or URLs into new tests.\n\n" + "\n\n".join(parts)})
    blocks[-1]["cache_control"] = {"type": "ephemeral"}
    return blocks


@app.get("/")
def index():
    return FileResponse(Path(__file__).with_name("index.html"))


@app.post("/api/stage")
def run_stage(req: StageRequest):
    if req.stage not in STAGES:
        raise HTTPException(400, "unknown stage")
    model, max_tokens = STAGES[req.stage]
    compact = lambda o: json.dumps(o, separators=(",", ":"))  # no whitespace = fewer tokens
    prompt = STAGE_PROMPTS[req.stage].format(
        answers=compact(req.answers),
        schema=compact(schema_of(req.data_json)) if req.data_json is not None else "{}",
        tcs=compact(req.test_cases) if not isinstance(req.test_cases, str) else req.test_cases,
        plan=req.plan, pages=req.pages, notes=req.notes or "none",
        log=req.log[-6000:], files=req.files,
    )
    if req.feedback:
        prompt += f"\n\nHuman reviewer feedback on the previous attempt (apply it): {req.feedback}"

    resp = client.messages.create(
        model=model,
        max_tokens=max_tokens,
        system=system_blocks(req.stage, req.examples),
        messages=[{"role": "user", "content": prompt}],
    )
    text = "".join(b.text for b in resp.content if b.type == "text")
    u = resp.usage
    return {
        "output": text,
        "model": model,
        "stop_reason": resp.stop_reason,
        "usage": {
            "input": u.input_tokens,
            "output": u.output_tokens,
            "cache_read": getattr(u, "cache_read_input_tokens", 0) or 0,
            "cache_write": getattr(u, "cache_creation_input_tokens", 0) or 0,
        },
    }


def parse_files(blob: str) -> dict:
    parts = re.split(r"^=== FILE: (.+?) ===\s*$", blob, flags=re.M)
    files = {}
    for i in range(1, len(parts) - 1, 2):
        body = re.sub(r"^```\w*\n|\n```\s*$", "", parts[i + 1].strip())
        files[parts[i].strip()] = body + "\n"
    return files


def safe_path(root: Path, rel: str) -> Path:
    p = (root / rel).resolve()
    if root.resolve() not in p.parents:
        raise HTTPException(400, f"unsafe path {rel}")
    return p


@app.post("/api/save")
def save(req: SaveRequest):
    """Called only when the human clicks Approve. Writes core + approved files."""
    name = re.sub(r"[^A-Za-z0-9_-]", "_", req.project) or "project"
    root = OUT_DIR / name
    for rel, body in FRAMEWORK_CORE.items():          # static, 0 tokens
        p = safe_path(root, rel)
        if not p.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body)
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "reports").mkdir(parents=True, exist_ok=True)
    if req.data_json is not None:
        safe_path(root, "data/test_data.json").write_text(json.dumps(req.data_json, indent=2))
    if req.answers:
        cfg = {"base_url": req.answers.get("base_url", ""), "api_url": req.answers.get("api_url", ""),
               "browser": req.answers.get("browser", "chromium"), "headless": True}
        safe_path(root, "config.json").write_text(json.dumps(cfg, indent=2))
    written = []
    if req.examples:  # keep them with the project so other projects can reuse them
        (root / "examples").mkdir(parents=True, exist_ok=True)
        safe_path(root, "examples/automation_examples.json").write_text(json.dumps(req.examples, indent=2))
        written.append("examples/automation_examples.json")
    if req.plan_json:
        safe_path(root, "test_plan.json").write_text(req.plan_json)
        written.append("test_plan.json")
    for rel, body in parse_files(req.content).items():
        p = safe_path(root, rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
        written.append(rel)
    return {"root": str(root), "written": written}


# ---------------- Reusable framework core (written once per project, never by AI) ----------------
FRAMEWORK_CORE = {
    "requirements.txt": "pytest\npytest-playwright\npytest-html\nrequests\n",
    "pytest.ini": "[pytest]\ntestpaths = tests\naddopts = -v --html=reports/report.html --self-contained-html\n",
    "core/__init__.py": "",
    "pages/__init__.py": "",
    "tests/__init__.py": "",
    "core/config.py": '''import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_config() -> dict:
    return json.loads((ROOT / "config.json").read_text())
''',
    "core/data_loader.py": '''import json
from functools import lru_cache
from core.config import ROOT


@lru_cache
def _all():
    return json.loads((ROOT / "data" / "test_data.json").read_text())


def load_data(key: str) -> list[dict]:
    """Return rows for a data key; a single dict is wrapped in a list."""
    value = _all()[key]
    return value if isinstance(value, list) else [value]
''',
    "core/base_page.py": '''from playwright.sync_api import Page, expect
from core.config import ROOT, load_config


class BasePage:
    def __init__(self, page: Page):
        self.page = page
        self.base_url = load_config()["base_url"].rstrip("/")

    def goto(self, path: str = ""):
        self.page.goto(f"{self.base_url}/{path.lstrip('/')}")

    def loc(self, locator):
        return self.page.locator(locator) if isinstance(locator, str) else locator(self.page)

    def click(self, locator):
        self.loc(locator).click()

    def fill(self, locator, value):
        self.loc(locator).fill(str(value))

    def text(self, locator) -> str:
        return self.loc(locator).inner_text()

    def expect_visible(self, locator):
        expect(self.loc(locator)).to_be_visible()

    def screenshot(self, name: str):
        (ROOT / "reports").mkdir(exist_ok=True)
        self.page.screenshot(path=str(ROOT / "reports" / f"{name}.png"), full_page=True)
''',
    "core/api_client.py": '''import requests


class ApiClient:
    def __init__(self, base_url: str, headers: dict | None = None, timeout: int = 30):
        self.base_url = base_url.rstrip("/")
        self.s = requests.Session()
        self.s.headers.update(headers or {})
        self.timeout = timeout

    def _url(self, path):
        return f"{self.base_url}/{path.lstrip('/')}"

    def get(self, path, **kw):    return self.s.get(self._url(path), timeout=self.timeout, **kw)
    def post(self, path, **kw):   return self.s.post(self._url(path), timeout=self.timeout, **kw)
    def put(self, path, **kw):    return self.s.put(self._url(path), timeout=self.timeout, **kw)
    def delete(self, path, **kw): return self.s.delete(self._url(path), timeout=self.timeout, **kw)
''',
    "conftest.py": '''import pytest
from core.api_client import ApiClient
from core.config import load_config


@pytest.fixture(scope="session")
def config():
    return load_config()


@pytest.fixture(scope="session")
def api(config):
    return ApiClient(config.get("api_url") or config["base_url"])


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """Screenshot on UI test failure."""
    outcome = yield
    rep = outcome.get_result()
    page = item.funcargs.get("page")
    if rep.when == "call" and rep.failed and page:
        page.screenshot(path=f"reports/FAIL_{item.name}.png", full_page=True)
''',
}
