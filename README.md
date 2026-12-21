# sub2api-guard

**Sub2API 账号智能巡检与降智守护（外挂容器版）**

这是一个完全独立于 Sub2API 主程序的轻量级守护服务，专为多账号池设计：

- **保持主程序原版不动**：不修改 Sub2API 任何代码，以后官方更新主程序直接升级即可。
- **不换 IP、不触发风控**：所有测活与测智商请求均交给 Sub2API 主程序自带的“单账号测试”接口发起，流量 100% 走每个账号原本绑定的代理节点与出口 IP。
- **错峰低频轮询**：每次只测 1 个账号（默认 30 分钟测 1 个，7 个账号约 3.5 小时一圈），省额度、防风控。
- **防背题 + 零裁判费用**：每次用随机种子生成 4 道轻量推理/指令遵循题，本地规则直接打分（0–100）。
- **三重异常检测 + 自动暂停调度**：
  - 限流 / 上游报错：零额度巡检发现异常状态或限流标记后，自动暂停调度。
  - 降速：单次测试耗时超过阈值，连续确认后自动暂停调度。
  - 降智：随机智商题得分低于及格线，连续确认后自动暂停调度。
- **保底安全阀**：最少保留指定数量的活跃账号（默认 2 个），避免上游整体波动时清空号池。
- **保留原有备注**：暂停时只在账号备注末尾更新 `[sub2api-guard] ...` 这一行，方便你打开主面板一眼看清原因，不覆盖你原本写的内容。
- **零外部依赖**：纯 Python 3.12 标准库实现，镜像极小，逻辑透明。

## 快速开始（部署在 192.168.1.53）

1. 复制 `.env.example` 为 `.env`，选择一种认证方式填写（**不要提交到 GitHub**）：
   - **方式 1（推荐）**：填写 `SUB2API_ADMIN_EMAIL` 和 `SUB2API_ADMIN_PASSWORD`，程序会在内网自动登录并自动续期，可直接调用主程序的单账号测智商接口。
   - **方式 2（可选）**：填写全站权限的 `SUB2API_ADMIN_API_KEY`。
2. 首次部署默认开启 `DRY_RUN=true`（**只测不暂停**），建议先试跑确认结果符合预期：
   ```bash
   docker compose up -d --build
   docker logs -f sub2api-guard
   ```
3. 手动指定测 1 个账号试跑（例如账号 ID 为 11）：
   ```bash
   docker compose run --rm sub2api-guard --account-id 11 --dry-run
   ```
4. 确认一切正常后，把 `.env` 里的 `DRY_RUN=true` 改成 `DRY_RUN=false`，再执行：
   ```bash
   docker compose up -d
   ```

## 常用配置说明

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `SUB2API_BASE_URL` | `http://sub2api:8080` | 与 Sub2API 同网络时走内网直连，不绕外网隧道 |
| `TARGET_PLATFORMS` | `openai` | 只巡检指定平台的账号（逗号分隔） |
| `CHECK_INTERVAL_SECONDS` | `1800` | 每次测 1 个账号的间隔秒数（1800 = 30 分钟） |
| `STATUS_SCAN_SECONDS` | `120` | 零额度巡检账号状态/限流标记的间隔秒数 |
| `SLOW_THRESHOLD_SECONDS` | `60` | 单次测试超过多少秒算降速 |
| `IQ_PASS_SCORE` | `75` | 随机智商题及格线（满分 100，4 题各 25 分） |
| `FAIL_STREAK_TO_PAUSE` | `2` | 连续不通过几次才真正暂停调度 |
| `MIN_ACTIVE_ACCOUNTS` | `2` | 号池最少保留几个正在调度的账号 |
| `AUTO_RECOVER` | `false` | 暂停后是否自动低频复测并恢复（false=等你手动打开） |
| `DRY_RUN` | `true` | 试跑模式（true=只记录不暂停） |

## 运行单元测试

```bash
python -m unittest discover -s tests -v
```
