"""飞书频道上下线提醒（可开关）。

行为：
  1. QwenPaw 启动 → 等飞书 channel 进入 connected → 发在线提醒
  2. QwenPaw 正常关闭/重启（SIGTERM，容器 stop）→ shutdown hook 发下线提醒
  3. 运行中每 15 秒查询 channel 状态；连续 2 次非 connected（约 30 秒）→ 发下线
     恢复 connected → 发在线（仅当之前发过下线，避免刷屏）
  4. 同一状态不重复发；状态落盘到 state/channel_notifier.json，重启后不误发旧消息
  5. 开关与文案都在 config.json，改完即生效（每次发送前现读，不用重启）：
       "enabled": false → 启动不挂载、关闭不发送、监控线程不启动

为什么用飞书 OpenAPI 直发而不是走 channel 发送接口：
  频道断开时 channel 本身不可用，但 app_id/app_secret 换 tenant_access_token
  的 HTTP 通路与长连接无关，所以「频道已断」这条消息仍发得出去。

局限（外部 watchdog 才能覆盖）：
  kill -9 / OOM / 断电 → 进程没有任何收尾机会，下线消息发不出去。
  这种情况只能靠容器外的定时探活补发，本插件不假装能覆盖。
"""

import json
import os
import threading
import time

import requests
from fastapi import APIRouter, Body, Request, Response
from fastapi.responses import JSONResponse

PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_JSON = os.path.join(PLUGIN_DIR, "config.json")

API_PORT = os.environ.get("QWENPAW_PORT") or "8088"
API_BASE = "http://127.0.0.1:%s" % API_PORT
STATUS_API = API_BASE + "/api/config/channels/schemas"


def _workspace():
    """当前工作区目录：SDK 上下文 > 环境变量 > 约定目录扫描。"""
    try:
        from qwenpaw.config.context import get_current_workspace_dir

        directory = get_current_workspace_dir()
        if directory:
            return str(directory)
    except Exception:  # noqa: BLE001 - 早期加载阶段上下文可能尚未就绪
        pass
    for name in ("QWENPAW_WORKSPACE_DIR", "QWENPAW_WORKSPACE"):
        value = os.environ.get(name)
        if value:
            return value
    working = os.environ.get("QWENPAW_WORKING_DIR") or "/app/working"
    root = os.path.join(working, "workspaces")
    try:
        names = sorted(os.listdir(root))
    except OSError:
        names = []
    if "default" in names:
        return os.path.join(root, "default")
    for name in names:
        candidate = os.path.join(root, name)
        if os.path.isfile(os.path.join(candidate, "agent.json")):
            return candidate
    return os.path.join(root, "default")


def _state_json():
    return os.path.join(_workspace(), "state", "channel_notifier.json")


def _agent_json():
    return os.path.join(_workspace(), "agent.json")


def _dispatch_json():
    return os.path.join(_workspace(), "state", "last_dispatch.json")


def _log_file():
    return os.path.join(_workspace(), "state", "channel-notifier.log")

DEFAULTS = {
    "enabled": True,
    "channel": "feishu",
    # 以下凭据留空时，自动从工作区的 agent.json（channels.feishu）读取
    "feishu_app_id": "",
    "feishu_app_secret": "",
    # 收件人留空时，自动从 state/last_dispatch.json 取最近一次投递目标
    "receive_id_type": "open_id",
    "receive_id": "",
    "online_text": "QwenPaw已在线✅",
    "offline_text": "QwenPaw已下线❌",
    "probe_interval": 15,       # 秒
    "offline_confirm": 2,       # 连续几次才判定断开（15s × 2 ≈ 30s）
    "startup_wait_seconds": 120,
}

_lock = threading.Lock()


def _log(msg):
    line = "[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        print("[channel-status-notifier] " + msg)
    except Exception:
        pass
    try:
        with open(_log_file(), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _config():
    """每次现读 config.json，改 enabled 或文案无需重启。"""
    cfg = dict(DEFAULTS)
    raw = _load_json(CONFIG_JSON, {}) or {}
    if isinstance(raw, dict):
        cfg.update({k: v for k, v in raw.items() if v is not None})
    return cfg


def _enabled():
    return bool(_config().get("enabled"))


def _save_state(state):
    try:
        os.makedirs(os.path.dirname(_state_json()), exist_ok=True)
        tmp = _state_json() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.replace(tmp, _state_json())
    except OSError as e:
        _log(f"⚠️ 状态写入失败：{e}")


def _read_state():
    return _load_json(_state_json(), {}) or {}


def _feishu_credentials():
    """凭据：插件配置 > 环境变量 > 工作区 agent.json。"""
    cfg = _config()
    app_id = cfg.get("feishu_app_id") or os.environ.get("FEISHU_APP_ID")
    app_secret = cfg.get("feishu_app_secret") or os.environ.get("FEISHU_APP_SECRET")
    if app_id and app_secret:
        return app_id, app_secret
    raw = _load_json(_agent_json(), {}) or {}
    feishu = (raw.get("channels") or {}).get("feishu") or {}
    return feishu.get("app_id"), feishu.get("app_secret")


def _receive_identity():
    """收件人：优先 last_dispatch.json（cron/主动消息实际投递目标）。"""
    cfg = _config()
    if cfg.get("receive_id"):
        return cfg.get("receive_id_type") or "open_id", cfg.get("receive_id")
    dispatch = _load_json(_dispatch_json(), {}) or {}
    if dispatch.get("channel") == "feishu" and dispatch.get("user_id"):
        return "open_id", dispatch["user_id"]
    ids = _load_json(os.path.join(_workspace(), "feishu_receive_ids.json"), {}) or {}
    for value in ids.values():
        if isinstance(value, list) and len(value) == 2:
            return value[0], value[1]
    return None, None


_session = requests.Session()


def _send_feishu(text):
    app_id, app_secret = _feishu_credentials()
    id_type, receive_id = _receive_identity()
    if not (app_id and app_secret and receive_id):
        _log("⚠️ 缺凭据或收件人，跳过发送")
        return False
    try:
        r = _session.post(
            "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
            json={"app_id": app_id, "app_secret": app_secret},
            timeout=5,
        )
        token = (r.json() or {}).get("tenant_access_token")
        if not token:
            _log(f"⚠️ 取 token 失败：{r.status_code} {r.text[:200]}")
            return False
        r = _session.post(
            "https://open.feishu.cn/open-apis/im/v1/messages",
            params={"receive_id_type": id_type},
            headers={"Authorization": "Bearer " + token},
            json={
                "receive_id": receive_id,
                "msg_type": "text",
                "content": json.dumps({"text": text}, ensure_ascii=False),
            },
            timeout=5,
        )
        body = r.json() or {}
        if body.get("code") == 0:
            _log(f"✓ 已发送：{text}")
            return True
        _log(f"⚠️ 发送失败：{r.status_code} {r.text[:200]}")
        return False
    except Exception as e:  # noqa: BLE001 - 通知失败绝不能拖垮 app
        _log(f"⚠️ 发送异常：{e}")
        return False


def _probe_channel():
    """返回 'connected' / 其他状态字符串 / None（探测失败）。"""
    try:
        r = _session.get(STATUS_API, timeout=3)
        data = r.json() if r.status_code == 200 else {}
        channel = str(_config().get("channel") or "feishu")
        row = data.get(channel) if isinstance(data, dict) else None
        if isinstance(row, dict):
            return row.get("runtime_state")
    except Exception:
        return None
    return None


def _notify(kind):
    """kind: online / offline。同状态去重；开关关闭时不发送。"""
    cfg = _config()
    if not cfg.get("enabled", True):
        return
    with _lock:
        state = _read_state()
        if state.get("last_state") == kind:
            return
        text = cfg.get("online_text") if kind == "online" else cfg.get("offline_text")
        if _send_feishu(text):
            state["last_state"] = kind
            state["last_notified_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            _save_state(state)


def _wait_until_connected(deadline_seconds):
    deadline = time.time() + deadline_seconds
    while time.time() < deadline:
        if not _enabled():
            return False
        if _probe_channel() == "connected":
            return True
        time.sleep(2)
    return False


def _monitor_loop(crashed=False):
    cfg = _config()
    if not cfg.get("enabled", True):
        return
    if crashed:
        # 上次异常退出，下线消息当时发不出去，这里补发（HTTP API 不依赖长连接）
        _notify("offline")

    if not _wait_until_connected(int(cfg.get("startup_wait_seconds", 120))):
        if not _enabled():
            return
        _log(f"⚠️ 启动后 {cfg.get('startup_wait_seconds', 120)} 秒内飞书频道仍未 connected —— 发下线提醒")
        _notify("offline")
    else:
        _log("飞书频道已 connected")
        _notify("online")

    failures = 0
    while True:
        cfg = _config()
        if not cfg.get("enabled", True):
            _log("开关已关闭，监控线程退出")
            return
        time.sleep(int(cfg.get("probe_interval", 15)))
        status = _probe_channel()
        if status == "connected":
            failures = 0
            if _read_state().get("last_state") == "offline":
                _log("飞书频道已恢复")
                _notify("online")
            continue
        failures += 1
        _log(f"飞书频道状态={status!r}（连续 {failures} 次）")
        if failures >= int(cfg.get("offline_confirm", 2)):
            _notify("offline")
            failures = 0


def _plugin_status(plugin_id):
    try:
        r = _session.get(API_BASE + "/api/plugins", timeout=5)
        rows = r.json() if r.status_code == 200 else []
        for row in rows if isinstance(rows, list) else []:
            if row.get("id") == plugin_id:
                return row.get("status")
    except Exception as e:  # noqa: BLE001
        _log(f"⚠️ 查插件状态失败：{e}")
    return None


def _feishu_disabled_by_user():
    cfg = _load_json(_agent_json(), {}) or {}
    feishu = (cfg.get("channels") or {}).get("feishu") or {}
    return feishu.get("enabled") is False


def _enable_feishu_once():
    try:
        r = _session.post(
            API_BASE + "/api/plugins/feishu/enabled",
            json={"enabled": True},
            timeout=30,
        )
        body = r.json() if r.status_code < 500 else {}
        _log(f"飞书重载返回：{r.status_code} {str(body)[:160]}")
        return r.status_code == 200
    except Exception as e:  # noqa: BLE001
        _log(f"⚠️ 飞书重载异常：{e}")
        return False


def _feishu_guard_loop():
    """启动后盯一会儿飞书：DNS 竞态导致插件 failed 时自动重载。

    容器刚起时 open.feishu.cn 可能解析不了，飞书插件会直接被判 failed 且不重试。
    这里最多补两次，之后交给人工。
    """
    if _feishu_disabled_by_user():
        _log("飞书通道在配置里是关闭的，跳过自愈")
        return
    attempts = 0
    for i in range(6):
        time.sleep(15 if i == 0 else 30)
        if not _enabled():
            return
        status = _plugin_status(str(_config().get("channel") or "feishu"))
        if status == "active" and _probe_channel() == "connected":
            _log("飞书通道正常，自愈守护退出")
            return
        if status == "active":
            continue  # 还在连，再等一轮
        if attempts >= 2:
            _log(f"飞书自愈重载已达上限（status={status}），停止")
            return
        attempts += 1
        _log(f"飞书插件状态={status!r}，第 {attempts} 次重载")
        _enable_feishu_once()
    _log("飞书自愈窗口结束")


def startup_hook():
    try:
        if not _enabled():
            _log("开关已关闭（enabled=false），跳过启动提醒")
            return
        state = _read_state()
        # 上次记录是 online 却没走到 shutdown（kill -9 / OOM / 断电）——
        # 当时那条下线消息根本发不出去，现在补发；随后照常发在线提醒。
        crashed = state.get("last_state") == "online"
        _log("启动钩子触发，后台等待频道就绪")
        _ensure_monitor(crashed=crashed)
        _ensure_guard()
    except Exception as e:  # noqa: BLE001
        _log(f"⚠️ 启动钩子异常（已忽略）：{e}")


def shutdown_hook():
    """正常关闭/重启时发下线提醒。超时短，不拖慢关闭。"""
    try:
        cfg = _config()
        if not cfg.get("enabled", True):
            _log("开关已关闭（enabled=false），跳过关机提醒")
            return
        _log("关闭钩子触发，发送下线提醒")
        with _lock:
            state = _read_state()
            if state.get("last_state") == "offline":
                _log("已是 offline 状态，不重复发送")
                return
            if _send_feishu(cfg.get("offline_text")):
                state["last_state"] = "offline"
                state["clean_shutdown"] = True
                state["last_notified_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
                _save_state(state)
    except Exception as e:  # noqa: BLE001
        _log(f"⚠️ 关闭钩子异常（已忽略）：{e}")


# ── 设置接口（给控制台扩展页用） ─────────────────────────────────────────

router = APIRouter()


def _masked(cfg):
    return {
        "version": "1.3.0",
        "enabled": bool(cfg.get("enabled", True)),
        "online_text": cfg.get("online_text", ""),
        "offline_text": cfg.get("offline_text", ""),
        "probe_interval": cfg.get("probe_interval", 15),
        "offline_confirm": cfg.get("offline_confirm", 2),
        "startup_wait_seconds": cfg.get("startup_wait_seconds", 120),
        "last_state": _read_state().get("last_state"),
        "last_notified_at": _read_state().get("last_notified_at"),
        "log_file": _log_file(),
    }


def _cors(request: Request):
    """控制台可能跑在不同端口，PUT 会先发 OPTIONS 预检；这里显式放行。"""
    origin = request.headers.get("origin")
    headers = {
        "Access-Control-Allow-Methods": "GET, PUT, OPTIONS",
        "Access-Control-Allow-Headers": (
            request.headers.get("access-control-request-headers")
            or "Content-Type, Authorization, X-Agent-Id"
        ),
        "Access-Control-Max-Age": "600",
        "Vary": "Origin",
    }
    if origin:
        headers["Access-Control-Allow-Origin"] = origin
        headers["Access-Control-Allow-Credentials"] = "true"
    else:
        headers["Access-Control-Allow-Origin"] = "*"
    return headers


@router.options("/settings")
async def options_settings(request: Request):
    return Response(status_code=204, headers=_cors(request))


@router.get("/settings")
async def get_settings(request: Request):
    _log(
        "GET settings host=%s origin=%s client=%s"
        % (
            request.headers.get("host"),
            request.headers.get("origin"),
            request.client.host if request.client else "?",
        )
    )
    return JSONResponse(_masked(_config()), headers=_cors(request))


def _apply_settings(payload):
    """返回 (cfg, error_or_None)。PUT 与 GET 兜底接口共用。"""
    cfg = _config()
    enabled = payload.get("enabled")
    if enabled is not None:
        if isinstance(enabled, str):
            enabled = enabled.strip().lower() in ("1", "true", "yes", "on")
        cfg["enabled"] = bool(enabled)
    for key in ("online_text", "offline_text"):
        if key in payload and payload.get(key) is not None:
            value = str(payload.get(key) or "").strip()
            if not value:
                return None, f"{key} 不能为空"
            if len(value) > 200:
                return None, f"{key} 超过 200 字"
            cfg[key] = value
    try:
        probe = int(payload.get("probe_interval", cfg.get("probe_interval", 15)))
        cfg["probe_interval"] = max(5, min(300, probe))
        confirm = int(payload.get("offline_confirm", cfg.get("offline_confirm", 2)))
        cfg["offline_confirm"] = max(1, min(10, confirm))
        wait = int(payload.get("startup_wait_seconds", cfg.get("startup_wait_seconds", 120)))
        cfg["startup_wait_seconds"] = max(10, min(600, wait))
    except (TypeError, ValueError):
        return None, "数值字段格式不对"
    try:
        tmp = CONFIG_JSON + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_JSON)
    except OSError as e:
        return None, f"写入失败：{e}"
    _log("控制台更新设置：" + json.dumps(
        {k: cfg.get(k) for k in ("enabled", "online_text", "offline_text")},
        ensure_ascii=False,
    ))
    if cfg.get("enabled", True):
        _ensure_monitor()
    return cfg, None


@router.put("/settings")
async def update_settings(request: Request, payload: dict = Body(default={})):
    cors = _cors(request)
    cfg, error = _apply_settings(payload or {})
    if error:
        return JSONResponse({"error": error}, status_code=400, headers=cors)
    return JSONResponse(_masked(cfg), headers=cors)


@router.get("/settings/update")
async def update_settings_get(
    request: Request,
    enabled: str = None,
    online_text: str = None,
    offline_text: str = None,
):
    """GET 兜底写接口。

    有些反代/网关只放行 GET，PUT 会直接 405。查询参数是简单请求，不触发
    预检，也不依赖 PUT，能穿过这种环境。
    """
    payload = {}
    if enabled is not None:
        payload["enabled"] = enabled
    if online_text is not None:
        payload["online_text"] = online_text
    if offline_text is not None:
        payload["offline_text"] = offline_text
    cors = _cors(request)
    cfg, error = _apply_settings(payload)
    if error:
        return JSONResponse({"error": error}, status_code=400, headers=cors)
    return JSONResponse(_masked(cfg), headers=cors)


# ── 线程管理：开关打开时立即起监控，关闭时线程自己退出 ───────────────────

_monitor_thread = None
_guard_thread = None


def _ensure_guard():
    global _guard_thread
    if _guard_thread is not None and _guard_thread.is_alive():
        return
    _guard_thread = threading.Thread(
        target=_feishu_guard_loop,
        name="feishu-self-heal",
        daemon=True,
    )
    _guard_thread.start()


def _ensure_monitor(crashed=False):
    global _monitor_thread
    if _monitor_thread is not None and _monitor_thread.is_alive():
        return
    _monitor_thread = threading.Thread(
        target=_monitor_loop,
        kwargs={"crashed": crashed},
        name="channel-status-monitor",
        daemon=True,
    )
    _monitor_thread.start()


class ChannelStatusNotifierPlugin:
    def register(self, api):
        api.register_startup_hook(
            hook_name="channel_status_notifier_startup",
            callback=startup_hook,
            priority=45,
        )
        api.register_shutdown_hook(
            hook_name="channel_status_notifier_shutdown",
            callback=shutdown_hook,
            priority=10,
        )
        api.register_http_router(router, prefix="/channel-status-notifier")


plugin = ChannelStatusNotifierPlugin()