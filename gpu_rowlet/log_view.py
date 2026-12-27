"""A transient view of one confirmed queue entry's output, on explicit request."""

from __future__ import annotations

from datetime import datetime
from queue import Empty, SimpleQueue
from threading import Thread

from PySide6.QtCore import QTimer
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QPlainTextEdit, QWidget

from .queue_log import MAX_BYTES, MAX_LINES, FAILED, LogTail, tail
from .widgets import button, column, label, row


def _read(server, plan, output):
    # No references to Qt objects or live widgets cross the worker boundary.
    try:
        result = tail(server, plan)
    except Exception:
        result = LogTail(error=FAILED)
    output.put(result)


class LogView(QWidget):
    def __init__(self, dashboard, token):
        super().__init__()
        self.service = dashboard.queue
        self.token = token
        self._results = None
        self._thread = None
        self.timer = QTimer(self)
        self.timer.setInterval(95)
        self.timer.timeout.connect(self.collect)
        c = dashboard.c
        layout = column(self, 11)
        layout.setContentsMargins(0, 0, 6, 0)
        head = row()
        head.addWidget(label("训练输出", 16, 600))
        self.status = label("", 12, 400, c["dim"])
        head.addWidget(self.status, 1)
        self.refresh = button("刷新", self.load, "", "refresh", c["strong"])
        head.addWidget(self.refresh)
        layout.addLayout(head)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setAccessibleName("远端训练日志末尾")
        self.output.setUndoRedoEnabled(False)
        self.output.setStyleSheet("font-family:Consolas,'Microsoft YaHei UI';font-size:13px;")
        layout.addWidget(self.output, 1)
        text = label(
            f"最多显示末尾 {MAX_LINES} 行或 {MAX_BYTES//1024} KiB，手动刷新。输出仅在此处显示，分享时请留意敏感信息。",
            13,
            400,
            c["dim"],
        )
        text.setWordWrap(True)
        layout.addWidget(text)

    def load(self):
        if self._thread and self._thread.is_alive():
            self.status.setText("上次读取尚未结束，稍后可刷新。")
            return
        service = self.service
        p = service.find(self.token)
        server = service.server(p.server_id) if p else None
        self.output.clear()
        if (
            service.mock
            or not service.running
            or not p
            or not p.bound_to(server)
            or not server.enabled
            or not p.run_key
        ):
            self.status.setText("当前无法读取此任务的输出。")
            return
        self.status.setText("正在读取…")
        self.refresh.setEnabled(False)
        self._results = SimpleQueue()
        self._thread = Thread(
            target=_read, args=(server, p, self._results), daemon=True, name="fangyang-output"
        )
        try:
            self._thread.start()
        except RuntimeError:
            self._results.put(LogTail(error=FAILED))
        self.timer.start()

    def collect(self):
        if self._results is None:
            return
        try:
            result = self._results.get_nowait()
        except Empty:
            return
        self._results = None
        self.timer.stop()
        self.refresh.setEnabled(True)
        if result.error:
            self.status.setText(result.error)
            return
        when = datetime.now().strftime("%H:%M:%S")
        self.status.setText(when + ("  ·  仅显示最近输出" if result.earlier else "  ·  已读取"))
        self.output.setPlaceholderText("暂时没有输出。Python 命令可加 -u 减少缓冲。")
        self.output.setPlainText(result.text)
        self.output.moveCursor(QTextCursor.MoveOperation.End)

    def hideEvent(self, event):
        self.timer.stop()
        self._results = None
        self.refresh.setEnabled(True)
        self.output.clear()
        self.output.setPlaceholderText("")
        self.status.setText("已收起，点击刷新重新读取。")
        super().hideEvent(event)
