# P1 实施验证（issue 8be78d49 · n8n / fastnote / clound）

## 变更
- LLDAP 新增 6 组：`app-{n8n,fastnote,clound}-{user,admin}`（现共 14 个 `app-*`）。
- Authelia 为 n8n / fastnote / clound 加 `subject: ['group:app-<key>-user']` + two_factor。
- NPM：n8n、fastnote 补 forward-auth（clound 原已有，未重复）。
- fastnote：与 P0 一致走 OIDC JIT —— `oidc.auto-register` true（含 providers.default），首次 SSO 登录自动建号；`user.register-is-enable` 保持 false（禁止本地自助注册）。只有被权限系统加入 `app-fastnote-user` 组的用户才能通过 Authelia 访问并触发 JIT。
- perm-adapter：P1 三应用入声明；clound 走 native_api，用密码库 `cloundreve Agent` 凭据经 `PUT /api/v4/admin/user` 建号；n8n 无凭据依赖，与 P0 一致。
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
After（最终）: register-is-enable: false（本地自助注册保持关闭）/ auto-register: true（OIDC JIT，含 providers.default）；OIDC start 302 跳转正常。
说明：与 P0 一致，账号在首次 SSO 登录时由应用自动创建；但只有被权限系统加入 `app-fastnote-user` 组的用户才能通过 Authelia 访问并触发 JIT，因此不构成开放自助注册。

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

## 限制与凭据说明
- clound 自动建号需 Cloudreve 管理员账号密码（写入 `CLOUDREVE_ADMIN_EMAIL`/`CLOUDREVE_ADMIN_PASSWORD`），当前返回 501 并说明缺口；现有管理员为用户 `sadkga@qq.com`。
- n8n 无凭据依赖：JIT 已默认开启，与 P0 一样只靠 `app-n8n-*` 授权组控制访问、回收退组；已删除早前的 `N8N_API_KEY` 角色同步代码。
- 未做浏览器端真实 SSO 登录回归（需人工 2FA）。
