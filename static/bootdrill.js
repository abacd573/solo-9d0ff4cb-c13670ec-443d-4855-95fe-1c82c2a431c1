/*
 * bootdrill.js —— 「启动演练」前端：两路（菜单 / 按键）+ 结果画面的
 * 字节流装配器（UMD，可被 Node 直接测试）与页面控制器（原生 JS，无依赖）。
 *
 * 与 receiver.js 的区别：启动演练同一推进步内可能有两条独立字节流
 * （menu / keys），各自维护偏移与装配缓冲；选定启动项后还有第三条
 * result 流（memtest / kernel-boot 整幅画面）。
 *
 * 规则：
 *   1. 段偏移必须与本流已收字节数衔接（防乱序/重复），否则拒收并记日志；
 *   2. 菜单/结果画面只在收齐 total 后才 TextDecoder 整体解码、整屏上屏；
 *   3. 按键流是确定性字节载荷，收齐即代表这组按键送达，无需解码展示。
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.BootDrill = factory();
  }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  function base64ToBytes(b64) {
    if (typeof atob === "function") {
      const bin = atob(b64);
      const out = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i += 1) out[i] = bin.charCodeAt(i);
      return out;
    }
    if (typeof Buffer !== "undefined") {
      return new Uint8Array(Buffer.from(b64, "base64"));
    }
    throw new Error("当前环境没有可用的 base64 解码器");
  }

  function concatBytes(parts) {
    let len = 0;
    for (const p of parts) len += p.length;
    const all = new Uint8Array(len);
    let off = 0;
    for (const p of parts) { all.set(p, off); off += p.length; }
    return all;
  }

  /** 一条字节流的分段装配器（菜单文本 / 按键载荷 / 结果画面共用）。 */
  function createStreamAssembler() {
    let total = null;
    let parts = [];
    let received = 0;
    let segmentCount = 0;
    let completeText = null;

    function snapshot() {
      return {
        total, received, segments: segmentCount,
        complete: completeText !== null || (total != null && received >= total),
        text: completeText,
      };
    }

    function reset(opts) {
      opts = opts || {};
      total = opts.total == null ? null : opts.total;
      parts = [];
      received = 0;
      segmentCount = 0;
      completeText = null;
      return snapshot();
    }

    /** 用服务端 partial_b64 水化（页面刷新后接续偏移）。 */
    function seed(bytes) {
      if (!(bytes instanceof Uint8Array)) bytes = new Uint8Array(Array.from(bytes || []));
      parts = [bytes];
      received = bytes.length;
      segmentCount = 0;
      completeText = null;
      if (total != null && received >= total) {
        completeText = new TextDecoder("utf-8").decode(concatBytes(parts));
      }
      return snapshot();
    }

    /** 投喂一个段；返回 {accepted, reason?, complete, text, received, total, segments}。 */
    function ingest(seg) {
      if (seg.offset !== received) {
        return Object.assign({ accepted: false, reason: "offset" }, snapshot());
      }
      const piece = base64ToBytes(seg.data_b64);
      parts.push(piece);
      received += piece.length;
      segmentCount += 1;

      let complete = false;
      let text = null;
      if (total != null && received >= total) {
        text = new TextDecoder("utf-8").decode(concatBytes(parts));
        complete = true;
        completeText = text;
      }
      return {
        accepted: true, reason: null, complete, text,
        received, total, segments: segmentCount,
      };
    }

    return { reset, seed, ingest, snapshot, base64ToBytes, concatBytes };
  }

  return { createStreamAssembler, base64ToBytes, concatBytes };
});

/* ------------------------------------------------------------------ */
/* 页面控制器（仅浏览器执行；Node require 时 document 不存在直接退出） */
/* ------------------------------------------------------------------ */
(function () {
  "use strict";
  if (typeof document === "undefined" || !document.getElementById("bdStartBtn")) return;

  const BD = window.BootDrill;
  const $ = (id) => document.getElementById(id);

  const els = {
    card: $("bootDrillCard"),
    phasePill: $("bdPhasePill"), phaseText: $("bdPhaseText"),
    openInput: $("bdOpenInput"), keyInput: $("bdKeyInput"), capInput: $("bdCapInput"),
    priorityRadios: document.querySelectorAll('input[name="bdPriority"]'),
    startBtn: $("bdStartBtn"),
    submitKeysBtn: $("bdSubmitKeysBtn"), advanceBtn: $("bdAdvanceBtn"),
    autoToggle: $("bdAutoToggle"), intervalInput: $("bdIntervalInput"),
    resetBtn: $("bdResetBtn"), clearLogBtn: $("bdClearLogBtn"),
    openNow: $("bdOpenNow"), openTotal: $("bdOpenTotal"),
    menuFill: $("bdMenuFill"), menuMeta: $("bdMenuMeta"), menuTag: $("bdMenuTag"),
    keyFill: $("bdKeyFill"), keyMeta: $("bdKeyMeta"), keyTag: $("bdKeyTag"),
    outcome: $("bdOutcome"),
    menuTerm: $("bdMenuTerm"), menuBadge: $("bdMenuBadge"),
    resultTerm: $("bdResultTerm"), resultTitle: $("bdResultTitle"), resultBadge: $("bdResultBadge"),
    resultFill: $("bdResultFill"), resultMeta: $("bdResultMeta"),
    statMenu: $("bdStatMenu"), statKeys: $("bdStatKeys"), statResult: $("bdStatResult"),
    statDropped: $("bdStatDropped"), statTotal: $("bdStatTotal"),
    stepTbody: $("bdStepTbody"), tableScroll: $("bdTableScroll"),
    logList: $("bdLogList"),
    presets: document.querySelectorAll(".bd-preset"),
  };

  const MENU_PLACEHOLDER =
    "GRUB 菜单字节尚未开始接收。\n规则：菜单是完整 UTF-8 画面（1013 B），分段到达时只装配、不显示；\n收齐全部字节后这里才整屏出现 GRUB 菜单。";
  const RESULT_PLACEHOLDER =
    "启动项选定后，下一次「推进一步」起才改发对应画面：\n" +
    "  · 按键赶在窗口内收齐 → 发送「MemTest86+ 内存检测」画面；\n" +
    "  · 到期未收齐 → 按默认项 Ubuntu Server 启动，发送 Linux 内核日志画面。";

  const ROW_PHASE_LABEL = { open: "菜单开放", result: "启动画面", done: "结束空步" };
  const PRESETS = {
    // 与 tests/boot_drill_scenario.py 的两组实测参数一致
    catch: { menu_open_steps: 20, key_bytes: 240, step_cap: 64, priority: "menu_first" },
    expire: { menu_open_steps: 18, key_bytes: 256, step_cap: 64, priority: "menu_first" },
  };

  let bd = null;
  let busy = false;
  let autoTimer = null;
  const menuAsm = BD.createStreamAssembler();
  const keysAsm = BD.createStreamAssembler();
  const resultAsm = BD.createStreamAssembler();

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
    const p = (n) => String(n).padStart(2, "0");
    return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}.${String(d.getMilliseconds()).padStart(3, "0")}`;
  }

  function fmtBytes(n) { return Number(n || 0).toLocaleString("zh-CN") + " B"; }

  function bdLog(kind, text) {
    const line = h("div", "log-line " + kind);
    line.appendChild(h("span", "log-ts", clientTs()));
    line.appendChild(document.createTextNode(text));
    els.logList.appendChild(line);
    while (els.logList.children.length > 300) els.logList.removeChild(els.logList.firstChild);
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

  function checkedPriority() {
    const r = document.querySelector('input[name="bdPriority"]:checked');
    return r ? r.value : "menu_first";
  }

  function setCheckedPriority(v) {
    els.priorityRadios.forEach((r) => { r.checked = (r.value === v); });
  }

  // ------------------------------------------------------------------
  // 段 / 事件编排
  // ------------------------------------------------------------------
  function handleBdSegment(item) {
    const seg = item.segment;
    const stream = item.stream;
    const asm = stream === "menu" ? menuAsm : stream === "keys" ? keysAsm : resultAsm;
    const r = asm.ingest(seg);
    if (!r.accepted) {
      bdLog("warn", `⚠ ${stream} 流段偏移不衔接：段 off=${seg.offset}，装配停在 ${r.received}，已拒收`);
      return;
    }
    if (stream === "menu") {
      if (r.complete && r.text) {
        els.menuTerm.textContent = r.text;
        els.menuBadge.textContent = "已整屏上屏";
        els.menuBadge.className = "bd-term-badge badge-ok";
        bdLog("ok", `✔ GRUB 菜单整幅收齐 ${r.total} B（${r.segments} 段），收齐后整屏上屏`);
      } else {
        bdLog("tx", `菜单段 #${seg.seq} off=${seg.offset} +${seg.length}B → 装配 ${r.received}/${r.total}B（未收齐不上屏）`);
      }
    } else if (stream === "keys") {
      if (r.complete) {
        bdLog("ok", `✔ 按键组载荷全部收齐 ${r.total} B（${r.segments} 段）`);
      } else {
        bdLog("tx", `按键段 #${seg.seq} off=${seg.offset} +${seg.length}B → ${r.received}/${r.total}B`);
      }
    } else {
      if (r.complete && r.text) {
        els.resultTerm.textContent = r.text;
        els.resultBadge.textContent = "已整屏显示";
        els.resultBadge.className = "bd-term-badge badge-ok";
        bdLog("ok", `✔ 选定启动项画面整幅收齐 ${r.total} B（${r.segments} 段），整屏显示`);
      } else {
        bdLog("tx", `启动画面段 #${seg.seq} off=${seg.offset} +${seg.length}B → ${r.received}/${r.total}B`);
      }
    }
  }

  function handleBdEvent(ev) {
    switch (ev.type) {
      case "boot_started":
        menuAsm.reset({ total: ev.menu_bytes_total });
        keysAsm.reset({ total: null });
        resultAsm.reset({ total: null });
        els.menuTerm.textContent = MENU_PLACEHOLDER;
        els.resultTerm.textContent = RESULT_PLACEHOLDER;
        els.menuBadge.textContent = "接收中";
        els.menuBadge.className = "bd-term-badge badge-live";
        els.resultBadge.textContent = "待选择";
        els.resultBadge.className = "bd-term-badge";
        els.resultTitle.textContent = "选定启动项后的画面 · 下一步起改发";
        bdLog("info",
          `▶ 新一轮启动演练开始：菜单开放 ${ev.menu_open_steps} 步，按键组 ${ev.key_bytes} B，` +
          `每步上限 ${ev.step_cap} B，调度顺序 ${ev.priority === "keys_first" ? "先送按键" : "优先补齐菜单"}`);
        bdLog("info", "GRUB 菜单已开放并开始计时；现在就可以「提交内存检测按键」（菜单未上屏也允许，每轮一次）");
        break;

      case "boot_keys_submitted":
        keysAsm.reset({ total: ev.key_bytes });
        bdLog("info", `⌨ 按键组已提交（${ev.key_bytes} B，第 ${ev.at_step} 步时入队）：${ev.script || ""}`);
        break;

      case "boot_priority_changed":
        bdLog("info", `调度顺序已切换为「${ev.priority === "keys_first" ? "先送按键" : "优先补齐菜单"}」，下一步生效`);
        break;

      case "boot_cap_changed":
        bdLog("info", `每步字节上限已调整为 ${ev.step_cap} B（对后续步生效，历史行保留当时上限）`);
        break;

      case "boot_menu_completed":
        // 上屏日志在段完成路径输出，这里仅补一条事件轨迹。
        break;

      case "boot_keys_completed":
        bdLog("ok", ev.exact_deadline
          ? `⏱ 按键在菜单开放最后一步（第 ${ev.open_step}/${ev.menu_open_steps} 步）收齐 —— 恰好赶上！`
          : `⏱ 按键于第 ${ev.open_step}/${ev.menu_open_steps} 个开放步收齐`);
        break;

      case "boot_decision":
        if (ev.item === "memtest") {
          bdLog("ok", `★ 决策：${ev.note}`);
        } else {
          bdLog("warn", `⏳ 决策：${ev.note}`);
        }
        break;

      case "boot_result_started":
        resultAsm.reset({ total: ev.total });
        els.resultTitle.textContent = `选定启动项后的画面 · ${ev.title}（${ev.total} B）`;
        els.resultBadge.textContent = "待发送";
        els.resultBadge.className = "bd-term-badge badge-live";
        bdLog("info", `→ 启动项已选定「${ev.title}」；下一次「推进一步」起改发该画面（共 ${ev.total} B）`);
        break;

      case "boot_result_completed":
        break; // 完成上屏日志在段路径输出

      case "boot_advance_idle":
        bdLog("info", "推进为空步：本轮画面均已发完");
        break;

      default:
        bdLog("info", `启动演练事件：${ev.type}`);
    }
  }

  function applyBdItems(items) {
    if (!Array.isArray(items)) return;
    for (const item of items) {
      if (!item) continue;
      if (item.kind === "bd_segment") handleBdSegment(item);
      else if (item.kind === "bd_event") handleBdEvent(item.event);
    }
  }

  // ------------------------------------------------------------------
  // 渲染
  // ------------------------------------------------------------------
  function setBar(fill, meta, received, total) {
    const pct = total ? Math.min(100, (received / total) * 100) : 0;
    fill.style.width = pct.toFixed(1) + "%";
    if (meta) meta.textContent = `${fmtBytes(received)} / ${fmtBytes(total)} · ${Math.round(pct)}%`;
  }

  function setTag(node, text, mod) {
    node.textContent = text;
    node.className = "bd-state-tag" + (mod ? " tag-" + mod : "");
  }

  function renderOutcome(s) {
    const box = els.outcome;
    box.replaceChildren();
    box.className = "bd-outcome";
    const d = s.decision;
    if (!d) return;
    if (d.reason === "keys_collected") {
      box.classList.add("show", "win");
      box.appendChild(h("span", "bd-outcome-icon", "✔"));
      box.appendChild(h("span", "bd-outcome-text", d.exact_deadline
        ? `按键恰好赶在 GRUB 菜单关闭前送达：第 ${d.open_step}/${d.menu_open_steps} 个开放步（最后一步）收齐全部 ${s.key_bytes} B 按键 → 选定「Memory test (memtest86+)」。下一次推进起改发内存检测画面。`
        : `按键已于第 ${d.open_step}/${d.menu_open_steps} 个开放步收齐 → 选定「Memory test (memtest86+)」。下一次推进起改发内存检测画面。`));
    } else {
      const got = s.keys ? s.keys.offset : 0;
      box.classList.add("show", "expire");
      box.appendChild(h("span", "bd-outcome-icon", "⏱"));
      box.appendChild(h("span", "bd-outcome-text",
        `菜单开放 ${d.menu_open_steps} 步到期，按键仅收齐 ${got}/${s.key_bytes} B，剩余 ${d.key_dropped_bytes} B 丢弃；按默认项「Ubuntu Server 24.04.2 LTS」启动，下一次推进起改发 Linux 内核日志画面。`));
    }
  }

  function renderTable(s) {
    const rows = s.step_log || [];
    els.stepTbody.replaceChildren();
    if (!rows.length) {
      const tr = h("tr");
      const td = h("td", "empty", "尚未开始 —— 设置菜单开放步数与按键字节数，点击「开始本轮启动演练」");
      td.colSpan = 10;
      tr.appendChild(td);
      els.stepTbody.appendChild(tr);
      return;
    }
    for (const r of rows) {
      const tr = h("tr", r.phase === "done" ? "row-idle" : "");
      tr.append(
        h("td", "mono", String(r.step)),
        h("td", null, ROW_PHASE_LABEL[r.phase] || r.phase),
        h("td", "num mono", String(r.cap)),
        h("td", "num bd-c-menu", String(r.menu_bytes || 0)),
        h("td", "num bd-c-keys", String(r.key_bytes || 0)),
        h("td", "num bd-c-result", String(r.result_bytes || 0)),
        h("td", "num", String(r.total_bytes || 0)),
        h("td", "num mono", r.menu_offset != null ? `${r.menu_offset}/${s.menu ? s.menu.total : "?"}` : "—"),
        h("td", "num mono", r.key_offset != null && s.keys ? `${r.key_offset}/${s.key_bytes}` : "—"),
        h("td", null, r.note || "")
      );
      els.stepTbody.appendChild(tr);
    }
    els.tableScroll.scrollTop = els.tableScroll.scrollHeight;
  }

  function renderBd(s) {
    bd = s;
    const phase = s.phase || "idle";
    const idle = phase === "idle";
    const open = phase === "open";
    const finished = phase === "done";

    // 阶段 pill
    els.phasePill.className = "bd-phase-pill phase-" + phase;
    els.phaseText.textContent = {
      idle: "未开始",
      open: `菜单开放中 · 第 ${s.open_step}/${s.menu_open_steps} 步`,
      result: s.decision && s.decision.item === "memtest" ? "已选定内存检测 · 发送对应画面" : "已按默认项启动 · 发送内核画面",
      done: "本轮演练完成",
    }[phase] || phase;

    // 窗口计数
    els.openNow.textContent = String(s.open_step || 0);
    els.openTotal.textContent = String(s.menu_open_steps || "—");

    // 输入框：活动轮次中锁定开局参数；cap 始终可调（对后续步生效）
    if (document.activeElement !== els.openInput) els.openInput.value = String(s.menu_open_steps);
    if (document.activeElement !== els.keyInput) els.keyInput.value = String(s.key_bytes);
    if (document.activeElement !== els.capInput) els.capInput.value = String(s.step_cap);
    els.openInput.disabled = !idle;
    els.keyInput.disabled = !idle;
    els.priorityRadios.forEach((r) => { r.disabled = !(idle || open); });
    setCheckedPriority(s.priority || "menu_first");

    // 按钮状态
    els.startBtn.disabled = busy;
    els.submitKeysBtn.disabled = busy || !open || !!(s.keys && s.keys.submitted);
    els.submitKeysBtn.textContent = (s.keys && s.keys.submitted)
      ? "✓ 按键已提交（每轮仅一次）"
      : "⌨ 提交内存检测按键（仅一次）";
    els.advanceBtn.disabled = busy || idle || finished;
    els.resetBtn.disabled = busy || idle;

    // 自动推进在结束/空闲时停掉
    if ((idle || finished) && els.autoToggle.checked) {
      els.autoToggle.checked = false;
      if (autoTimer) { clearInterval(autoTimer); autoTimer = null; }
    }

    // 菜单流
    if (s.menu) {
      setBar(els.menuFill, null, s.menu.offset, s.menu.total);
      els.menuMeta.textContent = `${fmtBytes(s.menu.offset)} / ${fmtBytes(s.menu.total)} · ${s.menu.segments} 段`;
      if (s.menu.complete) setTag(els.menuTag, "已收齐上屏", "ok");
      else if (open) setTag(els.menuTag, `接收中 ${Math.round((s.menu.offset / s.menu.total) * 100)}%`, "live");
      else setTag(els.menuTag, "已停止", "idle");
      if (s.menu.complete && els.menuTerm.textContent.indexOf("GRUB  version") === -1
          && menuAsm.snapshot().text) {
        els.menuTerm.textContent = menuAsm.snapshot().text;
      }
    } else {
      els.menuFill.style.width = "0%";
      els.menuMeta.textContent = "未开始";
      setTag(els.menuTag, "—", "idle");
    }

    // 按键流
    if (s.keys) {
      setBar(els.keyFill, null, s.keys.offset, s.keys.total);
      els.keyMeta.textContent = `${fmtBytes(s.keys.offset)} / ${fmtBytes(s.keys.total)} · ${s.keys.segments} 段`;
      if (s.keys.complete) setTag(els.keyTag, "已收齐 ✓", "ok");
      else if (s.decision && s.decision.reason === "deadline_default") setTag(els.keyTag, `未收齐 · 丢弃 ${s.key_dropped_bytes} B`, "drop");
      else if (open) setTag(els.keyTag, `传输中 ${Math.round((s.keys.offset / s.keys.total) * 100)}%`, "live");
      else setTag(els.keyTag, "等待", "idle");
    } else {
      els.keyFill.style.width = "0%";
      els.keyMeta.textContent = "尚未提交（菜单上屏前也可提交）";
      setTag(els.keyTag, "未提交", "idle");
    }

    // 结果画面流
    if (s.result) {
      setBar(els.resultFill, els.resultMeta, s.result.offset, s.result.total);
      els.resultBadge.textContent = s.result.complete ? "已整屏显示" : `接收中 ${s.result.segments} 段`;
      els.resultBadge.className = "bd-term-badge " + (s.result.complete ? "badge-ok" : "badge-live");
      if (s.result.complete && resultAsm.snapshot().text
          && els.resultTerm.textContent.indexOf("MemTest86+  v") === -1
          && els.resultTerm.textContent.indexOf("Linux version") === -1) {
        els.resultTerm.textContent = resultAsm.snapshot().text;
      }
    } else {
      els.resultFill.style.width = "0%";
      els.resultMeta.textContent = "尚未选定启动项";
    }

    // 记账
    els.statMenu.textContent = fmtBytes(s.totals.menu_bytes);
    els.statKeys.textContent = fmtBytes(s.totals.key_bytes);
    els.statResult.textContent = fmtBytes(s.totals.result_bytes);
    els.statDropped.textContent = fmtBytes(s.totals.key_dropped_bytes);
    els.statTotal.textContent = fmtBytes(s.totals.sent_bytes);

    renderOutcome(s);
    renderTable(s);
  }

  // ------------------------------------------------------------------
  // 动作
  // ------------------------------------------------------------------
  async function runBdAction(fn) {
    if (busy) return null;
    busy = true;
    els.card.classList.add("is-busy");
    try {
      const data = await fn();
      if (data && data.state) {
        applyBdItems(data.items);
        renderBd(data.state);
      }
      return data;
    } catch (err) {
      bdLog("danger", "操作失败：" + err.message);
      if (err.data && err.data.state) renderBd(err.data.state);
      return null;
    } finally {
      busy = false;
      els.card.classList.remove("is-busy");
      if (bd) renderBd(bd);
    }
  }

  function readSetup() {
    const n = parseInt(els.openInput.value, 10);
    const k = parseInt(els.keyInput.value, 10);
    const c = parseInt(els.capInput.value, 10);
    if (!Number.isInteger(n) || n < 1 || n > 500) {
      bdLog("danger", "菜单开放步数必须是 1–500 之间的整数"); return null;
    }
    if (!Number.isInteger(k) || k < 1 || k > 65536) {
      bdLog("danger", "按键组链路字节数必须是 1–65536 之间的整数"); return null;
    }
    if (!Number.isInteger(c) || c < 1 || c > 65536) {
      bdLog("danger", "每步字节上限必须是 1–65536 之间的整数"); return null;
    }
    return { menu_open_steps: n, key_bytes: k, step_cap: c, priority: checkedPriority() };
  }

  async function startRound() {
    const params = readSetup();
    if (!params) return;
    stopAuto();
    await runBdAction(() => api("/api/boot-drill/start", params));
    if (els.autoToggle.checked) { /* 用户仍可手动再开 */ }
  }

  async function submitKeys() {
    await runBdAction(() => api("/api/boot-drill/submit-keys", {}));
  }

  async function advanceOnce() {
    if (busy) return;
    await runBdAction(() => api("/api/boot-drill/advance", {}));
  }

  async function applyCapLive() {
    const c = parseInt(els.capInput.value, 10);
    if (!Number.isInteger(c) || c < 1 || c > 65536) {
      bdLog("danger", "每步字节上限必须是 1–65536 之间的整数");
      if (bd) els.capInput.value = String(bd.step_cap);
      return;
    }
    if (!bd || bd.phase === "idle") {
      bdLog("info", `上限 ${c} B/步 将在开始本轮时使用`);
      return;
    }
    await runBdAction(() => api("/api/boot-drill/config", { step_cap: c }));
  }

  async function changePriority() {
    const p = checkedPriority();
    if (!bd || bd.phase !== "open") return; // 空闲时仅作为开局选择
    await runBdAction(() => api("/api/boot-drill/priority", { priority: p }));
  }

  function stopAuto() {
    if (autoTimer) { clearInterval(autoTimer); autoTimer = null; }
    els.autoToggle.checked = false;
  }

  async function resetRound() {
    stopAuto();
    try {
      const data = await api("/api/boot-drill/reset", {});
      bd = data.state;
      menuAsm.reset({ total: null });
      keysAsm.reset({ total: null });
      resultAsm.reset({ total: null });
      els.menuTerm.textContent = MENU_PLACEHOLDER;
      els.resultTerm.textContent = RESULT_PLACEHOLDER;
      els.menuBadge.textContent = "未上屏";
      els.menuBadge.className = "bd-term-badge";
      els.resultBadge.textContent = "待选择";
      els.resultBadge.className = "bd-term-badge";
      els.resultTitle.textContent = "选定启动项后的画面 · 下一步起改发";
      els.logList.replaceChildren();
      bdLog("info", "启动演练已重置：参数回到表单当前值，可重新开始一轮");
      renderBd(bd);
    } catch (err) {
      bdLog("danger", "重置失败：" + err.message);
    }
  }

  // ------------------------------------------------------------------
  // 事件绑定
  // ------------------------------------------------------------------
  els.startBtn.addEventListener("click", startRound);
  els.submitKeysBtn.addEventListener("click", submitKeys);
  els.advanceBtn.addEventListener("click", advanceOnce);
  els.resetBtn.addEventListener("click", resetRound);
  els.clearLogBtn.addEventListener("click", () => { els.logList.replaceChildren(); });

  els.presets.forEach((btn) => btn.addEventListener("click", () => {
    const p = PRESETS[btn.dataset.preset];
    if (!p) return;
    els.openInput.value = String(p.menu_open_steps);
    els.keyInput.value = String(p.key_bytes);
    els.capInput.value = String(p.step_cap);
    setCheckedPriority(p.priority);
    bdLog("info", btn.dataset.preset === "catch"
      ? "已填入「恰好赶上」预设：64 B/步 · 开放 20 步 · 按键 240 B · 优先补齐菜单（开始后请提交按键并推进 20 步）"
      : "已填入「到期未收齐」预设：64 B/步 · 开放 18 步 · 按键 256 B · 优先补齐菜单（开始后请提交按键并推进 18 步）");
  }));

  els.capInput.addEventListener("change", applyCapLive);
  els.capInput.addEventListener("keydown", (e) => { if (e.key === "Enter") applyCapLive(); });
  els.priorityRadios.forEach((r) => r.addEventListener("change", changePriority));

  els.autoToggle.addEventListener("change", () => {
    if (!els.autoToggle.checked) {
      if (autoTimer) { clearInterval(autoTimer); autoTimer = null; }
      bdLog("info", "启动演练自动推进已停止");
      return;
    }
    if (!bd || bd.phase === "idle" || bd.phase === "done") {
      els.autoToggle.checked = false;
      bdLog("warn", "请先「开始本轮启动演练」再开启自动推进");
      return;
    }
    const ms = Math.max(100, parseInt(els.intervalInput.value, 10) || 600);
    bdLog("info", `启动演练自动推进开启：每 ${ms} ms 一步`);
    autoTimer = setInterval(() => { if (!busy) advanceOnce(); }, ms);
  });
  els.intervalInput.addEventListener("change", () => {
    if (els.autoToggle.checked) {
      els.autoToggle.checked = false;
      els.autoToggle.dispatchEvent(new Event("change"));
    }
  });

  // 卡片内空格 / → 推进；stopPropagation 防止触发主页 app.js 的全局空格推进。
  els.card.addEventListener("keydown", (e) => {
    const tag = (e.target && e.target.tagName) || "";
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
    if (e.code === "Space" || e.code === "ArrowRight") {
      e.preventDefault();
      e.stopPropagation();
      if (bd && (bd.phase === "open" || bd.phase === "result")) advanceOnce();
    }
  });

  // ------------------------------------------------------------------
  // 初始化：拉取权威状态并水化（刷新页面也能恢复本轮进度）
  // ------------------------------------------------------------------
  async function init() {
    try {
      const s = await api("/api/boot-drill/state");
      bd = s;
      if (s.phase !== "idle") {
        menuAsm.reset({ total: s.menu ? s.menu.total : null });
        keysAsm.reset({ total: s.keys ? s.keys.total : null });
        resultAsm.reset({ total: s.result ? s.result.total : null });
        if (s.menu && s.menu.partial_b64) {
          try { menuAsm.seed(BD.base64ToBytes(s.menu.partial_b64)); } catch (_) {}
        }
        if (s.keys && s.keys.partial_b64) {
          try { keysAsm.seed(BD.base64ToBytes(s.keys.partial_b64)); } catch (_) {}
        }
        if (s.result && s.result.partial_b64) {
          try { resultAsm.seed(BD.base64ToBytes(s.result.partial_b64)); } catch (_) {}
        }
        const ms = menuAsm.snapshot();
        if (ms.complete && ms.text) els.menuTerm.textContent = ms.text;
        const rs = resultAsm.snapshot();
        if (rs.complete && rs.text) els.resultTerm.textContent = rs.text;
      }
      renderBd(s);
      bdLog("info", "启动演练面板就绪：设置菜单开放步数与按键字节数，开始后可先提交按键再逐步竞速");
    } catch (err) {
      bdLog("danger", "无法获取启动演练状态：" + err.message);
    }
  }

  init();
})();
