"""One-shot training queue. Only a committed, explicitly armed plan may run."""

from __future__ import annotations

from dataclasses import replace
from queue import Empty, SimpleQueue
from threading import Thread
from time import monotonic

from PySide6.QtCore import QObject, QTimer, Signal

from .dispatch import dispatch, Reply, REJECTED, OUTCOMES, TRANSIENT
from .jobs import describe
from .plan_store import DemoStore, PlanStore
from .plans import EDITABLE, HISTORY, MAX_PLANS, Plan, WaitWindow, minutes_for, gpu_names

UNKNOWN = "尚未确认远端结果。为避免重复启动，请先核对任务。"
DISK_ERROR = "无法保存训练队列。已停止提交新任务，请检查配置目录权限。"
READ_ERROR = "无法读取此队列。请使用原 Windows 账户及原配置路径，原文件已保留。"
UNBOUND = "原服务器已移除或登录目标已变更，无法继续核对。已启动的命令可能仍在原服务器上运行。"


def _send(transport, results, server, plan, slots, boot, verify):
    try:
        reply = transport(server, plan, slots, boot, verify=verify)
    except Exception:
        reply = Reply("unknown")
    results.put((plan.request_id, verify, reply))


class TrainingQueue(QObject):
    changed = Signal()
    requestSample = Signal(str)
    alert = Signal(str, str)

    def __init__(self, fleet, path, mock, parent=None, *, store=None, transport=dispatch, clock=monotonic):
        super().__init__(parent)
        self.fleet = fleet
        self.mock = mock
        self.store = store if store is not None else (DemoStore() if mock else PlanStore(path))
        self.transport = transport
        self.clock = clock
        self.plans = []
        self.clocks = {}
        self.error = ""
        self.running = False
        self._active = set()
        self._checked = set()
        self._next_check = {}
        self._results = SimpleQueue()
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.collect)

    @property
    def count(self):
        return sum(p.phase in ("waiting", "sending") for p in self.plans)

    def find(self, token):
        return next((p for p in self.plans if p.request_id == token), None)

    def server(self, server_id):
        return next((s for s in self.fleet.servers if s.id == server_id), None)

    def start(self):
        if self.running:
            return
        self.running = True
        self._results = SimpleQueue()
        self._checked.clear()
        self._next_check.clear()
        self.error = ""
        try:
            records = self.store.load()
        except (ValueError, OSError, TypeError, KeyError, OverflowError, RecursionError):
            self.plans = []
            self.error = READ_ERROR
            self.changed.emit()
            return
        # A crash between committing the claim and receiving the SSH reply
        # must not cause a second command. Only read the original receipt.
        self.plans = [
            replace(p, phase="unknown", message=UNKNOWN) if p.phase == "sending" else p for p in records
        ]
        self.configure(self.fleet)
        self.changed.emit()

    def stop(self):
        self.running = False
        self.timer.stop()
        self.clocks.clear()
        self._active.clear()

    def _commit(self, updated):
        if self.error or len(updated) > MAX_PLANS:
            return False
        try:
            self.store.save(updated)
        except (OSError, ValueError, TypeError, OverflowError):
            self.error = DISK_ERROR
            self.clocks.clear()
            self.changed.emit()
            self.alert.emit("自动训练已暂停", self.error)
            return False
        self.plans = updated
        return True

    def _update(self, p):
        if not self.find(p.request_id):
            return False
        if not self._commit([p if current.request_id == p.request_id else current for current in self.plans]):
            return False
        if p.phase != "waiting":
            self.clocks.pop(p.request_id, None)
        self.changed.emit()
        return True

    def configure(self, fleet, force=None):
        previous = {s.id: s for s in self.fleet.servers}
        self.fleet = fleet
        if not self.running or self.error:
            return
        result = []
        for p in self.plans:
            server = self.server(p.server_id)
            if p.phase == "waiting":
                if (
                    not p.bound_to(server)
                    or not server.enabled
                    or server.id == force
                    or not server.config.is_connection_configured
                ):
                    p = p.pause("服务器或凭据发生变化，请检查后重新加入。")
                    self.clocks.pop(p.request_id, None)
                elif (
                    p.request_id not in self.clocks
                    or not previous.get(p.server_id)
                    or previous[p.server_id].config != server.config
                ):
                    self.clocks[p.request_id] = WaitWindow(self.clock())
            elif p.phase in ("running", "unknown") and not p.bound_to(server):
                # A live plan on a removed host must remain inspectable and
                # removable. Never poll its replacement for the old receipt.
                p = replace(p, phase="unknown", message=UNBOUND)
                self._checked.discard(p.request_id)
                self._next_check.pop(p.request_id, None)
            if p.bound_to(server) and server.name != p.server_name:
                p = replace(p, server_name=server.name)
            result.append(p)
        if result != self.plans and self._commit(result):
            self.changed.emit()

    def save(self, server, spec, *, arm, editing=None):
        """Explicit creation or replacement. A fresh ID is issued for each run."""
        if not self.running or self.error:
            raise ValueError(self.error or "监控尚未就绪。")
        if self.server(server.id) != server:
            raise ValueError("目标服务器已变更，请重新选择。")
        previous = self.find(editing) if editing else None
        if editing and (not previous or previous.phase not in EDITABLE):
            raise ValueError("任务已经开始提交，无法再修改。")
        if len(self.plans) >= MAX_PLANS and not previous:
            raise ValueError("队列已满，请先移除不再需要的记录。")
        plan = Plan.create(server, spec, arm=arm)
        if arm and any(
            p.request_id != editing
            and p.phase in ("waiting", "sending", "running", "unknown")
            and (p.host, p.port, p.username) == (plan.host, plan.port, plan.username)
            and (p.spec.command, p.spec.directory, p.spec.indices, p.spec.count)
            == (spec.command, spec.directory, spec.indices, spec.count)
            for p in self.plans
        ):
            raise ValueError("相同命令和条件的任务已在队列中，请先核对原任务。")
        updated = [plan if p.request_id == editing else p for p in self.plans]
        if not previous:
            updated.append(plan)
        if not self._commit(updated):
            raise ValueError(self.error or DISK_ERROR)
        self.clocks.pop(editing, None)
        if arm:
            self.clocks[plan.request_id] = WaitWindow(self.clock())
            self.requestSample.emit(server.id)
        self.changed.emit()
        return plan

    def pause(self, token):
        p = self.find(token)
        return bool(p and p.phase == "waiting" and self._update(p.pause("重新加入时会重新计时。")))

    def remove(self, token):
        p = self.find(token)
        if not p or p.phase not in EDITABLE | HISTORY | {"unknown"} or token in self._active:
            return False
        if not self._commit([item for item in self.plans if item.request_id != token]):
            return False
        self.clocks.pop(token, None)
        self._checked.discard(token)
        self._next_check.pop(token, None)
        self.changed.emit()
        return True

    def verifying(self, token):
        return token in self._active

    def verify(self, token):
        p = self.find(token)
        if not p or not self.running or self.error or p.phase not in ("unknown", "running"):
            return False
        s = self.server(p.server_id)
        if self.mock or token in self._active or not p.bound_to(s) or not s.enabled:
            return False
        self._checked.add(token)
        self._next_check[token] = self.clock() + max(60, 2 * s.config.poll_interval_seconds)
        self._submit(s, p, (), "", True)
        self.changed.emit()
        return True

    def _submit(self, server, plan, slots, boot, verify=False):
        self._active.add(plan.request_id)
        if self.mock:
            # Even an edited command in demo mode can never touch SSH.
            self._results.put((plan.request_id, False, Reply("demo")))
        else:
            try:
                Thread(
                    target=_send,
                    args=(self.transport, self._results, server, plan, slots, boot, verify),
                    daemon=True,
                    name="fangyang-check" if verify else "fangyang-launch",
                ).start()
            except RuntimeError:
                self._results.put((plan.request_id, verify, Reply("unknown" if verify else "client")))
        self.timer.start()

    def _resolve(self, p, verify, reply):
        state = reply.state
        detail = f"{p.server_name} · {p.spec.label} · {gpu_names(p.selected)}"
        if state in OUTCOMES and (not p.run_key or p.run_key == reply.run_key):
            if state == "started":
                if p.bound_to(self.server(p.server_id)):
                    updated = replace(p, phase="running", message="已收到服务器启动回执", run_key=reply.run_key)
                else:
                    updated = replace(p, phase="unknown", message=UNBOUND, run_key=reply.run_key)
                    self._checked.discard(p.request_id)
            elif state == "lost":
                updated = replace(p, phase="unknown", message=describe(state, 0), run_key=reply.run_key)
                self._checked.add(p.request_id)
            else:
                phase = "done" if state == "exit" and reply.value == 0 else "failed"
                updated = replace(p, phase=phase, run_key=reply.run_key, message=describe(state, reply.value))
            if p != updated and not self._update(updated):
                return
            if not verify and state == "started":
                self.alert.emit("训练已启动", detail)
            server = self.server(p.server_id)
            if state in ("exit", "signal", "spawn", "lost") and (
                server and server.owner != server.config.username
            ):
                # The normal ledger is only sampled when owner == login.
                if updated.phase == "failed" and self.fleet.failure_alerts:
                    self.alert.emit("训练任务异常退出", detail + " · " + updated.message)
                elif updated.phase in ("done", "unknown") and self.fleet.finish_alerts:
                    self.alert.emit("训练已结束", detail + " · " + updated.message)
            if not verify:
                self.requestSample.emit(p.server_id)
            return
        if verify:
            # A failed read cannot invalidate an earlier positive receipt.
            if not p.bound_to(self.server(p.server_id)):
                self._checked.discard(p.request_id)
                self._update(replace(p, phase="unknown", message=UNBOUND))
            elif p.phase == "unknown":
                info = "暂未查到启动记录，请核对服务器，任务不会自动重发。" if state == "absent" else UNKNOWN
                self._update(replace(p, message=info))
            else:
                self._update(replace(p, message="暂未更新回执，仍保留上次结果。"))
            return
        if state == "demo" and self.mock:
            if self._update(replace(p, phase="demo", message="条件已满足，演示模式未执行任何命令。")):
                self.alert.emit("模拟启动", detail + " · 未执行命令")
            return
        if state in TRANSIENT:
            server = self.server(p.server_id)
            if not p.bound_to(server) or not server.enabled:
                self._update(p.pause("目标服务器已变更。"))
                return
            clock = WaitWindow(self.clock())
            clock.reset("复核时状态已变，等待重新计时")
            self.clocks[p.request_id] = clock
            self._update(replace(p, phase="waiting", message="", selected=(), confirmed_minutes=None))
            return
        if state in REJECTED:
            if self._update(replace(p, phase="error", message=REJECTED[state], selected=())):
                self.alert.emit("训练启动失败", detail + " · " + REJECTED[state])
        elif self._update(replace(p, phase="unknown", message=UNKNOWN)):
            self.alert.emit("训练启动待核对", detail + " · 未获回执，不会自动重复提交。")
            self.requestSample.emit(p.server_id)

    def collect(self):
        changed = False
        while self.running:
            try:
                token, verify, reply = self._results.get_nowait()
            except Empty:
                break
            self._active.discard(token)
            changed = True
            p = self.find(token)
            if p and (p.phase in ("unknown", "running") if verify else p.phase == "sending"):
                self._resolve(p, verify, reply)
        if not self._active:
            self.timer.stop()
        if changed:
            self.changed.emit()

    def _follow(self, server, status):
        if status is None:
            return
        runs = {r.key: r for r in status.runs or ()}
        checking = any(p.request_id in self._active and p.server_id == server.id for p in self.plans)
        for p in list(self.plans):
            if not p.bound_to(server):
                continue
            if p.phase == "unknown" and not checking and p.request_id not in self._checked:
                checking = self.verify(p.request_id)
            if p.phase != "running":
                continue
            run = runs.get(p.run_key)
            if run and run.finished and run.phase != "lost":
                self._update(replace(p, phase="failed" if run.failed else "done", message=run.detail))
            elif status.boot_id and p.run_key.partition("@")[2].partition(":")[0] != status.boot_id:
                self._update(replace(p, phase="unknown", message="服务器重启，请核对上次启动的任务。"))
            elif (
                (not run or run.phase == "lost")
                and not checking
                and self.clock() >= self._next_check.get(p.request_id, 0)
            ):
                checking = self.verify(p.request_id)

    def observe(self, server, status, at, sample_started=None):
        """Called on the GUI thread once per completed query, never on repaint."""
        if not self.running or self.error or not self.plans:
            return None
        self._follow(server, status)
        reserved = set()
        sending = False
        for p in self.plans:
            if p.bound_to(server) and p.phase in ("sending", "running", "unknown"):
                reserved.update(p.selected)
                sending |= p.phase == "sending"
        next_due = None
        for p in list(self.plans):
            if p.phase != "waiting" or not p.bound_to(server) or not server.enabled:
                continue
            window = self.clocks.get(p.request_id)
            if not window:
                continue
            chosen = window.observe(
                p.spec,
                status,
                at,
                minutes=minutes_for(server, self.fleet),
                interval=server.config.poll_interval_seconds,
                reserved=reserved,
                sample_started=sample_started,
            )
            due = window.progress.deadline
            if due is not None and due > at:
                next_due = due if next_due is None else min(due, next_due)
            if not chosen or sending:
                continue
            # Durably claim BEFORE transmit. Reopening the desktop cannot
            # replay a job if it crashed while the SSH reply was in flight.
            claim = replace(
                p,
                phase="sending",
                selected=tuple(g.index for g in chosen),
                message="",
                confirmed_minutes=minutes_for(server, self.fleet),
            )
            if not self._update(claim):
                break
            reserved.update(claim.selected)
            sending = True
            self._submit(server, claim, chosen, status.boot_id)
        return next_due
