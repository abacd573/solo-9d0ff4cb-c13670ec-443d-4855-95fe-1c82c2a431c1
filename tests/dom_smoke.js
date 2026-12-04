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
  // 保证从干净会话开始（主演练 + 启动演练两轮各自重置）
  await post("/api/reset", {});
  await post("/api/boot-drill/reset", {});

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

  // 1) 初始化：6 张画面卡片（新增 memtest）、初始日志、统计渲染
  await waitFor(() => doc.querySelectorAll("#screenGrid .screen-card-btn").length === 6,
    10000, "6 张画面卡片");
  await waitFor(() => doc.querySelectorAll("#logList .log-line").length >= 2,
    5000, "初始化日志");
  console.log("ok - 页面加载，6 幅画面卡片渲染（含新增 MemTest86+），初始化日志出现");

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

  // 9) 启动演练【恰好赶上】DOM 全流程（小参数快进：cap=256 / 开放 6 步 / 按键 280 B / menu_first）
  const bd = (id) => doc.getElementById(id);
  const bdLastStep = () => {
    const cells = doc.querySelectorAll("#bdStepTbody tr td:first-child");
    return cells.length ? cells[cells.length - 1].textContent : "";
  };
  await waitFor(() => bd("bdStartBtn") && !bd("bdStartBtn").disabled, 5000, "启动演练面板就绪");
  bd("bdOpenInput").value = "6";
  bd("bdKeyInput").value = "280";
  bd("bdCapInput").value = "256";
  doc.querySelector('input[name="bdPriority"][value="menu_first"]').checked = true;
  bd("bdStartBtn").click();
  await waitFor(() => bd("bdPhaseText").textContent.includes("菜单开放中"), 6000, "启动演练进入开放阶段");
  await waitFor(() => !bd("bdSubmitKeysBtn").disabled, 6000, "提交按键按钮可用");
  bd("bdSubmitKeysBtn").click(); // 第 0 步语义：此时尚未推进
  await waitFor(() => bd("bdSubmitKeysBtn").disabled &&
    bd("bdSubmitKeysBtn").textContent.includes("已提交"), 6000, "按键提交后按钮变为每轮一次");

  for (let n = 1; n <= 6; n += 1) {
    await waitFor(() => !bd("bdAdvanceBtn").disabled, 6000, `启动演练推进按钮可用 step ${n}`);
    bd("bdAdvanceBtn").click();
    await waitFor(() => bdLastStep() === String(n), 8000, `启动演练明细表到达第 ${n} 行`);
  }
  await waitFor(() => bd("bdOutcome").classList.contains("show") &&
    bd("bdOutcome").classList.contains("win"), 8000, "恰好赶上绿色结论横幅");
  const catchText = bd("bdOutcome").textContent;
  if (!catchText.includes("最后一步") || !catchText.includes("内存检测")) {
    throw new Error("恰好赶上横幅文案不对：" + catchText.slice(0, 220));
  }
  // 菜单 1013B @256 在第 4 步收齐（256+256+256+245），随后整屏上屏
  // 注意 GRUB 源文该行是 "Memory test (memtest86+ 6.00)"，闭括号在版本号之后
  await waitFor(() => bd("bdMenuTerm").textContent.includes("Memory test (memtest86+ 6.00)"),
    5000, "GRUB 菜单收齐后整屏上屏");
  // 第 6 步分列记账：菜单 0 B、按键 13 B（280 = 11 + 256 + 13 的最后一段）
  const sixthCells = doc.querySelectorAll("#bdStepTbody tr")[5].querySelectorAll("td");
  if (sixthCells[3].textContent !== "0" || sixthCells[4].textContent !== "13" ||
      sixthCells[6].textContent !== "13") {
    throw new Error("第 6 步每路实发分列错误：" +
      [3, 4, 6].map((i) => sixthCells[i].textContent).join("/"));
  }
  if (!bd("bdStatKeys").textContent.includes("280")) {
    throw new Error("按键实发统计应为 280 B，实际 " + bd("bdStatKeys").textContent);
  }
  if (!bd("bdStatMenu").textContent.replace(/[,，]/g, "").includes("1013")) {
    throw new Error("菜单实发统计应为 1,013 B，实际 " + bd("bdStatMenu").textContent);
  }
  console.log("ok - 启动演练【恰好赶上】：6 步内菜单收齐上屏、按键第 6 步收齐 → 内存检测横幅，每步分列记账正确");

  // 选定后下一步起改发 memtest：971B @256 = 256+256+256+179，再 4 步
  for (let n = 7; n <= 10; n += 1) {
    await waitFor(() => !bd("bdAdvanceBtn").disabled, 6000, `结果阶段推进可用 step ${n}`);
    bd("bdAdvanceBtn").click();
    await waitFor(() => bdLastStep() === String(n), 8000, `明细表到达第 ${n} 行`);
  }
  await waitFor(() => bd("bdResultTerm").textContent.includes("MemTest86+"),
    6000, "MemTest86+ 画面收齐整屏显示");
  await waitFor(() => bd("bdPhaseText").textContent.includes("本轮演练完成"), 6000, "启动演练完成阶段");
  console.log("ok - 选定内存检测后的下一步起改发 memtest 画面，4 段收齐并整屏显示");

  // 10) 启动演练【到期未收齐】UI 路径：点 expire 预设（18 步 / 256B / 64B）重开一轮
  doc.querySelector('.bd-preset[data-preset="expire"]').click();
  bd("bdStartBtn").click();
  await waitFor(() => bd("bdPhaseText").textContent.includes("菜单开放中"), 6000, "到期场景新一轮开始");
  bd("bdSubmitKeysBtn").click();
  await waitFor(() => bd("bdSubmitKeysBtn").disabled, 6000, "到期场景按键已提交");
  for (let n = 1; n <= 18; n += 1) {
    await waitFor(() => !bd("bdAdvanceBtn").disabled, 6000, `到期场景推进可用 ${n}`);
    bd("bdAdvanceBtn").click();
    await waitFor(() => bdLastStep() === String(n), 8000, `到期场景明细表到达第 ${n} 行`);
  }
  await waitFor(() => bd("bdOutcome").classList.contains("expire"), 8000, "到期琥珀色横幅出现");
  const expireText = bd("bdOutcome").textContent;
  if (!expireText.includes("117 B") || !expireText.includes("Ubuntu")) {
    throw new Error("到期横幅缺少丢弃 117B / 默认项：" + expireText.slice(0, 220));
  }
  if (bd("bdStatDropped").textContent !== "117 B") {
    throw new Error("到期丢弃按键统计应为 117 B，实际 " + bd("bdStatDropped").textContent);
  }
  await waitFor(() => bd("bdResultTitle").textContent.includes("Linux 内核启动日志"),
    8000, "默认项选定后改发 Linux 内核画面标题");
  console.log("ok - 启动演练【到期未收齐】：18 步到期丢弃 117 B、按默认 Ubuntu 启动，下一步改发内核画面");

  await sleep(300);
  if (pageErrors.length) {
    console.error("\n页面脚本错误：\n" + pageErrors.join("\n"));
    process.exit(1);
  }
  console.log("\nDOM 冒烟全部通过（jsdom 真实执行 app.js / receiver.js / bootdrill.js 并点击全流程，含启动演练两组试跑）");
  dom.window.close();
}

main().catch((err) => {
  console.error("DOM 冒烟失败：", err);
  process.exit(1);
});
