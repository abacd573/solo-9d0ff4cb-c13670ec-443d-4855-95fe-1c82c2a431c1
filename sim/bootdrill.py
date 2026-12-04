# -*- coding: utf-8 -*-
"""启动演练引擎：GRUB 菜单开放窗口内的「菜单 vs 内存检测按键」字节竞速。

这是在原画面分段演练（``sim/engine.py``）之外新增的**第二轮演练**，
独立记账、独立步骤序列，但复用同一套 UTF-8 画面库（GRUB 菜单与新增的
memtest86+ 画面）与「每步字节上限」语义。

模型
----
* 一轮开始前可设：
  - ``menu_open_steps``：GRUB 菜单开放多少个推进步（倒计时按步数计，
    菜单一开放即进入传输，每调用一次 :meth:`advance` 计一个开放步）；
  - ``key_bytes``：这组内存检测启动键（↓/↓/↓/Enter 选 Memory test）
    在限速链路上占用的确定性字节数 K；
  - ``step_cap``：每步字节上限 C（菜单流与按键流在同一步内**共享**）；
  - ``priority``：两边都有待发字节时的分配顺序：
    - ``keys_first``  ：本步先切按键，剩余预算再补菜单；
    - ``menu_first``  ：本步先补齐菜单，剩余预算再送按键。
    （优先流本步发完后，剩余预算立即让给另一流；任一流本步无数据则
    预算全部归另一流。因此同一步可能同时有菜单段与按键段，两行字节
    分别记入 ``step_log`` 的 ``menu_bytes`` / ``key_bytes``。）
* 按键组在菜单上屏前（甚至第 0 步、尚未推进时）即可提交，每轮**仅一次**；
  提交只是把按键流放入待发队列，字节仍只在推进步中发出。
* 菜单是完整 UTF-8 画面（grub-menu，M 字节），接收端必须收齐 M 字节
  才整幅上屏；服务端照常逐段记账，已发字节不因后续选择而冲销。
* 开放窗口最后一步（第 N 个开放步）结束时：
  - 按键流已全部发出（含恰好在第 N 步收齐）→ 选定内存检测项
    （``memtest``），本轮进入 ``result`` 阶段；**下一次** advance 才
    开始发送 memtest 画面的第一段（选定项之后的下一步改发对应画面）；
  - 按键仍未收齐 → 到期按默认项 Ubuntu Server 启动（``kernel-boot``
    画面），剩余未发按键字节丢弃（记 ``key_dropped_bytes``），菜单未发
    余量随窗口关闭停止发送；同样在下一次 advance 起改发 kernel 画面。
* 结果画面阶段每步只发一个流（所选启动项对应的整幅画面），收齐后
  阶段置 ``done``，再推进只产生 idle 行。

所有状态在单个引擎实例中，方法加 ``RLock``，可被 Flask 多线程 /
gunicorn gthread 并发调用。
"""

from __future__ import annotations

import base64
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .engine import DrillError
from .screens import get_screen

# 缺省参数即「按键恰好赶上」示范配方（cap=64、开放 20 步、按键 240 B、
# 优先补齐菜单时按键恰在第 20 步收齐；详见 tests/boot_drill_scenario.py）。
DEFAULT_MENU_OPEN_STEPS = 20
MIN_MENU_OPEN_STEPS = 1
MAX_MENU_OPEN_STEPS = 500

DEFAULT_KEY_BYTES = 240
MIN_KEY_BYTES = 1
MAX_KEY_BYTES = 65536

DEFAULT_BOOT_CAP = 64
MIN_BOOT_CAP = 1
MAX_BOOT_CAP = 65536

PRIORITIES = ("keys_first", "menu_first")
DEFAULT_PRIORITY = "menu_first"

STREAM_MENU = "menu"
STREAM_KEYS = "keys"
STREAM_RESULT = "result"

PHASE_OPEN = "open"        # 菜单开放窗口竞速中
PHASE_RESULT = "result"    # 已选定启动项，正在发对应画面
PHASE_DONE = "done"        # 对应画面也已发完

ITEM_MEMTEST = "memtest"
ITEM_UBUNTU_DEFAULT = "ubuntu-default"
RESULT_SCREEN = {
    ITEM_MEMTEST: "memtest",
    ITEM_UBUNTU_DEFAULT: "kernel-boot",
}

KEY_SCRIPT_TEXT = "↓ ×3 + Enter：在 GRUB 中选择 Memory test (memtest86+)"

# 按键组字节载荷的确定性种子：把「这组按键」编码成可切分、可逐字节
# 核对的链路载荷；用户设置的 key_bytes 即该载荷的精确长度。
KEY_PAYLOAD_SEED = b"OOB-KEYSEQ|Down|Down|Down|Enter|target=memtest86+|v1;"


class BootDrillError(DrillError):
    """启动演练参数/状态错误（HTTP 层映射为 400）。"""


class BootDrillConflict(BootDrillError):
    """当前阶段不允许该操作（如重复提交按键、已选定后改优先级）→ 409。"""


def _now_ts() -> str:
    return datetime.now().strftime("%H:%M:%S.") + f"{datetime.now().microsecond // 1000:03d}"


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def build_key_payload(n: int) -> bytes:
    """生成恰好 n 字节的确定性按键组链路载荷（循环种子截取）。"""
    if n <= 0:
        return b""
    if n <= len(KEY_PAYLOAD_SEED):
        return KEY_PAYLOAD_SEED[:n]
    repeats = (n + len(KEY_PAYLOAD_SEED) - 1) // len(KEY_PAYLOAD_SEED)
    return (KEY_PAYLOAD_SEED * repeats)[:n]


def _as_int(value: Any, name: str, lo: int, hi: int) -> int:
    """严格整数校验：拒绝 bool、字符串、浮点与越界值。"""
    if isinstance(value, bool) or not isinstance(value, int):
        raise BootDrillError(f"{name} 必须是整数")
    if not (lo <= value <= hi):
        raise BootDrillError(f"{name} 需在 {lo}–{hi} 之间")
    return value


@dataclass
class ByteStream:
    """一条按原始字节切分的待发/在发字节流（菜单 / 按键 / 结果画面）。"""

    stream: str
    total: int
    data: bytes
    offset: int = 0          # 已发送字节数
    seq: int = 0             # 已发段数
    blob: bytearray = field(default_factory=bytearray)  # 已发字节拼接（刷新水化）
    complete: bool = False

    def take(self, budget: int) -> bytes:
        """从当前偏移切出至多 budget 字节；预算 <=0 或已发完返回空。"""
        if budget <= 0 or self.complete:
            return b""
        piece = self.data[self.offset:self.offset + budget]
        if not piece:
            self.complete = True
            return b""
        self.seq += 1
        self.offset += len(piece)
        self.blob.extend(piece)
        if self.offset >= self.total:
            self.complete = True
        return piece

    def view(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "offset": self.offset,
            "sent_bytes": self.offset,
            "segments": self.seq,
            "complete": self.complete,
            "partial_b64": _b64(bytes(self.blob)) if self.blob else None,
        }


@dataclass
class BootRound:
    round_id: str
    menu_open_steps: int
    key_bytes: int
    priority: str
    cap: int
    menu: ByteStream
    step_no: int = 0              # 本轮总推进次数（跨阶段单调，明细表「步骤」）
    open_step: int = 0           # 菜单开放窗口内已推进的开放步数
    phase: str = PHASE_OPEN
    keys: ByteStream | None = None
    keys_submitted: bool = False
    keys_submitted_step: int | None = None
    keys_complete_step: int | None = None
    keys_notified: bool = False
    menu_notified: bool = False
    result: ByteStream | None = None
    decision: dict[str, Any] | None = None
    key_dropped_bytes: int = 0    # 到期仍未发出的按键字节（丢弃）
    menu_unsent_at_close: int = 0  # 窗口关闭时菜单未发余量（停发，不作废已发）
    totals: dict[str, int] = field(default_factory=lambda: {
        "sent_bytes": 0, "menu_bytes": 0, "key_bytes": 0,
        "result_bytes": 0, "key_dropped_bytes": 0,
    })
    step_log: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    event_seq: int = 0


class BootDrillEngine:
    """启动演练状态机（单房间单轮；start 即开新一轮，reset 回空闲）。"""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.round: BootRound | None = None

    # ------------------------------------------------------------------
    # 事件 / 段
    # ------------------------------------------------------------------
    def _event(self, r: BootRound, etype: str, **payload: Any) -> dict[str, Any]:
        r.event_seq += 1
        ev = {"id": r.event_seq, "ts": _now_ts(), "type": etype, **payload}
        r.events.append(ev)
        if len(r.events) > 200:
            r.events = r.events[-200:]
        return {"kind": "bd_event", "event": ev}

    def _segment_item(self, r: BootRound, stream: str, tx: ByteStream,
                      piece: bytes, offset: int) -> dict[str, Any]:
        seg = {
            "round_id": r.round_id,
            "stream": stream,
            "seq": tx.seq,
            "offset": offset,
            "length": len(piece),
            "data_b64": _b64(piece),
        }
        return {"kind": "bd_segment", "stream": stream, "segment": seg}

    # ------------------------------------------------------------------
    # 快照
    # ------------------------------------------------------------------
    def state(self) -> dict[str, Any]:
        with self.lock:
            return self.state_locked()

    def state_locked(self) -> dict[str, Any]:
        r = self.round
        if r is None:
            return {
                "ok": True,
                "phase": "idle",
                "round_id": None,
                "menu_open_steps": DEFAULT_MENU_OPEN_STEPS,
                "key_bytes": DEFAULT_KEY_BYTES,
                "priority": DEFAULT_PRIORITY,
                "step_cap": DEFAULT_BOOT_CAP,
                "step_no": 0,
                "open_step": 0,
                "menu": None,
                "keys": None,
                "result": None,
                "decision": None,
                "totals": {"sent_bytes": 0, "menu_bytes": 0, "key_bytes": 0,
                           "result_bytes": 0, "key_dropped_bytes": 0},
                "step_log": [],
                "events": [],
                "key_script": KEY_SCRIPT_TEXT,
                "menu_screen_id": "grub-menu",
                "server_ts": _now_ts(),
            }

        menu_screen = get_screen("grub-menu")
        keys_view = None
        if r.keys is not None:
            keys_view = {
                **r.keys.view(),
                "submitted": r.keys_submitted,
                "submitted_step": r.keys_submitted_step,
                "complete_step": r.keys_complete_step,
                "script": KEY_SCRIPT_TEXT,
            }
        result_view = None
        if r.result is not None and r.decision is not None:
            result_sid = self._result_screen_id(r)
            result_view = {
                **r.result.view(),
                "screen_id": result_sid,
                "title": get_screen(result_sid)["title"],
                "item": r.decision["item"],
            }
        return {
            "ok": True,
            "phase": r.phase,
            "round_id": r.round_id,
            "menu_open_steps": r.menu_open_steps,
            "key_bytes": r.key_bytes,
            "priority": r.priority,
            "step_cap": r.cap,
            "step_no": r.step_no,
            "open_step": r.open_step,
            "menu": {
                "screen_id": "grub-menu",
                "title": menu_screen["title"],
                **r.menu.view(),
            },
            "keys": keys_view,
            "result": result_view,
            "decision": dict(r.decision) if r.decision else None,
            "key_dropped_bytes": r.key_dropped_bytes,
            "menu_unsent_at_close": r.menu_unsent_at_close,
            "totals": dict(r.totals),
            "step_log": list(r.step_log),
            "events": list(r.events[-100:]),
            "key_script": KEY_SCRIPT_TEXT,
            "menu_screen_id": "grub-menu",
            "server_ts": _now_ts(),
        }

    @staticmethod
    def _result_screen_id(r: BootRound) -> str:
        assert r.decision is not None
        return RESULT_SCREEN[r.decision["item"]]

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    def reset(self) -> dict[str, Any]:
        with self.lock:
            self.round = None
            return self.state_locked()

    def start(self, *, menu_open_steps: Any = None, key_bytes: Any = None,
               step_cap: Any = None, priority: Any = None) -> dict[str, Any]:
        """开始新一轮：校验参数 → 菜单开放（第 0 步），等待推进。"""
        with self.lock:
            n = _as_int(menu_open_steps if menu_open_steps is not None
                        else DEFAULT_MENU_OPEN_STEPS,
                        "菜单开放步数", MIN_MENU_OPEN_STEPS, MAX_MENU_OPEN_STEPS)
            k = _as_int(key_bytes if key_bytes is not None else DEFAULT_KEY_BYTES,
                        "按键组链路字节数", MIN_KEY_BYTES, MAX_KEY_BYTES)
            cap = _as_int(step_cap if step_cap is not None else DEFAULT_BOOT_CAP,
                          "每步字节上限", MIN_BOOT_CAP, MAX_BOOT_CAP)
            prio = priority if priority is not None else DEFAULT_PRIORITY
            if prio not in PRIORITIES:
                raise BootDrillError(
                    f"未知调度优先级：{prio!r}（应为 {('/'.join(PRIORITIES))}）")

            menu_raw = get_screen("grub-menu")["text"].encode("utf-8")
            r = BootRound(
                round_id=uuid.uuid4().hex[:12],
                menu_open_steps=n,
                key_bytes=k,
                priority=prio,
                cap=cap,
                menu=ByteStream(stream=STREAM_MENU, total=len(menu_raw),
                                data=menu_raw),
            )
            self.round = r
            items = [self._event(
                r, "boot_started",
                menu_open_steps=n, key_bytes=k, step_cap=cap, priority=prio,
                menu_screen_id="grub-menu", menu_bytes_total=len(menu_raw),
                note="GRUB 菜单已开放：传输随推进步计时；按键可在菜单上屏前提交")]
            return {"ok": True, "items": items, "state": self.state_locked()}

    def set_cap(self, cap: Any) -> dict[str, Any]:
        """修改本轮每步字节上限（对后续推进步生效；历史行保留当时 cap）。"""
        with self.lock:
            if self.round is None:
                raise BootDrillError("尚未开始启动演练，请先设置参数并开始")
            c = _as_int(cap, "每步字节上限", MIN_BOOT_CAP, MAX_BOOT_CAP)
            self.round.cap = c
            self._event(self.round, "boot_cap_changed", step_cap=c,
                        step=self.round.step_no)
            return {"ok": True, "state": self.state_locked()}

    def set_priority(self, priority: Any) -> dict[str, Any]:
        """开放窗口内切换两路分配顺序（下一次推进生效）。"""
        with self.lock:
            r = self._require_open()
            if priority not in PRIORITIES:
                raise BootDrillError(
                    f"未知调度优先级：{priority!r}（应为 {('/'.join(PRIORITIES))}）")
            old = r.priority
            r.priority = priority
            items = [self._event(
                r, "boot_priority_changed", priority=priority,
                previous=old, step=r.step_no,
                note=("本步起先送按键，剩余预算补菜单" if priority == "keys_first"
                      else "本步起优先补齐菜单，剩余预算再送按键"))]
            return {"ok": True, "items": items, "state": self.state_locked()}

    def submit_keys(self) -> dict[str, Any]:
        """提交一次内存检测按键组（菜单上屏前也允许；每轮仅一次）。"""
        with self.lock:
            r = self._require_open()
            if r.keys_submitted:
                raise BootDrillConflict("这组按键本轮已经提交过一次，不能重复提交")
            payload = build_key_payload(r.key_bytes)
            r.keys = ByteStream(stream=STREAM_KEYS, total=len(payload), data=payload)
            r.keys_submitted = True
            r.keys_submitted_step = r.step_no  # 可能为 0（尚未推进）
            items = [self._event(
                r, "boot_keys_submitted", key_bytes=r.key_bytes,
                at_step=r.step_no, priority=r.priority, script=KEY_SCRIPT_TEXT,
                note=("按键组已入队（第 0 步提交，菜单尚未上屏）"
                      if r.step_no == 0 else
                      f"按键组已入队（第 {r.step_no} 步提交，菜单未必已上屏）"))]
            return {"ok": True, "items": items, "state": self.state_locked()}

    def _require_round(self) -> BootRound:
        if self.round is None:
            raise BootDrillError("尚未开始启动演练：请先设置菜单开放步数与按键字节数并开始")
        return self.round

    def _require_open(self) -> BootRound:
        r = self._require_round()
        if r.phase != PHASE_OPEN:
            raise BootDrillConflict("启动项已经选定，开放窗口结束，不能再提交按键或改优先级")
        return r

    # ------------------------------------------------------------------
    # 推进一步
    # ------------------------------------------------------------------
    def advance(self) -> dict[str, Any]:
        with self.lock:
            r = self._require_round()
            items: list[dict[str, Any]] = []

            if r.phase == PHASE_DONE:
                r.step_no += 1
                row = self._make_row(r, step=r.step_no, phase=PHASE_DONE,
                                     cap=r.cap, note="对应启动画面已整幅发完，本轮演练结束")
                r.step_log.append(row)
                items.append(self._event(r, "boot_advance_idle", step=r.step_no,
                                         note="本轮已完成，可重置或开始新一轮"))
                return {"ok": True, "items": items, "step_row": row,
                        "state": self.state_locked()}

            if r.phase == PHASE_RESULT:
                return self._advance_result(r, items)

            # ---------------- 开放窗口竞速步 ----------------
            r.step_no += 1
            r.open_step += 1
            step = r.step_no
            cap = r.cap
            budget = cap
            sent_menu = 0
            sent_keys = 0

            # 按优先级决定先切哪一流；优先流占用后，剩余预算交给另一流。
            if r.priority == DEFAULT_PRIORITY or r.priority == "menu_first":
                m_piece = r.menu.take(budget)
                if m_piece:
                    sent_menu = len(m_piece)
                    items.append(self._segment_item(r, STREAM_MENU, r.menu,
                                                     m_piece, r.menu.offset - len(m_piece)))
                budget -= sent_menu
                if r.keys_submitted and r.keys is not None:
                    k_piece = r.keys.take(budget)
                    if k_piece:
                        sent_keys = len(k_piece)
                        items.append(self._segment_item(r, STREAM_KEYS, r.keys,
                                                        k_piece, r.keys.offset - len(k_piece)))
            else:  # keys_first
                if r.keys_submitted and r.keys is not None:
                    k_piece = r.keys.take(budget)
                    if k_piece:
                        sent_keys = len(k_piece)
                        items.append(self._segment_item(r, STREAM_KEYS, r.keys,
                                                        k_piece, r.keys.offset - len(k_piece)))
                budget -= sent_keys
                m_piece = r.menu.take(budget)
                if m_piece:
                    sent_menu = len(m_piece)
                    items.append(self._segment_item(r, STREAM_MENU, r.menu,
                                                     m_piece, r.menu.offset - len(m_piece)))

            total_sent = sent_menu + sent_keys
            r.totals["menu_bytes"] += sent_menu
            r.totals["key_bytes"] += sent_keys
            r.totals["sent_bytes"] += total_sent

            note_parts = [f"本步菜单 +{sent_menu}B", f"按键 +{sent_keys}B"]
            if not r.keys_submitted:
                note_parts.append("按键尚未提交")
            note = "；".join(note_parts) + f"（{r.priority}，预算 {cap}B，实发 {total_sent}B）"
            row = self._make_row(
                r, step=step, phase=PHASE_OPEN, cap=cap,
                menu_bytes=sent_menu, key_bytes=sent_keys, result_bytes=0,
                note=note)
            r.step_log.append(row)

            # 完成事件（段已先入 items，前端先收字节再收事件）。
            if r.menu.complete and not r.menu_notified:
                r.menu_notified = True
                items.append(self._event(
                    r, "boot_menu_completed", screen_id="grub-menu",
                    title=get_screen("grub-menu")["title"], bytes=r.menu.total,
                    step=step, open_step=r.open_step,
                    note="GRUB 菜单整幅收齐，此刻才允许整屏上屏"))
            if r.keys_submitted and r.keys is not None and r.keys.complete \
                    and not r.keys_notified:
                r.keys_notified = True
                r.keys_complete_step = r.open_step
                items.append(self._event(
                    r, "boot_keys_completed", key_bytes=r.key_bytes,
                    step=step, open_step=r.open_step,
                    menu_open_steps=r.menu_open_steps,
                    exact_deadline=(r.open_step == r.menu_open_steps),
                    note=("按键组全部字节收齐——恰好在菜单开放的最后一步"
                          if r.open_step == r.menu_open_steps
                          else f"按键组在第 {r.open_step}/{r.menu_open_steps} 个开放步收齐")))

            # 决策：按键收齐 → 内存检测（含最后一步恰好收齐）；
            # 否则到达开放步数上限 → 默认项启动并丢弃剩余按键。
            keys_done = bool(r.keys_submitted and r.keys is not None
                             and r.keys.complete)
            if keys_done:
                exact = r.open_step == r.menu_open_steps
                self._decide(r, item=ITEM_MEMTEST, reason="keys_collected",
                             step=step, items=items, exact_deadline=exact)
            elif r.open_step >= r.menu_open_steps:
                dropped = 0
                if r.keys is not None:
                    dropped = r.key_bytes - r.keys.offset
                r.key_dropped_bytes = dropped
                r.totals["key_dropped_bytes"] += dropped
                r.menu_unsent_at_close = r.menu.total - r.menu.offset
                self._decide(r, item=ITEM_UBUNTU_DEFAULT,
                             reason="deadline_default", step=step, items=items,
                             key_dropped=dropped,
                             menu_unsent=r.menu_unsent_at_close)

            return {"ok": True, "items": items, "step_row": r.step_log[-1],
                    "state": self.state_locked()}

    def _advance_result(self, r: BootRound, items: list[dict[str, Any]]) -> dict[str, Any]:
        r.step_no += 1
        step = r.step_no
        res = r.result
        assert res is not None
        cap = r.cap
        if res.complete:
            row = self._make_row(r, step=step, phase=PHASE_RESULT, cap=cap,
                                 result_bytes=0, note="启动项画面已发完；继续推进为空步")
            r.step_log.append(row)
            items.append(self._event(r, "boot_advance_idle", step=step))
            return {"ok": True, "items": items, "step_row": row,
                    "state": self.state_locked()}

        piece = res.take(cap)
        sent = len(piece)
        items.append(self._segment_item(r, STREAM_RESULT, res, piece,
                                        res.offset - sent))
        r.totals["result_bytes"] += sent
        r.totals["sent_bytes"] += sent
        sid = self._result_screen_id(r)
        row = self._make_row(r, step=step, phase=PHASE_RESULT, cap=cap,
                             result_bytes=sent,
                             note=f"选定启动项后的画面改发：{get_screen(sid)['title']} "
                                  f"第 {res.seq} 段 +{sent}B")
        r.step_log.append(row)

        if res.complete:
            r.phase = PHASE_DONE
            items.append(self._event(
                r, "boot_result_completed", screen_id=sid,
                title=get_screen(sid)["title"], bytes=res.total, step=step,
                note="选定启动项对应的画面整幅收齐并整屏显示，本轮演练完成"))
        return {"ok": True, "items": items, "step_row": r.step_log[-1],
                "state": self.state_locked()}

    def _decide(self, r: BootRound, *, item: str, reason: str, step: int,
                items: list[dict[str, Any]], exact_deadline: bool = False,
                key_dropped: int = 0, menu_unsent: int = 0) -> None:
        screen_id = RESULT_SCREEN[item]
        r.decision = {
            "item": item,
            "screen_id": screen_id,
            "title": get_screen(screen_id)["title"],
            "reason": reason,                 # keys_collected / deadline_default
            "step": step,
            "open_step": r.open_step,
            "menu_open_steps": r.menu_open_steps,
            "exact_deadline": exact_deadline,
            "key_dropped_bytes": key_dropped,
            "menu_unsent_bytes": menu_unsent,
            "ts": _now_ts(),
        }
        r.phase = PHASE_RESULT
        raw = get_screen(screen_id)["text"].encode("utf-8")
        r.result = ByteStream(stream=STREAM_RESULT, total=len(raw), data=raw)

        if reason == "keys_collected":
            if exact_deadline:
                note = (f"第 {r.open_step}/{r.menu_open_steps} 步（菜单开放最后一步）"
                        "按键全部收齐，恰好赶上关闭前送达 → 进入内存检测")
            else:
                note = (f"第 {r.open_step}/{r.menu_open_steps} 步按键全部收齐，"
                        "早于菜单关闭 → 进入内存检测")
        else:
            submitted = r.keys_submitted
            got = r.keys.offset if r.keys is not None else 0
            note = (f"菜单开放 {r.menu_open_steps} 步到期，按键收齐 {got}/{r.key_bytes} B"
                    f"（{'未提交' if not submitted else '未收齐'}），剩余 {key_dropped} B "
                    "丢弃 → 按默认项 Ubuntu Server 启动")
        items.append(self._event(
            r, "boot_decision", **{k: v for k, v in r.decision.items()
                                    if k != "ts"}, note=note))
        # 先通知前端重置结果装配上下文；结果字节要等下一次 advance。
        items.append(self._event(
            r, "boot_result_started", screen_id=screen_id,
            title=get_screen(screen_id)["title"], total=len(raw),
            item=item, reason=reason, step=step,
            note="选定启动项；下一次「推进一步」起改发对应画面"))

    # ------------------------------------------------------------------
    # 明细表行
    # ------------------------------------------------------------------
    def _make_row(self, r: BootRound, *, step: int, phase: str, cap: int,
                  menu_bytes: int = 0, key_bytes: int = 0,
                  result_bytes: int = 0, note: str = "") -> dict[str, Any]:
        return {
            "step": step,
            "ts": _now_ts(),
            "phase": phase,
            "open_step": r.open_step if phase == PHASE_OPEN else None,
            "cap": cap,
            "menu_bytes": menu_bytes,        # 本步菜单实发
            "key_bytes": key_bytes,           # 本步按键实发
            "result_bytes": result_bytes,     # 本步启动项画面实发
            "total_bytes": menu_bytes + key_bytes + result_bytes,
            "menu_offset": r.menu.offset if phase in (PHASE_OPEN, PHASE_RESULT) else None,
            "key_offset": (r.keys.offset if (r.keys is not None and phase == PHASE_OPEN)
                          else None),
            "result_offset": r.result.offset if (r.result is not None
                                                 and phase == PHASE_RESULT) else None,
            "cum_sent": r.totals["sent_bytes"],
            "note": note,
        }


# 模块级单例：与原演练引擎并列的「启动演练房间」。
boot_drill = BootDrillEngine()
