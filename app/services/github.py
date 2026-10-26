"""Admin "Run now": dispatch the daily-crawl workflow (docs/projectflow.md section 8)."""

from __future__ import annotations

import httpx

from app.core.config import get_settings


class DispatchError(RuntimeError):
    pass


async def dispatch_crawl(source_id: str, run_id: str, force: bool = False, ref: str = "main") -> None:
    s = get_settings()
    if not (s.github_repo and s.github_token_dispatch):
        raise DispatchError("GITHUB_REPO / GITHUB_TOKEN_DISPATCH are not configured")
    url = f"https://api.github.com/repos/{s.github_repo}/actions/workflows/{s.github_workflow_file}/dispatches"
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.post(
            url,
            headers={
                "Authorization": f"Bearer {s.github_token_dispatch}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            json={"ref": ref, "inputs": {"source_id": source_id, "run_id": run_id, "force": str(force).lower()}},
        )
    if r.status_code != 204:
        raise DispatchError(f"GitHub returned {r.status_code}: {r.text[:200]}")


async def dispatch_sync(site: str = "all", brand_limit: int = 1500, job_id: str | None = None, ref: str = "main") -> None:
    """Dispatch the daily-sync.yml cron workflow directly on GitHub Actions."""
    s = get_settings()
    if not (s.github_repo and s.github_token_dispatch):
        raise DispatchError("GITHUB_REPO / GITHUB_TOKEN_DISPATCH are not configured")
    url = f"https://api.github.com/repos/{s.github_repo}/actions/workflows/daily-sync.yml/dispatches"
    inputs = {"site": site, "brand_limit": str(brand_limit)}
    if job_id:
        inputs["job_id"] = str(job_id)
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.post(
            url,
            headers={
                "Authorization": f"Bearer {s.github_token_dispatch}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            json={"ref": ref, "inputs": inputs},
        )
    if r.status_code != 204:
        raise DispatchError(f"GitHub returned {r.status_code}: {r.text[:200]}")

