#!/usr/bin/env python3
"""Wire adapter_p0.py into the deployed perm-adapter and restart it.

Idempotent. Adds:
  - /data/apps/perm-adapter/adapter_p0.py (module copy)
  - import + P0 dispatch at the top of do_provision()/do_revoke()
  - LLDAP_BASE env (non-secret) in secret.env
  - second --env-file (LLDAP's own env, so no secret is duplicated) and a
    network connection so `lldap:17170` resolves inside the adapter container
"""
from __future__ import annotations

import shutil
from pathlib import Path

SRC = Path(__file__).with_name("adapter_p0.py")
APP = Path("/data/apps/perm-adapter")
ADAPTER = APP / "adapter.py"
RUN = APP / "run.sh"
SECRET_ENV = APP / "secret.env"
MODULE = APP / "adapter_p0.py"

PROVISION_MARK = "# --- P0 declarative dispatch (OIDC JIT + group authorization) ---"
PROVISION_CODE = '''    # --- P0 declarative dispatch (OIDC JIT + group authorization) ---
    try:
        import adapter_p0
        key, spec = adapter_p0.resolve_app(app)
        if key:
            result = adapter_p0.authorize(app, username, role, revoke=False)
            # Native-API apps (clound) also need an account created in the app.
            if result[0] == 200 and spec.get("account_model") == "native_api" and not getattr(adapter_p0, "_skip_create", False):
                acct_code, acct = adapter_p0.cloudreve_provision(email or (username + "@sadkga.cn"), username)
                if acct_code == 200:
                    result[1]["account"] = acct
                elif acct_code == 501:
                    result[1]["account_warning"] = acct.get("error")
                else:
                    return acct_code, {"ok": False, "error": "authorization ok but app account creation failed: %s" % str(acct)[:200]}
            return result
    except Exception as exc:
        return 502, {"ok": False, "error": "P0 authorization failed: %s" % str(exc)[:200]}
'''

REVOKE_CODE = '''    # --- P0 declarative dispatch (revoke group authorization) ---
    try:
        import adapter_p0
        key, spec = adapter_p0.resolve_app(app)
        if key:
            return adapter_p0.authorize(app, username, "普通用户", revoke=True)
    except Exception as exc:
        return 502, {"ok": False, "error": "P0 authorization revoke failed: %s" % str(exc)[:200]}
'''


def main() -> None:
    shutil.copy2(SRC, MODULE)
    text = ADAPTER.read_text(encoding="utf-8")

    if PROVISION_MARK not in text:
        needle = "def do_provision(app, username, email, role, purpose):\n"
        assert needle in text, "do_provision signature not found"
        text = text.replace(needle, needle + PROVISION_CODE, 1)

    revoke_mark = "    # --- P0 declarative dispatch (revoke group authorization) ---"
    if revoke_mark not in text:
        needle = "def do_revoke(app, username):\n"
        assert needle in text, "do_revoke signature not found"
        text = text.replace(needle, needle + REVOKE_CODE, 1)

    ADAPTER.write_text(text, encoding="utf-8")

    env = SECRET_ENV.read_text(encoding="utf-8")
    if "LLDAP_BASE=" not in env:
        env = env.rstrip("\n") + "\nLLDAP_BASE=http://lldap:17170\n"
        SECRET_ENV.write_text(env, encoding="utf-8")

    run = RUN.read_text(encoding="utf-8")
    if "--env-file /data/apps/lldap/.env" not in run:
        run = run.replace(
            "  --env-file /data/apps/perm-adapter/secret.env \\\n",
            "  --env-file /data/apps/perm-adapter/secret.env \\\n"
            "  --env-file /data/apps/lldap/.env \\\n",
        )
    if "-v /data/apps/perm-adapter/adapter.py:/app/adapter.py:ro \\\n" in run and "adapter_p0.py" not in run:
        run = run.replace(
            "  -v /data/apps/perm-adapter/adapter.py:/app/adapter.py:ro \\\n",
            "  -v /data/apps/perm-adapter/adapter.py:/app/adapter.py:ro \\\n"
            "  -v /data/apps/perm-adapter/adapter_p0.py:/app/adapter_p0.py:ro \\\n",
        )
    if "authelia_default" not in run:
        run = run.replace(
            'docker network connect sun-panel_default "$NAME" 2>/dev/null || true\n',
            'docker network connect sun-panel_default "$NAME" 2>/dev/null || true\n'
            'docker network connect authelia_default "$NAME" 2>/dev/null || true\n',
        )
    RUN.write_text(run, encoding="utf-8")
    print("adapter integration written")


if __name__ == "__main__":
    main()
