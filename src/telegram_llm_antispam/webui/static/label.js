/* 标注台 — blind human labelling for model evaluation.
 *
 * Shares the signed-initData session with the fingerprint review page (same origin,
 * same sessionStorage token). Untrusted text is only inserted as text nodes. Model
 * answers, queue reasons and moderation outcomes are shown only after a label is saved.
 */
(function () {
  "use strict";

  var tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
  var TOKEN_KEY = "fp-review-token";
  var PAGE_SIZE = 20;
  var UPDATE_TYPES = { message: "消息", edited_message: "编辑", new_chat_member: "入群" };
  var REASONS = {
    admin_released: "管理员放行", model_disagreement: "Jev 与 MiMo 分歧",
    allow_then_banned: "放行后用户被封", visual_enforced: "视觉判定处置",
    low_confidence_review: "待复核", random_sample: "随机抽样",
  };
  var ACTIONS = { allow: "放行", review: "待复核", withdraw_vote: "删除并投票", ban: "封禁" };
  var MESSAGE_LABELS = [["spam", "是广告/引流"], ["ham", "正常"], ["unknown", "无法判断"]];
  var PROFILE_LABELS = [["spam", "资料有广告"], ["ham", "资料正常"], ["unknown", "无法判断"],
    ["not_applicable", "不适用"]];
  var LABEL_TEXT = { spam: "广告", ham: "正常", unknown: "无法判断", not_applicable: "不适用" };
  var VISUAL_SOURCES = { avatar: "头像", status_emoji: "状态表情", photo: "图片", sticker: "贴纸",
    animation: "动图", video: "视频", premium_animation: "会员动画", body_layout: "正文排版",
    custom_emoji: "自定义表情" };
  var SCOPES = { text_only: "纯文字", visual: "含视觉", all: "全部" };
  var MODELS = { jev: "Jev", mimo: "MiMo", system: "实际处置" };

  var state = { token: null, view: "pending", items: [], total: 0, loading: false,
    listToken: 0, summary: null, detail: null, saving: false };
  var el = {};

  function h(tag, attrs) {
    var node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (key) {
        var value = attrs[key];
        if (value === null || value === undefined || value === false) return;
        if (key === "class") node.className = value;
        else if (key === "text") node.textContent = value;
        else if (key.slice(0, 2) === "on") node.addEventListener(key.slice(2), value);
        else if (value === true) node.setAttribute(key, "");
        else node.setAttribute(key, String(value));
      });
    }
    for (var i = 2; i < arguments.length; i++) append(node, arguments[i]);
    return node;
  }

  function append(node, child) {
    if (child === null || child === undefined || child === false) return;
    if (Array.isArray(child)) { child.forEach(function (c) { append(node, c); }); return; }
    node.appendChild(typeof child === "string" || typeof child === "number"
      ? document.createTextNode(String(child)) : child);
  }

  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }

  function pad(n) { return n < 10 ? "0" + n : String(n); }

  function formatTime(seconds) {
    if (!seconds) return "—";
    var d = new Date(seconds * 1000);
    return (d.getMonth() + 1) + "-" + pad(d.getDate()) + " " + pad(d.getHours()) + ":" + pad(d.getMinutes());
  }

  function pct(value) {
    return value === null || value === undefined ? "—" : Math.round(value * 100) + "%";
  }

  function toast(message, kind) {
    var node = h("div", { class: "toast" + (kind ? " toast--" + kind : ""), text: message });
    el.toasts.appendChild(node);
    setTimeout(function () { node.remove(); }, kind === "error" ? 6000 : 3000);
  }

  function storage(action, value) {
    try {
      if (action === "get") return window.sessionStorage.getItem(TOKEN_KEY);
      if (action === "set") window.sessionStorage.setItem(TOKEN_KEY, value);
      if (action === "clear") window.sessionStorage.removeItem(TOKEN_KEY);
    } catch (e) { /* storage unavailable: keep the token in memory only */ }
    return null;
  }

  function ApiError(status, code, message) {
    this.status = status;
    this.code = code;
    this.message = message;
  }

  function request(path, options) {
    options = options || {};
    var headers = {};
    if (state.token) headers.Authorization = "Bearer " + state.token;
    if (options.body !== undefined) headers["Content-Type"] = "application/json";
    return fetch(path, {
      method: options.method || "GET", headers: headers, credentials: "omit", cache: "no-store",
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
    }).then(function (res) {
      return res.json().catch(function () { return null; }).then(function (data) {
        if (res.ok) return data;
        var err = data && data.error;
        throw new ApiError(res.status, err ? err.code : "http",
          err ? err.message : "请求失败（HTTP " + res.status + "），请稍后重试。");
      });
    }, function () {
      throw new ApiError(0, "network", "网络连接失败，请检查网络后重试。");
    });
  }

  function api(path, options, attempt) {
    attempt = attempt || 0;
    return request(path, options).catch(function (error) {
      if (error.status === 401 && attempt === 0) {
        return login().then(function () { return api(path, options, 1); });
      }
      throw error;
    });
  }

  function login() {
    state.token = null;
    storage("clear");
    return request("api/session", { method: "POST", body: { init_data: tg.initData } })
      .then(function (data) { state.token = data.token; storage("set", data.token); });
  }

  function fatal(message) {
    clear(el.app);
    el.app.removeAttribute("aria-busy");
    el.app.appendChild(h("div", { class: "boot" },
      h("p", { class: "boot-title", text: "无法打开标注台" }),
      h("p", { class: "boot-text", text: message })));
  }

  function handleError(error) {
    if (!(error instanceof ApiError)) { console.error(error); toast("页面出现错误，请刷新后重试。", "error"); return; }
    if (error.status === 401 || error.status === 403) { fatal(error.message); return; }
    toast(error.message, "error");
  }

  function buildShell() {
    clear(el.app);
    el.app.removeAttribute("aria-busy");
    el.summary = h("p", { class: "summary", text: "正在统计……" });
    el.metrics = h("details", { class: "lb-metrics", hidden: true });
    el.tabs = h("nav", { class: "tabs", role: "tablist", "aria-label": "视图" });
    [["pending", "待标注"], ["done", "已标注"]].forEach(function (view) {
      var count = h("span", { class: "count" });
      var tab = h("button", {
        class: "tab", role: "tab", type: "button", "data-view": view[0],
        "aria-selected": String(view[0] === state.view),
        onclick: function () { switchView(view[0]); },
      }, view[1], count);
      tab._count = count;
      el.tabs.appendChild(tab);
    });
    el.top = h("header", { class: "top" },
      h("div", { class: "top-row" },
        h("h1", { text: "标注台" }),
        h("div", { class: "lb-actions" },
          h("a", { class: "btn btn--link", href: "./", text: "指纹复核台" }),
          h("button", { class: "btn btn--link", type: "button", text: "刷新", onclick: refresh }))),
      el.summary, el.metrics, el.tabs);
    el.listMeta = h("div", { class: "list-meta" });
    el.list = h("ul", { class: "lb-list", "aria-label": "样本列表" });
    el.more = h("div", { class: "more" });
    el.listPane = h("section", { class: "lb-pane" }, el.listMeta, el.list, el.more);
    el.detailPane = h("section", { class: "lb-pane lb-detail", hidden: true });
    el.app.appendChild(el.top);
    el.app.appendChild(h("main", null, el.listPane, el.detailPane));
  }

  function switchView(view) {
    if (view === state.view) return;
    state.view = view;
    Array.prototype.forEach.call(el.tabs.children, function (tab) {
      tab.setAttribute("aria-selected", String(tab.getAttribute("data-view") === view));
    });
    closeDetail();
    loadList(false);
  }

  function refresh() {
    loadSummary();
    if (!state.detail) loadList(false);
  }

  function loadSummary() {
    return api("api/labels/summary").then(function (summary) {
      state.summary = summary;
      renderSummary();
    }).catch(handleError);
  }

  function renderSummary() {
    var s = state.summary;
    clear(el.summary);
    append(el.summary, ["待标注 ", h("strong", { text: String(s.pending_total) }),
      " 条，已标注 ", h("strong", { text: String(s.labeled_total) }), " 条。"]);
    var parts = Object.keys(REASONS).filter(function (key) { return s.pending_by_reason[key]; })
      .map(function (key) { return REASONS[key] + " " + s.pending_by_reason[key]; });
    if (parts.length) append(el.summary, "待标注来源：" + parts.join("，") + "。");
    if (s.pending_hidden_same_user) {
      append(el.summary, "同一用户最多显示 2 条，另有 " + s.pending_hidden_same_user + " 条已折叠。");
    }
    var counts = { pending: s.pending_total, done: s.labeled_total };
    Array.prototype.forEach.call(el.tabs.children, function (tab) {
      tab._count.textContent = String(counts[tab.getAttribute("data-view")] || 0);
    });
    renderMetrics(s.metrics);
  }

  function renderMetrics(metrics) {
    clear(el.metrics);
    var scopes = Object.keys(SCOPES).filter(function (scope) {
      return metrics && metrics[scope] && metrics[scope].jev.n + metrics[scope].mimo.n > 0;
    });
    el.metrics.hidden = !scopes.length;
    if (!scopes.length) return;
    var body = h("tbody");
    scopes.forEach(function (scope) {
      Object.keys(MODELS).forEach(function (model) {
        var m = metrics[scope][model];
        body.appendChild(h("tr", null,
          h("td", { text: SCOPES[scope] }), h("td", { text: MODELS[model] }),
          h("td", { text: String(m.n) }), h("td", { text: pct(m.recall) }),
          h("td", { text: pct(m.precision) }), h("td", { text: pct(m.false_positive_rate) })));
      });
    });
    append(el.metrics, [
      h("summary", { text: "按你的标注对照模型（仅消息、证据充分）" }),
      h("table", { class: "lb-table" },
        h("thead", null, h("tr", null, ["范围", "模型", "样本", "召回", "精确", "误报率"].map(
          function (name) { return h("th", { text: name }); }))), body),
      h("p", { class: "muted", text: "标注队列偏向困难样本，这些数字用于比较模型，不代表全群真实准确率。" }),
    ]);
  }

  function loadList(appendPage) {
    var token = ++state.listToken;
    var offset = appendPage ? state.items.length : 0;
    var path = (state.view === "pending" ? "api/labels/queue" : "api/labels/done") +
      "?offset=" + offset + "&limit=" + PAGE_SIZE;
    state.loading = true;
    renderMore();
    return api(path).then(function (data) {
      if (token !== state.listToken) return;
      state.items = appendPage ? state.items.concat(data.items) : data.items;
      state.total = data.total;
      if (!appendPage) clear(el.list);
      data.items.forEach(function (item) { el.list.appendChild(renderRow(item)); });
      if (!state.items.length) {
        el.list.appendChild(h("li", { class: "empty", text: state.view === "pending"
          ? "暂时没有待标注的样本。新的模型分歧、放行后被封等消息会自动进入队列。"
          : "还没有标注记录。" }));
      }
      el.listMeta.textContent = state.items.length
        ? "共 " + state.total + " 条，已显示 " + state.items.length + " 条" : "";
    }).catch(handleError).then(function () {
      if (token !== state.listToken) return;
      state.loading = false;
      renderMore();
    });
  }

  function renderMore() {
    clear(el.more);
    if (state.loading) el.more.appendChild(h("span", { class: "muted", text: "加载中……" }));
    else if (state.items.length < state.total) {
      el.more.appendChild(h("button", { class: "btn btn--outline", type: "button", text: "加载更多",
        onclick: function () { loadList(true); } }));
    }
  }

  function renderRow(item) {
    var badges = h("div", { class: "lb-badges" },
      h("span", { class: "lb-badge", text: UPDATE_TYPES[item.update_type] || item.update_type }),
      h("span", { class: "muted", text: formatTime(item.observed_at) }));
    if (item.message_label) {
      append(badges, [
        h("span", { class: "lb-badge lb-badge--" + item.message_label, text: "消息：" + LABEL_TEXT[item.message_label] }),
        h("span", { class: "lb-badge lb-badge--" + item.profile_label, text: "资料：" + LABEL_TEXT[item.profile_label] }),
      ]);
      if (!item.evidence_sufficient) append(badges, h("span", { class: "lb-badge", text: "证据不足" }));
    }
    return h("li", null, h("button", { class: "lb-row", type: "button",
      onclick: function () { openDetail(item.id); } },
      badges, h("span", { class: "lb-preview", text: item.preview || "（无正文）" })));
  }

  function ago(seconds) {
    if (seconds === null || seconds === undefined) return "";
    if (seconds < 60) return Math.round(seconds) + " 秒前";
    if (seconds < 3600) return Math.round(seconds / 60) + " 分钟前";
    if (seconds < 86400) return Math.round(seconds / 3600) + " 小时前";
    return Math.round(seconds / 86400) + " 天前";
  }

  function openDetail(id) {
    return api("api/labels/items/" + id).then(function (data) {
      state.detail = data.item;
      el.listPane.hidden = true;
      el.detailPane.hidden = false;
      renderDetail();
      window.scrollTo(0, 0);
      if (tg && tg.BackButton) tg.BackButton.show();
    }).catch(handleError);
  }

  function closeDetail() {
    var dirty = state.dirty;
    state.detail = null;
    state.dirty = false;
    if (el.detailPane) { el.detailPane.hidden = true; clear(el.detailPane); }
    if (el.listPane) el.listPane.hidden = false;
    if (tg && tg.BackButton) tg.BackButton.hide();
    if (dirty) loadList(false);
  }

  function section(title, body) {
    return h("section", { class: "lb-section" }, h("h2", { text: title }), body);
  }

  function quote(text) { return h("pre", { class: "lb-text", text: text }); }

  function kv(name, value) {
    if (value === null || value === undefined || value === "") return null;
    return [h("dt", { text: name }), h("dd", null, value)];
  }
  function openTelegram(event) {
    if (tg && tg.openTelegramLink) {
      event.preventDefault();
      try { tg.openTelegramLink(event.currentTarget.href); } catch (e) { window.open(event.currentTarget.href); }
    }
  }

  function renderDetail() {
    var d = state.detail;
    clear(el.detailPane);
    append(el.detailPane, h("div", { class: "lb-head" },
      h("button", { class: "btn btn--link", type: "button", text: "返回列表", onclick: closeDetail }),
      h("span", { class: "lb-badge", text: UPDATE_TYPES[d.update_type] || d.update_type }),
      h("span", { class: "muted", text: formatTime(d.observed_at) }),
      d.link ? h("a", { class: "btn btn--link", href: d.link, target: "_blank",
        rel: "noopener noreferrer", text: "在 Telegram 中查看原消息", onclick: openTelegram }) : null));
    append(el.detailPane, renderEvidence(d.view));
    append(el.detailPane, renderForm(d));
    if (d.reveal) append(el.detailPane, renderReveal(d));
  }

  function renderEvidence(v) {
    var parts = [];
    if (v.edited_from) parts.push(section("编辑前正文", quote(v.edited_from)));
    parts.push(section(v.edited_from ? "编辑后正文" : "正文",
      v.text ? quote(v.text) : h("p", { class: "muted", text: "（无文字）" })));
    if (v.text_truncated) parts.push(h("p", { class: "muted", text: "正文过长，模型只看到了截断后的部分。" }));
    if (v.profile) {
      var p = v.profile;
      var flags = [p.is_bot ? "机器人" : null, p.is_premium ? "Telegram 会员" : null].filter(Boolean);
      parts.push(section("发送者资料", h("dl", { class: "lb-kv" },
        kv("昵称", p.display_name), kv("用户名", p.username ? "@" + p.username : null),
        kv("简介", p.bio), kv("标记", flags.join("、")))));
    }
    if (v.personal_chat) {
      var c = v.personal_chat;
      parts.push(section("个人频道", [h("dl", { class: "lb-kv" },
        kv("名称", c.title), kv("用户名", c.username ? "@" + c.username : null)),
        c.messages.map(function (text) { return quote(text); })]));
    }
    if (v.og_preview) {
      var og = v.og_preview;
      parts.push(section("链接预览", h("dl", { class: "lb-kv" },
        kv("链接", og.url), kv("跳转后", og.final_url !== og.url ? og.final_url : null),
        kv("标题", og.title), kv("描述", og.description))));
    }    if (v.links.length) {
      parts.push(section("消息中的链接", h("ul", { class: "lb-links" }, v.links.map(function (link) {
        return h("li", null, h("span", { class: "muted", text: (link.source || "链接") + "：" }),
          h("span", { class: "lb-url", text: link.url || "—" }));
      }))));
    }
    if (v.recent_messages.length) {
      parts.push(section("该用户近期消息", h("ul", { class: "lb-recent" }, v.recent_messages.map(function (item) {
        return h("li", null, h("span", { class: "muted", text: ago(item.age_seconds) }),
          quote(item.text || "（无文字）"));
      }))));
    }
    if (v.visual_sources.length || v.visual_transcripts.length) {
      var sources = v.visual_sources.map(function (key) { return VISUAL_SOURCES[key] || key; });
      parts.push(section("视觉材料", [
        sources.length ? h("p", null, "模型收到的图像：" + sources.join("、")) : null,
        h("p", { class: "lb-warn", text: "下面的文字是 MiMo 视觉模型读出的内容，仅供参考；判断请以 Telegram 原消息和头像为准。" }),
        h("ul", { class: "lb-links" }, v.visual_transcripts.map(function (item) {
          return h("li", null, h("span", { class: "muted", text: (VISUAL_SOURCES[item.source] || item.source || "图像") + "：" }),
            h("span", { text: item.text || "—" }));
        })),
      ]));
    }
    return parts;
  }

  function radioGroup(name, options, current) {
    return h("div", { class: "lb-choices", role: "radiogroup" }, options.map(function (option) {
      return h("label", { class: "lb-choice" },
        h("input", { type: "radio", name: name, value: option[0], checked: current === option[0] }),
        h("span", { text: option[1] }));
    }));
  }

  function renderForm(d) {
    var label = d.label || {};
    var isJoin = d.update_type === "new_chat_member";
    var note = h("textarea", { class: "lb-note", maxlength: 500, rows: 2, placeholder: "备注（可选，例如判断依据）" });
    note.value = label.note || "";
    var evidence = h("input", { type: "checkbox", checked: label.evidence_sufficient !== false });
    var save = h("button", { class: "btn btn--primary btn--block", type: "submit",
      text: d.label ? "更新标注" : "保存并查看模型答案" });
    var form = h("form", { class: "lb-form", onsubmit: function (event) {
      event.preventDefault();
      submit(form, d, save);
    } },
      h("h2", { text: d.label ? "你的判断（可修改）" : "你的判断" }),
      h("p", { class: "lb-q", text: isJoin ? "入群事件没有消息正文，这一项选“无法判断”。" : "这条消息本身是广告/引流吗？" }),
      radioGroup("message_label", MESSAGE_LABELS, label.message_label || (isJoin ? "unknown" : null)),
      h("p", { class: "lb-q", text: "发送者资料（昵称、简介、头像、个人频道）有广告吗？" }),
      radioGroup("profile_label", PROFILE_LABELS, label.profile_label || null),
      h("label", { class: "lb-check" }, evidence, h("span", { text: "证据充分：判断所需的内容都看得到" })),
      note, save);
    form._note = note;
    form._evidence = evidence;
    return form;
  }
  function submit(form, d, button) {
    if (state.saving) return;
    var message = form.querySelector('input[name="message_label"]:checked');
    var profile = form.querySelector('input[name="profile_label"]:checked');
    if (!message || !profile) { toast("请先选择消息和资料两项判断。", "warn"); return; }
    state.saving = true;
    button.disabled = true;
    api("api/labels/items/" + d.id, { method: "POST", body: {
      payload_hash: d.payload_hash, message_label: message.value, profile_label: profile.value,
      evidence_sufficient: form._evidence.checked, note: form._note.value,
    } }).then(function (data) {
      state.detail = data.item;
      state.dirty = true;
      renderDetail();
      toast("已保存。");
      var reveal = el.detailPane.querySelector(".lb-reveal");
      if (reveal) reveal.scrollIntoView({ block: "start", behavior: "smooth" });
      loadSummary();
    }).catch(function (error) {
      if (error instanceof ApiError && error.code === "observation_changed") {
        toast("这条记录已变化，请返回列表刷新后再标注。", "warn");
        return;
      }
      handleError(error);
    }).then(function () {
      state.saving = false;
      button.disabled = false;
    });
  }
  function verdict(isSpam, mine) {
    if (isSpam === null || isSpam === undefined) return "";
    if (mine !== "spam" && mine !== "ham") return "";
    return (isSpam === (mine === "spam")) ? "，与你一致" : "，与你不同";
  }

  function renderReveal(d) {
    var r = d.reveal;
    var mine = d.label.message_label;
    var jevSpam = r.jev_noul === null || r.jev_noul === undefined ? null : r.jev_noul >= 0.5;
    var jev = jevSpam === null ? "无结果" : (jevSpam ? "广告" : "正常") + "（Noul " +
      Number(r.jev_noul).toFixed(2) + (r.jev_category ? "，" + r.jev_category : "") +
      verdict(jevSpam, mine) + "）";
    var mimo = r.mimo_is_spam === null || r.mimo_is_spam === undefined
      ? (r.decision_source === "jev_only" ? "未参与（Jev 单独判定）" : "无结果")
      : (r.mimo_is_spam ? "广告" : "正常") + "（置信 " + pct(r.mimo_confidence) +
        (r.mimo_category ? "，" + r.mimo_category : "") + verdict(r.mimo_is_spam, mine) + "）";
    var yesNo = function (value) { return value === null || value === undefined ? "—" : value ? "是" : "否"; };
    var visual = r.visual_status ? r.visual_status + "；消息推广：" + yesNo(r.visual_message_promotional) +
      "；资料广告：" + yesNo(r.visual_profile_advertising) : null;
    var action = (ACTIONS[r.final_action] || r.final_action || "—") +
      (r.final_reason ? "（" + r.final_reason + "）" : "");
    var reasons = (r.queue_reasons || []).map(function (key) { return REASONS[key] || key; }).join("、");
    return h("section", { class: "lb-reveal" },
      h("h2", { text: "模型答案（标注后揭晓）" }),
      h("dl", { class: "lb-kv" },
        kv("Jev", jev), kv("MiMo", mimo), kv("决策来源", r.decision_source), kv("视觉审查", visual),
        kv("实际处置", action), kv("入队原因", reasons || "—"),
        kv("标注记录", "第 " + d.label.revision + " 版，" + formatTime(d.label.labeled_at))),
      nextButton(d));
  }

  function nextButton(d) {
    if (state.view !== "pending") return null;
    var index = -1;
    state.items.forEach(function (item, i) { if (item.id === d.id) index = i; });
    var next = index >= 0 ? state.items[index + 1] : null;
    return h("button", { class: "btn btn--primary btn--block", type: "button",
      text: next ? "下一条" : "返回列表", onclick: function () {
        if (!next) { closeDetail(); return; }
        state.dirty = true;
        openDetail(next.id);
      } });
  }
  function applyTheme() {
    var dark = tg ? tg.colorScheme === "dark"
      : window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    document.documentElement.setAttribute("data-scheme", dark ? "dark" : "light");
  }

  function boot() {
    el.app = document.getElementById("app");
    el.toasts = document.getElementById("toasts");
    applyTheme();
    if (!tg || !tg.initData) {
      fatal("请在 Telegram 中打开复核台，再点页面顶部的“标注台”进入。");
      return;
    }
    try { tg.ready(); tg.expand(); } catch (e) { /* older clients */ }
    try { tg.onEvent("themeChanged", applyTheme); } catch (e) { /* ignore */ }
    if (tg.BackButton) tg.BackButton.onClick(closeDetail);

    state.token = storage("get");
    var start = state.token ? Promise.resolve() : login();
    start.then(function () { return api("api/labels/summary"); }).then(function (summary) {
      buildShell();
      state.summary = summary;
      renderSummary();
      return loadList(false);
    }).catch(function (error) {
      if (error instanceof ApiError) fatal(error.message);
      else { console.error(error); fatal("页面加载失败，请关闭后重新打开。"); }
    });
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
