"""
DevOps Fixer MCP server.

Exposes read/diagnostic tools that the `devops` Copilot custom agent
(.github/agents/devops.agent.md) calls to diagnose CI failures:

  - get_latest_failed_run : latest failed GitHub Actions run for a repo
  - fetch_run_logs        : logs for a run (last 500 lines, secrets redacted)
  - run_local_tests       : run pytest locally and return the result
  - check_docker_build    : run `docker build .` and return the result
  - apply_fix_and_open_pr : after human approval, commit a fixed file on a new
                            branch via the GitHub API and open a PR into main

Run directly (VS Code does this via .vscode/mcp.json):
    python src/mcp_server.py

Requires GITHUB_TOKEN in .env (see .env.example) for the GitHub tools.
Local test/Docker tools do not need a token.
"""

import base64
import io
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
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


def _github_request_json(method: str, repo: str, path: str, payload=None) -> dict:
    """Call the GitHub API with an optional JSON body; return parsed JSON."""
    request = urllib.request.Request(
        f"{GITHUB_API}/repos/{repo}/{path}",
        data=json.dumps(payload).encode("utf-8") if payload is not None else None,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "devops-fixer-agent",
            "Content-Type": "application/json",
            **(
                {"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}"}
                if os.environ.get("GITHUB_TOKEN")
                else {}
            ),
        },
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        body = response.read()
    return json.loads(body) if body else {}


def _fix_path_error(file_path: str) -> str:
    """Return an error message if `file_path` is unsafe for the fix tool, else ''."""
    normalized = file_path.replace("\\", "/").strip()
    parts = [p for p in normalized.split("/") if p not in ("", ".")]
    if not normalized or normalized.startswith("/") or ".." in parts:
        return f"ERROR: unsafe file_path {file_path!r} (absolute paths and '..' are not allowed)."
    if parts and parts[0] in (".git", ".venv", "node_modules"):
        return f"ERROR: refusing to modify {file_path!r} (inside {parts[0]}/)."
    if normalized == ".env" or normalized.startswith(".env."):
        return "ERROR: refusing to modify .env files."
    return ""


def _ref_error(name: str, value: str) -> str:
    """Return an error if a branch/base name is not a plausible git ref name."""
    if not re.fullmatch(r"[A-Za-z0-9._/-]+", value or "") or ".." in value or value.startswith(("/", "-")):
        return f"ERROR: invalid {name} name {value!r}."
    return ""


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


@mcp.tool()
def apply_fix_and_open_pr(
    repo: str = "",
    base: str = "main",
    branch: str = "",
    file_path: str = "",
    new_content: str = "",
    commit_message: str = "",
    pr_title: str = "",
    pr_body: str = "",
    dry_run: bool = False,
) -> str:
    """Apply an approved fix and open a pull request, via the GitHub API.

    Call this ONLY after the human has approved the proposed fix (the agent
    must have shown root cause, evidence, and the exact change first). This
    tool never pushes to `base` directly: it creates `branch` from `base`,
    commits the full new content of `file_path` on that branch, and opens a
    PR from `branch` into `base`. The PR author on github.com is the owner
    of GITHUB_TOKEN, which needs Contents (write) and Pull requests (write)
    permissions on the repo.

    Args:
        repo: `owner/repo`. Empty = infer from the git remote.
        base: Target branch, default "main".
        branch: New branch name, e.g. "fix/divide-by-zero".
        file_path: Repo-relative path of the ONE file to change, e.g. "app.py".
        new_content: The FULL new content of that file (not a diff/patch).
        commit_message: Commit subject for the fix commit.
        pr_title: Pull request title.
        pr_body: PR description. Include root cause, quoted evidence, and the
            failed run URL; a provenance footer is appended automatically.
        dry_run: If True, make no GitHub calls; return the planned steps as
            JSON so the human can review them before the real call.

    Returns JSON with the PR URL/number on success, a dry-run plan when
    dry_run=True, or an "ERROR: ..." string describing the failed step.
    """
    repo = repo or _default_repo()
    if not repo:
        return "ERROR: repo is empty and could not be inferred from git remote. Pass repo as 'owner/repo'."
    branch = branch or "fix/agent-fix"
    commit_message = commit_message or f"fix: update {file_path} via devops-fixer agent"
    pr_title = pr_title or commit_message
    footer = "\n\n---\nGenerated by **devops-fixer-agent** (VS Code Copilot custom agent) via MCP tool `apply_fix_and_open_pr`, after human approval."
    full_body = pr_body if "devops-fixer-agent" in pr_body else pr_body + footer

    for error in (
        _fix_path_error(file_path),
        _ref_error("branch", branch),
        _ref_error("base", base),
    ):
        if error:
            return error
    if not new_content:
        return "ERROR: new_content is empty. Pass the FULL new file content."
    if len(new_content.encode("utf-8")) > 50_000:
        return "ERROR: new_content exceeds 50 KB; this tool fixes one small file per call."

    quoted_path = urllib.parse.quote(file_path.replace("\\", "/"), safe="/")
    encoded = base64.b64encode(new_content.encode("utf-8")).decode("ascii")
    plan = [
        f"GET repos/{repo}/git/ref/heads/{base}  (resolve base SHA)",
        f"POST repos/{repo}/git/refs  (create refs/heads/{branch})",
        f"GET repos/{repo}/contents/{file_path}?ref={base}  (current file SHA)",
        f"PUT repos/{repo}/contents/{file_path}  (commit on {branch}: {commit_message})",
        f"POST repos/{repo}/pulls  (open PR {branch} -> {base}: {pr_title})",
    ]
    if dry_run:
        return json.dumps(
            {"dry_run": True, "repo": repo, "base": base, "branch": branch,
             "file_path": file_path, "commit_message": commit_message,
             "pr_title": pr_title, "plan": plan},
            indent=2,
        )
    if not os.environ.get("GITHUB_TOKEN"):
        return "ERROR: GITHUB_TOKEN is not set (.env at project root). It needs Contents (write) + Pull requests (write) on this repo."

    step = "resolve base SHA"
    try:
        ref = _github_request_json("GET", repo, f"git/ref/heads/{base}")
        base_sha = ref.get("object", {}).get("sha", "")
        if not base_sha:
            return f"ERROR: could not resolve SHA for base branch {base!r} in {repo}."

        step = "create fix branch"
        _github_request_json("POST", repo, "git/refs", {"ref": f"refs/heads/{branch}", "sha": base_sha})

        step = "read current file"
        current = _github_request_json("GET", repo, f"contents/{quoted_path}?ref={base}")
        file_sha = current.get("sha", "")
        if not file_sha:
            return f"ERROR: {file_path!r} not found in {repo} at ref {base!r} (this tool updates existing files; creating new files is not supported)."

        step = "commit fix on branch"
        put = _github_request_json(
            "PUT", repo, f"contents/{quoted_path}",
            {"message": commit_message, "content": encoded, "sha": file_sha, "branch": branch},
        )

        step = "open pull request"
        pr = _github_request_json(
            "POST", repo, "pulls",
            {"title": pr_title, "body": full_body, "head": branch, "base": base},
        )
    except urllib.error.HTTPError as exc:
        body = _redact(exc.read().decode("utf-8", "replace"))[:500]
        hint = " (check token permissions: Contents + Pull requests write)" if exc.code in (401, 403) else ""
        return f"ERROR: GitHub API HTTP {exc.code} while trying to {step}: {body}{hint}"
    except (urllib.error.URLError, TimeoutError) as exc:
        return f"ERROR: could not reach GitHub API while trying to {step}: {exc}"

    return json.dumps(
        {
            "repo": repo,
            "pr_url": pr.get("html_url", ""),
            "pr_number": pr.get("number"),
            "branch": branch,
            "base": base,
            "file_path": file_path,
            "commit_sha": put.get("commit", {}).get("sha", ""),
            "note": "PR opened by devops-fixer-agent via GitHub API; author is the GITHUB_TOKEN owner.",
        },
        indent=2,
    )


if __name__ == "__main__":
    mcp.run()
