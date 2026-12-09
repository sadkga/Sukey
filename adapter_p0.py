#!/usr/bin/env python3
"""P0 declarative group-authorization extension for perm-adapter.

Drop-in module imported by adapter.py. It owns the four P0 OIDC/JIT apps:
plane, vault, weknora, immich. No account is created by this module (OIDC
JIT does that on first login); it only grants/revokes LLDAP group membership
at approval/expiry time. Access-tier gate rejects all non-requestable apps.

LLDAP credentials come from BW_SECRET_LLDAP_ADMIN / LLDAP_LDAP_USER_PASS in
the adapter's secret.env -- never from source or chat context.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

SPEC = {
    "plane": {
        "host": "plane.hserver.sadkga.cn",
        "access_tier": "requestable",
        "account_model": "oidc",
        "auto_provision": True,
        "group_map": {"普通用户": "app-plane-user", "管理员": "app-plane-admin"},
    },
    "vault": {
        "host": "vault.hserver.sadkga.cn",
        "access_tier": "requestable",
        "account_model": "oidc",
        "auto_provision": True,
        "group_map": {"普通用户": "app-vault-user", "管理员": "app-vault-admin"},
    },
    "weknora": {
        "host": "weknora.hserver.sadkga.cn",
        "access_tier": "requestable",
        "account_model": "oidc",
        "auto_provision": True,
        "group_map": {"普通用户": "app-weknora-user", "管理员": "app-weknora-admin"},
    },
    "n8n": {
        "host": "n8n.hserver.sadkga.cn",
        "access_tier": "requestable",
        "account_model": "oidc",
        "auto_provision": True,
        "group_map": {"普通用户": "app-n8n-user", "管理员": "app-n8n-admin"},
    },
    "fastnote": {
        "host": "fastnote.hserver.sadkga.cn",
        "access_tier": "requestable",
        "account_model": "oidc",
        "auto_provision": True,
        "group_map": {"普通用户": "app-fastnote-user", "管理员": "app-fastnote-admin"},
    },
    "clound": {
        "host": "clound.hserver.sadkga.cn",
        "access_tier": "requestable",
        "account_model": "native_api",
        "auto_provision": False,
        "group_map": {"普通用户": "app-clound-user", "管理员": "app-clound-admin"},
    },
    "immich": {
        "host": "immich.hserver.sadkga.cn",
        "access_tier": "requestable",
        "account_model": "oidc",
        "auto_provision": True,
        "group_map": {"普通用户": "app-immich-user", "管理员": "app-immich-admin"},
    },
}


def resolve_app(app: str) -> tuple[str, dict] | tuple[None, None]:
    """Resolve a host/name to (key, spec); None means not managed by P0."""
    key = str(app or "").strip().lower()
    if "@" in key or "." in key:
        key = key.split("@")[0].split(".")[0]
    return (key, SPEC[key]) if key in SPEC else (None, None)


def lldap_base() -> str:
    return os.environ.get("LLDAP_BASE", "http://lldap:17170").rstrip("/")


def lldap_login() -> str:
    user = os.environ.get("LLDAP_ADMIN_USER", "admin")
    password = os.environ.get("BW_SECRET_LLDAP_ADMIN") or os.environ.get("LLDAP_LDAP_USER_PASS", "")
    if not password:
        raise RuntimeError("LLDAP admin credential unavailable")
    body = json.dumps({"username": user, "password": password}).encode()
    req = urllib.request.Request(lldap_base() + "/auth/simple/login", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        token = (json.loads(r.read().decode() or "{}")).get("token")
    if not token:
        raise RuntimeError("LLDAP login returned no token")
    return str(token)


def graphql(token: str, query: str, variables: dict | None = None) -> dict:
    body = json.dumps({"query": query, "variables": variables or {}}).encode()
    req = urllib.request.Request(lldap_base() + "/api/graphql", data=body,
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=10) as r:
        reply = json.loads(r.read().decode() or "{}")
    if "errors" in reply:
        raise RuntimeError("LLDAP GraphQL: " + str(reply["errors"])[:200])
    return reply


def group_ids(token: str) -> dict[str, int]:
    reply = graphql(token, "query { groups { id displayName } }")
    return {g["displayName"]: g["id"] for g in reply["data"]["groups"]}


def member_ids(token: str, username: str) -> set[int]:
    """Return group IDs the user currently belongs to (read-only)."""
    reply = graphql(
        token,
        "query($u:String!){ user(userId:$u){ groups { id } } }",
        {"u": username},
    )
    user = (reply.get("data") or {}).get("user") or {}
    return {g["id"] for g in (user.get("groups") or [])}


def set_membership(token: str, username: str, group: str, add: bool) -> None:
    groups = group_ids(token)
    gid = groups.get(group)
    if gid is None:
        raise RuntimeError("LLDAP group missing: " + group)
    mutation = (
        "mutation($u:String!,$g:Int!){ addUserToGroup(userId:$u,groupId:$g){ __typename } }"
        if add else
        "mutation($u:String!,$g:Int!){ removeUserFromGroup(userId:$u,groupId:$g){ __typename } }"
    )
    graphql(token, mutation, {"u": username, "g": gid})


def authorize(app: str, username: str, role: str = "普通用户", *, revoke: bool = False) -> tuple[int, dict]:
    """Grant (or revoke) the LLDAP authorization group for a P0 app."""
    key, spec = resolve_app(app)
    if not spec:
        return 404, {"ok": False, "error": "app not managed by P0: %s" % app}
    if spec["access_tier"] != "requestable":
        return 403, {"ok": False, "error": "access tier not requestable"}
    if not username or "@" in username or " " in username:
        return 400, {"ok": False, "error": "username must be an LLDAP uid"}
    base_group = spec["group_map"]["普通用户"]
    admin_group = spec["group_map"].get("管理员")
    all_groups = list(dict.fromkeys(
        [base_group] + ([admin_group] if admin_group else [])
    ))
    if revoke:
        # Revocation must clear every authorization group for this app.
        groups = all_groups
    else:
        # Authelia gates on the *-user group, so an admin holds both groups.
        groups = [base_group]
        if str(role) == "管理员" and admin_group and admin_group != base_group:
            groups.append(admin_group)
    add = not revoke
    try:
        token = lldap_login()
        ids = group_ids(token)
        current = member_ids(token, username)
        for group in groups:
            gid = ids.get(group)
            if gid is None:
                raise RuntimeError("LLDAP group missing: " + group)
            # LLDAP membership mutations are not idempotent; skip no-ops.
            if (add and gid in current) or (not add and gid not in current):
                continue
            set_membership(token, username, group, add=add)
    except Exception as exc:
        return 502, {"ok": False, "error": "LLDAP membership update failed: %s" % str(exc)[:200]}
    if not revoke:
        # Clean up the admin group when re-granting as a normal user.
        if not revoke and admin_group and admin_group not in groups:
            try:
                set_membership(token, username, admin_group, add=False)
            except Exception:
                pass
    return 200, {"ok": True, "app": key, "host": spec["host"], "username": username,
                 "groups": groups, "action": "revoke" if revoke else "grant",
                 "account_created": False, "account_model": "oidc_jit"}


CLOUDREVE_BASE = os.environ.get("CLOUDREVE_BASE", "http://1Panel-cloudreve-NJD9:5212").rstrip("/")
CLOUDREVE_ADMIN_EMAIL = os.environ.get("CLOUDREVE_ADMIN_EMAIL", "")
CLOUDREVE_ADMIN_PASSWORD = os.environ.get("CLOUDREVE_ADMIN_PASSWORD", "")


def _cr_http(path: str, body: dict, token: str = "") -> tuple[int, dict]:
    import urllib.error
    payload = json.dumps(body).encode()
    req = urllib.request.Request(CLOUDREVE_BASE + path, data=payload, method="POST")
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read().decode() or "{}"
            return r.status, json.loads(raw)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode() or "{}"
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {"raw": raw[:200]}


def cloudreve_provision(email: str, nickname: str, group_id: int = 2) -> tuple[int, dict]:
    """Create a Cloudreve v4 user through its admin API.

    Requires CLOUDREVE_ADMIN_EMAIL / CLOUDREVE_ADMIN_PASSWORD (Cloudreve admin
    account). Without them the call reports the missing prerequisite instead of
    guessing a password or writing the user table directly.
    """
    if not (CLOUDREVE_ADMIN_EMAIL and CLOUDREVE_ADMIN_PASSWORD):
        return 501, {"ok": False, "error": "cloudreve admin credential not configured "
                      "(set CLOUDREVE_ADMIN_EMAIL/CLOUDREVE_ADMIN_PASSWORD)"}
    st, login = _cr_http("/api/v4/session/token", {"email": CLOUDREVE_ADMIN_EMAIL,
                                                  "password": CLOUDREVE_ADMIN_PASSWORD})
    token = (login.get("data") or {}).get("token") if isinstance(login, dict) else None
    if st != 200 or not token:
        return 502, {"ok": False, "error": "cloudreve admin login failed: HTTP %s" % st}
    st, created = _cr_http("/api/v4/admin/user", {"email": email, "nick": nickname,
                                                  "group_id": group_id}, token)
    if st != 200 or (created.get("code") not in (0, None)):
        return 502, {"ok": False, "error": "cloudreve create failed: %s" % str(created)[:160]}
    return 200, {"ok": True, "created": True, "email": email}


# ---------------- n8n role synchronization ----------------
# Authelia 4.39.28 only maps LDAP attributes into custom claims and has no
# attribute holding an n8n role, so SSO cannot deliver `n8n_instance_role`.
# Roles are therefore set through n8n's public API when an owner API key with
# the `user:manage` scope is configured. Without it the adapter reports the
# missing prerequisite instead of writing the user table directly.
N8N_BASE = os.environ.get("N8N_BASE", "http://n8n:5678").rstrip("/")
N8N_API_KEY = os.environ.get("N8N_API_KEY", "")


def _n8n_http(path: str, method: str = "GET", body: dict | None = None) -> tuple[int, dict]:
    import urllib.error
    payload = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(N8N_BASE + path, data=payload, method=method)
    req.add_header("X-N8N-API-KEY", N8N_API_KEY)
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode() or "{}"
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {"raw": raw[:200]}


def n8n_set_role(email: str, role: str) -> tuple[int, dict]:
    """Set an n8n instance role from the permission role label."""
    if not N8N_API_KEY:
        return 501, {"ok": False, "error": "N8N_API_KEY not configured; "
                      "create an n8n owner API key with user management scope"}
    slug = "global:admin" if str(role).strip() == "管理员" else "global:member"
    st, listing = _n8n_http("/api/v1/users?limit=250")
    if st != 200:
        return 502, {"ok": False, "error": "n8n user listing failed: HTTP %s" % st}
    users = (listing.get("data") or []) if isinstance(listing, dict) else []
    match = next((u for u in users if str(u.get("email", "")).lower() == email.lower()), None)
    if not match:
        return 404, {"ok": False, "error": "n8n user not found (must sign in via SSO once): %s" % email}
    st, out = _n8n_http("/api/v1/users/%s/role" % match.get("id"), "PATCH", {"newRoleName": slug})
    if st != 200:
        return 502, {"ok": False, "error": "n8n role update failed: HTTP %s %s" % (st, str(out)[:140])}
    return 200, {"ok": True, "email": email, "role": slug}
