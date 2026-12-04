#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
启动演练引擎（sim/bootdrill.py）直接单测 —— 不依赖 HTTP / Flask / 网络。

覆盖：
  * 参数严格校验（步数 / 按键字节 / 上限 / 优先级 / 布尔与字符串）；
  * 两组规定试跑：按键最后一步恰好收齐（menu_first 预设）与到期未收齐
    （默认项启动、剩余按键丢弃）；
  * keys_first 边界：按键恰在第 N 步收齐，菜单被饿死但仍「收齐才上屏」；
  * 每步两路实发之和 ≤ cap、偏移衔接、逐字节载荷可还原；
  * 第 0 步（菜单未上屏）即可提交按键；重复提交 409 类冲突；
  * 运行中切换优先级 / 上限；重置清零；刷新水化 partial_b64；
  * 选定启动项后的「下一步」才发对应画面，且逐字还原 memtest / kernel。

运行：python3 tests/test_boot_drill.py
"""

from __future__ import annotations

import base64
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from sim.bootdrill import (  # noqa: E402
    BootDrillEngine,
    BootDrillConflict,
    BootDrillError,
    build_key_payload,
)
from sim.screens import get_screen  # noqa: E402

GRUB = get_screen("grub-menu")["text"].encode("utf-8")
MEMTEST = get_screen("memtest")["text"].encode("utf-8")
KERNEL = get_screen("kernel-boot")["text"].encode("utf-8")
M_GRUB = len(GRUB)


class ByteMirror:
    """与 static/bootdrill.js 同规则的三路字节装配镜像。"""

    def __init__(self, total: int):
        self.total = total
        self.buf = b""
        self.received = 0
        self.segments = 0
        self.text = None

    def feed(self, seg: dict) -> None:
        assert seg["offset"] == self.received, (
            f"offset gap: seg={seg['offset']} recv={self.received}")
        piece = base64.b64decode(seg["data_b64"])
        self.buf += piece
        self.received += len(piece)
        self.segments += 1
        if self.received >= self.total:
            self.text = self.buf.decode("utf-8")


def drive_open(e: BootDrillEngine, n: int, menu: ByteMirror, keys: ByteMirror | None):
    """推进 n 个开放步，把段喂给镜像；返回最后一个响应。"""
    last = None
    for _ in range(n):
        last = e.advance()
        for item in last["items"]:
            if item.get("kind") != "bd_segment":
                continue
            stream = item["stream"]
            if stream == "menu":
                menu.feed(item["segment"])
            elif stream == "keys" and keys is not None:
                keys.feed(item["segment"])
    return last


def drain_result(e: BootDrillEngine, mirror: ByteMirror, max_steps: int = 200):
    for _ in range(max_steps):
        data = e.advance()
        for item in data["items"]:
            if item.get("kind") == "bd_segment" and item["stream"] == "result":
                mirror.feed(item["segment"])
        if data["state"]["phase"] == "done":
            return data
    raise AssertionError("结果画面未在限定步数内发完")


class BootDrillEngineTests(unittest.TestCase):
    def setUp(self):
        self.e = BootDrillEngine()

    # -- 参数校验 -------------------------------------------------------
    def test_01_parameter_validation(self):
        good = dict(menu_open_steps=10, key_bytes=64, step_cap=32,
                    priority="keys_first")
        self.assertTrue(self.e.start(**good)["ok"])
        self.e.reset()

        bad_cases = [
            dict(menu_open_steps=0), dict(menu_open_steps=-1),
            dict(menu_open_steps="10"), dict(menu_open_steps=True),
            dict(menu_open_steps=501),
            dict(key_bytes=0), dict(key_bytes=-3), dict(key_bytes="64"),
            dict(key_bytes=False), dict(key_bytes=70000),
            dict(step_cap=0), dict(step_cap=65537), dict(step_cap="96"),
            dict(step_cap=1.5), dict(step_cap=True),
            dict(priority="fast"),
        ]
        for patch in bad_cases:
            params = dict(menu_open_steps=10, key_bytes=64, step_cap=32)
            params.update(patch)
            with self.subTest(patch=patch):
                with self.assertRaises(BootDrillError):
                    self.e.start(**params)
                # 校验失败不得留下半轮状态
                self.assertIsNone(self.e.round)

        # 缺省参数可用（缺省即「恰好赶上」示范配方）
        d = self.e.start()
        s = d["state"]
        self.assertEqual(s["menu_open_steps"], 20)
        self.assertEqual(s["key_bytes"], 240)
        self.assertEqual(s["step_cap"], 64)
        self.assertEqual(s["priority"], "menu_first")

    def test_02_actions_without_round_rejected(self):
        with self.assertRaises(BootDrillError):
            self.e.submit_keys()
        with self.assertRaises(BootDrillError):
            self.e.advance()
        with self.assertRaises(BootDrillError):
            self.e.set_priority("keys_first")
        with self.assertRaises(BootDrillError):
            self.e.set_cap(32)

    # -- 规定试跑一：恰好赶上（menu_first 预设） --------------------------
    def test_03_exact_catch_at_last_open_step_menu_first(self):
        cap, n, k = 64, 20, 240
        self.e.start(menu_open_steps=n, key_bytes=k, step_cap=cap,
                      priority="menu_first")
        # 第 0 步、菜单尚未上屏即提交按键
        self.e.submit_keys()
        menu = ByteMirror(M_GRUB)
        keys = ByteMirror(k)
        last = drive_open(self.e, n, menu, keys)

        s = self.e.state()
        d = s["decision"]
        self.assertEqual(d["reason"], "keys_collected")
        self.assertEqual(d["item"], "memtest")
        self.assertTrue(d["exact_deadline"], "第 N 步收齐必须标记 exact_deadline")
        self.assertEqual(d["open_step"], n, "按键必须恰在第 N 步收齐")
        self.assertEqual(s["keys"]["complete_step"], n)

        # 菜单在第 16 步即整幅收齐并逐字还原（收齐才上屏）
        self.assertTrue(s["menu"]["complete"])
        self.assertEqual(menu.text.encode("utf-8"), GRUB)
        self.assertEqual(menu.received, M_GRUB)
        # 按键载荷逐字节还原
        self.assertEqual(keys.buf, build_key_payload(k))
        self.assertEqual(keys.received, k)

        # 每步两路实发之和不超过 cap，且明细行分别记账
        rows = [r for r in s["step_log"] if r["phase"] == "open"]
        self.assertEqual(len(rows), n)
        for r in rows:
            self.assertLessEqual(r["total_bytes"], cap)
            self.assertEqual(r["total_bytes"], r["menu_bytes"] + r["key_bytes"])
            self.assertEqual(r["cap"], cap)
        self.assertEqual(sum(r["menu_bytes"] for r in rows), M_GRUB)
        self.assertEqual(sum(r["key_bytes"] for r in rows), k)
        self.assertEqual(s["totals"]["menu_bytes"], M_GRUB)
        self.assertEqual(s["totals"]["key_bytes"], k)
        self.assertEqual(s["totals"]["sent_bytes"], M_GRUB + k)
        self.assertEqual(s["totals"]["key_dropped_bytes"], 0)

        # 关键边界行：第 16 步菜单末段 53B + 按键余量 11B；第 20 步按键 37B
        by_step = {r["step"]: r for r in rows}
        self.assertEqual((by_step[16]["menu_bytes"], by_step[16]["key_bytes"]), (53, 11))
        self.assertEqual((by_step[20]["menu_bytes"], by_step[20]["key_bytes"]), (0, 37))
        # 前 15 步菜单独占预算、按键 0
        self.assertTrue(all(by_step[i]["key_bytes"] == 0 for i in range(1, 16)))

        # 决策当步不发结果画面；下一次 advance 才从 offset 0 发 memtest
        self.assertEqual(last["state"]["phase"], "result")
        result = ByteMirror(len(MEMTEST))
        first = self.e.advance()
        for item in first["items"]:
            if item.get("kind") == "bd_segment" and item["stream"] == "result":
                result.feed(item["segment"])
        rsegs = [it["segment"] for it in first["items"]
                 if it.get("kind") == "bd_segment" and it["stream"] == "result"]
        self.assertEqual(len(rsegs), 1)
        self.assertEqual(rsegs[0]["offset"], 0)
        self.assertLessEqual(rsegs[0]["length"], cap)
        self.assertEqual(first["state"]["result"]["screen_id"], "memtest")
        drain_result(self.e, result)
        self.assertEqual(result.text.encode("utf-8"), MEMTEST)
        self.assertEqual(self.e.state()["phase"], "done")

    # -- 规定试跑二：到期未收齐，默认项启动、丢弃剩余按键 ----------------
    def test_04_expiry_default_boot_drops_remaining_keys(self):
        cap, n, k = 64, 18, 256
        self.e.start(menu_open_steps=n, key_bytes=k, step_cap=cap,
                      priority="menu_first")
        self.e.submit_keys()
        menu = ByteMirror(M_GRUB)
        keys = ByteMirror(k)
        drive_open(self.e, n, menu, keys)

        s = self.e.state()
        d = s["decision"]
        self.assertEqual(d["reason"], "deadline_default")
        self.assertEqual(d["item"], "ubuntu-default")
        self.assertFalse(d["exact_deadline"])
        # 菜单第 16 步收齐上屏；按键只发出 139 B
        self.assertTrue(s["menu"]["complete"])
        self.assertEqual(menu.text.encode("utf-8"), GRUB)
        self.assertEqual(s["keys"]["offset"], 139)
        self.assertFalse(s["keys"]["complete"])
        # 剩余 117 B 按键丢弃
        self.assertEqual(s["key_dropped_bytes"], 117)
        self.assertEqual(s["totals"]["key_dropped_bytes"], 117)
        self.assertEqual(d["key_dropped_bytes"], 117)
        # 已发字节照常入账
        self.assertEqual(s["totals"]["sent_bytes"], M_GRUB + 139)

        # 下一步改发默认项对应画面 kernel-boot，首段 offset=0
        result = ByteMirror(len(KERNEL))
        first = self.e.advance()
        for item in first["items"]:
            if item.get("kind") == "bd_segment" and item["stream"] == "result":
                result.feed(item["segment"])
        rsegs = [it["segment"] for it in first["items"]
                 if it.get("kind") == "bd_segment" and it["stream"] == "result"]
        self.assertEqual(len(rsegs), 1)
        self.assertEqual(rsegs[0]["offset"], 0)
        self.assertEqual(first["state"]["result"]["screen_id"], "kernel-boot")
        drain_result(self.e, result)
        self.assertEqual(result.text.encode("utf-8"), KERNEL)

    # -- keys_first：按键恰好最后一步，菜单被饿死但规则不变 ---------------
    def test_05_keys_first_exact_boundary_menu_still_waits(self):
        cap, n, k = 32, 8, 248
        self.e.start(menu_open_steps=n, key_bytes=k, step_cap=cap,
                      priority="keys_first")
        self.e.submit_keys()
        menu = ByteMirror(M_GRUB)
        keys = ByteMirror(k)
        drive_open(self.e, n, menu, keys)
        s = self.e.state()
        self.assertEqual(s["decision"]["item"], "memtest")
        self.assertTrue(s["decision"]["exact_deadline"])
        self.assertTrue(s["keys"]["complete"])
        self.assertEqual(s["keys"]["complete_step"], 8)
        # 前 7 步按键独占 32B；第 8 步按键 24B、菜单余量 8B
        rows = {r["step"]: r for r in s["step_log"]}
        self.assertEqual(rows[8]["key_bytes"], 24)
        self.assertEqual(rows[8]["menu_bytes"], 8)
        self.assertEqual(sum(r["menu_bytes"] for r in rows.values()), 8)
        # 菜单远未收齐 → 镜像端没有文本（收齐才上屏）
        self.assertIsNone(menu.text)
        self.assertFalse(s["menu"]["complete"])

    # -- 提交一次 / 冲突 -------------------------------------------------
    def test_06_submit_once_and_conflicts(self):
        self.e.start(menu_open_steps=10, key_bytes=32, step_cap=32)
        d1 = self.e.submit_keys()
        self.assertTrue(any(ev["type"] == "boot_keys_submitted"
                             for it in d1["items"] if it["kind"] == "bd_event"
                             for ev in [it["event"]]))
        with self.assertRaises(BootDrillConflict):
            self.e.submit_keys()
        # 决策后不能再改优先级 / 提交
        for _ in range(10):
            self.e.advance()
        self.assertEqual(self.e.state()["decision"]["reason"], "deadline_default")
        with self.assertRaises(BootDrillConflict):
            self.e.submit_keys()
        with self.assertRaises(BootDrillConflict):
            self.e.set_priority("keys_first")

    # -- 运行中切换优先级立即改变分配 ------------------------------------
    def test_07_priority_switch_changes_allocation(self):
        self.e.start(menu_open_steps=4, key_bytes=100, step_cap=32,
                      priority="menu_first")
        self.e.submit_keys()
        d = self.e.advance()  # 第 1 步：菜单先拿 32，按键 0
        row = d["step_row"]
        self.assertEqual((row["menu_bytes"], row["key_bytes"]), (32, 0))
        self.e.set_priority("keys_first")
        d = self.e.advance()  # 第 2 步：按键先拿 32，菜单 0
        row = d["step_row"]
        self.assertEqual((row["menu_bytes"], row["key_bytes"]), (0, 32))

    # -- 运行中改上限：历史行保留旧 cap，后续行用新 cap -------------------
    def test_08_cap_change_takes_effect_next_steps(self):
        self.e.start(menu_open_steps=5, key_bytes=10, step_cap=16,
                      priority="keys_first")
        self.e.submit_keys()
        self.e.advance()  # cap=16
        self.e.set_cap(32)
        d = self.e.advance()  # cap=32
        rows = self.e.state()["step_log"]
        self.assertEqual(rows[0]["cap"], 16)
        self.assertEqual(rows[1]["cap"], 32)
        self.assertLessEqual(d["step_row"]["total_bytes"], 32)
        with self.assertRaises(BootDrillError):
            self.e.set_cap(0)

    # -- 重置清空 ---------------------------------------------------------
    def test_09_reset_clears_round(self):
        self.e.start(menu_open_steps=10, key_bytes=64, step_cap=32)
        self.e.submit_keys()
        self.e.advance()
        s = self.e.reset()
        self.assertEqual(s["phase"], "idle")
        self.assertIsNone(s["round_id"])
        self.assertEqual(s["step_log"], [])
        self.assertEqual(s["totals"]["sent_bytes"], 0)
        with self.assertRaises(BootDrillError):
            self.e.advance()
        # 重置后可开新一轮
        self.assertTrue(self.e.start(menu_open_steps=3, key_bytes=8,
                                     step_cap=16)["ok"])

    # -- 刷新水化种子 = 已发字节前缀 --------------------------------------
    def test_10_partial_b64_seed_matches_sent_prefix(self):
        self.e.start(menu_open_steps=10, key_bytes=40, step_cap=7,
                      priority="menu_first")
        self.e.submit_keys()
        for _ in range(3):
            self.e.advance()
        s = self.e.state()
        menu_seed = base64.b64decode(s["menu"]["partial_b64"])
        self.assertEqual(menu_seed, GRUB[:s["menu"]["offset"]])
        # menu_first + 小上限下前 3 步预算全给菜单，按键可能 0 字节（无种子）
        if s["keys"]["partial_b64"]:
            key_seed = base64.b64decode(s["keys"]["partial_b64"])
            self.assertEqual(key_seed, build_key_payload(40)[:s["keys"]["offset"]])
        else:
            self.assertEqual(s["keys"]["offset"], 0)
        # 用水化种子重建镜像后，下一段偏移必须衔接
        mirror = ByteMirror(M_GRUB)
        mirror.buf = menu_seed
        mirror.received = len(menu_seed)
        d = self.e.advance()
        seg = next(it["segment"] for it in d["items"]
                   if it.get("kind") == "bd_segment" and it["stream"] == "menu")
        self.assertEqual(seg["offset"], len(menu_seed))
        mirror.feed(seg)
        self.assertEqual(mirror.received, len(menu_seed) + seg["length"])

    # -- 不变量：任意参数下每步合计 ≤ cap、偏移严格衔接、决策唯一 ----------
    def test_11_invariants_randomish_matrix(self):
        cases = [
            (1, 1, 1, "keys_first"), (1, 1, 1, "menu_first"),
            (3, 1000, 8, "keys_first"), (50, 1, 256, "menu_first"),
            (13, 333, 48, "keys_first"), (7, 900, 64, "menu_first"),
        ]
        for n, k, c, prio in cases:
            e = BootDrillEngine()
            e.start(menu_open_steps=n, key_bytes=k, step_cap=c, priority=prio)
            e.submit_keys()
            menu = ByteMirror(M_GRUB)
            keys = ByteMirror(k)
            s = None
            for _ in range(n):
                d = e.advance()
                for it in d["items"]:
                    if it.get("kind") == "bd_segment":
                        if it["stream"] == "menu":
                            menu.feed(it["segment"])
                        elif it["stream"] == "keys":
                            keys.feed(it["segment"])
                s = d["state"]
            for r in s["step_log"]:
                self.assertLessEqual(r["total_bytes"], c, (n, k, c, prio, r))
            # 决策与按键状态一致
            if s["keys"]["complete"]:
                self.assertEqual(s["decision"]["item"], "memtest")
            else:
                self.assertEqual(s["decision"]["item"], "ubuntu-default")
                self.assertEqual(s["key_dropped_bytes"], k - s["keys"]["offset"])
            # 开放窗口推进结束后再推进必须正常进入/继续结果流且不报错
            # （若按键提前收齐，结果画面可能已在 n 次推进内发完 → done）
            d = e.advance()
            self.assertIn(d["state"]["phase"], ("result", "done"))
            self.assertIsNotNone(d["state"]["decision"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
