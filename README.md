# DevOps Fixer Agent

A VS Code **Copilot Custom Agent** (`devops`) backed by a small **MCP server** that diagnoses
failed GitHub Actions runs from their real logs, reproduces the failure locally, proposes the
smallest fix, and — only after your approval — raises a PR with the fix via the GitHub API.

**Problem it solves:** debugging a red CI build by hand (hunting through logs, reproducing
locally, guessing the fix) takes 30–60 minutes of repeated work. This agent does the log
hunt and reproduction, and shows its evidence before touching any file.

```
CI fails ──► agent fetches run logs (MCP tool) ──► diagnosis + evidence
          ──► local reproduction (MCP tool) ──► proposed fix ──► YOU APPROVE
          ──► YOU APPROVE ──► agent tool opens PR (never auto-merge)
```

## How it works

| Piece | File | Role |
| :--- | :--- | :--- |
| Custom agent | `.github/agents/devops.agent.md` | Persona + workflow + safety rules Copilot follows |
| Project rules | `.github/muse-instructions.md` | Always-on context for Copilot in this repo |
| MCP server | `src/mcp_server.py` | The agent's hands: 5 tools (below) |
| MCP registration | `.vscode/mcp.json` | Tells VS Code how to launch the server |
| Sample app | `app.py`, `test_app.py`, `Dockerfile`, `.github/workflows/ci.yml` | Intentionally failing demo target |

**MCP tools:** `get_latest_failed_run`, `fetch_run_logs` (GitHub API, secrets redacted,
last 500 lines), `run_local_tests` (pytest), `check_docker_build` (`docker build .`),
`apply_fix_and_open_pr` (after approval: branch + commit + PR into `main` via GitHub API;
supports `dry_run` plan preview; never pushes to `main` directly).

Copilot is the brain (reasoning + edits, with approval prompts); the MCP server only
gathers evidence and runs checks. No separate LLM API key is needed.

## Setup (one time)

Prerequisites (required): VS Code with a GitHub Copilot subscription, Python 3.11/3.12, Git.
VS Code extensions: GitHub Copilot, GitHub Copilot Chat, Python, YAML, GitHub Actions.

Optional: Docker Desktop (only for the local `check_docker_build` tool — see
"No Docker Desktop" below) and the GitHub CLI (`gh`; or create the repo on github.com).

> **Windows note:** `python --version` must print a real version (e.g. `Python 3.12.x`).
> If it opens the Microsoft Store instead, you only have the WindowsApps stub: install
> Python from python.org with **"Add python.exe to PATH"** ticked (or disable the stub
> under Settings → Apps → App execution aliases), then reopen the terminal.

```powershell
# 1. Inside this folder, create a virtualenv and install dependencies
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt

# 2. Add your GitHub token (fine-grained, demo repo only: Actions read, Contents/PR write)
copy .env.example .env   # then edit .env and set GITHUB_TOKEN=...

# 3. Verify the demo failure reproduces locally (expect: 2 passed, 1 failed)
pytest -q

# 4. Make this folder its own git repo and push it to GitHub
git init -b main
git add .
git commit -m "initial devops-fixer agent (intentional CI failure demo)"
gh repo create devops-fixer-agent --public --source=. --push
```

The first GitHub Actions run will be **red on purpose** (`test_divide_by_zero_raises` fails
because `divide(1, 0)` returns `0` instead of raising `ValueError`). That red run is the
agent's first job — don't fix it by hand yet.

### No Docker Desktop (e.g. office PC)

Docker is **not required**. Of the 5 tools, only `check_docker_build` uses it, and when
Docker is absent that tool returns a clean "docker CLI not found" error and the agent
carries on with the other three. The Dockerfile is validated instead by the `docker` job
in `.github/workflows/ci.yml`, which runs on GitHub's hosted runners (Docker preinstalled).

To move this project to another PC:

1. Push to GitHub from the first PC, then `git clone` it on the second PC (preferred).
   If copying files manually, exclude `.venv/`, `__pycache__/`, and `.env` — a copied
   venv breaks because its paths point at the first machine's Python.
2. Install Python 3.12 (the python.org per-user install needs no admin rights;
   tick "Add python.exe to PATH"), then recreate the venv before opening Copilot:
   `python -m venv .venv` → activate → `pip install -r requirements.txt`.
   `.vscode/mcp.json` launches the server with `.venv`'s Python, so a system Python
   without the dependencies cannot break it.
3. Create a fresh `.env` on that PC with its own fine-grained `GITHUB_TOKEN`.
4. Restart VS Code once so it picks up the new PATH, then `MCP: List Servers` →
   start `devops-fixer` if the tools don't appear automatically.
5. Optional: to stop the agent ever trying the Docker tool locally, uncheck
   `check_docker_build` in the Copilot Chat tools picker.

If your office PC blocks Python installs entirely, use **GitHub Codespaces** instead:
create a codespace from this repo and open it in VS Code (browser) — Python and Docker
are prebuilt in the cloud, nothing installs locally, and Copilot works the same.

## Run the agent

1. Open this folder in VS Code (`code .`).
2. Open Copilot Chat (`Ctrl+Shift+I`), switch to **Agent** mode.
3. (One-time) If the MCP server doesn't appear, open the Command Palette →
   `MCP: List Servers` and start `devops-fixer`, or restart VS Code.
4. Select the **`devops`** agent and paste:

   > Use @devops: find the latest failed Actions run for this repo, fetch its logs,
   > diagnose the root cause with evidence, reproduce it with run_local_tests,
   > then propose the fix and wait for my approval before raising any PR.

5. Review the diagnosis (root cause + quoted log line + proposed fix). Approve it,
   then approve the agent's `apply_fix_and_open_pr` dry-run plan when shown.
6. Approve the real `apply_fix_and_open_pr` tool call. The agent creates branch
   `fix/<slug>`, commits the fixed file, and opens a PR into `main` via the GitHub
   API, then reports the PR URL. CI on the PR goes green; merge when satisfied.

## Demo proof script (2 minutes, record in this order)

Preconditions: fresh clone, `.venv` created + `pip install -r requirements.txt` done,
`.env` with `GITHUB_TOKEN` set, initial code pushed (first CI run is red on purpose).

1. **Show the red CI.** Push the initial commit and open the GitHub Actions tab.
   Expected: `test` job red, `docker` job green. *(Capture this screenshot.)*
2. **Reproduce locally.** In a terminal run `pytest -q`.
   Expected: `1 failed, 2 passed` — `test_divide_by_zero_raises` →
   `Failed: DID NOT RAISE ValueError` at `test_app.py:18`.
3. **Run the agent.** In VS Code open Copilot Chat → Agent mode → select the `devops`
   agent and paste the prompt from "Run the agent" step 4. Approve the MCP tool calls
   (`get_latest_failed_run`, `fetch_run_logs`, `run_local_tests`) when prompted.
   *(Capture the tool-call approval popups — this is the "reads real CI logs" proof.)*
4. **Check the diagnosis shape.** Expected: Root cause (`divide` returns `0` on zero
   instead of raising), Evidence (the quoted `DID NOT RAISE ValueError` log line),
   Proposed fix (one line in `app.py`: raise `ValueError`), Risk (low).
5. **Approve; agent raises the PR.** Approve the diagnosis, then approve the agent's
   `apply_fix_and_open_pr` dry-run plan and the real tool call. The agent creates
   branch `fix/divide-by-zero`, commits the fixed `app.py`, and opens a PR into
   `main`. *(Capture both tool-approval popups — this is the human-in-the-loop proof.)*
6. **Verify on the web, go green.** Open the returned PR URL:
   provenance footer in the body ("Generated by devops-fixer-agent…"), base `main`,
   one-file diff. Expected: PR CI `test` + `docker` jobs both green; merge to finish.
   *(Capture the PR page + all-green checks screenshot.)*

Evidence checklist — one artifact per claim:

| Claim | Artifact |
| :--- | :--- |
| Agent reads real GitHub CI logs | Tool-call popups + quoted log line in diagnosis |
| Agent reproduces the failure locally | `pytest` before: 1 failed, 2 passed |
| Human approval gates the fix | MCP approval popups for the dry-run plan and the real `apply_fix_and_open_pr` call |
| Agent raises the PR itself | PR opened by the tool (lineage footer in body, branch `fix/...` → `main`) |
| Fix is correct and minimal | PR CI green; diff is one line in `app.py` |
| Works without Docker Desktop | Runs on a machine with no Docker; CI `docker` job green |
| Secrets stay safe | `.env` never opened on camera, never committed, token never in chat |

Recording tips: one continuous screen recording of steps 1–6 with brief narration
("red build → agent diagnosis with evidence → I approve → green"). Never open `.env`
or paste the token on camera.

## Safety model

- Read-only diagnostic tools first. The one write tool (`apply_fix_and_open_pr`) runs only
  after your approval of both the diagnosis and its dry-run plan, and it can only open a
  PR from a new branch — it cannot push to `main`, merge, or touch `.env`/`.venv` paths.
- Token lives only in `.env` (git-ignored), scoped to the demo repo. Never paste it into chat.
- Log output is redacted and truncated before it reaches the model.
- The agent must quote log evidence for every claim — no evidence, no fix.
- Never auto-merge, never deploy, never force-push (also enforced in the agent prompt).

## Troubleshooting

| Symptom | Fix |
| :--- | :--- |
| MCP tools don't show in Copilot | Check `MCP: List Servers`; run `python src/mcp_server.py` manually to see errors; ensure `.venv` active or adjust the `command` in `.vscode/mcp.json` to your python path |
| Copilot says "no GitHub/log/shell tool exposed" | The MCP server isn't connected in that session (the `gh` CLI is *not* required — the server calls the GitHub API itself). Fixes in order: open the **repo root folder** (not its parent); confirm `.venv\Scripts\python.exe` exists there and `pip install -r requirements.txt` was run in it; `MCP: List Servers` → start `devops-fixer` and check its Output log for errors; in Copilot Chat (Agent mode) open the tools picker and enable the `devops-fixer` tools; make sure `.github/agents/devops.agent.md` has no `tools:` allow-list that hides built-in/MCP tools. Test in isolation: in VS Code's own terminal run `.venv\Scripts\python.exe -c "import sys; sys.path.insert(0,'src'); import mcp_server; print('OK')"` (expect `OK`), and restart VS Code after installing Python. |
| `python` opens the Microsoft Store | Install real Python with "Add to PATH" (see Setup note) and disable the WindowsApps python alias |
| `gh` not recognized at push time | Install GitHub CLI, or create the repo at github.com yourself, then `git remote add origin <url>` + `git push -u origin main` |
| `get_latest_failed_run` returns 401 | Token missing/expired in `.env`, or it lacks Actions read permission on this repo |
| `apply_fix_and_open_pr` returns 403 | Token lacks Contents (write) or Pull requests (write) on the demo repo — recreate the fine-grained token with both, update `.env`, restart the MCP server |
| `apply_fix_and_open_pr` returns 422 | Branch already exists (retry made after a partial run) — ask the agent to use a new branch name such as `fix/divide-by-zero-2` |
| `docker` tool errors | Start Docker Desktop and retry |
| `pytest` not found | Activate `.venv`, then `pip install -r requirements.txt` |

## Roadmap

- [x] MVP: MCP tools + custom agent in VS Code, human-approved fix, intentional-failure demo
- [ ] Record a 2-minute demo (red run → diagnosis → approved fix → green) and link it here
- [ ] Phase 2: FastAPI/GitHub Actions webhook version that detects a failure and runs the same diagnose → approve → `apply_fix_and_open_pr` flow automatically (still human-merged on GitHub)
- [ ] Phase 3: Kubernetes log/health tools (`kubectl` via MCP) for runtime incidents
