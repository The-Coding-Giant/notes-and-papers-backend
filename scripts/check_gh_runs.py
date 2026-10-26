import asyncio
import httpx
from app.core.config import get_settings

async def main():
    s = get_settings()
    headers = {
        'Accept': 'application/vnd.github+json',
        'Authorization': f'Bearer {s.github_token_dispatch}',
        'X-GitHub-Api-Version': '2022-11-28',
    }
    async with httpx.AsyncClient() as client:
        r = await client.get(
            f'https://api.github.com/repos/{s.github_repo}/actions/workflows/daily-sync.yml/runs?per_page=5',
            headers=headers
        )
        data = r.json()
        for run in data.get('workflow_runs', []):
            print(f"Run #{run['run_number']} (ID: {run['id']}) - event: {run['event']} - status: {run['status']} - conclusion: {run['conclusion']}")
            r_jobs = await client.get(f"https://api.github.com/repos/{s.github_repo}/actions/runs/{run['id']}/jobs", headers=headers)
            for j in r_jobs.json().get('jobs', []):
                print(f"  Job: {j['name']}, conclusion: {j['conclusion']}")
                for step in j.get('steps', []):
                    print(f"    Step: {step['name']} -> {step.get('conclusion')}")

if __name__ == '__main__':
    asyncio.run(main())
