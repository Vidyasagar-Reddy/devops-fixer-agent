# Project Rules

- Python 3.12, FastMCP (from the `mcp` Python SDK) for the MCP server, pip + requirements.txt for dependencies.
- The sample app at the repo root (`app.py`, `test_app.py`) is an intentional demo target. It is supposed to fail CI until fixed through the agent workflow.
- Never auto-merge. Always require human approval before editing files, committing, or opening a PR.
- Never expose secrets. Read tokens only from `.env` (see `.env.example`). Never print tokens in logs, chat, or commits.
- Every diagnosis must cite the exact log line as evidence. No evidence, no fix.
- Prefer the smallest fix that makes the failing check pass. Do not refactor unrelated code.
- Truncate long log/test output before returning it from a tool.
