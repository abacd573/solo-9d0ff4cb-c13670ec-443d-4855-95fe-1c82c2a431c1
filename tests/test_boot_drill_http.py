#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
启动演练 HTTP 端到端实测（仅 Python 标准库）。

用法：
    1) 先启动服务：PORT=8013 python3 app.py
    2) BASE_URL=http://127.0.0.1:8013 python3 tests/test_boot_drill_http.py

测试内用与 static/bootdrill.js 同规则的三路装配镜像（menu / keys / result），
覆盖页面资源、参数校验、两组规定试跑（恰好赶上 / 到期未收齐）、
第 0 步提交、重复提交 409、优先级/上限接口与重置。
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
    while time.time() < deadline:
        try:
            status, data = http_request("GET", "/api/health")
            if status == 200 and data.get("ok"):
                return
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.25)
    raise SystemExit(f"服务未就绪：{BASE_URL}")


class StreamMirror:
    """单条字节流的接收镜像（规则同 static/bootdrill.js 的 createStreamAssembler）。"""

    def __init__(self, total: int | None = None):
        self.total = total
        self.buf = b""
        self.received = 0
        self.segments = 0
        self.text = None
        self.drops = []

    def reset(self, total: int):
        self.total = total
        self.buf = b""
        self.received = 0
        self.segments = 0
        self.text = None
        self.drops = []

    def feed(self, seg: dict):
        if seg["offset"] != self.received:
            self.drops.append(("offset", seg))
            return "offset-drop"
        piece = base64.b64decode(seg["data_b64"])
        self.buf += piece
        self.received += len(piece)
        self.segments += 1
        if self.total is not None and self.received >= self.total:
            self.text = self.buf.decode("utf-8")
            return "complete"
        return "ok"


class BootHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        wait_for_server()
        status, data = http_request("GET", "/api/screens")
        assert status == 200, data
        cls.screens = {s["id"]: s for s in data["screens"]}
        cls.grub_total = len(cls.screens["grub-menu"]["text"].encode("utf-8"))
        cls.memtest_total = len(cls.screens["memtest"]["text"].encode("utf-8"))
        cls.kernel_total = len(cls.screens["kernel-boot"]["text"].encode("utf-8"))
        assert "memtest" in cls.screens

    def setUp(self):
        status, data = http_request("POST", "/api/boot-drill/reset", {})
        self.assertEqual(status, 200, data)

    # -- 页面 / 静态资源 / 健康 ------------------------------------------
    def test_01_panel_and_assets_served(self):
        with urllib.request.urlopen(BASE_URL + "/", timeout=10) as resp:
            self.assertEqual(resp.status, 200)
            page = resp.read().decode("utf-8")
        for marker in ("bootDrillCard", "bdStartBtn", "bdOpenInput", "bdKeyInput",
                       'name="bdPriority"', "bdStepTbody", "/static/bootdrill.js",
                       "菜单开放步数", "按键组链路字节数"):
            self.assertIn(marker, page, f"页面缺少 {marker}")

        with urllib.request.urlopen(BASE_URL + "/static/bootdrill.js", timeout=10) as resp:
            js = resp.read().decode("utf-8")
        self.assertEqual(resp.status, 200)
        self.assertIn("createStreamAssembler", js)
        self.assertIn("boot-drill/advance", js)

        status, health = http_request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["screens"], 6, "画面库应新增 memtest，共 6 幅")

        status, state = http_request("GET", "/api/boot-drill/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["phase"], "idle")
        self.assertEqual(state["step_log"], [])

    # -- 校验与空闲状态错误 ----------------------------------------------
    def test_02_validation_and_idle_conflicts(self):
        bad_starts = [
            {"menu_open_steps": 0, "key_bytes": 64, "step_cap": 64},
            {"menu_open_steps": 10, "key_bytes": -1, "step_cap": 64},
            {"menu_open_steps": "12", "key_bytes": 64, "step_cap": 64},
            {"menu_open_steps": True, "key_bytes": 64, "step_cap": 64},
            {"menu_open_steps": 10, "key_bytes": 64, "step_cap": 0},
            {"menu_open_steps": 10, "key_bytes": 64, "step_cap": "64"},
            {"menu_open_steps": 10, "key_bytes": 64, "step_cap": 64,
             "priority": "turbo"},
        ]
        for body in bad_starts:
            status, data = http_request("POST", "/api/boot-drill/start", body)
            self.assertEqual(status, 400, f"非法参数 {body} 应 400：{data}")
            self.assertFalse(data["ok"])

        for path in ("/api/boot-drill/advance", "/api/boot-drill/submit-keys"):
            status, data = http_request("POST", path, {})
            self.assertEqual(status, 400, f"空闲状态 {path} 应 400：{data}")

        status, data = http_request("POST", "/api/boot-drill/priority", {"priority": "keys_first"})
        self.assertEqual(status, 400, data)

    # -- 规定试跑一：按键恰好赶上 ----------------------------------------
    def test_03_exact_catch_scenario_over_http(self):
        cap, n, k = 64, 20, 240
        status, start = http_request("POST", "/api/boot-drill/start", {
            "menu_open_steps": n, "key_bytes": k, "step_cap": cap,
            "priority": "menu_first"})
        self.assertEqual(status, 200, start)
        self.assertEqual(start["state"]["phase"], "open")

        # 菜单尚未上屏（第 0 步）提交按键
        status, sub = http_request("POST", "/api/boot-drill/submit-keys", {})
        self.assertEqual(status, 200, sub)
        self.assertEqual(sub["state"]["keys"]["submitted_step"], 0)

        # 重复提交 → 409
        status, dup = http_request("POST", "/api/boot-drill/submit-keys", {})
        self.assertEqual(status, 409, dup)
        self.assertEqual(dup["error"], "BootDrillConflict")

        menu = StreamMirror(self.grub_total)
        keys = StreamMirror(k)
        last = None
        for step in range(1, n + 1):
            status, data = http_request("POST", "/api/boot-drill/advance", {})
            self.assertEqual(status, 200, data)
            for item in data["items"]:
                if item.get("kind") == "bd_segment":
                    if item["stream"] == "menu":
                        menu.feed(item["segment"])
                    elif item["stream"] == "keys":
                        keys.feed(item["segment"])
            last = data

        s = last["state"]
        d = s["decision"]
        self.assertEqual(d["reason"], "keys_collected")
        self.assertEqual(d["item"], "memtest")
        self.assertTrue(d["exact_deadline"])
        self.assertEqual(d["open_step"], n)
        self.assertEqual(s["keys"]["complete_step"], n)
        # 菜单逐字收齐（第 16 步完成），按键载荷长度与偏移全部衔接
        self.assertEqual(menu.text, self.screens["grub-menu"]["text"])
        self.assertEqual(menu.received, self.grub_total)
        self.assertEqual(keys.received, k)
        self.assertEqual(keys.drops, [])
        self.assertEqual(menu.drops, [])

        # 明细表：20 个开放步，每步合计 ≤ cap，分列记账
        open_rows = [r for r in s["step_log"] if r["phase"] == "open"]
        self.assertEqual([r["step"] for r in open_rows], list(range(1, n + 1)))
        for r in open_rows:
            self.assertLessEqual(r["total_bytes"], cap)
            self.assertEqual(r["total_bytes"], r["menu_bytes"] + r["key_bytes"])
        self.assertEqual(sum(r["menu_bytes"] for r in open_rows), self.grub_total)
        self.assertEqual(sum(r["key_bytes"] for r in open_rows), k)
        self.assertEqual(s["totals"]["sent_bytes"], self.grub_total + k)

        # 下一次推进改发 memtest，首段 offset=0；继续发到整幅逐字一致
        result = StreamMirror(self.memtest_total)
        status, nxt = http_request("POST", "/api/boot-drill/advance", {})
        self.assertEqual(status, 200, nxt)
        first_result = [it["segment"] for it in nxt["items"]
                        if it.get("kind") == "bd_segment" and it["stream"] == "result"]
        self.assertEqual(len(first_result), 1)
        self.assertEqual(first_result[0]["offset"], 0)
        self.assertEqual(nxt["state"]["result"]["screen_id"], "memtest")
        result.feed(first_result[0])
        for _ in range(60):
            status, data = http_request("POST", "/api/boot-drill/advance", {})
            self.assertEqual(status, 200, data)
            for item in data["items"]:
                if item.get("kind") == "bd_segment" and item["stream"] == "result":
                    result.feed(item["segment"])
            if data["state"]["phase"] == "done":
                break
        self.assertEqual(result.text, self.screens["memtest"]["text"])

    # -- 规定试跑二：到期未收齐 ------------------------------------------
    def test_04_expiry_scenario_over_http(self):
        cap, n, k = 64, 18, 256
        http_request("POST", "/api/boot-drill/start", {
            "menu_open_steps": n, "key_bytes": k, "step_cap": cap,
            "priority": "menu_first"})
        http_request("POST", "/api/boot-drill/submit-keys", {})
        menu = StreamMirror(self.grub_total)
        keys = StreamMirror(k)
        for _ in range(n):
            status, data = http_request("POST", "/api/boot-drill/advance", {})
            self.assertEqual(status, 200, data)
            for item in data["items"]:
                if item.get("kind") == "bd_segment":
                    if item["stream"] == "menu":
                        menu.feed(item["segment"])
                    elif item["stream"] == "keys":
                        keys.feed(item["segment"])
        s = data["state"]
        self.assertEqual(s["decision"]["reason"], "deadline_default")
        self.assertEqual(s["decision"]["item"], "ubuntu-default")
        self.assertEqual(s["keys"]["offset"], 139)
        self.assertEqual(s["key_dropped_bytes"], 117)
        self.assertEqual(s["totals"]["key_dropped_bytes"], 117)
        self.assertEqual(menu.text, self.screens["grub-menu"]["text"])
        # 到期后提交/改优先级均冲突
        status, _ = http_request("POST", "/api/boot-drill/submit-keys", {})
        self.assertEqual(status, 409)
        status, _ = http_request("POST", "/api/boot-drill/priority",
                                 {"priority": "keys_first"})
        self.assertEqual(status, 409)

        # 下一步改发 kernel-boot
        status, nxt = http_request("POST", "/api/boot-drill/advance", {})
        rseg = next(it["segment"] for it in nxt["items"]
                    if it.get("kind") == "bd_segment" and it["stream"] == "result")
        self.assertEqual(rseg["offset"], 0)
        self.assertEqual(nxt["state"]["result"]["screen_id"], "kernel-boot")
        result = StreamMirror(self.kernel_total)
        result.feed(rseg)
        for _ in range(40):
            _, data = http_request("POST", "/api/boot-drill/advance", {})
            for item in data["items"]:
                if item.get("kind") == "bd_segment" and item["stream"] == "result":
                    result.feed(item["segment"])
            if data["state"]["phase"] == "done":
                break
        self.assertEqual(result.text, self.screens["kernel-boot"]["text"])

    # -- 优先级 / 上限在线调整 + 重置 -------------------------------------
    def test_05_live_priority_cap_and_reset(self):
        status, start = http_request("POST", "/api/boot-drill/start", {
            "menu_open_steps": 6, "key_bytes": 100, "step_cap": 32,
            "priority": "menu_first"})
        self.assertEqual(status, 200, start)
        http_request("POST", "/api/boot-drill/submit-keys", {})

        _, d1 = http_request("POST", "/api/boot-drill/advance", {})
        self.assertEqual((d1["step_row"]["menu_bytes"], d1["step_row"]["key_bytes"]),
                         (32, 0))

        status, pc = http_request("POST", "/api/boot-drill/priority",
                                  {"priority": "keys_first"})
        self.assertEqual(status, 200, pc)
        _, d2 = http_request("POST", "/api/boot-drill/advance", {})
        self.assertEqual((d2["step_row"]["menu_bytes"], d2["step_row"]["key_bytes"]),
                         (0, 32))

        status, cfg = http_request("POST", "/api/boot-drill/config", {"step_cap": 16})
        self.assertEqual(status, 200, cfg)
        self.assertEqual(cfg["state"]["step_cap"], 16)
        status, bad = http_request("POST", "/api/boot-drill/config", {"step_cap": 0})
        self.assertEqual(status, 400, bad)

        status, rst = http_request("POST", "/api/boot-drill/reset", {})
        self.assertEqual(status, 200)
        self.assertEqual(rst["state"]["phase"], "idle")
        self.assertEqual(rst["state"]["step_log"], [])


if __name__ == "__main__":
    wait_for_server()
    unittest.main(verbosity=2)
