# sub2api-guard

**Sub2API 账号测智商与智能巡检面板（外挂容器版）**

- **保持 Sub2API 主程序原版不变**：不改主程序任何代码，以后官方更新直接拉新版。
- **题目与模型由上游 GitHub 维护**：直接集成 **[HoneyMeta/ccfingerprint](https://github.com/HoneyMeta/ccfingerprint)**（`ccfp iq`），不需要自己出题或维护模型列表；面板里提供 **“更新上游题库”** 按钮。
- **100% 不换出口 IP**：测任何账号时，通过专用隔离分组 `guard-probe` 经由 Sub2API 正式网关定向发起请求，出口节点与该账号平时正常对话完全一致。
- **主力号池 + 冷却降智号都能测**：
  - 活跃分组（主力号池）：错峰自动轮询测智商，连续不通过自动暂停调度并保留原备注。
  - 停用分组（冷却中的降智号）：不混入正式流量，也能在网页小面板里一键 **“立即测智商”** 或 **“检测全部冷却号”**，马上知道哪些已经恢复、哪些还在降智。
- **内置极简中文网页小面板**：默认监听 `http://192.168.1.53:8090`，可查看得分、耗时、最近结论、一键测智商、一键暂停/恢复、一键更新上游题库。

## 快速开始（部署在 192.168.1.53）

1. 复制 `.env.example` 为 `.env`，填入 `SUB2API_ADMIN_EMAIL` 和 `SUB2API_ADMIN_PASSWORD`（或全站权限 `SUB2API_ADMIN_API_KEY`）。
2. 启动容器：
   ```bash
   docker compose up -d --build
   ```
3. 浏览器打开 `http://192.168.1.53:8090` 即可使用中文小面板。
4. 首次运行默认 `DRY_RUN=true`（**只测不暂停**）。确认得分和耗时准确后，把 `.env` 里的 `DRY_RUN=true` 改为 `DRY_RUN=false` 并执行 `docker compose up -d` 即可正式开启自动暂停。

## 运行单元测试

```bash
python -m unittest discover -s tests -v
```
