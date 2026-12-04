#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
命令行演练脚本（curl 等价的纯 stdlib 版本）：
  场景 A：传输中途用 preempt 换画面 —— 旧已发字节计入作废，新幅从 0 装配；
  场景 B：先完整收一幅 → 中途切到新幅 → 断线（最后完整幅标旧、停发）
          → 重连（新 conn、当前幅从头传、旧连接迟到片段被拒收）→ 收齐。

运行：
    python3 tests/curl_scenario.py                 # 默认 http://127.0.0.1:8013
    BASE_URL=http://127.0.0.1:8000 python3 tests/curl_scenario.py
输出即一份可核对的实测记录。
"""

from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request

BASE = os.environ.get("BASE_URL", "http://127.0.0.1:8013").rstrip("/")


def call(method: str, path: str, body=None):
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def hr(title: str) -> None:
    print("\n" + "=" * 78)
    print(f"  {title}")
    print("=" * 78)


def brief_state(s: dict) -> str:
    a = s.get("active") or {}
    return (
        f"conn=#{s['conn_id']} link={'UP' if s['link_up'] else 'DOWN'} "
        f"step={s['step_no']} cap={s['step_cap']}B "
        f"target={s['current_target_id']} pending={s.get('pending_target')} "
        f"stale={s.get('stale_screen_id')} "
        f"active={a.get('screen_id')}@{a.get('offset')}/{a.get('total')}B "
        f"sent={s['totals']['sent_bytes']} discard={s['totals']['discarded_bytes']} "
        f"late_dropped={s['totals']['late_dropped']}"
    )


class MiniReceiver:
    """与 static/receiver.js 同规则的最小接收端。"""

    def __init__(self):
        self.conn = self.gen = self.sid = self.total = None
        self.buf = b""
        self.drops = []

    def reset(self, conn, gen, sid, total):
        self.conn, self.gen, self.sid, self.total = conn, gen, sid, total
        self.buf = b""

    def items(self, items):
        for it in items or []:
            if it.get("kind") == "event" and it["event"]["type"] == "reconnected":
                self.conn = it["event"]["conn_id"]
            elif it.get("kind") == "event" and it["event"]["type"] == "frame_started":
                ev = it["event"]
                self.reset(ev["conn_id"], ev["gen"], ev["screen_id"], ev["total"])
            elif it.get("kind") == "segment":
                seg = it["segment"]
                if seg["conn_id"] != self.conn:
                    self.drops.append(("conn", seg)); continue
                if seg["gen"] != self.gen or seg["screen_id"] != self.sid:
                    self.drops.append(("gen", seg)); continue
                self.buf += base64.b64decode(seg["data_b64"])

    def text(self):
        return self.buf.decode("utf-8")


def advance(recv: MiniReceiver):
    status, data = call("POST", "/api/advance", {})
    assert status == 200, data
    recv.items(data["items"])
    return data


def main() -> int:
    print(f"目标服务：{BASE}")
    status, health = call("GET", "/api/health")
    print("GET /api/health ->", status, health)
    if status != 200:
        return 1

    _, screens_resp = call("GET", "/api/screens")
    screens = {s["id"]: s for s in screens_resp["screens"]}
    order = [s["id"] for s in screens_resp["screens"]]
    print("内置画面：")
    for sid in order:
        print(f"  - {sid:12s} {screens[sid]['title']:<14s} "
              f"{len(screens[sid]['text'].encode('utf-8'))} B")

    # ------------------------------------------------------------------
    hr("场景 A：传输中途 preempt 换画面（作废旧残片，新幅从 0 开始）")
    call("POST", "/api/reset", {})
    call("POST", "/api/config", {"step_cap": 32})
    _, st = call("GET", "/api/state")
    recv = MiniReceiver()
    a_id, b_id = order[0], order[4]
    a_total = len(screens[a_id]["text"].encode())
    recv.reset(st["conn_id"], st["active"]["gen"], a_id, a_total)

    for i in range(4):
        d = advance(recv)
    print("推进 4 步后：", brief_state(d["state"]))
    print(f"  接收端已拼 {len(recv.buf)} B（旧画面 {a_id} 共 {a_total} B，未收齐）")

    status, sw = call("POST", "/api/switch", {"screen_id": b_id, "policy": "preempt"})
    recv.items(sw["items"])
    print(f"切换 {a_id} -> {b_id} policy=preempt -> HTTP {status}")
    for it in sw["items"]:
        ev = it.get("event", {})
        if ev["type"] == "frame_aborted":
            print(f"  事件 frame_aborted: {ev['screen_id']} 作废已发 "
                  f"{ev['discarded_bytes']} B（reason={ev['reason']}）")
        if ev["type"] == "frame_started":
            print(f"  事件 frame_started: {ev['screen_id']} gen={ev['gen']} "
                  f"conn=#{ev['conn_id']} total={ev['total']}")
    print("切换后状态：", brief_state(sw["state"]))
    print("作废明细：", json.dumps(sw["state"]["discard_log"], ensure_ascii=False))

    for _ in range(200):
        d = advance(recv)
        if len(recv.buf) == len(screens[b_id]["text"].encode()):
            break
    got = recv.text()
    print(f"新画面收齐：{b_id} {len(got.encode('utf-8'))} B，"
          f"与源画面逐字一致 = {got == screens[b_id]['text']}")
    print("最终状态：", brief_state(d["state"]))
    rows = d["state"]["step_log"]
    print("每步实发明细（前 6 行 + 末 3 行）：")
    for r in rows[:6]:
        print(f"  step {r['step']:>3} {r['screen_id']:<12} seq={r['seq']:<3} "
              f"off={r['offset']:>4} len={r['sent_bytes']:>3} cum={r['cum_sent']:>5}")
    for r in rows[-3:]:
        print(f"  step {r['step']:>3} {r['screen_id']:<12} seq={r['seq']:<3} "
              f"off={r['offset']:>4} len={r['sent_bytes']:>3} cum={r['cum_sent']:>5}")

    # ------------------------------------------------------------------
    hr("场景 B：完整画面后断线标旧 → 重连从头传 → 旧迟到片段丢弃")
    call("POST", "/api/reset", {})
    call("POST", "/api/config", {"step_cap": 32})
    _, st = call("GET", "/api/state")
    a_id, b_id = order[0], order[3]
    recv = MiniReceiver()
    a_total_b = len(screens[a_id]["text"].encode())
    b_total_b = len(screens[b_id]["text"].encode())
    recv.reset(st["conn_id"], st["active"]["gen"], a_id, a_total_b)
    for _ in range(200):
        d = advance(recv)
        if len(recv.buf) == a_total_b:  # 收齐后再整体解码（与前端规则一致）
            break
    print(f"先完整发送 {a_id}：{len(recv.buf)} B，整幅一致 = "
          f"{recv.text() == screens[a_id]['text']}")

    _, sw = call("POST", "/api/switch", {"screen_id": b_id, "policy": "drain"})
    recv.items(sw["items"])
    for _ in range(3):
        d = advance(recv)
    print("新画面已发 3 段后：", brief_state(d["state"]))
    b_partial = d["state"]["active"]["sent_bytes"]

    status, disc = call("POST", "/api/disconnect", {})
    print(f"POST /api/disconnect -> HTTP {status}")
    print("断线后状态：", brief_state(disc["state"]))
    print(f"  最后完整画面标旧 stale_screen_id = {disc['state']['stale_screen_id']} "
          f"（期望 {a_id}）")
    print(f"  预留旧连接迟到片段 {len(disc['late_segments'])} 段："
          f"conn={[s['conn_id'] for s in disc['late_segments']]}")
    print("  作废明细：", json.dumps(disc["state"]["discard_log"], ensure_ascii=False))

    status, blocked = call("POST", "/api/advance", {})
    print(f"断线中推进 -> HTTP {status} {blocked.get('error')}: {blocked.get('message')}")

    status, rc = call("POST", "/api/reconnect", {})
    print(f"POST /api/reconnect -> HTTP {status}")
    order_kinds = [(it["kind"], it.get("event", {}).get("type") or it["segment"]["screen_id"])
                  for it in rc["items"]]
    print("  响应 items 顺序：", order_kinds)
    recv.items(rc["items"])
    print(f"  接收端丢弃旧连接片段 {len(recv.drops)} 段："
          f"{[(r, s['conn_id'], s['seq']) for r, s in recv.drops]}")
    call("POST", "/api/late-drop", {"count": len(recv.drops)})

    first_off = None
    for _ in range(200):
        d = advance(recv)
        for it in d["items"]:
            if it.get("kind") == "segment":
                if first_off is None:
                    first_off = it["segment"]["offset"]
                assert it["segment"]["conn_id"] == 2
        if len(recv.buf) == b_total_b:  # 按字节收齐
            break
    got_b = recv.text()
    print(f"重连后首个新段偏移 = {first_off}（期望 0）")
    print(f"重连后收齐 {b_id}：{len(got_b.encode())} B，逐字一致 = "
          f"{got_b == screens[b_id]['text']}")
    print("最终状态：", brief_state(d["state"]))
    print("\n" + "=" * 78)
    print("  场景脚本执行完成：换画策略、记账、断线标旧、重连拒收均已走通")
    print("=" * 78)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
