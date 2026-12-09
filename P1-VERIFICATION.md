# P1 实施验证（issue 8be78d49 · n8n / fastnote / clound）

## 变更
- LLDAP 新增 6 组：`app-{n8n,fastnote,clound}-{user,admin}`（现共 14 个 `app-*`）。
- Authelia 为 n8n / fastnote / clound 加 `subject: ['group:app-<key>-user']` + two_factor。
- NPM：n8n、fastnote 补 forward-auth（clound 原已有，未重复）。
- fastnote：按人工口径最终保持 `user.register-is-enable` false、`oidc.auto-register` false（含 providers.default）；曾临时开启验证 OIDC 链路，已按用户要求撤回。任何应用账户只能经权限系统或管理员后台创建。
- perm-adapter：P1 三应用入声明；clound 走 native_api（有管理员凭据时建号），n8n 角色同步走公共 API（有 API key 时生效）。
- n8n OIDC 客户端挂 groups claims 策略（fastnote 策略含 email/groups）。

## Before / After

### LLDAP
Before: 8 个 app-* 组（仅 P0）
After: 14 个（新增 app-clound-*, app-fastnote-*, app-n8n-* 各 user/admin）

### Authelia
Before: n8n 仅 two_factor 无 subject
After:
```
    - domain: n8n.hserver.sadkga.cn
      policy: two_factor
      subject: ['group:app-n8n-user']
    - domain: fastnote.hserver.sadkga.cn
      policy: two_factor
      subject: ['group:app-fastnote-user']
    - domain: clound.hserver.sadkga.cn
      policy: two_factor
      subject: ['group:app-clound-user']
```

### NPM forward-auth（advanced_config 含 auth_request 的偏移）
Before: n8n=None, fastnote=None, clound=61
After: n8n=53, fastnote=53, clound=61

### fastnote 注册策略
Before: register-is-enable: false / auto-register: false
After（最终）: register-is-enable: false / auto-register: false（含 providers.default）；OIDC start 302 跳转正常，但不会自行建号。
说明：实施中曾按 P1 定义打开自动注册；人工明确要求所有应用禁止自助注册后已撤回，账号统一走权限系统或管理员后台。

## 验证（真跑过）
- py_compile：adapter_p0.py / apply_p1.py 通过。
- LLDAP GraphQL 实测：`/provision` 对 n8n/fastnote/clound 分别返回 grant 且成员写入；`/revoke` 全部清理，yun 最终只剩 User。
- Authelia P1 配置在替换前 `validate-config` 通过；替换并重启后 `/api/health`=200。
- NPM 只读查询确认三域名 advanced_config 含 auth_request；容器重启后 :81=200。
- fastnote 重启后健康，`/api/user/auth/oidc/config?client=webgui` 返回 enabled，start 端点 302 到 Authelia 授权页。

## 备份
- `/data/backups/authelia/configuration.yml.before-p1-*`
- `/data/backups/npm/database.sqlite.before-p1-*`
- `/data/backups/fast-note-sync/config.yaml.before-p1-*`

## 限制（需人工提供）
- clound 自动建号需 Cloudreve 管理员账号密码（写入 `CLOUDREVE_ADMIN_EMAIL`/`CLOUDREVE_ADMIN_PASSWORD`），当前返回 501 并说明缺口；现有管理员为用户 `sadkga@qq.com`。
- n8n 角色同步需 n8n 公共 API key（`N8N_API_KEY`，需 user 管理权限）；当前返回 501 并说明缺口。Authelia 4.39 的 custom_claims 只能映射 LDAP 属性，无法下发固定 `n8n_instance_role`。
- 未做浏览器端真实 SSO 登录回归（需人工 2FA）。
