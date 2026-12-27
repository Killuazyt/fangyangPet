"""Read-only process table shared between the overview and individual GPU details."""

from __future__ import annotations

from datetime import datetime
from pathlib import PurePosixPath
import shlex
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QWidget,
    QApplication,
    QAbstractItemView,
    QHeaderView,
    QTableWidget,
    QTableWidgetItem,
    QPlainTextEdit,
    QLineEdit,
)
from .widgets import badge, column, row, label, button, mem, panel


def duration(value):
    if value is None:
        return "—"
    minutes, sec = divmod(max(0, value), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{sec:02}"


def short_command(proc):
    try:
        tokens = shlex.split(proc.command or "")[:20]
    except ValueError:
        tokens = []
    for i, s in enumerate(tokens):
        if s.endswith((".py", ".sh", ".pl")):
            return PurePosixPath(s).name
        if s == "-m" and len(tokens) > i + 1:
            return tokens[i + 1]
    return PurePosixPath(proc.process_name or "—").name


def entries(servers, data, mine=False, card=None):
    for server in servers:
        status = data.get(server.id)
        if status is None:
            continue
        by_id = {g.uuid: g.index for g in status.gpus}
        for proc in status.processes:
            if mine and (not proc.user or proc.user != server.owner):
                continue
            if card is not None and (server.id, proc.gpu_uuid) != card:
                continue
            gpu = by_id.get(proc.gpu_uuid, "—")
            yield server, gpu, proc


class ProcessView(QWidget):
    def __init__(self, c, *, show_tracking=False):
        super().__init__()
        self.records = []
        self.elapsed = []
        self.commands = []
        self.tracked = []
        self.show_tracking = show_tracking
        self.c = c
        outer = column(self, 12)
        bar = row()
        self.count = label("", 16, 600)
        bar.addWidget(self.count)
        bar.addStretch()
        self.search = QLineEdit()
        self.search.setPlaceholderText("按用户、PID、脚本或服务器搜索")
        self.search.setClearButtonEnabled(True)
        self.search.setFixedWidth(290)
        self.search.textChanged.connect(self.populate)
        bar.addWidget(self.search)
        outer.addLayout(bar)
        self.hint = label("", 13, 500, c["warn"])
        self.hint.setWordWrap(True)
        outer.addWidget(self.hint)
        card, layout = panel(12, 8)
        outer.addWidget(card, 1)
        t = self.table = QTableWidget(0, 8)
        t.setAccessibleName("GPU 计算进程")
        t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        t.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        t.verticalHeader().hide()
        t.verticalHeader().setDefaultSectionSize(45)
        t.setHorizontalHeaderLabels(
            ["服务器", "GPU", "用户", "程序", "PID", "显存 (GiB)", "启动时间", "运行时长"]
        )
        t.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        t.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        t.setShowGrid(False)
        t.setStyleSheet(
            """
            QTableWidget {background:%(card)s; border:none; outline:none; selection-color:%(strong)s;
                          selection-background-color:%(pale)s; font-size:13px;}
            QTableWidget::item {padding:0px 6px; border:none; border-bottom:1px solid %(line)s;}
            QTableWidget::item:hover:!selected {background:%(hover)s;}
            QHeaderView {background:%(card)s; border:none;}
            QHeaderView::section {background:%(bg)s; color:%(dim)s; font-size:12px; font-weight:600;
                                  padding:11px 6px; border:none;}
        """
            % c
        )
        h = t.horizontalHeader()
        h.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for i, width in enumerate([103, 53, 93, 133, 76, 87, 152, 90]):
            h.resizeSection(i, width)
        h.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        h.setMinimumSectionSize(47)
        t.itemSelectionChanged.connect(self.select_command)
        layout.addWidget(t, 1)
        self.empty = label("暂无 GPU 进程", 14, 500, c["dim"])
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.empty, 1)
        lower = row()
        lower.addWidget(label("启动命令", 14, 600))
        self.tracking = badge("", c["pale"], c["strong"])
        self.tracking.hide()
        lower.addWidget(self.tracking)
        lower.addStretch()
        self.copy = button("复制命令", self.copy_text, "flat", "copy", c["dim"])
        self.meta = label("", 12, 500, c["dim"])
        lower.addWidget(self.meta)
        lower.addWidget(self.copy)
        layout.addLayout(lower)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setFixedHeight(76)
        self.detail.setPlaceholderText("选中进程后可查看启动命令")
        self.detail.setStyleSheet(
            "font-family:Consolas,'Microsoft YaHei UI'; font-size:13px;" f"background:{c['bg']};"
        )
        layout.addWidget(self.detail)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(1000)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Keep owner and start time visible at laptop widths.
        compact = self.width() < 864 and not self.table.isColumnHidden(0)
        for j in (4, 5, 7):
            self.table.setColumnHidden(j, compact)
        self.meta.setVisible(compact)
        self.search.setFixedWidth(235 if self.width() < 600 else 290)

    def show_data(self, rows, sampled, note=""):
        self.sampled = sampled
        self.records = list(rows)
        self.hint.setText(note)
        self.hint.setVisible(bool(note))
        self.populate()

    def tick(self):
        for row_index, start in enumerate(self.elapsed):
            if start is not None:
                self.table.item(row_index, 7).setText(duration(int(time.monotonic() - start)))
        self.update_metadata()

    def update_metadata(self):
        t = self.table
        i = t.currentRow()
        if i < 0:
            self.meta.clear()
        else:
            self.meta.setText(
                f"PID {t.item(i,4).text()}   ·   {t.item(i,5).text()} GiB   ·   {t.item(i,7).text()}"
            )

    def populate(self):
        term = self.search.text().casefold().strip()
        t = self.table
        selected = t.item(t.currentRow(), 0)
        key = selected.data(Qt.ItemDataRole.UserRole) if selected else None
        t.blockSignals(True)
        t.setUpdatesEnabled(False)
        scroll = t.verticalScrollBar().value()
        t.setRowCount(0)
        self.commands, self.elapsed = [], []
        self.tracked = []
        focus = 0
        for server, gpu, proc in self.records:
            started = (
                datetime.fromtimestamp(proc.started_at).strftime("%Y-%m-%d %H:%M:%S")
                if proc.started_at is not None
                else "—"
            )
            values = [
                server.name,
                str(gpu),
                proc.user or "—",
                short_command(proc),
                str(proc.pid or "—"),
                mem(proc.used_memory_mb),
                started,
                duration(proc.elapsed_seconds),
            ]
            if term and term not in " ".join([*values, proc.command or ""]).casefold():
                continue
            ident = (server.id, proc.gpu_uuid, proc.pid, proc.started_at)
            i = t.rowCount()
            t.insertRow(i)
            if ident == key:
                focus = i
            for j, val in enumerate(values):
                item = QTableWidgetItem(val)
                item.setToolTip(val)
                if j == 0:
                    item.setData(Qt.ItemDataRole.UserRole, ident)
                t.setItem(i, j, item)
            self.commands.append(proc.command)
            self.tracked.append(bool(proc.task_key))
            self.elapsed.append(
                self.sampled[server.id] - proc.elapsed_seconds if proc.elapsed_seconds is not None else None
            )
        self.count.setText(f"{t.rowCount()} 条显卡进程记录")
        self.empty.setText("没有匹配的记录" if term else "暂无可见的 GPU 进程")
        self.empty.setVisible(not t.rowCount())
        t.setVisible(bool(t.rowCount()))
        if t.rowCount():
            t.selectRow(focus)
            t.verticalScrollBar().setValue(scroll)
        t.setUpdatesEnabled(True)
        t.blockSignals(False)
        self.tick()
        self.select_command()

    def select_command(self):
        self.update_metadata()
        i = self.table.currentRow()
        if self.show_tracking:
            self.tracking.setVisible(0 <= i < len(self.tracked))
            if 0 <= i < len(self.tracked):
                tracked = self.tracked[i]
                self.tracking.setText("已接入退出码" if tracked else "仅跟踪进程")
                self.tracking.setStyleSheet(
                    f"background:{self.c['pale' if tracked else 'hover']};color:{self.c['strong' if tracked else 'dim']};"
                    "padding:3px 9px;border-radius:7px;font-size:12px;font-weight:600;"
                )
                self.tracking.setToolTip(
                    "训练结果以启动命令的退出码为准" if tracked else "未关联到记录器，退出后可能无法判定结果"
                )
        cmd = self.commands[i] if 0 <= i < len(self.commands) else ""
        self.copy.setEnabled(bool(cmd))
        value = (cmd or "当前账号无法读取该命令") if i >= 0 else ""
        if self.detail.toPlainText() != value:
            self.detail.setPlainText(value)

    def copy_text(self):
        QApplication.clipboard().setText(self.detail.toPlainText())
        self.copy.setText("已复制")
        QTimer.singleShot(1300, self, lambda: self.copy.setText("  复制命令"))
