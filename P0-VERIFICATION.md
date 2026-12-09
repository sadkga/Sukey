# P0 实施验证报告（issue 8be78d49）

## 变更
- LLDAP 新建 8 个授权组：app-{plane,vault,weknora,immich}-{user,admin}。
- Authelia 对 4 个 P0 域名加 `subject: ['group:app-*-user']` + two_factor 规则。
- NPM 对 4 个 proxy host 加 auth_request forward-auth（保留 Plane 原 advanced_config）。
- perm-adapter 加声明式 P0 分派：`/provision` 授权进组、`/revoke` 退组；OIDC JIT 不建号。
- n8n 审批工作流三处 identity 改为 applicant(uid)、adapter 改 `auto`。

## Before / After（实际生产状态）

### LLDAP 组
Before: User, admins, lldap_admin, lldap_password_manager, lldap_strict_readonly（无 app-* 组）
After: 增加 app-immich-admin/user、app-plane-admin/user、app-vault-admin/user、app-weknora-admin/user

### Authelia ACL
Before: plane/vault/weknora/immich 默认 one_factor，无 subject 限制
After:
```
    - domain: plane.hserver.sadkga.cn
      policy: two_factor
      subject: ['group:app-plane-user']
    - domain: vault.hserver.sadkga.cn
      policy: two_factor
      subject: ['group:app-vault-user']
    - domain: weknora.hserver.sadkga.cn
      policy: two_factor
      subject: ['group:app-weknora-user']
    - domain: immich.hserver.sadkga.cn
      policy: two_factor
      subject: ['group:app-immich-user']
```

### NPM forward-auth
Before: 4 个域名 advanced_config 无 auth_request（Plane 仅有 AI 浮窗注入）
After: 4 个域名 advanced_config 均含 `auth_request /internal/authelia/authrequest;`

## 验证（真跑过）
- `python3 -m py_compile` 三个脚本 + 部署后的 adapter.py/adapter_p0.py：通过。
- LLDAP GraphQL 实测：以真实用户 yun 调 `/provision` -> 200 `action=grant`，memberships 增加 app-plane-user；调 `/revoke` -> 200 `action=revoke`，membership 恢复原状。
- Authelia `validate-config`：修改后配置校验通过；容器 `authelia` healthy，`/api/health`=200。
- NPM DB 只读查询：4 个 proxy host 均含 P0 forward-auth marker；`nginx-proxy-manager` 已重启，:81=200。
- n8n workflow 节点只读确认：Approve/Delete/Expiry 三处 `ident=p.applicant`、`adapter='auto'`。
- 四个应用根服务 1080/18090/8081/2283 均 200。

## 备份
- Authelia 原始配置：`/data/backups/authelia/configuration.yml.pre-p0-20261209-161924`
- NPM DB：`/data/backups/npm/database.sqlite.pre-p0-20261209-161924`
- n8n workflow_entity：`/data/backups/n8n/workflow_entity.before-p0-*.sql`

## 限制
- 未做真实用户浏览器 SSO 登录回归（需要人工账号与 2FA）；配置与 API 层已验证。
- lldap 容器显示 unhealthy（">
-1<" 探测，非本次引入），Authelia 启动检查确认 LDAP 连通并 Startup complete。
