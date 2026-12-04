#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
演练台 HTTP 端到端实测（仅用 Python 标准库）。

用法：
    1) 先启动服务：python3 app.py            （默认 8000）
       或指定：PORT=8013 python3 app.py
    2) 运行：BASE_URL=http://127.0.0.1:8013 python3 tests/test_drill_http.py

也可直接运行 tests/run_checks.sh，它会自动拉起服务、跑本测试与 Node 接收
器测试。测试内部用一个与 static/receiver.js 同规则的 BrowserReceiver 模拟
浏览器：按 conn_id / gen / offset 校验段，收齐才解码整幅。
"""

from __future__ import annotations

import base64
import json
import os
import time
import unittest
import urllib.error
import urllib.request

BASE_URL = os.environ.get("BASE_URL", "http://127.0.0.1:8013").rstrip("/")


# ----------------------------------------------------------------------
# HTTP 辅助
# ----------------------------------------------------------------------
def http_request(method: str, path: str, body=None):
    url = BASE_URL + path
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = {"raw": raw}
        return exc.code, payload


def wait_for_server(timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    last_err = None
    while time.time() < deadline:
        try:
            status, data = http_request("GET", "/api/health")
            if status == 200 and data.get("ok"):
                return
        except Exception as exc:  # noqa: BLE001
            last_err = exc
        time.sleep(0.25)
    raise SystemExit(f"服务未就绪：{BASE_URL}（最后错误：{last_err}）")


# ----------------------------------------------------------------------
# 浏览器接收端镜像（规则必须与 static/receiver.js / static/app.js 一致）
# ----------------------------------------------------------------------
class BrowserReceiver:
    def __init__(self):
        self.conn_id = None
        self.gen = None
        self.screen_id = None
        self.total = None
        self.buf = b""
        self.received = 0
        self.segment_count = 0
        self.drops: list[tuple[str, dict]] = []
        self.accepted_screens: list[str] = []
        self.all_segments: list[dict] = []
        self.displayed: dict[str, str] = {}

    def reset_assembly(self, conn_id, gen, screen_id, total):
        self.conn_id = conn_id
        self.gen = gen
        self.screen_id = screen_id
        self.total = total
        self.buf = b""
        self.received = 0
        self.segment_count = 0

    def apply_items(self, items):
        for item in items or []:
            if not isinstance(item, dict):
                continue
            if item.get("kind") == "event":
                ev = item.get("event", {})
                etype = ev.get("type")
                if etype == "reconnected":
                    self.conn_id = ev["conn_id"]
                elif etype == "frame_started":
                    self.reset_assembly(
                        ev.get("conn_id", self.conn_id),
                        ev["gen"], ev["screen_id"], ev.get("total"))
            elif item.get("kind") == "segment":
                self.ingest(item["segment"])

    def ingest(self, seg: dict) -> str:
        self.all_segments.append(seg)
        if seg["conn_id"] != self.conn_id:
            self.drops.append(("conn", seg))
            return "conn-drop"
        if seg["gen"] != self.gen or seg["screen_id"] != self.screen_id:
            self.drops.append(("gen", seg))
            return "gen-drop"
        if seg["offset"] != self.received:
            self.drops.append(("offset", seg))
            return "offset-drop"
        piece = base64.b64decode(seg["data_b64"])
        self.buf += piece
        self.received += len(piece)
        self.segment_count += 1
        self.accepted_screens.append(seg["screen_id"])
        if self.total is not None and self.received >= self.total:
            self.displayed[seg["screen_id"]] = self.buf.decode("utf-8")
            return "complete"
        return "ok"

    def drop_count(self, reason=None):
        if reason is None:
            return len(self.drops)
        return sum(1 for r, _ in self.drops if r == reason)


# ----------------------------------------------------------------------
# 测试用例
# ----------------------------------------------------------------------
class DrillHTTPTests(unittest.TestCase):
    screens: dict[str, dict] = {}
    screen_order: list[str] = []

    @classmethod
    def setUpClass(cls):
        wait_for_server()
        status, data = http_request("GET", "/api/screens")
        assert status == 200, data
        cls.screens = {s["id"]: s for s in data["screens"]}
        cls.screen_order = [s["id"] for s in data["screens"]]
        assert len(cls.screens) >= 4, "至少内置 4 幅开机画面"

    def setUp(self):
        status, data = http_request("POST", "/api/reset", {})
        self.assertEqual(status, 200, data)
        self.state = data["state"]

    # -- 辅助 -----------------------------------------------------------
    def set_cap(self, cap):
        status, data = http_request("POST", "/api/config", {"step_cap": cap})
        self.assertEqual(status, 200, data)
        return data["state"]

    def make_receiver(self, state=None) -> BrowserReceiver:
        s = state or self.state
        recv = BrowserReceiver()
        a = s["active"]
        recv.reset_assembly(s["conn_id"], a["gen"], a["screen_id"], a["total"])
        return recv

    def select_screen(self, recv, screen_id, policy="preempt"):
        """在默认首幅尚未发出字节时切到指定画面，并让接收端跟随新装配代。"""
        status, data = http_request(
            "POST", "/api/switch",
            {"screen_id": screen_id, "policy": policy})
        self.assertEqual(status, 200, data)
        recv.apply_items(data.get("items"))
        return data

    def advance(self, recv=None):
        status, data = http_request("POST", "/api/advance", {})
        self.assertEqual(status, 200, data)
        if recv is not None:
            recv.apply_items(data.get("items"))
        return data

    def send_until_screen(self, recv, screen_id, max_steps=400):
        """推进直到指定画面在接收端整幅还原。返回最后一个响应。"""
        last = None
        for _ in range(max_steps):
            last = self.advance(recv)
            if screen_id in recv.displayed:
                return last
        raise AssertionError(f"画面 {screen_id} 在 {max_steps} 步内未收齐")

    # -- 1. 页面与静态资源、画面库 --------------------------------------
    def test_01_page_static_and_screens(self):
        with urllib.request.urlopen(BASE_URL + "/", timeout=10) as resp:
            self.assertEqual(resp.status, 200)
            page = resp.read().decode("utf-8")
        self.assertIn("带外管理网限速", page)
        self.assertIn('/static/receiver.js', page)
        self.assertIn('/static/app.js', page)
        self.assertIn('name="policy"', page)

        for path in ("/static/app.js", "/static/receiver.js", "/static/styles.css"):
            with urllib.request.urlopen(BASE_URL + path, timeout=10) as resp:
                self.assertEqual(resp.status, 200)
                self.assertGreater(len(resp.read()), 100)

        status, health = http_request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(health["ok"])

        for sid, scr in self.screens.items():
            self.assertTrue(scr["title"] and scr["text"])
            self.assertGreater(len(scr["text"].encode("utf-8")), 200,
                               f"{sid} 画面过小，无法体现分段")

    # -- 2. 字节上限校验 ------------------------------------------------
    def test_02_cap_validation(self):
        for bad in (0, -1, 1_000_000, "64", True, None):
            body = {} if bad is None else {"step_cap": bad}
            status, data = http_request("POST", "/api/config", body)
            self.assertEqual(status, 400, f"非法 cap={bad!r} 应返回 400，实际 {status}: {data}")
            self.assertFalse(data.get("ok", True))

        status, data = http_request("POST", "/api/config", {"step_cap": 64})
        self.assertEqual(status, 200, data)
        self.assertEqual(data["state"]["step_cap"], 64)

    # -- 3. 逐步实发记账 + 整幅装配 -------------------------------------
    def test_03_step_accounting_and_whole_screen_assembly(self):
        cap = 64
        state = self.set_cap(cap)
        sid = self.screen_order[0]
        expected = self.screens[sid]["text"]
        total = len(expected.encode("utf-8"))
        recv = self.make_receiver(state)

        last = self.send_until_screen(recv, sid)
        self.assertEqual(recv.displayed[sid], expected,
                         "收齐后整体 UTF-8 解码必须与源画面逐字一致")

        # 每段不超过上限，且全部被接受
        for seg in recv.all_segments:
            self.assertLessEqual(seg["length"], cap)
            self.assertEqual(len(base64.b64decode(seg["data_b64"])), seg["length"])
        self.assertEqual(recv.drop_count(), 0)

        status, fresh = http_request("GET", "/api/state")
        self.assertEqual(status, 200)
        rows = fresh["step_log"]
        data_rows = [r for r in rows if r["kind"] == "data"]
        self.assertEqual(len(rows), len(data_rows))  # 本场景无 idle 行
        self.assertEqual([r["step"] for r in rows], list(range(1, len(rows) + 1)))

        # 每步实发之和 == 画面字节数 == 累计实发
        self.assertEqual(sum(r["sent_bytes"] for r in data_rows), total)
        self.assertEqual(fresh["totals"]["sent_bytes"], total)

        # 累计列单调且等于前缀和
        cum = 0
        offsets = []
        for r in data_rows:
            cum += r["sent_bytes"]
            self.assertEqual(r["cum_sent"], cum)
            offsets.append(r["offset"])
        self.assertEqual(offsets[0], 0)
        self.assertEqual(offsets[-1] + data_rows[-1]["length"], total)
        # 偏移严格按段长衔接
        for prev, cur in zip(data_rows, data_rows[1:]):
            self.assertEqual(cur["offset"], prev["offset"] + prev["length"])

        # 最后一步响应的状态应标记该幅完成
        self.assertTrue(last["state"]["last_complete"]["screen_id"] == sid)
        self.assertIsNone(last["state"]["stale_screen_id"])

    # -- 4. drain：发完旧画面再追最新 -----------------------------------
    def test_04_drain_finishes_old_then_chases_new(self):
        self.set_cap(32)
        a_id = self.screen_order[0]   # bios-post
        b_id = self.screen_order[3]   # kernel-boot
        a_text = self.screens[a_id]["text"]
        b_text = self.screens[b_id]["text"]
        a_total = len(a_text.encode("utf-8"))
        b_total = len(b_text.encode("utf-8"))

        recv = self.make_receiver()
        for _ in range(3):  # 旧画面只发了约 3 段，远未完成
            self.advance(recv)
        self.assertNotIn(a_id, recv.displayed)
        sent_after_3 = http_request("GET", "/api/state")[1]["totals"]["sent_bytes"]
        self.assertGreater(sent_after_3, 0)
        self.assertLess(sent_after_3, a_total)

        # 中途切换到 B，策略 drain
        status, sw = http_request("POST", "/api/switch",
                                  {"screen_id": b_id, "policy": "drain"})
        self.assertEqual(status, 200, sw)
        recv.apply_items(sw["items"])
        self.assertEqual(sw["state"]["pending_target"], b_id)
        self.assertEqual(sw["state"]["totals"]["discarded_bytes"], 0)

        # 继续推进直到两幅都在接收端整幅还原
        for _ in range(400):
            self.advance(recv)
            if a_id in recv.displayed and b_id in recv.displayed:
                break
        self.assertIn(a_id, recv.displayed, "drain 下旧画面必须完整收到")
        self.assertIn(b_id, recv.displayed, "drain 后排队新画面必须发出并收齐")
        self.assertEqual(recv.displayed[a_id], a_text)
        self.assertEqual(recv.displayed[b_id], b_text)

        # 段顺序：所有 A 段先于所有 B 段
        seq = recv.accepted_screens
        first_b = seq.index(b_id)
        self.assertTrue(set(seq[:first_b]) == {a_id}, "旧画面未发完就出现新画面段")
        self.assertTrue(all(s == b_id for s in seq[first_b:]), "新画面段必须连续")

        status, final_state = http_request("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(final_state["discard_log"], [])
        self.assertEqual(final_state["totals"]["discarded_bytes"], 0,
                         "drain 不废弃任何已发字节")
        self.assertEqual(final_state["totals"]["sent_bytes"], a_total + b_total)
        screen_ids_in_log = {r["screen_id"] for r in final_state["step_log"]}
        self.assertEqual(screen_ids_in_log, {a_id, b_id})

    # -- 5. preempt：放弃旧画面，残片作废且不拼入下一幅 ------------------
    def test_05_preempt_aborts_old_and_restarts_new(self):
        self.set_cap(32)
        a_id = self.screen_order[1]   # raid-ctrl
        b_id = self.screen_order[4]   # login-prompt
        a_text = self.screens[a_id]["text"]
        b_text = self.screens[b_id]["text"]
        b_total = len(b_text.encode("utf-8"))

        recv = self.make_receiver()
        self.select_screen(recv, a_id)  # 从默认首幅切到 raid-ctrl（0 字节作废）
        for _ in range(4):
            self.advance(recv)
        partial_state = http_request("GET", "/api/state")[1]
        voided_expected = partial_state["totals"]["sent_bytes"]
        self.assertGreater(voided_expected, 0)
        self.assertLess(voided_expected, len(a_text.encode("utf-8")))

        status, sw = http_request("POST", "/api/switch",
                                  {"screen_id": b_id, "policy": "preempt"})
        self.assertEqual(status, 200, sw)
        recv.apply_items(sw["items"])

        aborted = [e["event"] for e in sw["items"]
                   if e.get("kind") == "event" and e["event"]["type"] == "frame_aborted"]
        self.assertEqual(len(aborted), 1)
        self.assertEqual(aborted[0]["reason"], "preempt")
        self.assertEqual(aborted[0]["discarded_bytes"], voided_expected)

        s = sw["state"]
        self.assertEqual(s["totals"]["discarded_bytes"], voided_expected)
        self.assertEqual(len(s["discard_log"]), 1)
        rec = s["discard_log"][0]
        self.assertEqual(rec["reason"], "preempt")
        self.assertEqual(rec["bytes"], voided_expected)
        self.assertEqual(rec["screen_id"], a_id)
        self.assertEqual(rec["target_screen_id"], b_id)

        # 新画面收齐
        last = self.send_until_screen(recv, b_id)
        self.assertEqual(recv.displayed[b_id], b_text)
        self.assertEqual(recv.received, b_total)  # 装配缓冲里只有 B

        # 切换后到达的旧 A 段（即使重放）也必须被 gen 规则拒收，不能拼进 B
        old_a_seg = next(seg for seg in recv.all_segments
                         if seg["screen_id"] == a_id)
        before = recv.received
        outcome = recv.ingest(old_a_seg)
        self.assertEqual(outcome, "gen-drop")
        self.assertEqual(recv.received, before)

        final_state = last["state"]
        self.assertEqual(final_state["totals"]["discarded_bytes"], voided_expected)
        # 实发账 = 旧幅已发（含作废） + 新幅完整字节
        self.assertEqual(final_state["totals"]["sent_bytes"],
                         voided_expected + b_total)
        # 旧幅每步明细仍在表中（已经发出的字节照常计入实发量）
        a_rows = [r for r in final_state["step_log"] if r["screen_id"] == a_id]
        self.assertEqual(sum(r["sent_bytes"] for r in a_rows), voided_expected)

    # -- 6. 断线 / 重连 / 旧连接迟到片段 --------------------------------
    def test_06_disconnect_reconnect_and_late_fragments(self):
        self.set_cap(32)
        a_id = self.screen_order[0]   # bios-post（先完整发完，成为最后完整幅）
        b_id = self.screen_order[3]   # kernel-boot（断线时在传）
        a_text = self.screens[a_id]["text"]
        b_text = self.screens[b_id]["text"]
        b_total = len(b_text.encode("utf-8"))

        recv = self.make_receiver()
        self.send_until_screen(recv, a_id)
        self.assertEqual(recv.displayed[a_id], a_text)

        # A 已完整，切换到 B（complete 分支立即启动 B）
        status, sw = http_request("POST", "/api/switch",
                                  {"screen_id": b_id, "policy": "preempt"})
        self.assertEqual(status, 200, sw)
        recv.apply_items(sw["items"])
        self.assertEqual(recv.screen_id, b_id)
        self.assertEqual(recv.conn_id, 1)

        # B 发 3 段后断线
        for _ in range(3):
            self.advance(recv)
        mid = http_request("GET", "/api/state")[1]
        b_partial = mid["active"]["sent_bytes"]
        self.assertTrue(0 < b_partial < b_total)
        b_gen_before = mid["active"]["gen"]

        # 断线
        status, disc = http_request("POST", "/api/disconnect", {})
        self.assertEqual(status, 200, disc)
        ds = disc["state"]
        self.assertFalse(ds["link_up"])
        self.assertEqual(ds["conn_id"], 1)
        self.assertEqual(ds["stale_screen_id"], a_id,
                         "最后一幅完整画面必须被标记为旧")
        self.assertEqual(ds["totals"]["discarded_bytes"], b_partial,
                         "断线中断的 B 残片已发字节计入作废")
        drec = ds["discard_log"][-1]
        self.assertEqual(drec["reason"], "disconnect")
        self.assertEqual(drec["bytes"], b_partial)
        self.assertEqual(len(disc["late_segments"]), 2,
                         "断线应预留旧连接最后两段作为迟到片段")
        self.assertTrue(all(seg["conn_id"] == 1 for seg in disc["late_segments"]))

        # 断线后推进被拒（停发）
        status, blocked = http_request("POST", "/api/advance", {})
        self.assertEqual(status, 409, blocked)
        self.assertEqual(blocked["error"], "LinkDownError")
        self.assertFalse(blocked["state"]["link_up"])

        # 重连：响应顺序 = 新连接事件 → 新装配事件 → 旧连接迟到段
        drops_before = recv.drop_count()
        status, rc = http_request("POST", "/api/reconnect", {})
        self.assertEqual(status, 200, rc)
        rs = rc["state"]
        self.assertTrue(rs["link_up"])
        self.assertEqual(rs["conn_id"], 2, "重连后连接世代 +1")
        self.assertEqual(rs["active"]["screen_id"], b_id)
        self.assertEqual(rs["active"]["offset"], 0, "当前画面必须从头传")
        new_gen = rs["active"]["gen"]
        self.assertGreater(new_gen, b_gen_before)

        recv.apply_items(rc["items"])  # 浏览器按真实顺序处理
        new_drops = recv.drops[drops_before:]
        self.assertEqual(len(new_drops), 2, "两段旧连接迟到片段都应被浏览器丢弃")
        self.assertTrue(all(reason == "conn" for reason, _ in new_drops))
        self.assertTrue(all(seg["conn_id"] == 1 for _, seg in new_drops))
        # 拒收后新装配缓冲为空（frame_started 已重置）
        self.assertEqual(recv.received, 0)
        self.assertEqual(recv.conn_id, 2)
        self.assertEqual(recv.gen, new_gen)

        # 浏览器把拒收数上报，服务端记账
        status, rep = http_request("POST", "/api/late-drop", {"count": 2})
        self.assertEqual(status, 200, rep)
        self.assertEqual(rep["state"]["totals"]["late_dropped"], 2)

        # 重连后从头传完 B
        first_new_offset = None
        for _ in range(400):
            data = self.advance(recv)
            for item in data["items"]:
                if item.get("kind") == "segment":
                    seg = item["segment"]
                    self.assertEqual(seg["conn_id"], 2, "重连后只允许新连接段")
                    self.assertEqual(seg["gen"], new_gen)
                    if first_new_offset is None:
                        first_new_offset = seg["offset"]
            if b_id in recv.displayed:
                final = data["state"]
                break
        else:
            raise AssertionError("重连后 B 未收齐")
        self.assertEqual(first_new_offset, 0, "重连后第一段偏移必须为 0")
        self.assertEqual(recv.displayed[b_id], b_text)
        self.assertIsNone(final["stale_screen_id"], "新完整幅上屏后旧标记清除")
        self.assertEqual(final["conn_id"], 2)

        # 总账：A 完整 + B 第一次残片作废 + B 重传完整；迟到段是残片重放不重复计数
        self.assertEqual(final["totals"]["discarded_bytes"], b_partial)
        self.assertEqual(final["totals"]["sent_bytes"],
                         len(a_text.encode("utf-8")) + b_partial + b_total)

    # -- 7. 从未收齐过完整画面时断线 -------------------------------------
    def test_07_disconnect_before_any_complete_screen(self):
        self.set_cap(32)
        sid = self.screen_order[2]   # grub-menu
        recv = self.make_receiver()
        self.select_screen(recv, sid)  # 切到 grub-menu 作为当前画面
        for _ in range(2):
            self.advance(recv)
        partial = http_request("GET", "/api/state")[1]["active"]["sent_bytes"]
        self.assertGreater(partial, 0)

        status, disc = http_request("POST", "/api/disconnect", {})
        self.assertEqual(status, 200, disc)
        self.assertIsNone(disc["state"]["stale_screen_id"])
        self.assertEqual(disc["state"]["discard_log"][-1]["reason"], "disconnect")

        status, rc = http_request("POST", "/api/reconnect", {})
        self.assertEqual(status, 200, rc)
        recv.apply_items(rc["items"])
        self.assertGreaterEqual(recv.drop_count("conn"), 1)

        last = self.send_until_screen(recv, sid)
        self.assertEqual(recv.displayed[sid], self.screens[sid]["text"])
        self.assertEqual(last["state"]["active"]["offset"],
                         len(self.screens[sid]["text"].encode("utf-8")))

    # -- 8. 重置 ---------------------------------------------------------
    def test_08_reset_wipes_session_accounting(self):
        self.set_cap(16)
        recv = self.make_receiver()
        for _ in range(2):
            self.advance(recv)
        a_id = self.screen_order[0]
        b_id = self.screen_order[1]
        http_request("POST", "/api/switch", {"screen_id": b_id, "policy": "preempt"})

        status, reset = http_request("POST", "/api/reset", {})
        self.assertEqual(status, 200, reset)
        s = reset["state"]
        self.assertEqual(s["step_no"], 0)
        self.assertEqual(s["step_log"], [])
        self.assertEqual(s["discard_log"], [])
        self.assertEqual(s["totals"]["sent_bytes"], 0)
        self.assertEqual(s["totals"]["discarded_bytes"], 0)
        self.assertEqual(s["conn_id"], 1)
        self.assertTrue(s["link_up"])
        self.assertEqual(s["step_cap"], 96, "重置恢复默认上限")
        self.assertEqual(s["active"]["screen_id"], a_id)
        self.assertEqual(s["active"]["offset"], 0)
        self.assertIsNone(s["last_complete"])

    # -- 9. 页面刷新水化种子（极小上限下段数很多也不能丢字节） -----------
    def test_09_hydration_seed_matches_sent_prefix(self):
        self.set_cap(1)  # 极端：每步 1 字节，多字节汉字会被逐字节切开
        sid = self.screen_order[0]
        expected_raw = self.screens[sid]["text"].encode("utf-8")
        recv = self.make_receiver()
        for _ in range(3):
            self.advance(recv)
        status, state = http_request("GET", "/api/state")
        self.assertEqual(status, 200)
        a = state["active"]
        self.assertEqual(a["offset"], 3)
        seed = base64.b64decode(a["partial_b64"])
        self.assertEqual(seed, expected_raw[:3],
                         "partial_b64 必须等于已发字节前缀，供刷新页面水化装配缓冲")
        # 水化后下一段偏移必须衔接（模拟刷新页面后用 partial_b64 播种装配器）
        recv2 = BrowserReceiver()
        recv2.reset_assembly(state["conn_id"], a["gen"], sid, a["total"])
        recv2.buf = bytes(seed)
        recv2.received = len(seed)
        data = self.advance(recv2)
        seg = next(it["segment"] for it in data["items"] if it.get("kind") == "segment")
        self.assertEqual(seg["offset"], 3)


if __name__ == "__main__":
    wait_for_server()
    unittest.main(verbosity=2)
