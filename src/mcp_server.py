"""
DevOps Fixer MCP server.

Exposes read/diagnostic tools that the `devops` Copilot custom agent
(.github/agents/devops.agent.md) calls to diagnose CI failures:

  - get_latest_failed_run : latest failed GitHub Actions run for a repo
  - fetch_run_logs        : logs for a run (last 500 lines, secrets redacted)
  - run_local_tests       : run pytest locally and return the result
  - check_docker_build    : run `docker build .` and return the result

Run directly (VS Code does this via .vscode/mcp.json):
    python src/mcp_server.py

Requires GITHUB_TOKEN in .env (see .env.example) for the GitHub tools.
Local test/Docker tools do not need a token.
"""

import io
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:
    pass  # python-dotenv is optional; env vars from VS Code envFile still work

try:
    from mcp.server.fastmcp import FastMCP  # mcp 1.x
except ImportError:
    try:
        # mcp 2.x renamed FastMCP to MCPServer (same tool()/run() API we use)
        from mcp.server.mcpserver import MCPServer as FastMCP
    except ImportError as exc:  # pragma: no cover
        raise SystemExit(
            "Missing dependency: install with `pip install -r requirements.txt`"
        ) from exc

PROJECT_ROOT = Path(__file__).resolve().parent.parent
GITHUB_API = "https://api.github.com"

mcp = FastMCP("devops-fixer")


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def _redact(text: str) -> str:
    """Remove tokens/secrets that must never reach the model or chat."""
    token = os.environ.get("GITHUB_TOKEN", "")
    if token:
        text = text.replace(token, "[REDACTED]")
    text = re.sub(r"gh[pousr]_[A-Za-z0-9_]{10,}", "[REDACTED]", text)
    text = re.sub(r"github_pat_[A-Za-z0-9_]{10,}", "[REDACTED]", text)
    text = re.sub(r"(?i)(authorization|token|password|secret)\s*[:=]\s*\S+", r"\1=[REDACTED]", text)
    return text


def _tail(text: str, max_lines: int) -> str:
    """Return the last `max_lines` lines (failures are at the end of logs)."""
    lines = text.splitlines()
    if len(lines) > max_lines:
        omitted = len(lines) - max_lines
        return f"... ({omitted} earlier lines omitted)\n" + "\n".join(lines[-max_lines:])
    return text


def _default_repo() -> str:
    """Infer `owner/repo` from the git remote, or return '' if unknown."""
    try:
        out = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=10,
        )
        url = out.stdout.strip()
        match = re.search(r"github\.com[/:]([^/]+)/([^/]+?)(?:\.git)?$", url)
        if match:
            return f"{match.group(1)}/{match.group(2)}"
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def _github_get(repo: str, path: str) -> bytes:
    """GET https://api.github.com/repos/{repo}/{path} and return raw bytes."""
    request = urllib.request.Request(
        f"{GITHUB_API}/repos/{repo}/{path}",
        headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "devops-fixer-agent",
            **(
                {"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}"}
                if os.environ.get("GITHUB_TOKEN")
                else {}
            ),
        },
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------
@mcp.tool()
def get_latest_failed_run(repo: str = "") -> str:
    """Get the latest failed GitHub Actions run for a repo.

    Args:
        repo: `owner/repo`. Leave empty to infer it from the git remote
            of this project.
    Returns JSON with run id, name, branch, sha, and URL, or a plain
    message when no failed run exists / the call fails.
    """
    repo = repo or _default_repo()
    if not repo:
        return "ERROR: repo is empty and could not be inferred from git remote. Pass repo as 'owner/repo'."
    try:
        data = json.loads(_github_get(repo, "actions/runs?status=failure&per_page=1"))
    except urllib.error.HTTPError as exc:
        body = _redact(exc.read().decode("utf-8", "replace"))[:500]
        return f"ERROR: GitHub API returned HTTP {exc.code} for {repo}: {body}"
    except (urllib.error.URLError, TimeoutError) as exc:
        return f"ERROR: could not reach GitHub API: {exc}"

    runs = data.get("workflow_runs", [])
    if not runs:
        return f"No failed GitHub Actions runs found for {repo}."
    run = runs[0]
    return json.dumps(
        {
            "repo": repo,
            "run_id": run.get("id"),
            "name": run.get("name"),
            "branch": run.get("head_branch"),
            "sha": run.get("head_sha"),
            "event": run.get("event"),
            "conclusion": run.get("conclusion"),
            "created_at": run.get("created_at"),
            "html_url": run.get("html_url"),
        },
        indent=2,
    )


@mcp.tool()
def fetch_run_logs(repo: str = "", run_id: int = 0) -> str:
    """Fetch the logs of a GitHub Actions run (last 500 lines, secrets redacted).

    Args:
        repo: `owner/repo`. Leave empty to infer it from the git remote.
        run_id: The run id, e.g. from get_latest_failed_run.
    Failing steps are at the end of the log, so the tail is most relevant.
    """
    repo = repo or _default_repo()
    if not repo:
        return "ERROR: repo is empty and could not be inferred from git remote. Pass repo as 'owner/repo'."
    if not run_id:
        return "ERROR: run_id is required (get it from get_latest_failed_run)."
    try:
        raw = _github_get(repo, f"actions/runs/{run_id}/logs")
    except urllib.error.HTTPError as exc:
        body = _redact(exc.read().decode("utf-8", "replace"))[:500]
        return f"ERROR: GitHub API returned HTTP {exc.code} fetching logs for run {run_id}: {body}"
    except (urllib.error.URLError, TimeoutError) as exc:
        return f"ERROR: could not reach GitHub API: {exc}"

    if raw[:2] == b"PK":  # GitHub returns logs as a zip archive
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                parts = []
                for name in sorted(archive.namelist()):
                    parts.append(archive.read(name).decode("utf-8", "replace"))
                text = "\n".join(parts)
        except zipfile.BadZipFile:
            return "ERROR: GitHub returned logs in an unreadable format."
    else:
        text = raw.decode("utf-8", "replace")
    return _tail(_redact(text), 500)


@mcp.tool()
def run_local_tests() -> str:
    """Run the project's test suite locally with pytest and return the result.

    Runs `python -m pytest -q` in the project root. Use this to reproduce
    a CI failure locally and to confirm a proposed fix works.
    """
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q"],
            cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=180,
        )
    except subprocess.TimeoutExpired:
        return "ERROR: pytest timed out after 180 seconds."
    except OSError as exc:
        return f"ERROR: could not run pytest: {exc} (install dependencies with `pip install -r requirements.txt`)"
    status = "PASSED" if result.returncode == 0 else f"FAILED (exit code {result.returncode})"
    output = _redact(result.stdout + result.stderr)
    return f"pytest result: {status}\n\n{_tail(output, 200)}"


@mcp.tool()
def check_docker_build() -> str:
    """Build the project Dockerfile with `docker build .` and return the result.

    Use this when the failure involves Docker, a Dockerfile, or image build
    steps in CI. Requires Docker Desktop to be running.
    """
    try:
        result = subprocess.run(
            ["docker", "build", "."],
            cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=300,
        )
    except FileNotFoundError:
        return "ERROR: `docker` CLI not found. Install Docker Desktop and make sure it is running."
    except subprocess.TimeoutExpired:
        return "ERROR: docker build timed out after 300 seconds."
    status = "SUCCEEDED" if result.returncode == 0 else f"FAILED (exit code {result.returncode})"
    output = _redact(result.stdout + result.stderr)
    return f"docker build result: {status}\n\n{_tail(output, 100)}"


if __name__ == "__main__":
    mcp.run()
