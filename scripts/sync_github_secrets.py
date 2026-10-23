"""Upload the repository secrets the GitHub workflows need, from your local .env.

Reads every `secrets.NAME` used in .github/workflows/*.yml, takes the value of NAME from .env, encrypts it with the
repository's public key and stores it as a GitHub Actions secret. Empty values are skipped. Values are never printed.

  1. Create a fine-grained token: GitHub -> Settings -> Developer settings -> Fine-grained tokens, this one repository,
     permission "Secrets: Read and write". Put it in .env as  GITHUB_SECRETS_TOKEN=...  (delete it afterwards).
  2. pip install pynacl
  3. python scripts/sync_github_secrets.py --dry-run     (shows what would be uploaded)
     python scripts/sync_github_secrets.py               (uploads)

Run it again after changing a value (for example a rotated Backblaze key) to update the secret.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def workflow_secrets() -> list[str]:
    names: set[str] = set()
    for f in (ROOT / ".github" / "workflows").glob("*.yml"):
        names |= set(re.findall(r"secrets\.([A-Z0-9_]+)", f.read_text(encoding="utf-8")))
    names.discard("GITHUB_TOKEN")  # provided by GitHub itself
    return sorted(names)


def api(token: str, method: str, path: str, body: dict | None = None):
    req = urllib.request.Request(
        f"https://api.github.com{path}",
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read()
        return json.loads(raw) if raw else {}


def encrypt(public_key_b64: str, value: str) -> str:
    from nacl import encoding, public  # pip install pynacl

    box = public.SealedBox(public.PublicKey(public_key_b64.encode(), encoding.Base64Encoder()))
    return base64.b64encode(box.encrypt(value.encode())).decode()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    env = read_env(ROOT / ".env")
    repo = env.get("GITHUB_REPO", "")
    names = workflow_secrets()
    todo = [n for n in names if env.get(n)]
    empty = [n for n in names if not env.get(n)]
    print(f"repository: {repo}")
    print(f"will upload ({len(todo)}): {', '.join(todo)}")
    print(f"empty in .env, skipped ({len(empty)}): {', '.join(empty) or '-'}")
    if args.dry_run:
        return 0
    token = env.get("GITHUB_SECRETS_TOKEN", "") or env.get("GITHUB_TOKEN_DISPATCH", "")
    if not (token and repo):
        print("GITHUB_SECRETS_TOKEN or GITHUB_REPO missing in .env")
        return 1
    try:
        key = api(token, "GET", f"/repos/{repo}/actions/secrets/public-key")
        for name in todo:
            api(token, "PUT", f"/repos/{repo}/actions/secrets/{name}",
                {"encrypted_value": encrypt(key["key"], env[name]), "key_id": key["key_id"]})
            print(f"  uploaded {name}")
    except urllib.error.HTTPError as e:
        print(f"GitHub refused: {e.code} {e.read()[:160].decode()}")
        return 1
    print("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
