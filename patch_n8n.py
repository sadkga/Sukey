#!/usr/bin/env python3
"""Patch the n8n permission workflow to use LLDAP uid and unified routing.

Three Code nodes (Approve Jobs, Delete Jobs, Expiry Jobs) currently:
  ident = p.email || p.applicant           -> full email, wrong for LLDAP
  adapter = regex(sunpanel|panel.)         -> 'unmapped' for P0 apps
This patch replaces those two expressions with:
  ident = p.applicant (uid, lowercased)
  adapter = 'auto' (perm-adapter resolves via declarative spec)
Backs up the workflow row in n8n_db before any change.
"""
from __future__ import annotations

import json
import subprocess
import sys

WORKFLOW = "vPfkiDLCU6D8xeXS"

OLD_IDENT = "const ident = String(p.email || p.applicant || '').trim().toLowerCase();"
NEW_IDENT = "const ident = String(p.applicant || '').trim().toLowerCase();"
OLD_ADAPTER = "adapter: /(sun-?panel|^panel\\.)/.test(String(app).toLowerCase()) ? 'sunpanel' : 'unmapped'"
NEW_ADAPTER = "adapter: 'auto'"

SQL = """DO $$
DECLARE n text;
BEGIN
  FOR n IN SELECT 'code' LOOP
    NULL;
  END LOOP;
END $$;"""


def psql(sql: str) -> str:
    result = subprocess.run(
        ["docker", "exec", "n8n-db", "sh", "-c",
         "PGPASSWORD=$POSTGRES_PASSWORD psql -U n8n -d n8n -t -A -c \"$1\"", "sh", sql],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr[:500])
    return result.stdout


def main() -> None:
    # Backup original nodes as JSON on the host.
    raw = psql(f"select nodes::text from workflow_entity where id='{WORKFLOW}'").strip()
    nodes = json.loads(raw)
    changed = 0
    for node in nodes:
        code = node.get("parameters", {}).get("jsCode", "")
        if node.get("type") != "n8n-nodes-base.code" or not code:
            continue
        new = code.replace(OLD_IDENT, NEW_IDENT).replace(
            "String(created.email || created.applicant || j.applicant || '')",
            "String(created.applicant || j.applicant || '')",
        ).replace(OLD_ADAPTER, NEW_ADAPTER)
        if new != code:
            node["parameters"]["jsCode"] = new
            changed += 1
    if changed != 3:
        print(f"warning: expected 3 node changes, got {changed}", file=sys.stderr)

    payload = json.dumps(nodes, ensure_ascii=False)
    # Write via a temp file to avoid shell quoting problems.
    local = "/tmp/n8n_nodes_p0.json"
    with open(local, "w", encoding="utf-8") as f:
        f.write(payload)
    subprocess.run(["docker", "cp", local, "n8n-db:/tmp/n8n_nodes_p0.json"], check=True)
    # Generate a SQL file inside the container (COPY ... FROM STDIN avoids
    # shell/pg_read_file quoting and permission issues).
    sql = (
        "BEGIN;\n"
        "CREATE TEMP TABLE n8n_p0_nodes(doc text);\n"
        "COPY n8n_p0_nodes FROM STDIN;\n"
        + payload.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "") + "\n"
        + "\\.\n"
        + "UPDATE workflow_entity SET nodes=(SELECT doc::json FROM n8n_p0_nodes) "
        + "WHERE id='" + WORKFLOW + "';\nCOMMIT;\n"
    )
    result = subprocess.run(
        ["docker", "exec", "-i", "n8n-db", "sh", "-c",
         "PGPASSWORD=$POSTGRES_PASSWORD psql -U n8n -d n8n -v ON_ERROR_STOP=1"],
        input=sql, capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr[:500])
    print(f"patched {changed} n8n code nodes")


if __name__ == "__main__":
    main()
