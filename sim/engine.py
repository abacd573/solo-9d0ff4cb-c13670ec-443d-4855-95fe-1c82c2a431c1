# -*- coding: utf-8 -*-
"""带外限速演练的服务端模拟引擎（与 Flask 解耦，可直接单测）。

模型要点
--------
* 一次「推进一步」(advance) 产生且仅产生一个段：从当前画面的 UTF-8
  原始字节偏移处切出最多 ``step_cap`` 字节（可能切断多字节字符，
  但浏览器只在整幅收齐后整体解码）。
* 每个段携带 ``conn_id``（模拟 OOB 连接世代）与 ``gen``（画面装配
  世代：每次换画/重连重启都会 +1），接收端据此丢弃旧连接、旧世代残片。
* 换画面两种策略：
  - ``drain``   发完旧画面再追最新：旧幅继续发完，再启动排队中的最新幅；
  - ``preempt`` 放弃旧画面改发最新：旧幅已发字节立即计入「累计作废」。
* 断线：立即停发；中断画面的已发字节计入作废；最后一幅完整画面被标记
  为 ``stale``（旧）；把旧连接最后若干段放进 ``pending_late``，重连时
  作为「旧连接迟到片段」下发，由浏览器按 conn_id 拒收。
* 重连：conn_id +1，当前目标画面从偏移 0 重新开始（gen +1）。

所有状态保存在单个引擎实例中（演练台为单房间模型），方法内部加锁，
可被 Flask 多线程 / gunicorn gthread 并发调用。
"""

from __future__ import annotations

import base64
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .screens import BOOT_SCREENS, get_screen, screen_meta

DEFAULT_STEP_CAP = 96
MIN_STEP_CAP = 1
MAX_STEP_CAP = 65536
POLICIES = ("drain", "preempt")
LATE_FRAGMENT_COUNT = 2  # 断线时留在旧连接管道里、重连后才到达的片段数


class DrillError(ValueError):
    """演练参数/状态错误（HTTP 层映射为 400）。"""


class LinkDownError(DrillError):
    """链路断开时仍尝试推进（HTTP 层映射为 409）。"""


def _now_ts() -> str:
    return datetime.now().strftime("%H:%M:%S.") + f"{datetime.now().microsecond // 1000:03d}"


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


@dataclass
class ActiveTx:
    """一幅正在发送的画面传输状态（服务端发送侧视角）。"""

    screen_id: str
    gen: int
    conn_id: int
    started_step: int = 0
    offset: int = 0          # 已发送的原始字节数
    sent_bytes: int = 0     # 同上（语义化别名，记账用）
    seq: int = 0
    complete: bool = False
    sent_blob: bytes = b""  # 已发原始字节拼接（供页面刷新水化，最长为整幅）


class DrillEngine:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.reset()

    # ------------------------------------------------------------------
    # 生命周期 / 重置
    # ------------------------------------------------------------------
    def reset(self) -> dict[str, Any]:
        with self.lock:
            self.session_id = uuid.uuid4().hex[:12]
            self.step_cap = DEFAULT_STEP_CAP
            self.step_no = 0
            self.link_up = True
            self.conn_id = 1
            self.gen = 1
            self.policy = "drain"
            self.current_target_id = BOOT_SCREENS[0]["id"]
            self.pending_target: str | None = None
            self.active: ActiveTx | None = None
            self.last_complete: dict[str, Any] | None = None
            self.stale_screen_id: str | None = None
            self.sent_bytes_total = 0
            self.discarded_bytes_total = 0
            self.late_issued_total = 0
            self.late_dropped_total = 0
            self.step_log: list[dict[str, Any]] = []
            self.discard_log: list[dict[str, Any]] = []
            self.event_log: list[dict[str, Any]] = []
            self.recent_segments: list[dict[str, Any]] = []
            self.pending_late: list[dict[str, Any]] = []
            self._event_seq = 0
            self._start_active(self.current_target_id, gen=self.gen,
                               conn=self.conn_id, step=0)
            return self.state_locked()

    # ------------------------------------------------------------------
    # 事件 / 状态快照
    # ------------------------------------------------------------------
    def _event(self, etype: str, **payload: Any) -> dict[str, Any]:
        self._event_seq += 1
        ev = {"id": self._event_seq, "ts": _now_ts(), "type": etype, **payload}
        self.event_log.append(ev)
        if len(self.event_log) > 200:
            self.event_log = self.event_log[-200:]
        return {"kind": "event", "event": ev}

    def _segment_item(self, tx: ActiveTx, offset: int, piece: bytes,
                       seq: int) -> dict[str, Any]:
        seg = {
            "conn_id": tx.conn_id,
            "gen": tx.gen,
            "screen_id": tx.screen_id,
            "seq": seq,
            "offset": offset,
            "length": len(piece),
            "data_b64": _b64(piece),
        }
        return {"kind": "segment", "segment": seg}

    def _active_view(self) -> dict[str, Any] | None:
        tx = self.active
        if tx is None:
            return None
        raw_total = len(get_screen(tx.screen_id)["text"].encode("utf-8"))
        # 已发出字节的完整拼接，供页面刷新后水化装配缓冲（正常流程不用）。
        return {
            "screen_id": tx.screen_id,
            "title": get_screen(tx.screen_id)["title"],
            "gen": tx.gen,
            "conn_id": tx.conn_id,
            "seq": tx.seq,
            "offset": tx.offset,
            "sent_bytes": tx.sent_bytes,
            "total": raw_total,
            "remaining": max(0, raw_total - tx.offset),
            "complete": tx.complete,
            "started_step": tx.started_step,
            "partial_b64": _b64(tx.sent_blob) if tx.sent_blob else None,
        }

    def state(self) -> dict[str, Any]:
        with self.lock:
            return self.state_locked()

    def state_locked(self) -> dict[str, Any]:
        last_full = None
        last_full_screen = None
        if self.last_complete:
            last_full = dict(self.last_complete)
            last_full_screen = dict(get_screen(self.last_complete["screen_id"]))
        return {
            "ok": True,
            "session_id": self.session_id,
            "step_cap": self.step_cap,
            "step_no": self.step_no,
            "link_up": self.link_up,
            "conn_id": self.conn_id,
            "gen": self.gen,
            "policy": self.policy,
            "current_target_id": self.current_target_id,
            "pending_target": self.pending_target,
            "stale_screen_id": self.stale_screen_id,
            "active": self._active_view(),
            "last_complete": last_full,
            "last_complete_screen": last_full_screen,
            "screens": [screen_meta(s) for s in BOOT_SCREENS],
            "screen_texts": {s["id"]: s["text"] for s in BOOT_SCREENS},
            "totals": {
                "sent_bytes": self.sent_bytes_total,
                "discarded_bytes": self.discarded_bytes_total,
                "steps": self.step_no,
                "discard_events": len(self.discard_log),
                "late_issued": self.late_issued_total,
                "late_dropped": self.late_dropped_total,
            },
            "step_log": list(self.step_log),
            "discard_log": list(self.discard_log),
            "event_log": list(self.event_log[-100:]),
            "pending_late_count": len(self.pending_late),
            "server_ts": _now_ts(),
        }

    # ------------------------------------------------------------------
    # 配置
    # ------------------------------------------------------------------
    def set_cap(self, cap: Any) -> dict[str, Any]:
        with self.lock:
            if isinstance(cap, bool) or not isinstance(cap, int):
                raise DrillError("每步字节上限必须是整数（字节）")
            if not (MIN_STEP_CAP <= cap <= MAX_STEP_CAP):
                raise DrillError(
                    f"每步字节上限需在 {MIN_STEP_CAP}–{MAX_STEP_CAP} 字节之间")
            self.step_cap = cap
            return self.state_locked()

    def report_late_drop(self, count: Any = 1) -> dict[str, Any]:
        with self.lock:
            if isinstance(count, bool) or not isinstance(count, int):
                raise DrillError("count 必须是整数")
            count = max(0, min(count, 10000))
            self.late_dropped_total += count
            return self.state_locked()

    # ------------------------------------------------------------------
    # 发送侧：启动一幅新传输
    # ------------------------------------------------------------------
    def _start_active(self, screen_id: str, *, gen: int, conn: int,
                      step: int) -> ActiveTx:
        get_screen(screen_id)  # 校验存在
        tx = ActiveTx(screen_id=screen_id, gen=gen, conn_id=conn,
                      started_step=step)
        self.active = tx
        return tx

    def _discard(self, tx: ActiveTx, reason: str, *, target: str | None,
                 note: str) -> dict[str, Any]:
        """把一幅被中断画面的「已发字节」记入作废账。"""
        rec = {
            "step": self.step_no,
            "ts": _now_ts(),
            "screen_id": tx.screen_id,
            "title": get_screen(tx.screen_id)["title"],
            "conn_id": tx.conn_id,
            "gen": tx.gen,
            "bytes": tx.sent_bytes,
            "reason": reason,           # preempt / disconnect
            "target_screen_id": target,
            "note": note,
        }
        self.discard_log.append(rec)
        self.discarded_bytes_total += tx.sent_bytes
        return rec

    # ------------------------------------------------------------------
    # 推进一步：发送一个段
    # ------------------------------------------------------------------
    def advance(self) -> dict[str, Any]:
        with self.lock:
            if not self.link_up:
                raise LinkDownError("模拟链路已断线：请先「重连」再推进")

            self.step_no += 1
            step = self.step_no
            items: list[dict[str, Any]] = []
            tx = self.active

            # 当前传输已完成（或不存在）：drain 排队的最新画面在此接力。
            if tx is None or tx.complete:
                nxt = self.pending_target
                if nxt:
                    self.pending_target = None
                    self.gen += 1
                    tx = self._start_active(nxt, gen=self.gen,
                                            conn=self.conn_id, step=step)
                    items.append(self._event(
                        "frame_started", screen_id=nxt, gen=self.gen,
                        conn_id=self.conn_id, total=len(
                            get_screen(nxt)["text"].encode("utf-8")),
                        reason="drain_followup"))
                else:
                    row = self._make_row(step, None, kind="idle", length=0,
                                         note="当前画面已整幅发完，无待发画面；可切换画面")
                    self.step_log.append(row)
                    items.append(self._event("advance_idle", step=step))
                    return {"ok": True, "items": items,
                            "step_row": row, "state": self.state_locked()}

            assert tx is not None
            screen = get_screen(tx.screen_id)
            raw = screen["text"].encode("utf-8")
            offset = tx.offset
            piece = raw[offset:offset + self.step_cap]
            if not piece:  # 防御：理论上 complete 后已接力
                row = self._make_row(step, tx, kind="idle", length=0,
                                     note="无剩余字节")
                self.step_log.append(row)
                items.append(self._event("advance_idle", step=step))
                return {"ok": True, "items": items,
                        "step_row": row, "state": self.state_locked()}

            tx.seq += 1
            seg_item = self._segment_item(tx, offset, piece, tx.seq)
            seg = seg_item["segment"]
            tx.sent_blob += piece
            self.recent_segments.append(seg)
            if len(self.recent_segments) > 64:
                self.recent_segments = self.recent_segments[-64:]

            tx.offset += len(piece)
            tx.sent_bytes += len(piece)
            self.sent_bytes_total += len(piece)

            row = self._make_row(step, tx, kind="data", length=len(piece),
                                offset=offset, seq=tx.seq,
                                note=f"发送第 {tx.seq} 段")
            self.step_log.append(row)
            items.append(seg_item)

            if tx.offset >= len(raw):
                tx.complete = True
                self.last_complete = {
                    "screen_id": tx.screen_id,
                    "title": screen["title"],
                    "step": step,
                    "bytes": len(raw),
                    "conn_id": tx.conn_id,
                    "gen": tx.gen,
                    "ts": _now_ts(),
                }
                # 只要有新的完整幅上屏，旧画面的「旧」标记清除。
                self.stale_screen_id = None
                items.append(self._event(
                    "frame_completed", screen_id=tx.screen_id,
                    title=screen["title"], step=step, bytes=len(raw),
                    conn_id=tx.conn_id, gen=tx.gen))

                # drain 策略：旧幅发完后，自动把排队中的最新幅置为下一传输
                # （本步不再发它的字节，下一次推进发出第一段）。
                if self.pending_target and self.pending_target != tx.screen_id:
                    nxt = self.pending_target
                    self.pending_target = None
                    self.gen += 1
                    self._start_active(nxt, gen=self.gen,
                                       conn=self.conn_id, step=step)
                    items.append(self._event(
                        "frame_started", screen_id=nxt, gen=self.gen,
                        conn_id=self.conn_id,
                        total=len(get_screen(nxt)["text"].encode("utf-8")),
                        reason="drain_after_complete"))
                elif self.pending_target == tx.screen_id:
                    self.pending_target = None

            return {"ok": True, "items": items,
                    "step_row": self.step_log[-1],
                    "state": self.state_locked()}

    def _make_row(self, step: int, tx: ActiveTx | None, *, kind: str,
                  length: int, offset: int = 0, seq: int = 0,
                  note: str = "") -> dict[str, Any]:
        return {
            "step": step,
            "ts": _now_ts(),
            "kind": kind,
            "screen_id": tx.screen_id if tx else None,
            "title": get_screen(tx.screen_id)["title"] if tx else None,
            "conn_id": tx.conn_id if tx else self.conn_id,
            "gen": tx.gen if tx else self.gen,
            "seq": seq,
            "offset": offset,
            "length": length,                       # 本步实发字节
            "sent_bytes": length,                   # 同 length，表头语义
            "cum_sent": self.sent_bytes_total,      # 含本步后的累计实发
            "cap": self.step_cap,
            "note": note,
        }

    # ------------------------------------------------------------------
    # 切换画面（含两种策略）
    # ------------------------------------------------------------------
    def switch_screen(self, screen_id: str, policy: str | None = None
                      ) -> dict[str, Any]:
        with self.lock:
            screen = get_screen(screen_id)  # 未知 id → KeyError → 路由 400
            if policy is None:
                policy = self.policy
            if policy not in POLICIES:
                raise DrillError(f"未知换画策略：{policy!r}（应为 drain/preempt）")
            self.policy = policy
            previous_id = self.current_target_id
            self.current_target_id = screen_id
            items: list[dict[str, Any]] = []
            tx = self.active

            # 断线状态下只登记目标；重连时按当前目标从头传。
            if not self.link_up:
                items.append(self._event(
                    "switch_offline", screen_id=screen_id,
                    title=screen["title"], policy=policy,
                    previous_screen_id=previous_id))
                return {"ok": True, "items": items,
                        "state": self.state_locked()}

            # 没有进行中的传输（理论上仅重置后不可能，防御处理）。
            if tx is None:
                self.gen += 1
                tx = self._start_active(screen_id, gen=self.gen,
                                        conn=self.conn_id, step=self.step_no)
                items.append(self._frame_started_item(screen_id))
                return {"ok": True, "items": items,
                        "state": self.state_locked()}

            # 当前幅已完整：切换 = 立即开始新一幅（同 id 即重新发送）。
            if tx.complete:
                self.gen += 1
                self._start_active(screen_id, gen=self.gen,
                                   conn=self.conn_id, step=self.step_no)
                items.append(self._event(
                    "switch_after_complete", screen_id=screen_id,
                    title=screen["title"], policy=policy,
                    previous_screen_id=tx.screen_id))
                items.append(self._frame_started_item(screen_id))
                return {"ok": True, "items": items,
                        "state": self.state_locked()}

            # 进行中且就是同一幅：空操作。
            if tx.screen_id == screen_id:
                items.append(self._event(
                    "switch_noop", screen_id=screen_id,
                    note="当前画面仍在发送中，无需切换"))
                return {"ok": True, "items": items,
                        "state": self.state_locked()}

            if policy == "drain":
                replaced = self.pending_target is not None
                self.pending_target = screen_id  # 只追最新：覆盖旧排队
                items.append(self._event(
                    "switch_queued", screen_id=screen_id,
                    title=screen["title"], policy="drain",
                    after_screen_id=tx.screen_id,
                    after_title=get_screen(tx.screen_id)["title"],
                    replaced_pending=replaced,
                    note=("已有排队画面被最新请求覆盖" if replaced
                          else "旧画面发完后再发送该画面")))
                return {"ok": True, "items": items,
                        "state": self.state_locked()}

            # preempt：立即作废旧幅已发字节，新幅从 0 开始。
            # 若旧幅一个字节都还没发出，则没有「已发字节」可作废，
            # 只发中止事件，不写作废账（避免 0 字节噪声记录）。
            voided = tx.sent_bytes
            rec = None
            if voided > 0:
                # _discard 内部会追加 discard_log 并累加 discarded_bytes_total
                rec = self._discard(
                    tx, reason="preempt", target=screen_id,
                    note=f"值班员选择放弃 {get_screen(tx.screen_id)['title']}，"
                         f"改发 {screen['title']}")
            items.append(self._event(
                "frame_aborted", screen_id=tx.screen_id,
                title=get_screen(tx.screen_id)["title"], gen=tx.gen,
                conn_id=tx.conn_id, discarded_bytes=voided,
                reason="preempt", target_screen_id=screen_id,
                discard_record=rec))
            self.gen += 1
            self._start_active(screen_id, gen=self.gen,
                               conn=self.conn_id, step=self.step_no)
            items.append(self._frame_started_item(screen_id))
            return {"ok": True, "items": items,
                    "state": self.state_locked()}

    def _frame_started_item(self, screen_id: str) -> dict[str, Any]:
        tx = self.active
        assert tx is not None and tx.screen_id == screen_id
        return self._event(
            "frame_started", screen_id=screen_id,
            title=get_screen(screen_id)["title"], gen=tx.gen,
            conn_id=tx.conn_id,
            total=len(get_screen(screen_id)["text"].encode("utf-8")),
            reason="switch_start")

    # ------------------------------------------------------------------
    # 断线 / 重连
    # ------------------------------------------------------------------
    def disconnect(self) -> dict[str, Any]:
        with self.lock:
            if not self.link_up:
                raise DrillError("链路已经是断线状态")
            old_conn = self.conn_id
            self.link_up = False
            items: list[dict[str, Any]] = [
                self._event("link_down", conn_id=old_conn, step=self.step_no,
                            note="模拟带外链路中断，发送立即停止")]

            tx = self.active
            if tx is not None and not tx.complete and tx.sent_bytes > 0:
                rec = self._discard(
                    tx, reason="disconnect", target=self.current_target_id,
                    note="断线时未收齐的画面残片无法拼入重连后的新传输")
                items.append(self._event(
                    "frame_aborted", screen_id=tx.screen_id,
                    title=get_screen(tx.screen_id)["title"], gen=tx.gen,
                    conn_id=old_conn, discarded_bytes=rec["bytes"],
                    reason="disconnect", discard_record=rec))

            # 最后一幅完整画面标旧（没有则为 None，终端显示空态）。
            self.stale_screen_id = (self.last_complete["screen_id"]
                                    if self.last_complete else None)
            items.append(self._event(
                "stale_marked", screen_id=self.stale_screen_id,
                title=(self.last_complete["title"] if self.last_complete
                       else None),
                note="最后一幅完整画面标记为「旧画面」"))

            # 旧连接管道中最后若干段视为迟到片段，重连后才送达浏览器。
            late = [s for s in self.recent_segments
                    if s["conn_id"] == old_conn][-LATE_FRAGMENT_COUNT:]
            self.pending_late = late
            self.late_issued_total += len(late)

            # 发送侧活动传输清空；重连时按 current_target 从头重建。
            self.active = None
            return {"ok": True, "items": items,
                    "late_segments": list(late),
                    "state": self.state_locked()}

    def reconnect(self) -> dict[str, Any]:
        with self.lock:
            if self.link_up:
                raise DrillError("链路已经是连接状态，无需重连")
            old_conn = self.conn_id
            self.conn_id += 1
            new_conn = self.conn_id
            self.link_up = True
            self.gen += 1
            new_gen = self.gen

            target = self.current_target_id
            self._start_active(target, gen=new_gen, conn=new_conn,
                               step=self.step_no)

            late = self.pending_late
            self.pending_late = []

            # 顺序至关重要：先让浏览器切换到新连接世代/新装配代，
            # 再投递旧连接迟到片段 —— 接收器会按 conn_id 全部拒收。
            items: list[dict[str, Any]] = [
                self._event("reconnected", conn_id=new_conn,
                            old_conn_id=old_conn,
                            note="新连接建立；当前画面从头传输"),
                self._event("frame_started", screen_id=target,
                            title=get_screen(target)["title"], gen=new_gen,
                            conn_id=new_conn,
                            total=len(get_screen(target)["text"].encode("utf-8")),
                            reason="reconnect_restart"),
            ]
            for seg in late:
                items.append({"kind": "segment", "segment": seg})

            return {"ok": True, "items": items,
                    "late_segments": list(late),
                    "state": self.state_locked()}


# 模块级单例：一个演练房间。Flask 路由直接使用。
engine = DrillEngine()
