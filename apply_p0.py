#!/usr/bin/env python3
"""Implement P0 app authorization from a declarative spec.

The spec (p0-authorization.yaml) declares the four requestable OIDC/JIT apps:
plane, vault, weknora, immich. This script:

1. Reads the LLDAP admin password from the password vault (BW_* injected by
   the DSH bitwarden plugin, or BITWARDEN_CLIENT_SECRET env). It NEVER reads a
   password from chat/context or logs it.
2. Logs in to the LLDAP HTTP API and creates the `app-<key>-user` /
   `app-<key>-admin` groups used by perm-adapter at approval time. Existing
   groups and memberships are preserved.
3. Prints the exact Authelia access_control rules and NPM forward-auth block
   that pair with those groups. Production Authelia/NPM config is not touched
   by this script: apply those via the printed patch after review.

Usage:
    BITWARDEN_CLIENT_SECRET=... python3 apply_p0.py --spec p0-authorization.yaml --apply
    python3 apply_p0.py --spec p0-authorization.yaml --print-patches
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

LLDAP_BASE = os.environ.get("LLDAP_BASE", "http://127.0.0.1:17170").rstrip("/")
SPEC_PATH = Path(__file__).with_name("p0-authorization.yaml")


def parse_spec(path: Path) -> dict:
    """Minimal YAML subset parser (no PyYAML dependency)."""
    data: dict = {"version": 1, "identity": {}, "apps": []}
    section = None
    app = None
    in_groups = False
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        text = line.strip()
        if indent == 0:
            key, _, val = text.partition(":")
            section = key
            if key == "version":
                data["version"] = int(val.strip())
            continue
        if section == "identity" and indent == 2:
            key, _, val = text.partition(":")
            data["identity"][key.strip()] = val.strip().strip('"\'')
            continue
        if section == "apps":
            if indent == 2 and text.startswith("- "):
                app = {}
                data["apps"].append(app)
                in_groups = False
                text = text[2:]
                key, _, val = text.partition(":")
                app[key.strip()] = val.strip().strip('"\'')
                continue
            if app is None:
                continue
            if indent == 4:
                key, _, val = text.partition(":")
                key, val = key.strip(), val.strip()
                if key == "required_groups" and val.startswith("["):
                    app[key] = [x.strip() for x in val.strip("[]").split(",") if x.strip()]
                    in_groups = False
                elif key == "group_map" and not val:
                    app[key] = {}
                    in_groups = True
                else:
                    app[key] = val.strip('"\'')
                    in_groups = False
                continue
            if indent == 6 and in_groups:
                key, _, val = text.partition(":")
                app.setdefault("group_map", {})[key.strip().strip('"\'')] = val.strip().strip('"\'')
    return data


def vault_secret() -> str:
    """Resolve the LLDAP admin password from Bitwarden-provided secrets only."""
    for name in ("BW_SECRET_LLDAP_ADMIN", "BITWARDEN_CLIENT_SECRET"):
        value = os.environ.get(name, "")
        if value:
            return value
    raise RuntimeError(
        "LLDAP admin credential not available. Set BW_SECRET_LLDAP_ADMIN "
        "(revealed value from the DSH Bitwarden plugin) or BITWARDEN_CLIENT_SECRET."
    )


def http_json(path: str, method: str = "GET", body=None, token: str | None = None):
    payload = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(LLDAP_BASE + path, data=payload, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode() or "{}"
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, {"raw": raw[:200]}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode() or "{}"
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {"raw": raw[:200]}


def login(user: str, password: str) -> str:
    status, reply = http_json("/api/auth/login", "POST", {"username": user, "password": password})
    token = (reply or {}).get("token") if isinstance(reply, dict) else None
    if status != 200 or not token:
        raise RuntimeError(f"LLDAP login failed: HTTP {status}")
    return str(token)


def graphql(token: str, query: str, variables: dict | None = None):
    status, reply = http_json("/api/graphql", "POST", {"query": query, "variables": variables or {}}, token)
    if status != 200 or not isinstance(reply, dict) or "errors" in reply:
        raise RuntimeError(f"LLDAP GraphQL failed: HTTP {status}: {str(reply)[:200]}")
    return reply


def ensure_groups(token: str, groups: list[str]) -> None:
    query = """query { groups { group_id display_name } }"""
    reply = graphql(token, query)
    current = {g["display_name"].lower(): g["group_id"] for g in reply["data"]["groups"]}
    for name in groups:
        if name.lower() in current:
            print(f"  group exists: {name}")
            continue
        mutation = (
            'mutation($name:String!){ createGroup(input:{display_name:$name}) { group_id } }'
        )
        graphql(token, mutation, {"name": name})
        print(f"  group created: {name}")


def authelia_rules(apps: list[dict]) -> str:
    lines = []
    for app in apps:
        rules = " OR ".join("group:" + g for g in app.get("required_groups", []))
        lines.append(
            "    - domain: {host}\n"
            "      policy: {policy}\n"
            "      subject: [{rules}]".format(
                host=app["host"], policy=app.get("authorization_policy", "two_factor"), rules=rules
            )
        )
    return "  rules:\n" + "\n".join(lines)


NPM_BLOCK = """# ===== Authelia forward-auth (P0 app web UI) =====
auth_request /internal/authelia/authrequest;
error_page 401 =302 https://auth.hserver.sadkga.cn/?rd=$scheme://$http_host$request_uri;

location = /internal/authelia/authrequest {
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
}"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path, default=SPEC_PATH)
    parser.add_argument("--apply", action="store_true", help="create LLDAP groups")
    parser.add_argument("--print-patches", action="store_true", help="print Authelia/NPM patches only")
    args = parser.parse_args()

    spec = parse_spec(args.spec)
    apps = spec["apps"]
    groups = sorted({g for app in apps for g in list(app.get("group_map", {}).values()) + app.get("required_groups", [])})
    print(f"P0 apps: {len(apps)}, required groups: {len(groups)}")
    for app in apps:
        print(f"  {app['key']}: {app['host']} ({app['account_model']}, {app['authorization_policy']})")

    if args.apply:
        user = spec["identity"].get("fallback_user", "admin")
        token = login(user, vault_secret())
        print("LLDAP login ok")
        ensure_groups(token, groups)
        print("LLDAP groups ready")
    else:
        print("(dry run: pass --apply to create LLDAP groups)")

    if args.print_patches or not args.apply:
        print("\n=== Authelia access_control rules ===")
        print(authelia_rules(apps))
        print("\n=== NPM advanced_config (add to each P0 proxy host) ===")
        print(NPM_BLOCK)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
