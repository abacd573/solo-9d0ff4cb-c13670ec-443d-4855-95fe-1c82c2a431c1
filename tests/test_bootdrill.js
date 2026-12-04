/*
 * tests/test_bootdrill.js —— 直接加载 static/bootdrill.js（与浏览器同一份 UMD），
 * 在 Node 下验证启动演练三路字节流装配器：任意边界切分（含被切断的汉字）、
 * 收齐才解码、偏移断裂拒收、reset/seed 水化。
 * 运行：node tests/test_bootdrill.js
 */
"use strict";

const assert = require("node:assert/strict");
const BD = require("../static/bootdrill.js");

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

function b64(bytes) { return Buffer.from(bytes).toString("base64"); }

function segmentsOf(text, cutEvery) {
  const raw = Buffer.from(text, "utf-8");
  const segs = [];
  let offset = 0;
  let seq = 0;
  while (offset < raw.length) {
    const piece = raw.subarray(offset, Math.min(raw.length, offset + cutEvery));
    seq += 1;
    segs.push({ seq, offset, length: piece.length, data_b64: b64(piece) });
    offset += piece.length;
  }
  return { segs, total: raw.length };
}

const GRUB_LIKE = [
  "GNU GRUB  version 2.06",
  "  ┌────────────────────────────────────────────────────────────┐",
  "  │ * Ubuntu Server 24.04.2 LTS                               │",
  "  │   Memory test (memtest86+ 6.00)                           │",
  "  └────────────────────────────────────────────────────────────┘",
  "  默认启动项：Ubuntu Server；倒计时由推进步数驱动。",
].join("\n");

console.log("bootdrill.js 启动演练装配器测试");

test("1/2/3/7/16/64 字节任意边界切分都能整幅还原（含被切断的 3 字节汉字）", () => {
  for (const cut of [1, 2, 3, 7, 16, 64]) {
    const { segs, total } = segmentsOf(GRUB_LIKE, cut);
    const asm = BD.createStreamAssembler();
    asm.reset({ total });
    let last = null;
    for (const seg of segs) last = asm.ingest(seg);
    assert.equal(last.accepted, true, `cut=${cut} 所有段应被接受`);
    assert.equal(last.complete, true, `cut=${cut} 应收齐`);
    assert.equal(last.text, GRUB_LIKE, `cut=${cut} 文本必须逐字一致`);
    assert.equal(last.received, total);
    assert.equal(last.segments, segs.length);
  }
});

test("收齐之前不产出文本（菜单仍须收齐才上屏）", () => {
  const { segs, total } = segmentsOf(GRUB_LIKE, 32);
  const asm = BD.createStreamAssembler();
  asm.reset({ total });
  for (let i = 0; i < segs.length - 1; i += 1) {
    const r = asm.ingest(segs[i]);
    assert.equal(r.complete, false);
    assert.equal(r.text, null);
  }
  const done = asm.ingest(segs[segs.length - 1]);
  assert.equal(done.complete, true);
  assert.equal(done.text, GRUB_LIKE);
});

test("按键二进制式载荷（ASCII 种子循环）可逐字节还原", () => {
  const payload = Buffer.from("OOB-KEYSEQ|Down|Down|Down|Enter|target=memtest86+|v1;".repeat(8), "utf-8")
    .subarray(0, 240);
  const asm = BD.createStreamAssembler();
  asm.reset({ total: payload.length });
  for (let i = 0; i < payload.length; i += 13) {
    const piece = payload.subarray(i, Math.min(payload.length, i + 13));
    const r = asm.ingest({ offset: i, length: piece.length, data_b64: b64(piece) });
    assert.equal(r.accepted, true);
  }
  assert.equal(asm.snapshot().received, 240);
  assert.equal(asm.snapshot().complete, true);
});

test("偏移不衔接（乱序/重复）被拒收且缓冲不前进", () => {
  const asm = BD.createStreamAssembler();
  asm.reset({ total: 40 });
  assert.equal(asm.ingest({ offset: 0, length: 4, data_b64: b64(Buffer.from("abcd")) }).accepted, true);
  const bad = asm.ingest({ offset: 9, length: 2, data_b64: b64(Buffer.from("xy")) });
  assert.equal(bad.accepted, false);
  assert.equal(bad.reason, "offset");
  assert.equal(asm.snapshot().received, 4);
  // 正确的下一段仍可衔接
  const ok = asm.ingest({ offset: 4, length: 36, data_b64: b64(Buffer.alloc(36, 0x41)) });
  assert.equal(ok.accepted, true);
  assert.equal(ok.complete, true);
});

test("reset 清空上下文；seed 水化后偏移可衔接", () => {
  const asm = BD.createStreamAssembler();
  asm.reset({ total: 10 });
  asm.ingest({ offset: 0, length: 3, data_b64: b64(Buffer.from("abc")) });
  asm.reset({ total: 5 });
  assert.equal(asm.snapshot().received, 0);
  const seed = BD.base64ToBytes(b64(Buffer.from("ab")));
  asm.seed(seed);
  assert.equal(asm.snapshot().received, 2);
  const r = asm.ingest({ offset: 2, length: 3, data_b64: b64(Buffer.from("cde")) });
  assert.equal(r.accepted, true);
  assert.equal(r.complete, true);
  assert.equal(r.text, "abcde");
});

test("base64ToBytes 与 concatBytes 工具正确", () => {
  const bytes = BD.base64ToBytes(b64(Buffer.from("中文")));
  assert.equal(bytes.length, 6);
  const joined = BD.concatBytes([new Uint8Array([1, 2]), new Uint8Array([3])]);
  assert.deepEqual(Array.from(joined), [1, 2, 3]);
});

console.log(`\nbootdrill.js 装配器 ${passed} 组测试全部通过`);
