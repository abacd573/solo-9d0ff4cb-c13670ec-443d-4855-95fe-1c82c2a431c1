#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
启动演练「试跑」走查脚本（纯 stdlib，等价于按页面按钮的完整 API 流程）。

固定复现题目要求的两组实测：
  场景一【按键恰好赶上】  cap=64 B/步，菜单开放 20 步，按键组 240 B，
                         调度顺序 menu_first（优先补齐菜单）；
                         第 0 步（菜单未上屏）提交按键；
                         菜单第 16 步收齐上屏，按键在第 20 步（最后一步）
                         恰好收齐 → 进入 MemTest86+，下一步起改发内存检测画面。
  场景二【到期未收齐】    cap=64 B/步，菜单开放 18 步，按键组 256 B，
                         menu_first；菜单第 16 步收齐，按键仅 139/256 B；
                         第 18 步到期 → 按默认项 Ubuntu 启动，丢弃剩余 117 B；
                         下一步起改发 kernel-boot 画面。
  场景三【先送按键·边界】 cap=32，开放 8 步，按键 248 B，keys_first；
                         按键恰在第 8 步收齐，菜单仅发出 8 B（未收齐不上屏）。

运行：
    python3 tests/boot_drill_scenario.py                 # 默认 127.0.0.1:8013
    BASE_URL=http://127.0.0.1:8000 python3 tests/boot_drill_scenario.py
输出即一份可核对的实测记录（含每步两路实发量表）。
"""

from __future__ import annotations

import base64
import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("BASE_URL", "http://127.0.0.1:8013").rstrip("/")
FAILURES: list[str] = []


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
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {"raw": raw}


def hr(title: str) -> None:
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def check(cond: bool, msg: str) -> None:
    print(("  [PASS] " if cond else "  [FAIL] ") + msg)
    if not cond:
        FAILURES.append(msg)


class Mirror:
    def __init__(self, total):
        self.total = total
        self.buf = b""
        self.recv = 0
        self.text = None

    def feed(self, seg):
        if seg["offset"] != self.recv:
            raise AssertionError(f"偏移断裂：seg={seg['offset']} recv={self.recv}")
        p = base64.b64decode(seg["data_b64"])
        self.buf += p
        self.recv += len(p)
        if self.recv >= self.total:
            self.text = self.buf.decode("utf-8")


def print_step_table(state) -> None:
    rows = state["step_log"]
    print("  步骤 阶段      上限  菜单B  按键B  画面B  合计B  菜单累计/总   按键累计/总   备注")
    for r in rows:
        m_cum = f"{r['menu_offset']:>4}" if r["menu_offset"] is not None else "  - "
        k_cum = f"{r['key_offset']:>4}" if r["key_offset"] is not None else "  - "
        phase = {"open": "开放竞速", "result": "启动画面", "done": "结束空步"}.get(r["phase"], r["phase"])
        note = r["note"]
        if len(note) > 46:
            note = note[:45] + "…"
        print(f"  {r['step']:>4} {phase:<6} {r['cap']:>4} {r['menu_bytes']:>6} "
              f"{r['key_bytes']:>6} {r['result_bytes']:>6} {r['total_bytes']:>6}   "
              f"{m_cum}/{state['menu']['total'] if state['menu'] else '-':<4}   "
              f"{k_cum}/{state['key_bytes']:<4}  {note}")


def run_window(cfg: dict, screens: dict, *, label: str) -> dict:
    hr(f"场景 {label}：{cfg['title']}")
    print(f"  参数：cap={cfg['cap']} B/步；菜单开放 {cfg['n']} 步；按键组 "
          f"{cfg['k']} B；优先级 {cfg['prio']}")
    print(f"  目标画面字节：grub-menu={len(screens['grub-menu']['text'].encode('utf-8'))} B，"
          f"memtest={len(screens['memtest']['text'].encode('utf-8'))} B，"
          f"kernel-boot={len(screens['kernel-boot']['text'].encode('utf-8'))} B")

    st, health = call("GET", "/api/health")
    if st != 200:
        print(f"  无法连接服务 {BASE}：HTTP {st}。请先启动：PORT=8013 python3 app.py "
              f"或 docker compose up --build")
        sys.exit(2)

    call("POST", "/api/boot-drill/reset", {})
    st, start = call("POST", "/api/boot-drill/start", {
        "menu_open_steps": cfg["n"], "key_bytes": cfg["k"],
        "step_cap": cfg["cap"], "priority": cfg["prio"]})
    check(st == 200 and start["ok"], f"开始演练 HTTP 200（实际 {st}）")

    # 菜单尚未上屏（甚至尚未推进）即提交一次按键
    st, sub = call("POST", "/api/boot-drill/submit-keys", {})
    check(st == 200 and sub["state"]["keys"]["submitted_step"] == 0,
          "第 0 步（菜单未上屏）提交按键成功，submitted_step=0")
    st, dup = call("POST", "/api/boot-drill/submit-keys", {})
    check(st == 409 and dup.get("error") == "BootDrillConflict",
          f"重复提交按键被拒 HTTP 409（实际 {st} {dup.get('error')}）")

    menu = Mirror(len(screens["grub-menu"]["text"].encode("utf-8")))
    keys = Mirror(cfg["k"])
    data = None
    for _ in range(cfg["n"]):
        st, data = call("POST", "/api/boot-drill/advance", {})
        if st != 200:
            check(False, f"推进失败 HTTP {st}: {data}")
            return data
        for item in data["items"]:
            if item.get("kind") == "bd_segment":
                if item["stream"] == "menu":
                    menu.feed(item["segment"])
                elif item["stream"] == "keys":
                    keys.feed(item["segment"])

    print_step_table(data["state"])
    s = data["state"]
    d = s["decision"]
    print(f"\n  决策：item={d['item']} reason={d['reason']} open_step={d['open_step']}/"
          f"{d['menu_open_steps']} exact_deadline={d['exact_deadline']}")
    print(f"  菜单：{s['menu']['offset']}/{s['menu']['total']} B complete={s['menu']['complete']}；"
          f"镜像整幅还原={menu.text == screens['grub-menu']['text']}")
    print(f"  按键：{s['keys']['offset']}/{s['keys']['total']} B complete={s['keys']['complete']} "
          f"complete_step={s['keys']['complete_step']}；到期丢弃={s['key_dropped_bytes']} B")
    print(f"  总账：{s['totals']}")

    return {"state": s, "menu_mirror": menu, "keys_mirror": keys, "screens": screens}


def run_result_phase(ctx: dict, screen_id: str, label: str) -> None:
    screens = ctx["screens"]
    total = len(screens[screen_id]["text"].encode("utf-8"))
    mirror = Mirror(total)
    st, data = call("POST", "/api/boot-drill/advance", {})
    assert st == 200, data
    first = [it["segment"] for it in data["items"]
             if it.get("kind") == "bd_segment" and it["stream"] == "result"]
    check(len(first) == 1 and first[0]["offset"] == 0,
          f"{label}：选定后下一步改发「{screens[screen_id]['title']}」首段 offset=0 "
          f"len={first[0]['length'] if first else '-'}")
    mirror.feed(first[0])
    for _ in range(120):
        st, data = call("POST", "/api/boot-drill/advance", {})
        if st != 200:
            check(False, f"结果画面推进失败：{data}")
            return
        for item in data["items"]:
            if item.get("kind") == "bd_segment" and item["stream"] == "result":
                mirror.feed(item["segment"])
        if data["state"]["phase"] == "done":
            break
    ok = mirror.text == screens[screen_id]["text"]
    check(ok, f"{label}：结果画面 {screen_id} 收齐 {mirror.recv}/{total} B 且与源画面逐字一致")


def main() -> int:
    print(f"启动演练试跑走查 · BASE_URL={BASE}")
    st, screens_resp = call("GET", "/api/screens")
    if st != 200:
        print(f"无法获取画面库：HTTP {st}")
        return 2
    screens = {s["id"]: s for s in screens_resp["screens"]}

    # ---- 场景一：恰好赶上 ------------------------------------------------
    ctx1 = run_window({
        "title": "按键恰好赶上（菜单优先补齐，第 20 步最后一步收齐 240B 按键）",
        "cap": 64, "n": 20, "k": 240, "prio": "menu_first",
    }, screens, label="一")
    s1 = ctx1["state"]
    check(s1["decision"]["reason"] == "keys_collected" and s1["decision"]["item"] == "memtest",
          "场景一：决策为 keys_collected → memtest")
    check(s1["decision"]["exact_deadline"] is True and s1["keys"]["complete_step"] == 20,
          "场景一：按键恰在第 20/20 步（最后一步）收齐")
    check(s1["menu"]["complete"] and ctx1["menu_mirror"].text == screens["grub-menu"]["text"],
          "场景一：GRUB 菜单 1013 B 收齐并逐字还原（收齐才上屏）")
    check(ctx1["keys_mirror"].recv == 240 and len(ctx1["keys_mirror"].buf) == 240,
          "场景一：按键 240 B 全部送达，偏移逐段衔接（Mirror 遇断裂即抛错）")
    check(s1["totals"]["sent_bytes"] == 1013 + 240,
          f"场景一：总实发 = 菜单 1013 + 按键 240 = 1253 B（实际 {s1['totals']['sent_bytes']}）")
    run_result_phase(ctx1, "memtest", "场景一")

    # ---- 场景二：到期未收齐 ----------------------------------------------
    ctx2 = run_window({
        "title": "到期未收齐（菜单优先补齐，18 步到期时按键 139/256 B）",
        "cap": 64, "n": 18, "k": 256, "prio": "menu_first",
    }, screens, label="二")
    s2 = ctx2["state"]
    check(s2["decision"]["reason"] == "deadline_default" and s2["decision"]["item"] == "ubuntu-default",
          "场景二：到期决策为 deadline_default → ubuntu-default")
    check(s2["keys"]["offset"] == 139 and not s2["keys"]["complete"],
          "场景二：按键仅收齐 139/256 B")
    check(s2["key_dropped_bytes"] == 117 and s2["totals"]["key_dropped_bytes"] == 117,
          "场景二：剩余 117 B 按键丢弃并入账 key_dropped_bytes")
    check(s2["menu"]["complete"] and ctx2["menu_mirror"].text == screens["grub-menu"]["text"],
          "场景二：菜单同样收齐上屏（已发字节照常入账）")
    check(s2["totals"]["sent_bytes"] == 1013 + 139,
          f"场景二：已发总账 = 菜单 1013 + 按键 139 = 1152 B（实际 {s2['totals']['sent_bytes']}），丢弃的 117 B 未发送")
    run_result_phase(ctx2, "kernel-boot", "场景二")

    # ---- 场景三：先送按键的边界对照 --------------------------------------
    ctx3 = run_window({
        "title": "对照：先送按键 keys_first，按键第 8 步恰好收齐而菜单仅 8 B",
        "cap": 32, "n": 8, "k": 248, "prio": "keys_first",
    }, screens, label="三")
    s3 = ctx3["state"]
    check(s3["decision"]["item"] == "memtest" and s3["decision"]["exact_deadline"] is True,
          "场景三：keys_first 下按键也在第 8/8 步恰好收齐 → memtest")
    check(s3["menu"]["offset"] == 8 and not s3["menu"]["complete"]
          and ctx3["menu_mirror"].text is None,
          "场景三：菜单仅发 8/1013 B，未收齐 → 终端不显示菜单（整幅才上屏）")

    hr("试跑结论")
    if FAILURES:
        print(f"  共 {len(FAILURES)} 项断言失败：")
        for m in FAILURES:
            print("   - " + m)
        return 1
    print("  两组规定试跑（恰好赶上 / 到期未收齐）及优先级对照全部符合预期。")
    print("  接口：/api/boot-drill/{start,submit-keys,advance,priority,config,reset,state}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
