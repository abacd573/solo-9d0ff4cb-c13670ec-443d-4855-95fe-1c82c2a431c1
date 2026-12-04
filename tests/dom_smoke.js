/*
 * tests/dom_smoke.js —— 用 jsdom 加载真实 index.html + receiver.js + app.js，
 * 在 DOM 中点击控件，验证前端接线与完整交互链路（无需真实浏览器）。
 *
 * 依赖（可选，不影响零依赖的 test_receiver.js）：
 *   npm install jsdom
 *   BASE_URL=http://127.0.0.1:8013 node tests/dom_smoke.js
 * 找不到 jsdom 时打印 SKIP 并以 0 退出。
 */
"use strict";

let JSDOM, VirtualConsole;
try {
  ({ JSDOM, VirtualConsole } = require("jsdom"));
} catch (_) {
  console.log("SKIP: 未安装 jsdom（npm i jsdom 后可运行 DOM 冒烟）");
  process.exit(0);
}

const BASE_URL = process.env.BASE_URL || "http://127.0.0.1:8013";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function waitFor(pred, timeout = 8000, label = "condition") {
  const t0 = Date.now();
  let lastErr = null;
  while (Date.now() - t0 < timeout) {
    try {
      if (pred()) return;
    } catch (e) { lastErr = e; }
    await sleep(40);
  }
  throw new Error(`等待超时：${label}${lastErr ? "（" + lastErr.message + "）" : ""}`);
}

async function post(path, body) {
  const res = await fetch(BASE_URL + path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  return res.json();
}

async function main() {
  // 保证从干净会话开始
  await post("/api/reset", {});

  const pageErrors = [];
  const vc = new VirtualConsole();
  vc.on("jsdomError", (e) => pageErrors.push("jsdomError: " + (e.error && e.error.stack || e.message)));
  vc.on("error", (...a) => pageErrors.push("console.error: " + a.join(" ")));

  const dom = await JSDOM.fromURL(BASE_URL + "/", {
    runScripts: "dangerously",
    resources: "usable",
    virtualConsole: vc,
    beforeParse(window) {
      // 让页面里的相对 fetch 走 Node 的全局 fetch（补绝对 URL）
      window.fetch = (input, init) => {
        const url = typeof input === "string" ? new URL(input, window.location.origin).toString() : input;
        return globalThis.fetch(url, init);
      };
      window.TextDecoder = TextDecoder;
      window.TextEncoder = TextEncoder;
      if (!window.atob) window.atob = (s) => Buffer.from(s, "base64").toString("binary");
      if (!window.btoa) window.btoa = (s) => Buffer.from(s, "binary").toString("base64");
    },
  });

  const { window } = dom;
  const doc = window.document;

  // 1) 初始化：5 张画面卡片、初始日志、统计渲染
  await waitFor(() => doc.querySelectorAll("#screenGrid .screen-card-btn").length === 5,
    10000, "5 张画面卡片");
  await waitFor(() => doc.querySelectorAll("#logList .log-line").length >= 2,
    5000, "初始化日志");
  console.log("ok - 页面加载，5 幅画面卡片渲染，初始化日志出现");

  const rowCount = () => doc.querySelectorAll("#stepTbody tr").length;
  const logText = () => doc.getElementById("logList").textContent;
  const stat = (id) => doc.getElementById(id).textContent;

  async function advanceOnce(expectedStep) {
    await waitFor(() => !doc.getElementById("advanceBtn").disabled, 6000,
      `推进按钮可用（step ${expectedStep}）`);
    doc.getElementById("advanceBtn").click();
    await waitFor(() => stat("statSteps") === String(expectedStep), 8000,
      `步数到达 ${expectedStep}`);
  }

  // 2) 设上限 32 并推进 4 步（默认首幅 bios-post；表中始终有行，故用步数判断）
  const capInput = doc.getElementById("capInput");
  capInput.value = "32";
  doc.getElementById("capApply").click();
  await waitFor(() => stat("statSteps") === "0", 3000, "重置后步数为 0");
  await sleep(150);
  for (let n = 1; n <= 4; n += 1) await advanceOnce(n);
  if (stat("statSent") !== "128 B") throw new Error("累计实发应为 128 B，实际 " + stat("statSent"));
  if (rowCount() !== 4) throw new Error("明细表应有 4 行数据，实际 " + rowCount());
  console.log("ok - 设 cap=32，推进 4 步，累计实发 128 B，明细表 4 行");

  // 3) 选 preempt 策略并点击 login-prompt 卡片（中途换画）
  doc.querySelector('input[name="policy"][value="preempt"]').checked = true;
  const loginCard = doc.querySelector('.screen-card-btn[data-id="login-prompt"]');
  if (!loginCard) throw new Error("找不到 login-prompt 卡片");
  loginCard.click();
  await waitFor(() => stat("statDiscard") === "128 B", 6000, "作废统计 128 B");
  await waitFor(() => doc.querySelectorAll("#discardTbody tr").length === 1, 6000, "作废表 1 行");
  const reasonText = doc.querySelector("#discardTbody .reason-tag").textContent;
  if (!reasonText.includes("放弃旧画面")) throw new Error("作废原因标签不对：" + reasonText);
  if (!logText().includes("frame_aborted") && !logText().includes("作废已发残片 128 B")) {
    throw new Error("日志缺少作废事件");
  }
  console.log("ok - preempt 中途换画：作废 128 B 入账，作废表/日志正确");

  // 4) 推进到 login 整幅收齐（495B / 32 = 16 段 → 第 5..20 步）
  for (let n = 5; n <= 20; n += 1) await advanceOnce(n);
  await waitFor(() => !doc.getElementById("freshBadge").hidden, 4000, "login 整幅显示");
  const term = doc.getElementById("terminal").textContent;
  if (!term.includes("oob-node-01 login: administrator") ||
      !term.includes("administrator@oob-node-01:~$")) {
    throw new Error("终端未整屏显示 login 画面，实际开头：" + term.slice(0, 160));
  }
  if (doc.getElementById("terminalTitle").textContent !==
      `服务器开机画面 · 系统登录提示符 · 整幅 495 B / 16 段`) {
    // 标题里应带画面名与整幅统计（段数随切分固定为 16）
    console.log("  （终端标题实际为：" + doc.getElementById("terminalTitle").textContent + "）");
  }
  console.log("ok - 新画面收齐后整屏显示 login-prompt（含中文与提示符），新鲜徽章出现");

  // 5) 断线：停发、最后完整幅标旧、按钮状态切换
  doc.getElementById("disconnectBtn").click();
  await waitFor(() => doc.getElementById("linkPill").classList.contains("down"),
    6000, "链路 pill 变断线");
  await waitFor(() => !doc.getElementById("staleBadge").hidden, 6000, "旧画面徽章");
  if (!doc.getElementById("advanceBtn").disabled) throw new Error("断线后推进按钮应禁用");
  if (doc.getElementById("reconnectBtn").disabled) throw new Error("断线后重连按钮应可用");
  console.log("ok - 断线：状态 pill 变红、最后完整 login 标【旧画面】、推进禁用");

  // 6) 重连：新 conn；旧连接最后两段迟到片段被前端拒收并上报
  doc.getElementById("reconnectBtn").click();
  await waitFor(() => !doc.getElementById("linkPill").classList.contains("down"),
    6000, "链路恢复");
  await waitFor(() => doc.getElementById("connId").textContent === "#2", 6000, "conn #2");
  await waitFor(() => logText().includes("丢弃旧连接迟到片段"), 6000, "迟到片段丢弃日志");
  await waitFor(() => stat("statLate") === "2 段", 8000, "拒收计数 2 段");
  console.log("ok - 重连：conn=#2，旧连接 2 个迟到片段被前端按 conn 拒收并计数");

  // 7) 重连后从头传完 login（16 段 → 第 21..36 步），旧徽章消失、新鲜徽章回来
  for (let n = 21; n <= 36; n += 1) await advanceOnce(n);
  await waitFor(() => doc.getElementById("staleBadge").hidden &&
    !doc.getElementById("freshBadge").hidden, 4000, "重传完成后徽章翻转");
  const term2 = doc.getElementById("terminal").textContent;
  if (!term2.includes("Ubuntu 24.04.2 LTS")) throw new Error("重连后画面内容不正确");
  console.log("ok - 重连后当前画面从 0 重传并整屏恢复，旧标记清除");

  // 8) 重置按钮恢复初始
  doc.getElementById("resetBtn").click();
  await waitFor(() => stat("statSent") === "0 B" && stat("statDiscard") === "0 B",
    6000, "重置统计清零");
  await waitFor(() => doc.getElementById("connId").textContent === "#1", 6000, "重置 conn #1");
  console.log("ok - 重置按钮：统计与连接世代归零");

  await sleep(300);
  if (pageErrors.length) {
    console.error("\n页面脚本错误：\n" + pageErrors.join("\n"));
    process.exit(1);
  }
  console.log("\nDOM 冒烟全部通过（jsdom 真实执行 app.js/receiver.js 并点击全流程）");
  dom.window.close();
}

main().catch((err) => {
  console.error("DOM 冒烟失败：", err);
  process.exit(1);
});
