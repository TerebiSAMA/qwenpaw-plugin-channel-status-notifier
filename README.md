# 频道上下线提醒 / Channel Status Notifier

QwenPaw 进程上下线时，给你的 IM 发一条提醒。

- 启动并连上频道 → `🟢 已上线，可以开聊啦~`
- 正常关闭 / 重启 → `🔴 已离线，暂时无法继续对话。`
- 运行中掉线（连续 N 次探测非 connected）→ 发下线；恢复 → 发上线
- 异常退出（kill -9 / OOM / 断电）→ 进程没有收尾机会，下次启动先补发下线

## 为什么能发出去

消息走 IM 的 HTTP OpenAPI 直发，不经过频道长连接。频道断了、插件挂了，这条“我已经掉线”的消息反而更发得出去。

当前发送实现针对**飞书（Feishu / Lark）**：`tenant_access_token` + `POST /open-apis/im/v1/messages`。

## 安装

控制台 → 插件市场搜索安装，或：

```sh
qwenpaw plugins install /path/to/channel-status-notifier.zip
```

装好后重启 QwenPaw，控制台 **设置 → 频道** 页顶部会出现开关卡片。

## 配置

配置在插件目录的 `config.json`，每次发送前现读，改完即生效，无需重启。

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | `true` | 总开关；关闭时不挂监控线程、不发消息 |
| `channel` | `feishu` | 探测哪个频道的 `runtime_state` |
| `online_text` / `offline_text` | 见上 | 两段文案 |
| `probe_interval` | `15` | 探测间隔（秒） |
| `offline_confirm` | `2` | 连续几次非 connected 才判下线（≈30 秒抖动过滤） |
| `startup_wait_seconds` | `120` | 启动后等频道就绪的上限 |
| `feishu_app_id` / `feishu_app_secret` | 空 | 留空则自动读工作区 `agent.json` 的 `channels.feishu` |
| `receive_id` / `receive_id_type` | 空 / `open_id` | 留空则自动读 `state/last_dispatch.json` 的最近投递目标 |

凭据留空即可开箱工作：绝大多数情况下 `agent.json` 里已经有飞书 app 凭据，而 `last_dispatch.json` 记录着最近一次给你发消息的 open_id。

## 已知边界

- `kill -9`、OOM、断电：进程没有收尾机会，下线消息当场发不出，只能下次启动补发。要监控“再也不回来”需要容器外的探活，本插件不假装能覆盖。
- 发送路径目前只有飞书。其他 IM 需要补一个对应的 OpenAPI 发送函数。
- 启动时若频道插件处于 `failed`（常见于容器刚起、DNS 未就绪），插件会尝试重载最多 2 次。

## 日志

`<workspace>/state/channel-notifier.log`

---

# Channel Status Notifier

Sends you an IM message when QwenPaw goes down and when it comes back.

- Startup + channel connected → `🟢 online` message
- Normal shutdown / restart → `🔴 offline` message
- Runtime disconnect (N consecutive failed probes) → offline; recovery → online
- Hard crash (kill -9 / OOM / power loss) → no chance to send; the next startup补 sends the missed offline notice

Messages are sent through the IM **HTTP OpenAPI**, not the channel's long connection — so the "I'm offline" notice can still go out when that connection is down.

Sending is currently implemented for **Feishu / Lark** (`tenant_access_token` + `POST /open-apis/im/v1/messages`).

## Configuration

`config.json` in the plugin directory, re-read on every send (no restart needed). Credentials and recipient can be left empty: they are auto-detected from the workspace `agent.json` (`channels.feishu`) and `state/last_dispatch.json`.

See the Chinese table above for the full field list.