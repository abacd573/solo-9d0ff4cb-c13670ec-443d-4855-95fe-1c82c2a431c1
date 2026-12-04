/*
 * receiver.js —— 浏览器侧 UTF-8 画面分段装配器（无框架、无依赖）。
 *
 * 规则（与演练要求一一对应）：
 *   1. 每个段必须属于「当前连接世代」conn_id，否则视为旧连接迟到片段，拒收；
 *   2. 每个段必须属于「当前画面装配世代」gen 且 screen_id 一致，
 *      否则视为作废残片，绝不拼进下一幅；
 *   3. 段偏移必须与已收字节数衔接，防止乱序/重复；
 *   4. 只在收齐 total 字节后才用 TextDecoder 整体解码为 UTF-8 文本，
 *      收齐之前终端不显示任何画面内容（整幅才上屏）。
 *
 * 同时以 UMD 形式导出，便于 tests/test_receiver.js 在 Node 下直接实测
 * 同一份前端装配逻辑。
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.DrillReceiver = factory();
  }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  function base64ToBytes(b64) {
    if (typeof atob === "function") {
      const bin = atob(b64);
      const out = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i += 1) {
        out[i] = bin.charCodeAt(i);
      }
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
    for (const p of parts) {
      all.set(p, off);
      off += p.length;
    }
    return all;
  }

  function createAssembler() {
    let connId = null;
    let gen = null;
    let screenId = null;
    let total = null;
    let parts = [];
    let received = 0;
    let segmentCount = 0;
    let completeText = null;

    function snapshot() {
      return {
        connId, gen, screenId, total,
        received, segments: segmentCount,
        complete: completeText !== null,
        text: completeText,
      };
    }

    /** 重置为一幅新画面的装配上下文（换画/重连/初始化时调用）。 */
    function reset(opts) {
      connId = opts.connId;
      gen = opts.gen;
      screenId = opts.screenId;
      total = opts.total == null ? null : opts.total;
      parts = [];
      received = 0;
      segmentCount = 0;
      completeText = null;
      return snapshot();
    }

    /** 用水化字节种子初始化（页面刷新后恢复服务端已发送的部分）。 */
    function seed(bytes) {
      if (!(bytes instanceof Uint8Array)) {
        bytes = new Uint8Array(Array.from(bytes || []));
      }
      parts = [bytes];
      received = bytes.length;
      segmentCount = 0;
      completeText = null;
      if (total != null && received >= total) {
        completeText = new TextDecoder("utf-8").decode(concatBytes(parts));
      }
      return snapshot();
    }

    /**
     * 投喂一个段。
     * 返回 { accepted, reason?, complete, text, received, total, segments }
     * reason: 'conn' | 'gen' | 'offset'
     */
    function ingest(seg) {
      if (seg.conn_id !== connId) {
        return Object.assign({ accepted: false, reason: "conn" }, snapshot());
      }
      if (seg.gen !== gen || seg.screen_id !== screenId) {
        return Object.assign({ accepted: false, reason: "gen" }, snapshot());
      }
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
        accepted: true,
        reason: null,
        complete,
        text,
        received,
        total,
        segments: segmentCount,
      };
    }

    return { reset, seed, ingest, snapshot, base64ToBytes, concatBytes };
  }

  return { createAssembler, base64ToBytes, concatBytes };
});
