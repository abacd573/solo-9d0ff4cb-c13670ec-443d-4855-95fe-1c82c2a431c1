/*
 * tests/test_receiver.js —— 直接加载 static/receiver.js（与浏览器同一份 UMD），
 * 在 Node 下验证分段 UTF-8 装配、整幅才解码、conn/gen/offset 拒收规则。
 * 运行：node tests/test_receiver.js
 */
"use strict";

const assert = require("node:assert/strict");
const { createAssembler, base64ToBytes } = require("../static/receiver.js");

let passed = 0;
function test(name, fn) {
  try {
    fn();
    passed += 1;
    console.log(`  ok - ${name}`);
  } catch (err) {
    console.error(`  FAIL - ${name}\n${err && err.stack ? err.stack : err}`);
    process.exitCode = 1;
  }
}

function b64FromBytes(bytes) {
  return Buffer.from(bytes).toString("base64");
}

/** 按任意字节边界把 UTF-8 文本切成段（模拟服务端 raw byte slice）。 */
function sliceSegments(text, cutEvery, meta) {
  const raw = Buffer.from(text, "utf-8");
  const segs = [];
  let offset = 0;
  let seq = 0;
  while (offset < raw.length) {
    const piece = raw.subarray(offset, Math.min(raw.length, offset + cutEvery));
    seq += 1;
    segs.push({
      conn_id: meta.conn_id,
      gen: meta.gen,
      screen_id: meta.screen_id,
      seq,
      offset,
      length: piece.length,
      data_b64: b64FromBytes(piece),
    });
    offset += piece.length;
  }
  return segs;
}

const SCREEN = [
  "╔══════════════════════════════════════════════╗",
  "║  带外管理网限速演练 · BIOS POST 自检画面      ║",
  "╚══════════════════════════════════════════════╝",
  "",
  "  CPU  : Xeon Gold 6430 ........................ OK",
  "  OOB  : ipmi0 192.168.7.20  带外管理口 ....... Link Up",
  "  进度：汉字 3 字节，可能被 7 字节切分边界切断。",
  "administrator@oob-node-01:~$ _",
].join("\n");
const TOTAL = Buffer.byteLength(SCREEN, "utf-8");

console.log("receiver.js 装配器测试");

test("任意字节边界切段（含被切断的多字节汉字）仍能整幅还原 UTF-8", () => {
  for (const cut of [1, 2, 3, 7, 16, 64]) {
    const a = createAssembler();
    a.reset({ connId: 1, gen: 1, screenId: "bios-post", total: TOTAL });
    const segs = sliceSegments(SCREEN, cut, { conn_id: 1, gen: 1, screen_id: "bios-post" });
    let last = null;
    for (const seg of segs) last = a.ingest(seg);
    assert.equal(last.accepted, true);
    assert.equal(last.complete, true, `cut=${cut} 应收齐`);
    assert.equal(last.text, SCREEN, `cut=${cut} 文本必须逐字一致`);
    assert.equal(last.received, TOTAL);
  }
});

test("收齐之前不产出文本（整幅才显示）", () => {
  const a = createAssembler();
  a.reset({ connId: 1, gen: 1, screenId: "x", total: TOTAL });
  const segs = sliceSegments(SCREEN, 32, { conn_id: 1, gen: 1, screen_id: "x" });
  for (let i = 0; i < segs.length - 1; i += 1) {
    const r = a.ingest(segs[i]);
    assert.equal(r.complete, false);
    assert.equal(r.text, null);
  }
  const done = a.ingest(segs[segs.length - 1]);
  assert.equal(done.complete, true);
  assert.equal(done.text, SCREEN);
});

test("旧连接 conn_id 的迟到片段被拒收且不进缓冲", () => {
  const a = createAssembler();
  a.reset({ connId: 2, gen: 3, screenId: "login", total: TOTAL });
  const oldSegs = sliceSegments(SCREEN, 32, { conn_id: 1, gen: 2, screen_id: "login" });
  const before = a.snapshot().received;
  const r = a.ingest(oldSegs[0]);
  assert.equal(r.accepted, false);
  assert.equal(r.reason, "conn");
  assert.equal(a.snapshot().received, before);
  // 新连接的正确段仍可正常装配
  const newSegs = sliceSegments(SCREEN, 32, { conn_id: 2, gen: 3, screen_id: "login" });
  let last;
  for (const s of newSegs) last = a.ingest(s);
  assert.equal(last.complete, true);
  assert.equal(last.text, SCREEN);
});

test("gen / screen_id 不符的作废残片不能拼进下一幅", () => {
  const a = createAssembler();
  a.reset({ connId: 1, gen: 2, screenId: "new-screen", total: 10 });
  const stale = {
    conn_id: 1, gen: 1, screen_id: "old-screen", seq: 1, offset: 0,
    length: 4, data_b64: b64FromBytes(Buffer.from("OLD!", "utf-8")),
  };
  assert.equal(a.ingest(stale).reason, "gen");
  const wrongScreen = { ...stale, gen: 2, screen_id: "other" };
  assert.equal(a.ingest(wrongScreen).reason, "gen");
  assert.equal(a.snapshot().received, 0);
});

test("偏移不衔接（乱序/重复）被拒收", () => {
  const a = createAssembler();
  a.reset({ connId: 1, gen: 1, screenId: "x", total: 100 });
  const seg = (offset, bytes) => ({
    conn_id: 1, gen: 1, screen_id: "x", seq: 1, offset,
    length: bytes.length, data_b64: b64FromBytes(bytes),
  });
  assert.equal(a.ingest(seg(0, Buffer.from("abcd"))).accepted, true);
  const bad = a.ingest(seg(10, Buffer.from("efgh")));
  assert.equal(bad.accepted, false);
  assert.equal(bad.reason, "offset");
  assert.equal(a.snapshot().received, 4);
});

test("reset 与 seed 水化可用", () => {
  const a = createAssembler();
  a.reset({ connId: 1, gen: 1, screenId: "x", total: TOTAL });
  const firstHalf = Buffer.from(SCREEN, "utf-8").subarray(0, 40);
  a.seed(new Uint8Array(firstHalf));
  assert.equal(a.snapshot().received, 40);
  const rest = Buffer.from(SCREEN, "utf-8").subarray(40);
  const r = a.ingest({
    conn_id: 1, gen: 1, screen_id: "x", seq: 99, offset: 40,
    length: rest.length, data_b64: b64FromBytes(rest),
  });
  assert.equal(r.complete, true);
  assert.equal(r.text, SCREEN);

  a.reset({ connId: 9, gen: 9, screenId: "y", total: 1 });
  assert.equal(a.snapshot().received, 0);
  assert.equal(base64ToBytes(b64FromBytes(Buffer.from("中文"))).length, 6);
});

if (process.exitCode) {
  console.error(`\nreceiver 测试存在失败`);
} else {
  console.log(`\nreceiver.js 全部 ${passed} 组测试通过`);
}
