"""Exit status history and opt-in setup. No writes to the remote machine."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QDialog,
    QHeaderView,
    QLineEdit,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from .launcher import EXAMPLE, PREFIX, installer
from .widgets import badge, button, column, label, panel, row


class SetupDialog(QDialog):
    def __init__(self, parent, c):
        super().__init__(parent)
        self.setWindowTitle("接入训练退出码")
        self.resize(min(646, self.screen().availableGeometry().width() - 36), 500)
        root = column(self, 14)
        root.setContentsMargins(23, 21, 23, 20)
        top = row()
        top.addWidget(label("接入训练退出码", 21, 700))
        top.addStretch()
        top.addWidget(badge("Linux  ·  Python 3", c["pale"], c["strong"]))
        root.addLayout(top)

        def hint(box, text):
            note = label(text, 13, 400, c["dim"])
            note.setWordWrap(True)
            box.addWidget(note)

        hint(root, "手动启动训练时，可按以下步骤接入退出码。「自动训练」已内置记录功能，无需另外安装。")
        first, box = panel(16, 10)
        head = row()
        head.addWidget(label("1    在服务器终端安装一次", 15, 600))
        head.addStretch()
        head.addWidget(button("复制安装命令", self.copy_installer, "", "copy", c["strong"]))
        box.addLayout(head)
        hint(
            box,
            "用 SSH 登录账号执行复制的命令。脚本保存到 ~/.local/share/fangyang-pet/，已有文件会保留。请确保「我的训练」所属用户与登录账号一致。",
        )
        root.addWidget(first)
        second, box = panel(16, 10)
        head = row()
        head.addWidget(label("2    在训练命令前加上前缀", 15, 600))
        head.addStretch()
        head.addWidget(
            button(
                "复制前缀", lambda: self.copy(PREFIX, "已复制前缀，请接上原来的训练命令。"), "primary", "copy"
            )
        )
        box.addLayout(head)
        example = label(EXAMPLE, 13, 500, c["strong"])
        example.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        example.setStyleSheet(
            example.styleSheet()
            + f"background:{c['pale']};padding:10px;border-radius:8px;font-family:Consolas;"
        )
        box.addWidget(example)
        hint(
            box,
            "把示例中的 python train.py 换成实际命令。多卡训练请把前缀放在 torchrun 前面。环境变量放在前缀前，保持训练命令在前台运行。",
        )
        root.addWidget(second)
        hint(root, "返回 0 表示命令正常退出，非零或信号终止会触发异常提醒。只看到进程消失时，结果标为未知。")
        root.addStretch()
        bottom = row()
        self.feedback = label("", 13, 500, c["strong"])
        self.feedback.setWordWrap(True)
        bottom.addWidget(self.feedback, 1)
        ok = button("完成", self.accept)
        ok.setDefault(True)
        bottom.addWidget(ok)
        root.addLayout(bottom)

    def copy_installer(self):
        try:
            text = installer()
        except (ValueError, OSError):
            self.feedback.setText("找不到完整的 rowlet_run.py，请从发行包恢复脚本。")
            return
        self.copy(text, "已复制安装命令。请在目标服务器的 Bash 终端执行。")

    def copy(self, text, msg):
        QApplication.clipboard().setText(text)
        self.feedback.setText(msg)


def _time(stamp):
    if not stamp:
        return "—"
    try:
        return datetime.fromtimestamp(stamp).strftime("%m-%d  %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return "—"


class TrainingView(QWidget):
    def __init__(self, c):
        super().__init__()
        self.c = c
        self.records = []
        outer = column(self, 12)
        bar = row(gap=6)
        self.filters = QButtonGroup(self)
        for i, text in enumerate(("全部", "异常", "运行中")):
            item = button(text, self.populate, "flat")
            item.setCheckable(True)
            item.setChecked(i == 0)
            item.setFixedWidth(66)
            self.filters.addButton(item, i)
            bar.addWidget(item)
        bar.addStretch()
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索任务、服务器或退出码")
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(246)
        self.search.textChanged.connect(self.populate)
        bar.addWidget(self.search)
        outer.addLayout(bar)
        self.notice = label("", 13, 500, c["warn"])
        self.notice.setWordWrap(True)
        outer.addWidget(self.notice)
        card, box = panel(13, 12)
        outer.addWidget(card, 1)
        head = row()
        self.count = label("", 15, 600)
        head.addWidget(self.count)
        head.addStretch()
        head.addWidget(label("本次服务器启动以来  ·  本地时间", 12, 400, c["dim"]))
        box.addLayout(head)
        t = self.table = QTableWidget(0, 6)
        t.setAccessibleName("训练命令及退出结果")
        t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        t.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        t.verticalHeader().hide()
        t.verticalHeader().setDefaultSectionSize(48)
        t.setHorizontalHeaderLabels(["任务", "服务器", "结果", "依据", "启动时间", "结束时间"])
        t.setShowGrid(False)
        t.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        t.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        t.setStyleSheet(
            """
            QTableWidget {background:%(card)s; border:none; outline:none; font-size:13px;
              selection-color:%(ink)s; selection-background-color:%(pale)s;}
            QTableWidget::item {padding:0 6px; border:none; border-bottom:1px solid %(line)s;}
            QTableWidget::item:hover:!selected {background:%(hover)s;}
            QHeaderView {background:%(card)s; border:none;}
            QHeaderView::section {background:%(bg)s; color:%(dim)s; font-size:12px; font-weight:600;
              padding:10px 6px; border:none;}
        """
            % c
        )
        header = t.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setMinimumSectionSize(94)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for k, width in enumerate((110, 102, 166, 138, 138), 1):
            header.resizeSection(k, width)
        box.addWidget(t, 1)
        self.empty = label("", 14, 500, c["dim"])
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box.addWidget(self.empty, 1)
        bottom = label(
            "每台服务器最多显示最近 256 条命令记录。退出码反映命令状态，无法验证训练指标或模型文件。",
            12,
            400,
            c["dim"],
        )
        bottom.setWordWrap(True)
        box.addWidget(bottom)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        for i in (4, 5):
            self.table.setColumnHidden(i, self.width() < 820)

    def show_data(self, servers, data, monitor):
        self.records = []
        others, stale = [], []
        for server in servers:
            if not server.enabled:
                continue
            if server.owner != server.config.username:
                others.append(server.name)
                continue
            current = data.get(server.id)
            old = current is None or current.runs is None
            if old:
                stale.append(server.name)
            for run in monitor.job_records(server.id):
                self.records.append((server, run, old))
        notes = []
        if others:
            notes.append("、".join(others) + " 的任务用户与登录账号不同，仅跟踪 GPU 进程。")
        if stale:
            notes.append("、".join(stale) + " 暂无最新记录，仅显示上次查询的状态。")
        self.notice.setText("  ".join(notes))
        self.notice.setVisible(bool(notes))
        self.records.sort(key=lambda item: item[1].ended_at or item[1].started_at, reverse=True)
        self.populate()

    def populate(self):
        t = self.table
        mode = self.filters.checkedId()
        search = self.search.text().strip().casefold()
        rows = []
        for server, run, old in self.records:
            if mode == 1 and not run.failed or mode == 2 and (run.phase != "running" or old):
                continue
            if (
                search
                and search not in f"{server.name} {run.label} {run.result} {run.detail} {run.pid}".casefold()
            ):
                continue
            rows.append((server, run, old))
        self.count.setText(f"{len(rows)} 条任务记录")
        self.empty.setText(
            "没有符合筛选条件的记录"
            if self.records
            else "暂无训练命令记录\n\n点击上方「接入退出码」，记录新任务的退出状态。\n已有 GPU 进程仍可在左侧标签页查看。"
        )
        t.setVisible(bool(rows))
        self.empty.setVisible(not rows)
        previous = t.verticalScrollBar().value()
        t.setUpdatesEnabled(False)
        t.clearContents()
        t.setRowCount(len(rows))
        for i, (server, run, old) in enumerate(rows):
            status = "待更新" if old and not run.finished else run.result
            hue = (
                "bad"
                if run.failed
                else "strong" if status == "正常退出" else "blue" if status == "运行中" else "warn"
            )
            detail = "等待恢复监控" if status == "待更新" else run.detail
            columns = (run.label, server.name, status, detail, _time(run.started_at), _time(run.ended_at))
            help_text = (
                "  ·  ".join(columns[:4]) + f"\n记录器 PID {run.pid}    启动 {columns[4]}    结束 {columns[5]}"
            )
            for j, text in enumerate(columns):
                item = QTableWidgetItem(text)
                item.setToolTip(help_text)
                if j in (0, 2):
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                if j == 2:
                    item.setForeground(QColor(self.c[hue]))
                t.setItem(i, j, item)
        t.verticalScrollBar().setValue(previous)
        t.setUpdatesEnabled(True)
