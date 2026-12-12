#!/usr/bin/env python3
"""Shared desktop interface for RNGdle Roller."""

import os
import re
import runpy
import shutil
import sqlite3
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from heapq import nsmallest
from pathlib import Path
from threading import Event
from time import monotonic

from PySide6.QtCore import QFileSystemWatcher, QLockFile, QProcess, QProcessEnvironment, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor, QDesktopServices, QFont, QFontDatabase, QIcon, QKeySequence, QPalette, QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QBoxLayout, QCheckBox, QComboBox, QDialog, QFrame,
    QGridLayout, QHBoxLayout, QHeaderView, QLabel, QListView,
    QMenu, QMessageBox, QPushButton, QSizePolicy, QSystemTrayIcon,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

sys.dont_write_bytecode = True
from rngdle_capture_cache import CaptureCache
from rngdle_lifetime import legacy_mythics, record_mythics, valid_capture
from rngdle_notifications import CaptureNotifications
from rngdle_scores import LEADERBOARD_SIZE, STAMP_FORMAT, screenshot_score
from rngdle_widgets import CaptureListModel, CapturePreview, CaptureTile, InstrumentPanel, PageBar
from rngdle_settings import (
    APP_FOLDER, BROWSER_COUNTS, DATA, DEFAULT_TIERS, SCREENSHOTS, TIERS, WINDOWS,
    browser_count, gpu_acceleration_enabled, read_settings, save_settings, save_screenshot_tiers, screenshot_tiers,
)

ICON = APP_FOLDER / "rngdle-icon.png"
CAPTURE_NAME = re.compile(r"(\d{8}T\d{6}\.\d+Z)-([a-z]+)-(\d+)\.png")
TIER_COLORS = dict(zip(TIERS, (
    "#aaa7b4", "#d9d7df", "#b9cfbe", "#aec5e3", "#cbbbe9", "#e4b4cc", "#ffc1dd",
)))
TOP_RANK_COLORS = (TIER_COLORS["Mythic"], "#dfddf3", "#d9b8ee")


@dataclass(frozen=True)
class Capture:
    path: Path
    tier: str
    number: int
    stamp: str
    time: datetime

    @classmethod
    def from_path(cls, path):
        match = CAPTURE_NAME.fullmatch(path.name)
        if match is None:
            return None
        stamp, tier, number = match.groups()
        tier = tier.title()
        if tier not in TIERS:
            return None
        try:
            time = datetime.strptime(stamp, STAMP_FORMAT)
            return cls(path, tier, int(number), stamp, time.replace(tzinfo=timezone.utc).astimezone())
        except ValueError:
            return None


def label(text="", role=None):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if role:
        widget.setProperty("role", role)
    return widget


def button(text, action, role=None):
    widget = QPushButton(text)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    widget.clicked.connect(action)
    if role:
        widget.setProperty("role", role)
    return widget


def card(role="card", margin=16):
    widget = QFrame()
    widget.setProperty("role", role)
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(margin, margin, margin, margin)
    layout.setSpacing(8)
    return widget, layout


class CaptureIndex(QThread):
    files_changed = Signal(object, object)
    scores_ready = Signal(object)
    lifetime_ready = Signal(int)
    lifetime_failed = Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.files = None
        self.known_captures = {}
        self.lifetime_synced = False
        self.cache = None

    def run(self):
        files = {}
        captures = {}
        try:
            with os.scandir(SCREENSHOTS) as entries:
                for entry in entries:
                    if self.isInterruptionRequested():
                        return
                    if not entry.name.endswith(".png"):
                        continue
                    path = Path(entry.path)
                    capture = self.known_captures.get(path) or Capture.from_path(path)
                    if capture is None:
                        continue
                    try:
                        info = entry.stat()
                    except FileNotFoundError:
                        continue
                    files[path] = (info.st_mtime_ns, info.st_size, info.st_ino)
                    captures[path] = capture
        except FileNotFoundError:
            pass
        except OSError:
            if not self.lifetime_synced:
                self.index_mythics({}, [])
            return
        previous = self.files or {}
        changed = files != self.files
        if not changed and self.lifetime_synced:
            return
        self.files = files
        self.known_captures = captures
        ordered = [captures[path] for path in sorted(captures, reverse=True)]
        if changed:
            self.files_changed.emit(files, ordered)
        self.index_mythics(previous, ordered)
        if not changed:
            return
        if self.cache is None:
            self.cache = CaptureCache()
        self.cache.retain(files)
        results = {}
        for capture in ordered:
            if self.isInterruptionRequested():
                return
            path = capture.path
            if previous.get(path) == files[path]:
                continue
            try:
                score = self.cache.get(capture, files[path])
            except KeyError:
                try:
                    score = screenshot_score(capture)
                except (OSError, ValueError):
                    score = None
                else:
                    self.cache.put(capture, files[path], score)
            results[path] = score
            if len(results) >= 12:
                self.scores_ready.emit(results)
                results = {}
        if results:
            self.scores_ready.emit(results)
        try:
            self.cache.flush()
        except OSError:
            pass

    def index_mythics(self, previous, captures):
        keys = [] if self.lifetime_synced else legacy_mythics()
        for capture in captures:
            if self.isInterruptionRequested():
                return
            if capture.tier != "Mythic":
                continue
            if self.lifetime_synced and previous.get(capture.path) == self.files[capture.path]:
                continue
            if valid_capture(capture.path):
                keys.append((capture.stamp, capture.number))
        if not keys and self.lifetime_synced:
            return
        try:
            count = record_mythics(keys)
        except (OSError, sqlite3.Error) as error:
            self.lifetime_synced = False
            self.lifetime_failed.emit(f"Could not update lifetime Mythics.\n{error}")
        else:
            self.lifetime_synced = True
            self.lifetime_ready.emit(count)


class RollWorker(QThread):
    ready = Signal(float)
    rolled = Signal(object, float)
    captured = Signal(object)
    retrying = Signal(int, str)
    capture_failed = Signal(str)
    lifetime_changed = Signal(int)
    failed = Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.stop = Event()

    def run(self):
        try:
            roll = runpy.run_path(str(APP_FOLDER / "rngdle-roller.py"))["main"]
            roll(self.stop, self.captured.emit, on_roll=lambda result: self.rolled.emit(result, monotonic()),
                 on_retry=self.retrying.emit, on_ready=self.browser_ready,
                 on_capture_error=self.capture_failed.emit, on_lifetime=self.lifetime_changed.emit,
                 on_lifetime_error=self.failed.emit)
        except ModuleNotFoundError as error:
            if error.name == "playwright":
                self.failed.emit("Playwright is missing. Install the app's dependencies and try again.")
            else:
                self.failed.emit(str(error))
        except Exception as error:
            self.failed.emit(str(error))

    def browser_ready(self):
        if not WINDOWS and os.environ.get("RNGDLE_LEGACY_SERVICE") == "1":
            result = subprocess.run(
                ["systemctl", "--user", "is-active", "rngdle-roller.service"],
                capture_output=True, text=True, timeout=5,
            )
            if result.returncode == 0 and not self.stop.is_set():
                stopped = subprocess.run(
                    ["systemctl", "--user", "stop", "rngdle-roller.service"],
                    capture_output=True, text=True, timeout=10,
                )
                if stopped.returncode:
                    raise RuntimeError(f"Could not stop the previous Linux roller.\n{stopped.stderr}")
        self.ready.emit(monotonic())


class RollerWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("window")
        self.setWindowTitle("RNGdle Roller")
        self.setMinimumSize(760, 540)
        self.resize(1210, 730)
        self.state = "idle"
        self.exiting = False
        self.started = None
        self.throughput_started = None
        self.roll_count = 0
        self.capture_count = 0
        self.lifetime_count = None
        self.captures = []
        self.filtered_captures = []
        self.capture_positions = {}
        self.pending_capture_selection = None
        self.screenshot_scores = {}
        self.pending_scores = set()
        self.scores = []
        self.gallery_paths = {}
        self.capture_scan_pending = False
        self.capture_scan_closed = False
        self.notifications_enabled = read_settings().get("notifications", True) is not False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header_frame = QFrame()
        header_frame.setObjectName("dashboardHeader")
        header = QHBoxLayout(header_frame)
        header.setContentsMargins(19, 7, 19, 7)
        header.setSpacing(10)
        icon = QLabel()
        icon.setPixmap(QIcon(str(ICON)).pixmap(37, 37))
        header.addWidget(icon)
        header.addWidget(label("RNGdle Roller", "brand"))
        header.addStretch()
        self.status = label(role="status")
        self.pace = label("— s / roll", "pace")
        self.pace.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pace.setMinimumWidth(91)
        self.pace.setToolTip("Average seconds per successful roll since the browser was ready.")
        header.addWidget(self.pace)
        header.addWidget(self.status)
        settings_button = button("Settings", self.open_settings)
        settings_button.setToolTip("Settings · Ctrl+4")
        header.addWidget(settings_button)
        layout.addWidget(header_frame)

        self.content = QWidget()
        content_layout = QVBoxLayout(self.content)
        self.content_layout = content_layout
        content_layout.setContentsMargins(14, 10, 14, 10)
        content_layout.setSpacing(9)
        self.live_panel = self.dashboard()
        self.recent_panel = self.recent_rolls()
        self.score_panel = self.leaderboard()
        self.capture_panel = self.gallery()
        self.workspace = QGridLayout()
        self.workspace.setSpacing(10)
        self.metrics_in_header = False
        content_layout.addWidget(self.live_panel)
        content_layout.addLayout(self.workspace, 1)
        self.metrics_panel = self.session_metrics()
        content_layout.addWidget(self.metrics_panel)
        self.results_panel = QWidget()
        results_layout = QVBoxLayout(self.results_panel)
        results_layout.setContentsMargins(0, 0, 0, 0)
        results_layout.setSpacing(10)
        results_layout.addWidget(self.recent_panel)
        results_layout.addWidget(self.score_panel, 1)
        self.workspace.addWidget(self.capture_panel, 0, 0)
        self.workspace.addWidget(self.results_panel, 0, 1)
        self.workspace.setColumnStretch(0, 64)
        self.workspace.setColumnStretch(1, 36)
        self.settings_dialog = QDialog(self)
        self.settings_dialog.setWindowTitle("RNGdle Roller settings")
        settings_layout = QVBoxLayout(self.settings_dialog)
        settings_layout.setContentsMargins(15, 15, 15, 15)
        settings_layout.addWidget(self.settings())
        settings_layout.addWidget(button("Done", self.settings_dialog.accept),
                                  alignment=Qt.AlignmentFlag.AlignRight)

        self.error = label(role="error")
        self.error.setWordWrap(True)
        self.error.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.error.hide()
        layout.addWidget(self.error)
        layout.addWidget(self.content, 1)

        self.worker = RollWorker(self)
        self.worker.ready.connect(self.worker_ready)
        self.worker.rolled.connect(self.record_roll)
        self.worker.captured.connect(self.capture_notification)
        self.worker.lifetime_changed.connect(self.update_lifetime_mythics)
        self.worker.failed.connect(self.show_error)
        self.worker.retrying.connect(self.show_retry)
        self.worker.capture_failed.connect(
            lambda details: self.show_error("Could not save the screenshot.", details)
        )
        self.worker.finished.connect(self.worker_stopped)

        self.tray = QSystemTrayIcon(QIcon(str(ICON)), self)
        self.tray.setToolTip("RNGdle Roller")
        self.tray_menu = QMenu(self)
        self.tray_menu.addAction("Open RNGdle Roller", self.show_window)
        self.tray_toggle = self.tray_menu.addAction("Start rolling", self.toggle_rolling)
        self.tray_menu.addSeparator()
        self.tray_menu.addAction("Quit RNGdle Roller", self.quit_roller)
        self.tray.setContextMenu(self.tray_menu)
        self.tray.activated.connect(self.tray_activated)
        self.notifications = CaptureNotifications(self.tray, ICON, self)
        self.notifications.opened.connect(self.notification_clicked)
        if self.tray.isSystemTrayAvailable():
            self.tray.show()

        for shortcut_text, action in (
            ("Ctrl+R", self.toggle.click), ("Ctrl+1", self.activity.setFocus),
            ("Ctrl+2", self.show_latest_capture), ("Ctrl+3", self.score_table.setFocus),
            ("Ctrl+4", self.open_settings),
        ):
            shortcut = QShortcut(QKeySequence(shortcut_text), self)
            shortcut.activated.connect(action)
        self.clock = QTimer(self)
        self.clock.timeout.connect(self.update_elapsed)
        self.clock.start(1000)
        self.capture_timer = QTimer(self)
        self.capture_timer.timeout.connect(self.refresh_captures)
        self.capture_timer.start(5000)
        self.capture_refresh = QTimer(self)
        self.capture_refresh.setSingleShot(True)
        self.capture_refresh.timeout.connect(self.refresh_captures)
        self.capture_watcher = QFileSystemWatcher(self)
        self.capture_watcher.directoryChanged.connect(self.queue_capture_refresh)
        self.leaderboard_refresh = QTimer(self)
        self.leaderboard_refresh.setSingleShot(True)
        self.leaderboard_refresh.timeout.connect(self.refresh_scores)
        self.capture_index = CaptureIndex(self)
        self.capture_index.files_changed.connect(self.apply_capture_files)
        self.capture_index.scores_ready.connect(self.apply_capture_scores)
        self.capture_index.lifetime_ready.connect(self.update_lifetime_mythics)
        self.capture_index.lifetime_failed.connect(self.show_error)
        self.capture_index.finished.connect(self.capture_index_finished)

        self.set_state("idle")
        self.refresh_captures()
        self.adapt_layout()
        self.toggle.setFocus()

    def dashboard(self):
        panel = InstrumentPanel(APP_FOLDER / "rngdle-wallpaper.jpg")
        self.command_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight, panel)
        self.command_layout.setContentsMargins(15, 8, 10, 8)
        self.command_layout.setSpacing(13)
        result_panel = QWidget()
        result = QVBoxLayout(result_panel)
        result.setContentsMargins(0, 0, 0, 0)
        result.setSpacing(0)
        result.addWidget(label("Latest roll", "consoleLabel"))
        self.roll_number = label("—", "roll")
        result.addWidget(self.roll_number)
        self.roll_tier = label("Ready to roll", "tier")
        result.addWidget(self.roll_tier)
        self.command_layout.addWidget(result_panel, 1)

        self.toggle = button("Start rolling", self.toggle_rolling, "primary")
        self.toggle.setMinimumWidth(111)
        self.toggle.setToolTip("Start or stop rolling · Ctrl+R")
        self.command_layout.addWidget(self.toggle)

        self.lifetime_tile, milestone = card("mythicCounter", 11)
        self.lifetime_tile.setMinimumWidth(160)
        self.lifetime_tile.setToolTip("All Mythic rolls recorded on this device, including imported captures.")
        milestone.setSpacing(1)
        milestone.addWidget(label("Lifetime Mythics", "mythicLabel"))
        self.lifetime_mythics = label("—", "mythicCount")
        self.lifetime_mythics.setAccessibleName("Lifetime Mythic rolls")
        milestone.addWidget(self.lifetime_mythics)
        self.command_layout.addWidget(self.lifetime_tile)
        panel.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        return panel

    def update_lifetime_mythics(self, count):
        if self.lifetime_count is None or count > self.lifetime_count:
            self.lifetime_count = count
            self.lifetime_mythics.setText(f"{count:,}")

    def recent_rolls(self):
        panel, layout = card(margin=10)
        layout.setSpacing(5)
        layout.addWidget(label("Recent rolls", "heading"))
        self.activity_empty = label("Rolls will appear here.", "muted")
        self.activity_empty.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.activity_empty, 1)
        self.activity = QTableWidget(0, 3)
        self.activity.setObjectName("rollFeed")
        self.activity.setAccessibleName("Recent rolls")
        self.activity.setHorizontalHeaderLabels(["Roll", "Tier", "Rarity"])
        self.activity.horizontalHeader().hide()
        self.activity.verticalHeader().hide()
        self.activity.verticalHeader().setMinimumSectionSize(24)
        self.activity.verticalHeader().setDefaultSectionSize(24)
        header = self.activity.horizontalHeader()
        header.setMinimumSectionSize(55)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.activity.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.activity.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.activity.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.activity.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerItem)
        self.activity.setShowGrid(False)
        self.activity.setAlternatingRowColors(True)
        self.activity.setMinimumHeight(48)
        layout.addWidget(self.activity, 1)
        self.activity.hide()
        return panel

    def session_metrics(self):
        strip = QFrame()
        strip.setObjectName("sessionMetrics")
        self.metrics_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight, strip)
        self.metrics_layout.setContentsMargins(8, 5, 8, 5)
        self.metrics_layout.setSpacing(6)
        self.metrics = []
        for title, initial in (("Session rolls", "0"), ("Captures", "0"),
                               ("Elapsed", "0:00"), ("Rolls / min", "—")):
            tile = QWidget()
            row = QHBoxLayout(tile)
            row.setContentsMargins(3, 0, 3, 0)
            row.setSpacing(5)
            row.addWidget(label(title, "caption"))
            row.addStretch()
            value = label(initial, "metric")
            row.addWidget(value)
            self.metrics.append(value)
            self.metrics_layout.addWidget(tile, 1)
        return strip

    def open_settings(self):
        self.settings_dialog.open()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "metrics_panel"):
            self.adapt_layout()

    def adapt_layout(self):
        compact = self.width() < 920
        in_header = self.width() >= 1_030
        if in_header != self.metrics_in_header:
            self.metrics_in_header = in_header
            if in_header:
                self.content_layout.removeWidget(self.metrics_panel)
                self.command_layout.insertWidget(1, self.metrics_panel, 2, Qt.AlignmentFlag.AlignVCenter)
            else:
                self.command_layout.removeWidget(self.metrics_panel)
                self.content_layout.addWidget(self.metrics_panel)

        if self.roll_number.property("dense") != compact:
            self.roll_number.setProperty("dense", compact)
            self.roll_number.style().unpolish(self.roll_number)
            self.roll_number.style().polish(self.roll_number)
            self.roll_number.updateGeometry()
            self.score_table.setProperty("compact", compact)
            self.score_table.style().unpolish(self.score_table)
            self.score_table.style().polish(self.score_table)
            mode = QHeaderView.ResizeMode.ResizeToContents if compact else QHeaderView.ResizeMode.Stretch
            header = self.score_table.horizontalHeader()
            self.score_table.setColumnWidth(0, 34 if compact else 40)
            header.setSectionResizeMode(1, mode)
            header.setSectionResizeMode(2, mode)

        self.score_table.setColumnHidden(0, self.width() < 850)
        self.lifetime_tile.setMinimumWidth(131 if compact else 150)
        self.preview.setMinimumHeight(68 if compact else 100)
        recent_rows = max(2, min(7, 2 + (self.height() - 520) // 67))
        self.recent_panel.setFixedHeight(43 + recent_rows * 24)

    def gallery(self):
        panel, layout = card(margin=12)
        layout.setSpacing(8)
        toolbar = QHBoxLayout()
        toolbar.addWidget(label("Captures", "heading"))
        toolbar.addStretch()
        self.tier_filter = QComboBox()
        self.tier_filter.setAccessibleName("Filter captures by tier")
        self.tier_filter.addItems(["All tiers", *reversed(TIERS)])
        self.tier_filter.currentTextChanged.connect(self.update_gallery)
        toolbar.addWidget(self.tier_filter)
        self.view_capture = button("Latest", self.show_latest_capture)
        self.view_capture.setEnabled(False)
        toolbar.addWidget(self.view_capture)
        folder = button("Folder", self.open_folder)
        folder.setToolTip("Open screenshots folder")
        toolbar.addWidget(folder)
        layout.addLayout(toolbar)

        filmstrip = QHBoxLayout()
        filmstrip.setContentsMargins(0, 0, 0, 0)
        filmstrip.setSpacing(7)
        self.capture_list = QListView()
        self.capture_list.setObjectName("captureList")
        self.capture_list.setAccessibleName("Saved screenshots")
        self.capture_list.setFlow(QListView.Flow.LeftToRight)
        self.capture_list.setWrapping(False)
        self.capture_list.setResizeMode(QListView.ResizeMode.Adjust)
        self.capture_list.setUniformItemSizes(True)
        self.capture_list.setFixedHeight(70)
        self.capture_model = CaptureListModel(self.screenshot_scores, TIER_COLORS, self.capture_list)
        self.capture_list.setModel(self.capture_model)
        self.capture_list.setItemDelegate(CaptureTile(self.capture_list, lambda path: self.gallery_paths.get(path)))
        self.capture_list.selectionModel().currentChanged.connect(self.select_capture)
        self.capture_list.activated.connect(self.expand_capture)
        self.capture_list.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerItem)
        filmstrip.addWidget(self.capture_list, 1)
        self.no_captures = label("No screenshots yet.", "muted")
        self.no_captures.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.no_captures.setWordWrap(True)
        self.no_captures.setMinimumHeight(52)
        filmstrip.addWidget(self.no_captures, 1)
        self.capture_pager = PageBar(self.capture_list, 163, horizontal=True)
        self.capture_pager.setFixedWidth(138)
        self.capture_pager.changed.connect(self.render_capture_page)
        filmstrip.addWidget(self.capture_pager)

        preview_card, preview_layout = card(margin=0)
        preview_card.setProperty("role", "preview")
        preview_layout.setSpacing(5)
        self.capture_heading = label("Capture preview", "subheading")
        self.capture_heading.setWordWrap(True)
        self.capture_date = label("", "caption")
        preview_layout.addWidget(self.capture_heading)
        preview_layout.addWidget(self.capture_date)
        self.preview = CapturePreview()
        preview_layout.addWidget(self.preview, 1)
        controls = self.zoom_controls(self.preview)
        self.focus_image = button("Result", lambda: self.preview.focus_result(), "compact")
        self.focus_image.setToolTip("Frame the roll result in the original screenshot")
        self.focus_image.setEnabled(False)
        controls.addWidget(self.focus_image)
        controls.addStretch()
        self.expand_image = button("Expand", self.expand_capture)
        self.expand_image.setEnabled(False)
        controls.addWidget(self.expand_image)
        self.open_image = button("Open", self.open_selected_capture)
        self.open_image.setEnabled(False)
        controls.addWidget(self.open_image)
        preview_layout.addLayout(controls)
        layout.addWidget(preview_card, 1)
        layout.addLayout(filmstrip)
        return panel

    def zoom_controls(self, viewer):
        controls = QHBoxLayout()
        controls.setSpacing(6)
        smaller = button("−", lambda: viewer.zoom_by(0.8), "compact")
        bigger = button("+", lambda: viewer.zoom_by(1.25), "compact")
        fit = button("Fit", lambda: viewer.fit(), "compact")
        for control, title in ((smaller, "Zoom out"), (bigger, "Zoom in"), (fit, "Fit image")):
            control.setAccessibleName(title)
            control.setToolTip(title)
            control.setEnabled(not viewer.picture.isNull())
        meter = label("—", "zoom")
        meter.setMinimumWidth(42)
        meter.setAlignment(Qt.AlignmentFlag.AlignCenter)
        controls.addWidget(smaller)
        controls.addWidget(meter)
        controls.addWidget(bigger)
        controls.addWidget(fit)

        def update_zoom(percent):
            meter.setText(f"{percent}%" if percent else "—")
            for control in (smaller, bigger, fit):
                control.setEnabled(bool(percent))

        viewer.zoom_changed.connect(update_zoom)
        return controls

    def expand_capture(self):
        if not self.preview.path or self.preview.picture.isNull():
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(self.capture_heading.text())
        dialog.resize(1080, 720)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(14, 14, 14, 14)
        viewer = CapturePreview()
        controls = self.zoom_controls(viewer)
        controls.addStretch()
        controls.addWidget(button("Close", dialog.accept))
        layout.addWidget(viewer, 1)
        layout.addLayout(controls)
        viewer.show_capture(self.preview.path)
        viewer.setFocus()
        dialog.exec()

    def leaderboard(self):
        self.score_panel, layout = card(margin=10)
        layout.setSpacing(7)
        title = QHBoxLayout()
        title.addWidget(label("Best scores", "heading"))
        title.addStretch()
        self.score_summary = label("By EP", "caption")
        title.addWidget(self.score_summary)
        layout.addLayout(title)
        self.score_table = QTableWidget(0, 4)
        self.score_table.setObjectName("scoreTable")
        self.score_table.setAccessibleName("Best scores leaderboard")
        self.score_table.setHorizontalHeaderLabels(["#", "Roll", "EP", "Rarity"])
        self.score_table.setAlternatingRowColors(True)
        self.score_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.score_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.score_table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.score_table.setShowGrid(False)
        self.score_table.verticalHeader().hide()
        self.score_table.verticalHeader().setMinimumSectionSize(24)
        self.score_table.verticalHeader().setDefaultSectionSize(26)
        header = self.score_table.horizontalHeader()
        header.setMinimumSectionSize(25)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.score_table.setColumnWidth(0, 40)
        self.score_table.horizontalHeaderItem(0).setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.score_table.horizontalHeaderItem(2).setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.score_table.cellActivated.connect(self.open_score_capture)
        self.score_table.setMinimumHeight(63)
        self.score_table.hide()
        layout.addWidget(self.score_table, 1)
        self.no_scores = label("No scored screenshots found.", "muted")
        self.no_scores.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.no_scores, 1)
        self.score_pager = PageBar(self.score_table, 26)
        self.score_pager.changed.connect(self.render_score_page)
        layout.addWidget(self.score_pager)
        return self.score_panel

    def refresh_scores(self):
        ranked = [(path, result) for path, result in self.screenshot_scores.items() if result is not None]
        scores = nsmallest(LEADERBOARD_SIZE, ranked, key=lambda entry: (-entry[1].score, entry[1].stamp))
        pending = len(self.pending_scores)
        unreadable = len(self.screenshot_scores) - len(ranked)
        summary = f"Top {LEADERBOARD_SIZE} by EP"
        if pending:
            summary = f"Reading {pending:,}…"
        elif unreadable:
            summary = f"{unreadable:,} unreadable"
        self.score_summary.setText(summary)
        self.no_scores.setText("Reading screenshots…" if pending else "No scored screenshots found.")
        if scores == self.scores:
            return
        current_row = self.score_table.currentRow()
        selected_row = self.score_pager.start + current_row
        selected = self.scores[selected_row][0] if current_row >= 0 and selected_row < len(self.scores) else None
        self.scores = scores
        self.score_pager.set_total(len(scores))
        self.render_score_page(selected)

    def render_score_page(self, selected=None):
        start = self.score_pager.start
        visible = self.scores[start:self.score_pager.stop]
        self.score_table.setUpdatesEnabled(False)
        self.score_table.clearSelection()
        self.score_table.setCurrentCell(-1, -1)
        self.score_table.setRowCount(len(visible))
        for row, (path, result) in enumerate(visible):
            rank = start + row + 1
            values = (str(rank), f"{result.number:,}", f"{result.score:,}", result.rarity or "—")
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(f"Rank {rank} · {result.tier} · {result.time:%b %d, %Y}")
                if column == 0:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if column == 2:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if column == 1:
                    item.setForeground(QColor(TIER_COLORS[result.tier]))
                if column == 3 and result.tier == "Mythic" and result.rarity:
                    item.setForeground(QColor(TIER_COLORS["Mythic"]))
                if column == 0 and rank <= 3:
                    item.setForeground(QColor(TOP_RANK_COLORS[rank - 1]))
                self.score_table.setItem(row, column, item)
            if path == selected:
                self.score_table.selectRow(row)
        self.score_table.setUpdatesEnabled(True)
        self.score_table.setVisible(bool(self.scores))
        self.no_scores.setVisible(not self.scores)

    def open_score_capture(self, row, _column):
        if 0 <= row < self.score_table.rowCount():
            self.show_capture_in_gallery(self.scores[self.score_pager.start + row][0])

    def settings(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        browser_card, browser_layout = card(margin=18)
        browser_row = QHBoxLayout()
        browser_label = label("Parallel browsers", "heading")
        self.browser_count_box = QComboBox()
        for count in BROWSER_COUNTS:
            self.browser_count_box.addItem(str(count), count)
        self.browser_count_box.setCurrentIndex(self.browser_count_box.findData(browser_count()))
        self.browser_count_box.currentIndexChanged.connect(self.save_browser_count)
        browser_label.setBuddy(self.browser_count_box)
        browser_row.addWidget(browser_label)
        browser_row.addStretch()
        browser_row.addWidget(self.browser_count_box)
        browser_layout.addLayout(browser_row)
        if WINDOWS:
            self.gpu_acceleration_box = QCheckBox("Prefer GPU acceleration")
            self.gpu_acceleration_box.setChecked(gpu_acceleration_enabled())
            self.gpu_acceleration_box.toggled.connect(self.save_gpu_acceleration)
            browser_layout.addWidget(self.gpu_acceleration_box)
        browser_layout.addWidget(label("Changes apply the next time you start rolling.", "muted"))
        layout.addWidget(browser_card)

        capture_card, capture_layout = card(margin=18)
        capture_layout.addWidget(label("Screenshot tiers", "heading"))
        capture_layout.addWidget(label("Save a screenshot when a roll lands in a selected tier.", "muted"))
        presets = QHBoxLayout()
        for title, tiers in (("Anomaly + Mythic", DEFAULT_TIERS), ("All tiers", TIERS), ("Clear", ())):
            presets.addWidget(button(title, lambda checked=False, picked=tiers: self.apply_preset(picked)))
        presets.addStretch()
        capture_layout.addSpacing(4)
        capture_layout.addLayout(presets)

        grid = QGridLayout()
        grid.setSpacing(4)
        selected = screenshot_tiers()
        self.tier_boxes = {}
        for index, tier in enumerate(reversed(TIERS)):
            box = QCheckBox(tier)
            box.setStyleSheet(f"color: {TIER_COLORS[tier]};")
            box.setChecked(tier in selected)
            box.toggled.connect(self.save_parameters)
            self.tier_boxes[tier] = box
            grid.addWidget(box, index // 3, index % 3)
        capture_layout.addLayout(grid)
        self.tier_summary = label(role="caption")
        capture_layout.addWidget(self.tier_summary)
        self.update_tier_summary()
        layout.addWidget(capture_card)

        notifications, notification_layout = card(margin=18)
        notification_layout.addWidget(label("Desktop notifications", "heading"))
        self.notification_box = QCheckBox("Notify me when a screenshot is saved")
        self.notification_box.setChecked(self.notifications_enabled)
        self.notification_box.toggled.connect(self.save_notification_setting)
        notification_layout.addWidget(self.notification_box)
        layout.addWidget(notifications)
        layout.addStretch()
        return panel

    def apply_preset(self, tiers):
        for tier, box in self.tier_boxes.items():
            box.blockSignals(True)
            box.setChecked(tier in tiers)
            box.blockSignals(False)
        self.save_parameters()

    def update_tier_summary(self):
        count = sum(box.isChecked() for box in self.tier_boxes.values())
        self.tier_summary.setText(f"{count} of {len(TIERS)} tiers selected. Changes apply to upcoming rolls."
                                  if count else "Screenshots are turned off. Rolls still appear on the dashboard.")

    def save_parameters(self):
        try:
            save_screenshot_tiers(tier for tier, box in self.tier_boxes.items() if box.isChecked())
        except OSError as error:
            previous = screenshot_tiers()
            for tier, box in self.tier_boxes.items():
                box.blockSignals(True)
                box.setChecked(tier in previous)
                box.blockSignals(False)
            self.show_error("Could not save screenshot preferences.", str(error))
        self.update_tier_summary()

    def save_notification_setting(self, enabled):
        try:
            save_settings(notifications=enabled)
        except OSError as error:
            self.notification_box.blockSignals(True)
            self.notification_box.setChecked(self.notifications_enabled)
            self.notification_box.blockSignals(False)
            self.show_error("Could not save notification preferences.", str(error))
        else:
            self.notifications_enabled = enabled

    def save_browser_count(self, index):
        try:
            save_settings(browser_count=self.browser_count_box.itemData(index))
        except OSError as error:
            self.browser_count_box.blockSignals(True)
            self.browser_count_box.setCurrentIndex(self.browser_count_box.findData(browser_count()))
            self.browser_count_box.blockSignals(False)
            self.show_error("Could not save the browser count.", str(error))

    def save_gpu_acceleration(self, enabled):
        try:
            save_settings(gpu_acceleration=enabled)
        except OSError as error:
            self.gpu_acceleration_box.blockSignals(True)
            self.gpu_acceleration_box.setChecked(gpu_acceleration_enabled())
            self.gpu_acceleration_box.blockSignals(False)
            self.show_error("Could not save the GPU preference.", str(error))

    def set_state(self, state):
        self.state = state
        text, tone, action, enabled = {
            "idle": ("●  Idle", "idle", "Start rolling", True),
            "starting": ("●  Starting browser", "busy", "Stop rolling", True),
            "rolling": ("●  Rolling", "live", "Stop rolling", True),
            "retry": ("●  Retrying", "busy", "Stop rolling", True),
            "stopping": ("●  Stopping", "busy", "Stopping…", False),
        }[state]
        self.status.setText(text)
        self.status.setProperty("state", tone)
        self.status.setToolTip("")
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        self.toggle.setText(action)
        self.toggle.setEnabled(enabled)
        self.tray_toggle.setText(action)
        self.tray_toggle.setEnabled(enabled)

    def toggle_rolling(self):
        if self.worker.isRunning():
            self.stop_rolling()
            return
        if self.state != "idle":
            return
        self.error.hide()
        self.roll_count = 0
        self.capture_count = 0
        self.throughput_started = None
        self.activity.setRowCount(0)
        self.activity.hide()
        self.activity_empty.show()
        self.metrics[0].setText("0")
        self.metrics[1].setText("0")
        self.metrics[3].setText("—")
        self.pace.setText("— s / roll")
        self.roll_number.setText("—")
        self.roll_tier.setStyleSheet("")
        self.roll_tier.setText("Waiting for the first roll")
        self.started = monotonic()
        self.update_elapsed()
        self.worker.stop.clear()
        self.set_state("starting")
        self.worker.start()

    def stop_rolling(self):
        if self.state != "stopping":
            self.set_state("stopping")
            self.status.setToolTip("Waiting for the browser to finish its current operation.")
            self.worker.stop.set()

    def worker_ready(self, timestamp):
        self.throughput_started = timestamp
        if self.state == "starting":
            self.set_state("rolling")

    def worker_stopped(self):
        self.update_elapsed()
        self.started = None
        self.set_state("idle")
        if self.roll_count == 0:
            self.roll_tier.setText("Ready to roll")
        if self.exiting:
            self.stop_capture_index()
            QApplication.quit()

    def show_retry(self, seconds, details):
        if self.state not in {"stopping", "idle"}:
            self.set_state("retry")
            self.status.setToolTip(f"Retry delay: {seconds}s\n{details}")

    def record_roll(self, result, completed_at=None):
        tier, number = result.tier, result.number
        if self.state != "stopping" and self.state != "rolling":
            self.set_state("rolling")
        self.roll_count += 1
        if self.throughput_started is not None:
            now = monotonic() if completed_at is None else completed_at
            seconds = (now - self.throughput_started) / self.roll_count
            if seconds > 0:
                self.metrics[3].setText(f"{60 / seconds:,.0f}")
                self.pace.setText(f"{seconds:.3f} s / roll")
        self.metrics[0].setText(f"{self.roll_count:,}")
        self.roll_number.setText(f"{number:,}")
        self.roll_tier.setText(f"{tier}  ·  {result.rarity}")
        self.roll_tier.setStyleSheet(f"color: {TIER_COLORS[tier]};")
        self.activity_empty.hide()
        self.activity.show()
        bar = self.activity.verticalScrollBar()
        browsing = bar.value() > 0
        self.activity.insertRow(0)
        for column, value in enumerate((f"{number:,}", tier, result.rarity)):
            cell = QTableWidgetItem(value)
            cell.setToolTip(f"{result.score:,} EP")
            if column == 1:
                cell.setForeground(QColor(TIER_COLORS[tier]))
            self.activity.setItem(0, column, cell)
        if self.activity.rowCount() > 50:
            self.activity.removeRow(50)
        if not browsing:
            self.activity.scrollToTop()

    def update_elapsed(self):
        if self.started is not None:
            minutes, seconds = divmod(int(monotonic() - self.started), 60)
            self.metrics[2].setText(f"{minutes}:{seconds:02d}")

    def capture_notification(self, result):
        self.capture_count += 1
        self.metrics[1].setText(f"{self.capture_count:,}")
        self.queue_capture_refresh()
        if self.notifications_enabled:
            self.notifications.show_capture(
                f"{result.number:,} · {result.tier} · {result.score:,} EP",
                SCREENSHOTS / result.capture_name,
            )

    def queue_capture_refresh(self):
        if not self.capture_scan_closed and not self.capture_refresh.isActive():
            self.capture_refresh.start(140)

    def refresh_captures(self):
        if self.capture_scan_closed:
            return
        # Watch for new and deleted captures. Poll less often to catch edits
        # that platforms may not report as directory changes.
        folder = str(SCREENSHOTS)
        watched = folder in self.capture_watcher.directories()
        if not watched and SCREENSHOTS.is_dir():
            watched = self.capture_watcher.addPath(folder)
        interval = 20_000 if watched else 5_000
        if self.capture_timer.interval() != interval:
            self.capture_timer.setInterval(interval)
        if self.capture_index.isRunning():
            self.capture_scan_pending = True
        else:
            self.capture_scan_pending = False
            self.capture_index.start()

    def capture_index_finished(self):
        if self.capture_scan_pending:
            self.refresh_captures()

    def stop_capture_index(self):
        self.notifications.close()
        self.capture_scan_closed = True
        self.capture_scan_pending = False
        self.capture_timer.stop()
        self.capture_refresh.stop()
        self.leaderboard_refresh.stop()
        self.capture_index.requestInterruption()
        self.capture_index.wait()

    def apply_capture_files(self, paths, captures):
        previous = self.gallery_paths
        self.gallery_paths = paths
        self.captures = captures
        changed = {path for path in set(previous) | set(paths) if paths.get(path) != previous.get(path)}
        for path in changed:
            self.screenshot_scores.pop(path, None)
        self.pending_scores = paths.keys() - self.screenshot_scores.keys()
        if self.preview.path in changed:
            self.preview.show_capture(None)
        self.update_gallery()
        path = self.pending_capture_selection
        if path is not None and (self.reveal_capture(path) or not path.is_file()):
            self.pending_capture_selection = None
        self.capture_model.update_scores(changed)
        self.update_latest_capture()
        self.refresh_scores()

    def apply_capture_scores(self, results):
        self.screenshot_scores.update(results)
        self.pending_scores.difference_update(results)
        self.capture_model.update_scores(results)
        selected = self.capture_list.currentIndex()
        capture = self.capture_model.capture(selected)
        if capture and capture.path in results:
            self.select_capture(selected)
        self.update_latest_capture()
        if not self.pending_scores:
            self.leaderboard_refresh.stop()
            self.refresh_scores()
        elif not self.leaderboard_refresh.isActive():
            self.leaderboard_refresh.start(90)

    def update_latest_capture(self):
        latest = self.captures[0] if self.captures else None
        self.view_capture.setToolTip(self.capture_caption(latest) if latest else "No captures yet")
        self.view_capture.setEnabled(latest is not None)

    def capture_caption(self, capture):
        caption = f"{capture.number:,} · {capture.tier}"
        result = self.screenshot_scores.get(capture.path)
        rarity = result.rarity if result else ""
        return f"{caption} · {rarity}" if rarity else caption

    def update_gallery(self):
        current = self.capture_model.capture(self.capture_list.currentIndex())
        tier = self.tier_filter.currentText()
        self.filtered_captures = [capture for capture in self.captures if tier in {"All tiers", capture.tier}]
        self.capture_positions = {capture.path: index for index, capture in enumerate(self.filtered_captures)}
        total = len(self.filtered_captures)
        self.capture_pager.set_total(total)
        if current is not None and current.path in self.capture_positions:
            self.capture_pager.reveal(self.capture_positions[current.path])
        self.capture_list.setVisible(bool(total))
        self.no_captures.setVisible(not total)
        self.no_captures.setText("No screenshots for this tier." if self.captures else "No screenshots yet.")
        self.render_capture_page(current.path if current else None)

    def render_capture_page(self, selected=None):
        selection = self.capture_list.selectionModel()
        current = self.capture_model.capture(selection.currentIndex())
        if selected is None and current is not None:
            selected = current.path
        captures = self.filtered_captures[self.capture_pager.start:self.capture_pager.stop]
        selection.blockSignals(True)
        self.capture_model.replace(captures)
        index = self.capture_model.index_for_path(selected)
        if not index.isValid():
            index = self.capture_model.index(0, 0)
        if selection.currentIndex() != index:
            self.capture_list.setCurrentIndex(index)
        selection.blockSignals(False)
        self.select_capture(index)

    def select_capture(self, index):
        capture = self.capture_model.capture(index)
        if capture:
            result = self.screenshot_scores.get(capture.path)
            title = [f"{capture.number:,}", capture.tier]
            if result:
                title.extend((f"{result.score:,} EP", result.rarity or "Rarity unavailable"))
            self.capture_heading.setText(" · ".join(title))
            self.capture_date.setText(f"{capture.time:%b %d, %Y · %H:%M}")
        else:
            self.capture_heading.setText("Capture preview")
            self.capture_date.clear()
        path = capture.path if capture else None
        if path != self.preview.path or (path and self.preview.picture.isNull()):
            self.preview.show_capture(path, detail=True)
        self.focus_image.setEnabled(not self.preview.picture.isNull())
        self.expand_image.setEnabled(not self.preview.picture.isNull())
        self.open_image.setEnabled(capture is not None)

    def show_latest_capture(self):
        path = self.captures[0].path if self.captures else None
        self.show_capture_in_gallery(path)

    def show_capture_in_gallery(self, path):
        self.show_window()
        self.select_saved_capture(path)

    def select_saved_capture(self, path):
        self.pending_capture_selection = path if path is not None and not self.reveal_capture(path) else None
        self.refresh_captures()

    def reveal_capture(self, path):
        self.tier_filter.setCurrentIndex(0)
        position = self.capture_positions.get(path)
        if position is None:
            return False
        self.capture_pager.reveal(position)
        self.render_capture_page(path)
        return True

    def open_folder(self):
        try:
            SCREENSHOTS.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            self.show_error("Could not open the screenshots folder.", str(error))
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(SCREENSHOTS))):
            self.show_error("Could not open the screenshots folder.")

    def open_selected_capture(self):
        capture = self.capture_model.capture(self.capture_list.currentIndex())
        if capture is None:
            return
        path = capture.path
        if not path.is_file():
            self.refresh_captures()
            self.show_error("That screenshot has been moved or deleted.")
            return
        viewer = shutil.which("gwenview") if not WINDOWS else None
        if viewer and QProcess.startDetached(viewer, [str(path)])[0]:
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self.show_error("Could not open the screenshot.")

    def show_error(self, message, details=""):
        self.error.setText(message.splitlines()[0] if message else "The roller stopped unexpectedly.")
        self.error.setToolTip(details or message)
        self.error.show()

    def show_window(self):
        if self.isMinimized():
            self.showNormal()
        elif not self.isVisible():
            self.show()
        self.raise_()
        self.activateWindow()

    def notification_clicked(self, token, path):
        self.select_saved_capture(path)
        if not QApplication.platformName().startswith("wayland"):
            self.show_window()
            return

        # Qt's Wayland backend consumes this token when requesting focus.
        key = "XDG_ACTIVATION_TOKEN"
        previous = os.environ.get(key)
        try:
            if token:
                os.environ[key] = token
            if self.isMinimized():
                self.showNormal()
            elif not self.isVisible():
                self.show()
            handle = self.windowHandle()
            if handle is not None and (not token or QProcessEnvironment.systemEnvironment().contains(key)):
                handle.requestActivate()
        finally:
            if token:
                if previous is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = previous

    def tray_activated(self, reason):
        if reason in {QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick}:
            self.show_window()

    def quit_roller(self):
        self.exiting = True
        if self.worker.isRunning():
            self.stop_rolling()
        else:
            self.stop_capture_index()
            QApplication.quit()

    def closeEvent(self, event):
        if self.worker.isRunning():
            event.ignore()
            if self.tray.isVisible() and self.tray.isSystemTrayAvailable():
                self.hide()
            else:
                self.quit_roller()
        else:
            self.stop_capture_index()
            super().closeEvent(event)


def main():
    if WINDOWS:
        from ctypes import c_wchar_p, windll

        set_app_id = windll.shell32.SetCurrentProcessExplicitAppUserModelID
        set_app_id.argtypes = [c_wchar_p]
        set_app_id("RNGdle.Roller.Desktop")
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName("RNGdle Roller")
    if not WINDOWS:
        app.setDesktopFileName("rngdle-roller")
    app.setWindowIcon(QIcon(str(ICON)))
    font_id = QFontDatabase.addApplicationFont(str(APP_FOLDER / "AdwaitaSans-Regular.ttf"))
    QFontDatabase.addApplicationFont(str(APP_FOLDER / "AdwaitaMono-Numerals.ttf"))
    if font_id >= 0:
        app.setFont(QFont(QFontDatabase.applicationFontFamilies(font_id)[0]))
    palette = app.palette()
    for role, color in (
        (QPalette.ColorRole.Window, "#151929"), (QPalette.ColorRole.WindowText, "#ececf7"),
        (QPalette.ColorRole.Base, "#181d30"), (QPalette.ColorRole.Text, "#ececf7"),
        (QPalette.ColorRole.Button, "#2c334d"), (QPalette.ColorRole.ButtonText, "#ececf7"),
        (QPalette.ColorRole.Highlight, "#e1a3bc"), (QPalette.ColorRole.HighlightedText, "#271d36"),
    ):
        palette.setColor(role, QColor(color))
    app.setPalette(palette)
    app.setStyleSheet((APP_FOLDER / "rngdle.qss").read_text(encoding="utf-8"))
    try:
        DATA.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        QMessageBox.critical(None, "RNGdle Roller", f"Could not open the data folder.\n{error}")
        return 1
    app_lock = QLockFile(str(DATA / "rngdle-app.lock"))
    app_lock.setStaleLockTime(0)
    if not app_lock.tryLock(0):
        message = ("RNGdle Roller is already open. Check the system tray."
                   if app_lock.error() == QLockFile.LockError.LockFailedError else
                   f"Could not lock the data folder. Check write access to {DATA}.")
        QMessageBox.information(None, "RNGdle Roller", message)
        return 1

    window = RollerWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
