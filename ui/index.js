/**
 * 上下线提醒 — 控制台【频道】页内嵌设置卡
 * 插件：channel-status-notifier
 *
 * 后端：
 *   GET /api/channel-status-notifier/settings
 *   GET /api/channel-status-notifier/settings/update?enabled=…&online_text=…&offline_text=…
 *
 * 挂载：route.wrap("core.channels")，插在频道页顶部。
 * 视觉对齐控制台原生「运行配置」：白底描边卡片、左标签右控件、次要文字弱化。
 */
(function () {
  "use strict";

  if (!window.QwenPaw || !window.QwenPaw.host) {
    console.error("[channel-status-notifier] QwenPaw host SDK 未就绪");
    return;
  }

  var QP = window.QwenPaw;
  var React = QP.host.React;
  var h = React.createElement;
  var antd = QP.host.antd || {};
  var Card = antd.Card;
  var Switch = antd.Switch;
  var Input = antd.Input;
  var Button = antd.Button;
  var Space = antd.Space;
  var Alert = antd.Alert;
  var Tag = antd.Tag;
  var Divider = antd.Divider;
  var Typography = antd.Typography;
  var Text = Typography ? Typography.Text : "span";

  var PLUGIN_ID = "channel-status-notifier";
  var API_PATH = "/channel-status-notifier/settings";

  function apiUrl() {
    if (QP.host.getApiUrl) {
      try { return QP.host.getApiUrl(API_PATH); } catch (e) { /* fall through */ }
    }
    return "/api" + API_PATH;
  }

  // 不用 host.fetch：宿主包装会再拼一次基址，导致 /api/api/…。
  function rawFetch(url, options) {
    var opts = Object.assign({}, options || {});
    var headers = Object.assign({}, opts.headers || {});
    try {
      var token = QP.host.getApiToken && QP.host.getApiToken();
      if (token) headers.Authorization = "Bearer " + token;
    } catch (e) { /* ignore */ }
    opts.headers = headers;
    return window.fetch(url, opts);
  }

  function readJson(resp, label, url) {
    return resp.json()
      .catch(function () { return {}; })
      .then(function (data) {
        if (!resp.ok) {
          throw new Error(
            (data && data.error) || ("HTTP " + resp.status + " · " + label + " " + url)
          );
        }
        return data;
      });
  }

  function toast(text, type) {
    if (antd.message && antd.message[type || "success"]) {
      antd.message[type || "success"](text);
    }
  }

  function fmtTime(value) {
    if (!value) return "—";
    var d = new Date(value);
    return isNaN(d.getTime()) ? value : d.toLocaleString();
  }

  function SettingsCard() {
    var loadingState = React.useState(true);
    var loading = loadingState[0];
    var setLoading = loadingState[1];

    var errState = React.useState("");
    var err = errState[0];
    var setErr = errState[1];

    var dataState = React.useState(null);
    var data = dataState[0];
    var setData = dataState[1];

    var enabledState = React.useState(false);
    var enabled = enabledState[0];
    var setEnabled = enabledState[1];

    var onlineState = React.useState("");
    var onlineText = onlineState[0];
    var setOnlineText = onlineState[1];

    var offlineState = React.useState("");
    var offlineText = offlineState[0];
    var setOfflineText = offlineState[1];

    var savingState = React.useState(false);
    var saving = savingState[0];
    var setSaving = savingState[1];

    function apply(next) {
      setData(next);
      setEnabled(!!next.enabled);
      setOnlineText(next.online_text || "");
      setOfflineText(next.offline_text || "");
    }

    function load() {
      setLoading(true);
      setErr("");
      var url = apiUrl();
      rawFetch(url, { method: "GET" })
        .then(function (resp) { return readJson(resp, "GET", url); })
        .then(apply)
        .catch(function (e) { setErr(String(e.message || e)); })
        .then(function () { setLoading(false); });
    }

    React.useEffect(load, []);

    function save(body, okText) {
      setSaving(true);
      setErr("");
      var params = [];
      Object.keys(body).forEach(function (key) {
        if (body[key] === undefined || body[key] === null) return;
        params.push(encodeURIComponent(key) + "=" + encodeURIComponent(body[key]));
      });
      var url = apiUrl() + "/update" + (params.length ? "?" + params.join("&") : "");
      // GET + 查询参数：简单请求，不触发预检，也不依赖 PUT
      rawFetch(url, { method: "GET" })
        .then(function (resp) { return readJson(resp, "GET", url); })
        .then(function (next) {
          apply(next);
          toast(okText);
        })
        .catch(function (e) {
          setErr(String(e.message || e));
          toast("保存失败：" + String(e.message || e), "error");
        })
        .then(function () { setSaving(false); });
    }

    var lastState = data && data.last_state;
    var stateTag = lastState === "online"
      ? h(Tag, { color: "success" }, "在线")
      : lastState === "offline"
      ? h(Tag, { color: "error" }, "离线")
      : h(Tag, null, "无记录");

    var labelStyle = {
      // 不写死颜色：交给 Typography.Text type="secondary" 跟随主题
      display: "inline-block",
      minWidth: 72,
    };
    var rowStyle = {
      display: "flex",
      alignItems: "center",
      gap: 12,
      marginBottom: 16,
    };

    var body = null;
    if (loading) {
      body = h(Text, { type: "secondary" }, "读取中…");
    } else {
      body = h(
        React.Fragment,
        null,
        err ? h(Alert, {
          type: "error",
          showIcon: true,
          style: { marginBottom: 16 },
          message: err,
        }) : null,

        h("div", { style: rowStyle },
          h(Text, { type: "secondary", style: labelStyle }, "在线文案"),
          h(Input, {
            value: onlineText,
            maxLength: 200,
            style: { flex: 1, maxWidth: 360 },
            onChange: function (e) { setOnlineText(e.target.value); },
          })
        ),

        h("div", { style: rowStyle },
          h(Text, { type: "secondary", style: labelStyle }, "下线文案"),
          h(Input, {
            value: offlineText,
            maxLength: 200,
            style: { flex: 1, maxWidth: 360 },
            onChange: function (e) { setOfflineText(e.target.value); },
          })
        ),

        h(Divider, { style: { margin: "4px 0 16px" } }),

        h("div", { style: { display: "flex", alignItems: "center", gap: 12 } },
          h(Button, {
            // 不指定 color/style：type="primary" 直接取控制台当前主题色
            type: "primary",
            loading: saving,
            onClick: function () {
              save({ enabled: enabled, online_text: onlineText, offline_text: offlineText },
                "设置已保存");
            },
          }, "保存"),
          h(Button, { onClick: load }, "重置"),
          h(Text, { type: "secondary", style: { fontSize: 12 } },
            "最近通知：" + fmtTime(data && data.last_notified_at))
        )
      );
    }

    return h(
      Card,
      {
        size: "small",
        style: { marginBottom: 16, borderRadius: 12 },
        title: h(Text, { strong: true }, "上下线提醒"),
        extra: h(Space, { size: 8 },
          stateTag,
          h(Switch, {
            checked: enabled,
            loading: saving,
            onChange: function (checked) {
              setEnabled(checked);
              save({ enabled: checked }, checked ? "已启用提醒" : "已关闭提醒");
            },
          })
        ),
      },
      body
    );
  }

  function withCard(Inner) {
    return function ChannelStatusNotifierWrapped(props) {
      return h(React.Fragment, null, h(SettingsCard, null), h(Inner, props));
    };
  }

  if (QP.route && QP.route.wrap) {
    try {
      QP.route.wrap(PLUGIN_ID, "core.channels", withCard);
    } catch (e) {
      console.error("[channel-status-notifier] 挂载频道页失败", e);
    }
  } else {
    console.error("[channel-status-notifier] 宿主缺少 route.wrap");
  }
})();