#!/usr/bin/env python3
"""Add P0 group-gated Authelia rules and NPM forward-auth to the four apps.

Prerequisite: apply_p0.py --apply has created the eight LLDAP app groups.
Backups are taken before any write; Authelia config is validated with
`authelia validate-config` before restart. Idempotent.
"""
from __future__ import annotations

import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

AUTHELIA_CONTAINER = "authelia"
AUTHELIA_PATH = "/config/configuration.yml"
NPM_DB = "/data/volumes/npm/data/database.sqlite"
BACKUP_DIR = Path("/data/backups")

# (host, required LLDAP group, extra rules) -- extra rules preserve each app's
# existing advanced_config quirks (e.g. Plane's AI-float injection).
P0_HOSTS = [
    "plane.hserver.sadkga.cn",
    "vault.hserver.sadkga.cn",
    "weknora.hserver.sadkga.cn",
    "immich.hserver.sadkga.cn",
]
GROUPS = {
    "plane.hserver.sadkga.cn": "app-plane-user",
    "vault.hserver.sadkga.cn": "app-vault-user",
    "weknora.hserver.sadkga.cn": "app-weknora-user",
    "immich.hserver.sadkga.cn": "app-immich-user",
}

NPM_BLOCK = """# ===== Authelia forward-auth (P0 app web UI) =====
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


def docker_cp_out(container: str, src: str, dest: Path) -> None:
    subprocess.run(["docker", "cp", f"{container}:{src}", str(dest)], check=True)


def docker_cp_in(container: str, src: Path, dest: str) -> None:
    subprocess.run(["docker", "cp", str(src), f"{container}:{dest}"], check=True)


def main() -> int:
    ts = time.strftime("%Y%m%d-%H%M%S")

    # 1. Authelia config: add rules INSIDE access_control.rules (after the
    # existing rules, never before `default_policy`/`rules` keys).
    cfg_local = BACKUP_DIR / f"authelia/configuration.yml.live-{ts}"
    docker_cp_out(AUTHELIA_CONTAINER, AUTHELIA_PATH, cfg_local)
    cfg_backup = BACKUP_DIR / f"authelia/configuration.yml.before-p0-rules-{ts}"
    shutil.copy2(cfg_local, cfg_backup)
    text = cfg_local.read_text(encoding="utf-8")
    lines = text.splitlines()
    if "app-plane-user" not in text:
        # Insert at the end of the rules block = before the next top-level
        # section (`session:`) or end-of-file.
        # Walk from `access_control:` until the next top-level section and
        # append after the last `- domain:` rule in that block.
        start = next(i for i, l in enumerate(lines) if l.strip() == "access_control:")
        insert_at = next((i for i in range(start + 1, len(lines))
                          if lines[i] and not lines[i][0].isspace()), len(lines))
        while insert_at > start + 1 and not lines[insert_at - 1].strip():
            insert_at -= 1
        rules = []
        for host in P0_HOSTS:
            rules.extend([
                f"    - domain: {host}",
                "      policy: two_factor",
                f"      subject: ['group:{GROUPS[host]}']",
            ])
        lines[insert_at:insert_at] = [""] + rules
    out = "\n".join(lines) + "\n"
    cfg_new = BACKUP_DIR / f"authelia/configuration.yml.p0-{ts}"
    cfg_new.write_text(out, encoding="utf-8")

    # Validate before touching the live container.
    validate = subprocess.run(
        ["docker", "run", "--rm", "-v", f"{cfg_new}:/config.yml:ro",
         "authelia/authelia:latest", "authelia", "validate-config", "--config", "/config.yml"],
        capture_output=True, text=True,
    )
    if validate.returncode != 0:
        print(validate.stdout[-2000:] + validate.stderr[-2000:], file=sys.stderr)
        raise RuntimeError("Authelia config validation failed; no changes applied")
    docker_cp_in(AUTHELIA_CONTAINER, cfg_new, AUTHELIA_PATH)
    subprocess.run(["docker", "restart", AUTHELIA_CONTAINER], check=True)
    print(f"Authelia group rules applied (backup: {cfg_backup})")

    # 2. NPM proxy_host advanced_config: prepend forward-auth to each P0 host.
    db_backup = BACKUP_DIR / f"npm/database.sqlite.before-p0-auth-{ts}"
    shutil.copy2(NPM_DB, db_backup)
    patch_script = BACKUP_DIR / f"npm/p0-advanced-config-{ts}.py"
    patch_script.write_text(
        "import sqlite3\n"
        "c=sqlite3.connect('/data/database.sqlite')\n"
        + "".join(
            "block='''" + NPM_BLOCK.format() + "'''\n"
            + "c.execute(\"UPDATE proxy_host SET advanced_config=? || COALESCE(advanced_config,'') "
            + "WHERE domain_names LIKE '%\\\"{0}\\\"%' AND is_deleted=0 AND "
            + "COALESCE(advanced_config,'') NOT LIKE '%Authelia forward-auth (P0 app web UI)%'\", "
            + "(block+'\\n\\n',))\n".format(host)
            for host in P0_HOSTS
        )
        + "c.commit()\nprint('patched')\n",
        encoding="utf-8",
    )
    subprocess.run(
        ["docker", "cp", str(patch_script), "nginx-proxy-manager:/tmp/p0-advanced-config.py"],
        check=True,
    )
    subprocess.run(
        ["docker", "exec", "nginx-proxy-manager", "python3", "/tmp/p0-advanced-config.py"],
        check=True,
    )
    subprocess.run(["docker", "restart", "nginx-proxy-manager"], check=True, capture_output=True)
    print(f"NPM forward-auth applied (backup: {db_backup})")

    # 3. Readiness checks.
    for _ in range(30):
        code = subprocess.run(
            ["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "http://127.0.0.1:19091/api/health"],
            capture_output=True, text=True,
        ).stdout.strip()
        if code == "200":
            print("Authelia health: 200")
            break
        time.sleep(2)
    else:
        raise RuntimeError("Authelia did not become healthy")
    conn = sqlite3.connect(f"file:{NPM_DB}?mode=ro", uri=True)
    try:
        for host in P0_HOSTS:
            row = conn.execute(
                "SELECT advanced_config FROM proxy_host WHERE domain_names LIKE ? AND is_deleted=0",
                ('%"' + host + '"%',),
            ).fetchone()
            ok = bool(row and "Authelia forward-auth (P0 app web UI)" in (row[0] or ""))
            print(f"  NPM {host}: forward-auth={'yes' if ok else 'NO'}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
