#!/usr/bin/env python3
"""P1: group authorization for n8n / fastnote / clound (OIDC + group gate).

Adds the three P1 LLDAP groups, Authelia group rules, and NPM forward-auth
(where missing; clound already has it). Authelia config is validated before
it replaces the live file. Idempotent.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path

BACKUP_DIR = Path("/data/backups")
NPM_DB = "/data/volumes/npm/data/database.sqlite"
AUTHELIA = "authelia"
AUTHELIA_PATH = "/config/configuration.yml"
LLDAP_ENV = Path("/data/apps/lldap/.env")
LLDAP_BASE = "http://127.0.0.1:17170"

P1 = [
    ("n8n.hserver.sadkga.cn", "app-n8n-user"),
    ("fastnote.hserver.sadkga.cn", "app-fastnote-user"),
    ("clound.hserver.sadkga.cn", "app-clound-user"),
]

NPM_BLOCK = """# ===== Authelia forward-auth (P1 app web UI) =====
auth_request /internal/authelia/authrequest;
error_page 401 =302 https://auth.hserver.sadkga.cn/?rd=$scheme://$http_host$request_uri;

location = /internal/authelia/authrequest {{
    internal;
    proxy_pass http://100.82.148.76:19091/api/authz/auth-request;
    proxy_pass_request_body off;
    proxy_set_header Content-Length "";
    proxy_set_header X-Original-URL $scheme://$http_host$request_uri;
    proxy_set_header X-Original-Method $request_method;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-Host $http_host;
    proxy_set_header X-Forwarded-URI $request_uri;
    proxy_set_header X-Forwarded-Method $request_method;
}}"""


def lldap_pass() -> str:
    for line in LLDAP_ENV.read_text(encoding="utf-8").splitlines():
        if line.startswith("LLDAP_LDAP_USER_PASS="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError("LLDAP admin password not found in lldap env")


def ensure_groups() -> None:
    import json
    import urllib.request

    password = lldap_pass()
    body = json.dumps({"username": "admin", "password": password}).encode()
    req = urllib.request.Request(LLDAP_BASE + "/auth/simple/login", data=body,
                                 headers={"Content-Type": "application/json"})
    token = json.loads(urllib.request.urlopen(req, timeout=10).read() or b"{}")["token"]

    def gql(query, variables=None):
        payload = json.dumps({"query": query, "variables": variables or {}}).encode()
        r = urllib.request.Request(LLDAP_BASE + "/api/graphql", data=payload,
                                   headers={"Content-Type": "application/json",
                                            "Authorization": "Bearer " + token})
        reply = json.loads(urllib.request.urlopen(r, timeout=10).read() or b"{}")
        if reply.get("errors"):
            raise RuntimeError(str(reply["errors"])[:200])
        return reply

    have = {g["displayName"] for g in gql("query { groups { id displayName } }")["data"]["groups"]}
    for _, group in P1:
        if group in have:
            print(f"  exists: {group}")
            continue
        gql("mutation($n:String!){ createGroup(name:$n){ id } }", {"n": group})
        print(f"  created: {group}")
    for _, group in P1:
        admin = group.replace("-user", "-admin")
        if admin in have:
            continue
        gql("mutation($n:String!){ createGroup(name:$n){ id } }", {"n": admin})
        print(f"  created: {admin}")


def patch_authelia(ts: str) -> None:
    live = BACKUP_DIR / f"authelia/configuration.yml.p1-live-{ts}"
    subprocess.run(["docker", "cp", f"{AUTHELIA}:{AUTHELIA_PATH}", str(live)], check=True)
    shutil.copy2(live, BACKUP_DIR / f"authelia/configuration.yml.before-p1-rules-{ts}")
    text = live.read_text(encoding="utf-8")
    if "app-n8n-user" not in text:
        anchor = "    - domain: immich.hserver.sadkga.cn"
        idx = text.index(anchor)
        end = text.index("\n", text.index("subject:", idx)) + 1
        block = "".join(
            f"    - domain: {host}\n      policy: two_factor\n      subject: ['group:{group}']\n"
            for host, group in P1
        )
        text = text[:end] + block + text[end:]
    if "claims_policy: fastnote" not in text.split("client_id: n8n", 1)[1][:200]:
        text = text.replace("      - client_id: n8n\n        client_name: n8n",
                            "      - client_id: n8n\n        claims_policy: fastnote\n        client_name: n8n")
    candidate = BACKUP_DIR / f"authelia/configuration.yml.p1-{ts}"
    candidate.write_text(text, encoding="utf-8")
    check = subprocess.run(
        ["docker", "run", "--rm", "-v", f"{candidate}:/config.yml:ro",
         "authelia/authelia:latest", "authelia", "validate-config", "--config", "/config.yml"],
        capture_output=True, text=True,
    )
    if check.returncode != 0:
        print(check.stdout[-1500:] + check.stderr[-800:], file=sys.stderr)
        raise RuntimeError("Authelia P1 config validation failed")
    subprocess.run(["docker", "cp", str(candidate), f"{AUTHELIA}:{AUTHELIA_PATH}"], check=True)
    subprocess.run(["docker", "restart", AUTHELIA], check=True)
    print("Authelia P1 rules + n8n claims policy applied")


def patch_npm(ts: str) -> None:
    shutil.copy2(NPM_DB, BACKUP_DIR / f"npm/database.sqlite.before-p1-auth-{ts}")
    script = BACKUP_DIR / f"npm/p1-advanced-config-{ts}.py"
    block = NPM_BLOCK.format()
    script.write_text(
        "import sqlite3\n"
        "c=sqlite3.connect('/data/database.sqlite')\n"
        f"block={block!r}\n"
        f"hosts={[h for h, _ in P1]!r}\n"
        "marker='Authelia forward-auth (P1 app web UI)'\n"
        "for host in hosts:\n"
        "    cur=c.execute(\"UPDATE proxy_host SET advanced_config=? || COALESCE(advanced_config,'') \"\n"
        "                  \"WHERE domain_names LIKE ? AND is_deleted=0 \"\n"
        "                  \"AND COALESCE(advanced_config,'') NOT LIKE '%auth_request%'\",\n"
        "                  (block+'\\n\\n','%'+host+'%'))\n"
        "    print(host,'patched',cur.rowcount)\n"
        "c.commit()\n",
        encoding="utf-8",
    )
    subprocess.run(["docker", "cp", str(script), "nginx-proxy-manager:/tmp/p1-npm.py"], check=True)
    subprocess.run(["docker", "exec", "nginx-proxy-manager", "python3", "/tmp/p1-npm.py"], check=True)
    subprocess.run(["docker", "restart", "nginx-proxy-manager"], check=True, capture_output=True)
    print("NPM P1 forward-auth applied")


def main() -> int:
    ts = time.strftime("%Y%m%d-%H%M%S")
    print("1. LLDAP groups")
    ensure_groups()
    print("2. Authelia rules")
    patch_authelia(ts)
    print("3. NPM forward-auth")
    patch_npm(ts)
    for _ in range(30):
        code = subprocess.run(
            ["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "http://127.0.0.1:19091/api/health"],
            capture_output=True, text=True,
        ).stdout.strip()
        if code == "200":
            print("Authelia healthy")
            return 0
        time.sleep(2)
    raise RuntimeError("Authelia did not become healthy")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
