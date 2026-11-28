#!/usr/bin/env python3
"""桌面版的 GUI 审批通道。

问题：`PermissionGate` 原本只有 `input()` 一条审批路径，而 Electron 拉起的
后端进程**没有 stdin**，所以「需要批准的操作」在桌面版根本走不通。
用户抱怨的「agent 不够自由」，根因就在这里，不在模型能力上。

做法：
  1. 需要审批时，把请求塞进队列并**阻塞**当前工作线程
  2. SSE 流把审批请求推给前端，弹出确认框
  3. 用户点「允许/拒绝」→ 前端 POST /api/approve
  4. 这里唤醒等待的线程，返回用户的决定

安全要点（都是代码强制，不靠提示词）：
  * 用户没回应就一直等，**超时视为拒绝**
  * 前端传来的 id 必须匹配当前挂起的请求，否则忽略（防伪造）
  * 拒绝/超时/异常一律不给权限
  * 删除类操作永远不「记住」
"""

from __future__ import annotations

import queue
import threading
import time
import uuid
from dataclasses import dataclass, field


@dataclass
class PendingApproval:
    """一次待用户确认的操作。"""

    id: str
    action: str
    target: str
    risk: str
    note: str
    reason: str = ""
    detail: dict = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    # 用户点了之后置位
    done: threading.Event = field(default_factory=threading.Event)
    granted: bool = False
    remember: bool = False
    answered: bool = False

    def to_event(self) -> dict:
        """给前端看的数据（不含内部字段）。"""
        return {
            "t": "approval",
            "id": self.id,
            "action": self.action,
            "target": self.target,
            "risk": self.risk,
            "note": self.note,
            "reason": self.reason,
            "rememberable": self.action != "delete",
        }


class DesktopApprover:
    """把审批请求送到前端，等用户点按钮。

    同时只处理一个请求（串行），因为工具调用本身就是顺序的。
    """

    # 用户不回应就等这么久，然后**视为拒绝**
    DEFAULT_TIMEOUT = 180.0

    def __init__(self, timeout: float | None = None) -> None:
        self.timeout = timeout if timeout is not None else self.DEFAULT_TIMEOUT
        self._events: queue.Queue[PendingApproval] = queue.Queue()
        self._lock = threading.Lock()
        self._pending: PendingApproval | None = None
        self.asked = 0
        self.granted = 0
        self.denied = 0
        self.timed_out = 0

    # -------------------------------------------------- 工具层调用（阻塞）

    def __call__(self, request, note: str) -> tuple[bool, bool]:
        """符合 PermissionGate 的 approver 签名。会阻塞到用户回应或超时。"""
        pending = PendingApproval(
            id=uuid.uuid4().hex[:12],
            action=getattr(request, "action", "?"),
            target=str(getattr(request, "target", ""))[:500],
            risk=getattr(request, "risk", "medium"),
            note=note,
            reason=str(getattr(request, "reason", "") or "")[:500],
            detail=getattr(request, "detail", {}) or {},
        )

        with self._lock:
            self._pending = pending
            self.asked += 1

        # 推给 SSE 流
        self._events.put(pending)

        # 等用户点按钮
        got = pending.done.wait(timeout=self.timeout)

        with self._lock:
            self._pending = None

        if not got:
            self.timed_out += 1
            # 超时 = 拒绝。绝不能因为用户没看就放行。
            return False, False

        if pending.granted:
            self.granted += 1
        else:
            self.denied += 1
        # 删除类永远不记住（双保险，前端也标了 rememberable=False）
        remember = bool(pending.remember and pending.action != "delete")
        return pending.granted, remember

    # -------------------------------------------------- 服务端读取

    def drain(self) -> list[PendingApproval]:
        """取出所有待推送的审批请求（非阻塞）。"""
        out = []
        while True:
            try:
                out.append(self._events.get_nowait())
            except queue.Empty:
                break
        return out

    def answer(self, request_id: str, granted: bool,
               remember: bool = False) -> bool:
        """用户在界面上做了决定。返回是否成功匹配到挂起的请求。"""
        with self._lock:
            pending = self._pending
        # id 必须匹配，否则忽略（防止伪造/串台）
        if pending is None or pending.id != str(request_id):
            return False
        if pending.answered:
            return False
        pending.answered = True
        pending.granted = bool(granted)
        pending.remember = bool(remember)
        pending.done.set()
        return True

    def status(self) -> dict:
        with self._lock:
            pending = self._pending
        return {
            "asked": self.asked,
            "granted": self.granted,
            "denied": self.denied,
            "timed_out": self.timed_out,
            "waiting": pending.to_event() if pending else None,
            "timeout": self.timeout,
        }
