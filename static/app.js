/*
 * app.js —— 演练页主逻辑（原生 JS，无构建、无外部依赖）。
 *
 * 数据流：所有控制动作走 Flask JSON 接口；每个响应带有序的 items：
 *   { kind:'segment', segment }  浏览器按 receiver.js 的规则装配/拒收
 *   { kind:'event',   event }   状态迁移（开始/中止/排队/断线/重连…）
 * 响应中的 state 是服务端权威快照，用于表格、记账与按钮状态。
 */
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);

  const els = {
    linkPill: $("linkPill"), linkText: $("linkText"),
    connId: $("connId"), stepNo: $("stepNo"), sessionPill: $("sessionPill"),
    capInput: $("capInput"), capApply: $("capApply"), capPresets: $("capPresets"),
    advanceBtn: $("advanceBtn"), autoToggle: $("autoToggle"),
    intervalInput: $("intervalInput"),
    disconnectBtn: $("disconnectBtn"), reconnectBtn: $("reconnectBtn"),
    resetBtn: $("resetBtn"), screenGrid: $("screenGrid"),
    termCard: document.querySelector(".terminal-card"),
    terminalTitle: $("terminalTitle"), terminal: $("terminal"),
    staleBadge: $("staleBadge"), freshBadge: $("freshBadge"),
    progressFill: $("progressFill"), assemblyMeta: $("assemblyMeta"),
    etaLine: $("etaLine"), logList: $("logList"), clearLogBtn: $("clearLogBtn"),
    statSent: $("statSent"), statDiscard: $("statDiscard"),
    statDiscardSub: $("statDiscardSub"), statSteps: $("statSteps"),
    statLate: $("statLate"),
    stepCountNote: $("stepCountNote"), stepScroll: $("stepScroll"),
    stepTbody: $("stepTbody"),
    discardSumNote: $("discardSumNote"), discardScroll: $("discardScroll"),
    discardTbody: $("discardTbody"),
  };

  const PLACEHOLDER = [
    "等待第一段载荷…",
    "",
    "操作提示：",
    "  1. 设置「每步字节上限」（可点 32/64/96… 快捷值）；",
    "  2. 反复点击「推进一步」，观察右侧分段日志与装配进度；",
    "  3. 收齐一整幅 UTF-8 后，这里才会整屏显示开机画面；",
    "  4. 传输中途点击另一幅画面，分别试用两种换画策略；",
    "  5. 中途「模拟断线」再「重连」，观察旧连接迟到片段被丢弃。",
  ].join("\n");

  const REASON_LABEL = {
    preempt: "放弃旧画面（抢占）",
    disconnect: "断线中断",
  };

  let state = null;
  let assembler = window.DrillReceiver.createAssembler();
  let displayed = null; // { screenId, text }
  let busy = false;
  let autoTimer = null;

  // ------------------------------------------------------------------
  // 工具
  // ------------------------------------------------------------------
  function h(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function clientTs() {
    const d = new Date();
    const p = (n, l) => String(n).padStart(l || 2, "0");
    return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}.${p(d.getMilliseconds(), 3)}`;
  }

  function fmtBytes(n) {
    return Number(n || 0).toLocaleString("zh-CN") + " B";
  }

  function addLog(kind, text) {
    const line = h("div", "log-line " + kind);
    line.appendChild(h("span", "log-ts", clientTs()));
    line.appendChild(document.createTextNode(text));
    els.logList.appendChild(line);
    while (els.logList.children.length > 300) {
      els.logList.removeChild(els.logList.firstChild);
    }
    els.logList.scrollTop = els.logList.scrollHeight;
  }

  async function api(path, body) {
    const opts = body === undefined
      ? {}
      : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
    const res = await fetch(path, opts);
    let data = null;
    try { data = await res.json(); } catch (_) { /* 非 JSON */ }
    if (!res.ok || (data && data.ok === false)) {
      const err = new Error((data && data.message) || `请求失败（HTTP ${res.status}）`);
      err.data = data;
      err.status = res.status;
      throw err;
    }
    return data;
  }

  function reportLateDrop(count) {
    // 上报后用服务端权威快照刷新统计卡（拒收计数即时可见）；失败不影响演练。
    api("/api/late-drop", { count: count || 1 })
      .then((data) => { if (data && data.state) renderState(data.state); })
      .catch(() => { /* 记账失败不影响演练 */ });
  }

  function screenTitle(id) {
    const sc = state && state.screens ? state.screens.find((x) => x.id === id) : null;
    return sc ? sc.title : id;
  }

  // ------------------------------------------------------------------
  // 段接收 / 事件编排（与 tests/test_drill_http.py 的 Python 接收端同规则）
  // ------------------------------------------------------------------
  function updateAssemblyBar() {
    const snap = assembler.snapshot();
    const total = snap.total || 0;
    const pct = total ? Math.min(100, (snap.received / total) * 100) : 0;
    els.progressFill.style.width = pct.toFixed(1) + "%";
    els.assemblyMeta.textContent =
      `装配缓冲 ${snap.received} / ${total} B · ${snap.segments} 段` +
      (snap.complete ? " · 已整体解码" : "");
  }

  function showCompleteScreen(screenId, text, totalBytes, segmentCount) {
    displayed = { screenId, text };
    els.terminal.textContent = text; // textContent 赋值，安全且保留换行
    els.terminalTitle.textContent =
      `服务器开机画面 · ${screenTitle(screenId)} · 整幅 ${totalBytes} B / ${segmentCount} 段`;
  }

  function handleSegment(seg) {
    const r = assembler.ingest(seg);
    if (!r.accepted) {
      if (r.reason === "conn") {
        addLog("drop",
          `✗ 丢弃旧连接迟到片段：段 conn=#${seg.conn_id}（当前 #${state ? state.conn_id : "?"}）` +
          ` ${seg.screen_id} #${seg.seq} off=${seg.offset} len=${seg.length}B`);
        reportLateDrop(1);
      } else if (r.reason === "gen") {
        addLog("drop",
          `✗ 丢弃旧装配世代残片：gen=${seg.gen} / ${seg.screen_id}（当前 gen=${state ? state.gen : "?"}）`);
      } else {
        addLog("warn", `⚠ 段偏移不衔接：段 off=${seg.offset}，装配缓冲停在 ${r.received}，已拒收`);
      }
      updateAssemblyBar();
      return;
    }

    addLog("tx",
      `收段 #${seg.seq} [conn#${seg.conn_id}] ${seg.screen_id} off=${seg.offset} +${seg.length}B` +
      ` → 装配 ${r.received}/${r.total}B`);

    if (r.complete) {
      showCompleteScreen(seg.screen_id, r.text, r.total, r.segments);
      addLog("ok",
        `✔ 收齐整幅「${screenTitle(seg.screen_id)}」${r.total} B（${r.segments} 段），整屏显示`);
    }
    updateAssemblyBar();
  }

  function handleEvent(ev) {
    switch (ev.type) {
      case "frame_started":
        assembler.reset({
          connId: ev.conn_id != null ? ev.conn_id : (state ? state.conn_id : null),
          gen: ev.gen,
          screenId: ev.screen_id,
          total: ev.total == null ? null : ev.total,
        });
        els.progressFill.style.width = "0%";
        addLog("info",
          `▶ 开始装配「${ev.title || ev.screen_id}」gen=${ev.gen} conn=#${ev.conn_id}，共 ${ev.total} B` +
          (ev.reason === "reconnect_restart" ? "（重连后从字节 0 重新传输）"
            : ev.reason === "drain_after_complete" ? "（旧幅已完整上屏，排队新幅接力）"
              : ev.reason === "drain_followup" ? "（drain 接力）" : ""));
        updateAssemblyBar();
        break;

      case "frame_completed":
        // 完成上屏日志已在段接收路径输出，这里不重复刷屏。
        break;

      case "frame_aborted":
        addLog("warn",
          `✖ 画面「${ev.title || ev.screen_id}」作废已发残片 ${ev.discarded_bytes} B` +
          `（原因：${REASON_LABEL[ev.reason] || ev.reason}）` +
          (ev.target_screen_id ? ` → 改发「${screenTitle(ev.target_screen_id)}」` : ""));
        break;

      case "switch_queued":
        addLog("info",
          `⇄ drain 策略：「${ev.title}」排队追赶 —— 先发完「${ev.after_title || ev.after_screen_id}」` +
          (ev.replaced_pending ? "；此前排队的最新请求被本次请求覆盖" : ""));
        break;

      case "switch_noop":
        addLog("info", "切换目标就是当前正在发送的画面，无需操作");
        break;

      case "switch_after_complete":
        addLog("info", `当前画面已完整发完，立即开始发送「${ev.title}」（策略 ${ev.policy}）`);
        break;

      case "switch_offline":
        addLog("warn", `链路断线中已登记目标画面「${ev.title}」（策略 ${ev.policy}），重连后从头发送`);
        break;

      case "link_down":
        addLog("danger", `⛓ 模拟断线（旧 conn=#${ev.conn_id}，第 ${ev.step} 步）：发送立即停止`);
        break;

      case "stale_marked":
        addLog("warn", ev.screen_id
          ? `最后一幅完整画面「${ev.title}」已标记为【旧画面】`
          : "尚无任何完整画面，没有可标旧的画面");
        break;

      case "reconnected":
        addLog("ok",
          `↻ 重连成功：新 conn=#${ev.conn_id}（旧 conn=#${ev.old_conn_id}）；` +
          "当前画面从字节 0 重传，旧连接迟到片段将按 conn 拒收");
        break;

      case "advance_idle":
        break;

      case "reset":
        break;

      default:
        addLog("info", `事件：${ev.type}`);
    }
  }

  function applyItems(items) {
    if (!Array.isArray(items)) return;
    for (const item of items) {
      if (!item) continue;
      if (item.kind === "segment") handleSegment(item.segment);
      else if (item.kind === "event") handleEvent(item.event);
    }
    updateAssemblyBar();
  }

  // ------------------------------------------------------------------
  // 渲染：画面卡片 / 统计 / 明细表 / 徽章 / 估算
  // ------------------------------------------------------------------
  function renderScreenCards(s) {
    els.screenGrid.replaceChildren();
    for (const sc of s.screens) {
      const btn = h("button", "screen-card-btn");
      btn.type = "button";
      btn.dataset.id = sc.id;
      const top = h("div", "screen-card-top");
      top.appendChild(h("span", "screen-card-title", sc.title));
      top.appendChild(h("span", "screen-tag", sc.tag));
      const desc = h("div", "screen-card-desc", sc.description);
      const meta = h("div", "screen-card-meta");
      meta.appendChild(h("span", null, `${sc.bytes} B`));
      meta.appendChild(h("span", null, `${sc.lines} 行`));
      meta.appendChild(h("span", "screen-state-flag", ""));
      btn.append(top, desc, meta);
      btn.addEventListener("click", () => switchScreen(sc.id));
      els.screenGrid.appendChild(btn);
    }
  }

  function updateScreenCards(s) {
    els.screenGrid.querySelectorAll(".screen-card-btn").forEach((btn) => {
      const id = btn.dataset.id;
      btn.classList.toggle("active", id === s.current_target_id);
      const flag = btn.querySelector(".screen-state-flag");
      flag.className = "screen-state-flag";
      flag.textContent = "";
      if (s.pending_target === id) {
        flag.classList.add("flag-queued");
        flag.textContent = "排队追赶";
      } else if (s.active && s.active.screen_id === id && !s.active.complete && s.link_up) {
        flag.classList.add("flag-sending");
        flag.textContent = `发送中 ${s.active.offset}/${s.active.total} B`;
      } else if (s.stale_screen_id === id) {
        flag.classList.add("flag-stale");
        flag.textContent = "旧画面";
      } else if (s.last_complete && s.last_complete.screen_id === id) {
        flag.classList.add("flag-done");
        flag.textContent = "已整幅显示";
      } else if (s.active && s.active.screen_id === id && s.active.complete) {
        flag.classList.add("flag-done");
        flag.textContent = "已发完";
      }
    });
  }

  function renderStepTable(s) {
    const rows = s.step_log || [];
    els.stepCountNote.textContent = `共 ${rows.length} 行 · 累计实发 ${fmtBytes(s.totals.sent_bytes)}`;
    els.stepTbody.replaceChildren();
    if (!rows.length) {
      const tr = h("tr");
      const td = h("td", "empty", "暂无推进记录 —— 点击「推进一步」开始");
      td.colSpan = 9;
      tr.appendChild(td);
      els.stepTbody.appendChild(tr);
      return;
    }
    for (const r of rows) {
      const tr = h("tr", r.kind === "idle" ? "row-idle" : "");
      tr.append(
        h("td", "mono", String(r.step)),
        h("td", "mono", r.ts),
        h("td", "mono", "#" + r.conn_id),
        h("td", null, r.title || "—"),
        h("td", "num mono", r.seq ? "#" + r.seq : "—"),
        h("td", "num mono", String(r.offset)),
        h("td", "num", String(r.sent_bytes)),
        h("td", "num", String(r.cum_sent)),
        h("td", null, r.note || "")
      );
      els.stepTbody.appendChild(tr);
    }
    els.stepScroll.scrollTop = els.stepScroll.scrollHeight;
  }

  function renderDiscardTable(s) {
    const rows = s.discard_log || [];
    els.discardSumNote.textContent = `累计作废 ${fmtBytes(s.totals.discarded_bytes)} · ${rows.length} 条`;
    els.discardTbody.replaceChildren();
    if (!rows.length) {
      const tr = h("tr");
      const td = h("td", "empty", "暂无作废记录（正常发完的画面不会产生作废字节）");
      td.colSpan = 6;
      tr.appendChild(td);
      els.discardTbody.appendChild(tr);
      return;
    }
    for (const r of rows) {
      const tr = h("tr", "row-discard");
      const reasonTd = h("td");
      const tag = h("span", "reason-tag reason-" + r.reason,
        REASON_LABEL[r.reason] || r.reason);
      reasonTd.appendChild(tag);
      tr.append(
        h("td", "mono", String(r.step)),
        h("td", "mono", r.ts),
        h("td", null, r.title || r.screen_id),
        h("td", "mono", "#" + r.conn_id),
        h("td", "num", String(r.bytes)),
        reasonTd
      );
      // 原因列补充去向说明（title 属性 + 小字）
      if (r.note) reasonTd.title = r.note;
      els.discardTbody.appendChild(tr);
    }
    els.discardScroll.scrollTop = els.discardScroll.scrollHeight;
  }

  function updateStats(s) {
    els.statSent.textContent = fmtBytes(s.totals.sent_bytes);
    els.statDiscard.textContent = fmtBytes(s.totals.discarded_bytes);
    els.statSteps.textContent = String(s.totals.steps);
    els.statLate.textContent = `${s.totals.late_dropped} 段`;
    els.statDiscardSub.textContent =
      s.totals.discard_events > 0
        ? `来自 ${s.totals.discard_events} 次中断/放弃；旧连接迟到片段另计拒收`
        : "换画面放弃 / 断线中断的残片";
  }

  function updateEta(s) {
    const a = s.active;
    const ms = parseInt(els.intervalInput.value, 10);
    const parts = [];
    if (!s.link_up) {
      parts.push("链路<b>已断开</b>，发送停止；重连后当前画面将从第 0 字节重新传输");
    } else if (a && !a.complete) {
      const steps = Math.ceil(a.remaining / Math.max(1, s.step_cap));
      let line = `当前画面「${a.title}」剩余 <b>${a.remaining}</b> B；按 ${s.step_cap} B/步估算还需 <b>${steps}</b> 步`;
      if (els.autoToggle.checked && ms >= 100) {
        line += `；自动间隔 ${ms} ms ⇒ 约 <b>${(steps * ms / 1000).toFixed(1)}</b> 秒`;
      }
      parts.push(line);
    } else if (a && a.complete) {
      parts.push("当前画面已整幅发完。");
      if (s.pending_target) {
        parts.push(`drain 排队中：下一步接力「${screenTitle(s.pending_target)}」`);
      } else {
        parts.push("可点击其他画面切换，或重置演练");
      }
    } else {
      parts.push("引擎空闲：点击「推进一步」开始发送");
    }
    els.etaLine.innerHTML = parts.join("　｜　");
  }

  function updateBadges(s) {
    const shownId = displayed ? displayed.screenId : null;
    const stale = !!(s.stale_screen_id && shownId === s.stale_screen_id);
    els.staleBadge.hidden = !stale;
    els.freshBadge.hidden = !(shownId && !s.stale_screen_id);
    els.termCard.classList.toggle("is-stale", stale);
    els.termCard.classList.toggle("link-down", !s.link_up);
  }

  function renderState(s) {
    state = s;
    els.linkPill.classList.toggle("down", !s.link_up);
    els.linkText.textContent = s.link_up ? "链路正常（已连接）" : "链路中断（停发）";
    els.connId.textContent = "#" + s.conn_id;
    els.stepNo.textContent = String(s.step_no);
    els.sessionPill.textContent = "会话 " + String(s.session_id).slice(0, 8);

    if (document.activeElement !== els.capInput) {
      els.capInput.value = String(s.step_cap);
    }
    els.capPresets.querySelectorAll("button").forEach((b) => {
      b.classList.toggle("active", Number(b.dataset.cap) === s.step_cap);
    });

    els.advanceBtn.disabled = busy || !s.link_up;
    els.disconnectBtn.disabled = !s.link_up || busy;
    els.reconnectBtn.disabled = s.link_up || busy;
    els.capApply.disabled = busy;

    // 断线时自动停掉自动推进，避免空转报错。
    if (!s.link_up && els.autoToggle.checked) {
      els.autoToggle.checked = false;
      if (autoTimer) { clearInterval(autoTimer); autoTimer = null; }
      addLog("warn", "检测到链路断开，自动推进已停止");
    }

    updateStats(s);
    renderStepTable(s);
    renderDiscardTable(s);
    updateScreenCards(s);
    updateBadges(s);
    updateEta(s);
    updateAssemblyBar();
  }

  // ------------------------------------------------------------------
  // 动作
  // ------------------------------------------------------------------
  async function runAction(fn) {
    if (busy) return null;
    busy = true;
    document.body.classList.add("is-busy");
    try {
      const data = await fn();
      if (data && data.state) {
        applyItems(data.items);
        renderState(data.state);
      }
      return data;
    } catch (err) {
      addLog("danger", "操作失败：" + err.message);
      if (err.data && err.data.state) renderState(err.data.state);
      return null;
    } finally {
      busy = false;
      document.body.classList.remove("is-busy");
      if (state) {
        els.advanceBtn.disabled = !state.link_up;
        els.disconnectBtn.disabled = !state.link_up;
        els.reconnectBtn.disabled = state.link_up;
        els.capApply.disabled = false;
      }
    }
  }

  async function doAdvance() {
    if (busy) return;
    await runAction(() => api("/api/advance", {}));
  }

  async function switchScreen(id) {
    const policy = document.querySelector('input[name="policy"]:checked').value;
    addLog("info", `请求切换画面 →「${screenTitle(id)}」（策略 ${policy}）`);
    await runAction(() => api("/api/switch", { screen_id: id, policy }));
  }

  async function applyCap() {
    const v = parseInt(els.capInput.value, 10);
    if (!Number.isInteger(v) || v < 1 || v > 65536) {
      addLog("danger", "每步字节上限必须是 1–65536 之间的整数");
      return;
    }
    const data = await runAction(() => api("/api/config", { step_cap: v }));
    if (data) addLog("info", `每步字节上限已设置为 ${v} B`);
  }

  function stopAuto() {
    if (autoTimer) { clearInterval(autoTimer); autoTimer = null; }
    els.autoToggle.checked = false;
  }

  async function resetDrill() {
    stopAuto();
    try {
      const data = await api("/api/reset", {});
      state = data.state;
      assembler = window.DrillReceiver.createAssembler();
      const a = state.active;
      if (a) {
        assembler.reset({ connId: state.conn_id, gen: a.gen, screenId: a.screen_id, total: a.total });
      }
      displayed = null;
      els.terminal.textContent = PLACEHOLDER;
      els.terminalTitle.textContent = "服务器开机画面 · 等待接收";
      els.logList.replaceChildren();
      addLog("info", `演练已重置：会话 ${state.session_id}，上限 ${state.step_cap} B/步，连接 #1，画面「${screenTitle(state.current_target_id)}」待发`);
      renderState(state);
    } catch (err) {
      addLog("danger", "重置失败：" + err.message);
    }
  }

  // ------------------------------------------------------------------
  // 事件绑定
  // ------------------------------------------------------------------
  els.advanceBtn.addEventListener("click", doAdvance);
  els.capApply.addEventListener("click", applyCap);
  els.capInput.addEventListener("keydown", (e) => { if (e.key === "Enter") applyCap(); });
  els.capPresets.addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-cap]");
    if (!btn) return;
    els.capInput.value = btn.dataset.cap;
    applyCap();
  });
  els.disconnectBtn.addEventListener("click", () => runAction(() => api("/api/disconnect", {})));
  els.reconnectBtn.addEventListener("click", () => runAction(() => api("/api/reconnect", {})));
  els.resetBtn.addEventListener("click", resetDrill);
  els.clearLogBtn.addEventListener("click", () => { els.logList.replaceChildren(); });

  els.autoToggle.addEventListener("change", () => {
    if (!els.autoToggle.checked) {
      if (autoTimer) { clearInterval(autoTimer); autoTimer = null; }
      addLog("info", "自动推进已停止");
      return;
    }
    const ms = Math.max(100, parseInt(els.intervalInput.value, 10) || 800);
    addLog("info", `自动推进开启：每 ${ms} ms 推进一步`);
    autoTimer = setInterval(() => { if (!busy) doAdvance(); }, ms);
  });
  els.intervalInput.addEventListener("change", () => {
    if (els.autoToggle.checked) {
      els.autoToggle.checked = false;
      els.autoToggle.dispatchEvent(new Event("change"));
    }
  });

  // 键盘快捷键：空格 / → 推进（输入框内除外）
  document.addEventListener("keydown", (e) => {
    const tag = (e.target && e.target.tagName) || "";
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
    if (e.code === "Space" || e.code === "ArrowRight") {
      e.preventDefault();
      if (state && state.link_up && !busy) doAdvance();
    }
  });

  // ------------------------------------------------------------------
  // 初始化：拉取权威状态并水化（刷新页面也能恢复最后完整幅与装配进度）
  // ------------------------------------------------------------------
  async function init() {
    try {
      const s = await api("/api/state");
      state = s;
      renderScreenCards(s);

      const a = s.active;
      if (a) {
        assembler.reset({ connId: s.conn_id, gen: a.gen, screenId: a.screen_id, total: a.total });
        if (a.partial_b64) {
          try { assembler.seed(window.DrillReceiver.base64ToBytes(a.partial_b64)); }
          catch (_) { /* 水化失败则从空缓冲继续，偏移校验会提示 */ }
        }
      }
      if (s.last_complete_screen) {
        displayed = { screenId: s.last_complete_screen.id, text: s.last_complete_screen.text };
        els.terminal.textContent = displayed.text;
        els.terminalTitle.textContent =
          `服务器开机画面 · ${screenTitle(displayed.screenId)} · 上次完整幅恢复`;
      }
      renderState(s);
      addLog("info",
        `演练台就绪：会话 ${s.session_id}；内置 ${s.screens.length} 幅文本开机画面；默认上限 ${s.step_cap} B/步`);
      addLog("info", "点击「推进一步」逐段发送；传输中途切换画面可对比 drain / preempt 两种策略");
    } catch (err) {
      els.terminal.textContent =
        "无法连接 Flask 后端 /api/state：" + err.message +
        "\n\n请先启动服务：\n  python3 app.py\n或\n  docker compose up --build";
    }
  }

  init();
})();
