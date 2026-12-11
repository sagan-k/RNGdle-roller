#!/usr/bin/python3
"""Desktop controls for the RNGdle Roller background service."""

import re
import runpy
import sys
from threading import Event

from PySide6.QtCore import QLockFile, QProcess, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSystemTrayIcon,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

sys.dont_write_bytecode = True
from rngdle_settings import (
    APP_FOLDER as FOLDER,
    DATA,
    SCREENSHOTS,
    TIERS,
    WINDOWS,
    save_screenshot_tiers,
    screenshot_tiers,
)

ROLLER = FOLDER / ("rngdle-roller.py" if WINDOWS else "rngdle-roller")
UNIT = "rngdle-roller.service"
CAPTURE_NAME = re.compile(r"\d{8}T\d{6}\.\d+Z-([a-z]+)-(\d+)\.png")
ICON = FOLDER / "rngdle-icon.png"


class WindowsRoller(QThread):
    captured = Signal(str, int)
    failed = Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.stop = Event()

    def run(self):
        try:
            runpy.run_path(str(ROLLER))["main"](self.stop, self.captured.emit)
        except Exception as error:
            self.failed.emit(str(error))


class RollerWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("RNGdle Roller")
        self.resize(580, 570)
        self.running = False
        self.latest = None
        self.operation = "status"
        self.exiting = False

        self.status = QLabel("Checking roller status…")
        self.toggle = QPushButton("Start rolling")
        self.toggle.setEnabled(False)
        self.toggle.clicked.connect(self.toggle_service)
        folder = QPushButton("Open screenshots folder")
        folder.clicked.connect(self.open_folder)

        controls = QHBoxLayout()
        controls.addWidget(self.toggle)
        controls.addWidget(folder)
        controls.addStretch()

        self.result = QLabel("No screenshots yet.")
        font = self.result.font()
        font.setPointSize(font.pointSize() + 4)
        font.setBold(True)
        self.result.setFont(font)
        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.preview.setMinimumHeight(180)
        self.picture = QPixmap()
        self.open_latest = QPushButton("Open latest screenshot")
        self.open_latest.setEnabled(False)
        self.open_latest.clicked.connect(self.open_screenshot)
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.hide()

        overview = QWidget()
        layout = QVBoxLayout(overview)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)
        layout.addWidget(self.status)
        layout.addLayout(controls)
        layout.addSpacing(8)
        layout.addWidget(self.result)
        layout.addWidget(self.preview, 1)
        layout.addWidget(self.open_latest, alignment=Qt.AlignmentFlag.AlignLeft)

        tabs = QTabWidget()
        tabs.addTab(overview, "Roller")
        tabs.addTab(self.parameters_tab(), "Parameters")
        window_layout = QVBoxLayout(self)
        window_layout.addWidget(tabs)
        window_layout.addWidget(self.error)

        self.command = QProcess(self)
        self.command.finished.connect(self.command_finished)
        self.command.errorOccurred.connect(self.command_error)
        if WINDOWS:
            self.worker = WindowsRoller(self)
            self.worker.captured.connect(self.capture_notification)
            self.worker.failed.connect(self.show_error)
            self.worker.finished.connect(self.windows_stopped)
            self.tray = QSystemTrayIcon(QIcon(str(ICON)), self)
            self.tray.setToolTip("RNGdle Roller")
            self.tray_menu = QMenu(self)
            self.tray_menu.addAction("Open RNGdle Roller", self.show_window)
            self.tray_menu.addAction("Quit RNGdle Roller", self.quit_windows)
            self.tray.setContextMenu(self.tray_menu)
            self.tray.activated.connect(self.tray_activated)
            self.tray.messageClicked.connect(self.show_window)
            self.tray.show()
            self.update_status("inactive")
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(2_000)
        self.refresh()

    def parameters_tab(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.addWidget(QLabel("Save screenshots for these roll tiers"))
        selected = screenshot_tiers()
        self.tier_boxes = {}
        for tier in reversed(TIERS):
            box = QCheckBox(tier)
            box.setChecked(tier in selected)
            box.toggled.connect(self.save_parameters)
            self.tier_boxes[tier] = box
            layout.addWidget(box)
        layout.addStretch()
        return panel

    def save_parameters(self):
        try:
            save_screenshot_tiers(
                tier for tier, box in self.tier_boxes.items() if box.isChecked()
            )
            self.error.hide()
        except OSError as error:
            self.show_error(f"Could not save screenshot preferences. {error}")

    def refresh(self):
        for path in sorted(SCREENSHOTS.glob("*.png"), reverse=True):
            match = CAPTURE_NAME.fullmatch(path.name)
            if not match:
                continue
            if path != self.latest:
                picture = QPixmap(str(path))
                if picture.isNull():
                    continue
                self.latest = path
                self.picture = picture
                tier, number = match.groups()
                self.result.setText(f"Latest match · {int(number):,} · {tier.title()}")
                self.open_latest.setEnabled(True)
                self.update_preview()
            break

        if not WINDOWS and self.command.state() == QProcess.ProcessState.NotRunning:
            self.operation = "status"
            self.command.start("systemctl", ["--user", "is-active", UNIT])

    def toggle_service(self):
        if WINDOWS:
            self.toggle_windows()
            return
        if self.command.state() != QProcess.ProcessState.NotRunning:
            return
        self.error.hide()
        self.toggle.setEnabled(False)
        if self.running:
            self.operation = "stop"
            self.status.setText("Stopping…")
            self.command.start("systemctl", ["--user", "stop", UNIT])
        else:
            self.operation = "start"
            self.status.setText("Starting…")
            self.command.start(
                "systemd-run",
                ["--user", f"--unit={UNIT}", "--collect", f"--working-directory={FOLDER}",
                 str(ROLLER)],
            )

    def command_finished(self, exit_code, _exit_status):
        stdout = bytes(self.command.readAllStandardOutput()).decode(errors="replace").strip()
        stderr = bytes(self.command.readAllStandardError()).decode(errors="replace").strip()
        if self.operation != "status":
            if exit_code:
                self.show_error(stderr or stdout or "Could not change the roller's status.")
            self.refresh()
            return
        if not stdout and exit_code:
            self.status.setText("Roller status unavailable")
            self.toggle.setEnabled(False)
            self.show_error(stderr or "Could not connect to the background service.")
            return
        self.update_status(stdout)

    def update_status(self, status):
        self.running = status in {"active", "activating", "reloading"}
        self.status.setText("Rolling in the background" if self.running else "Roller stopped")
        self.toggle.setText("Stop rolling" if self.running else "Start rolling")
        self.toggle.setEnabled(status not in {"activating", "deactivating"})

    def toggle_windows(self):
        self.error.hide()
        if self.worker.isRunning():
            self.stop_windows()
            return
        self.worker.stop.clear()
        self.worker.start()
        self.update_status("active")

    def stop_windows(self):
        self.toggle.setEnabled(False)
        self.status.setText("Stopping…")
        self.worker.stop.set()

    def windows_stopped(self):
        self.update_status("inactive")
        if self.exiting:
            QApplication.quit()

    def quit_windows(self):
        self.exiting = True
        if self.worker.isRunning():
            self.stop_windows()
        else:
            QApplication.quit()

    def show_window(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def tray_activated(self, reason):
        if reason in {QSystemTrayIcon.ActivationReason.Trigger,
                      QSystemTrayIcon.ActivationReason.DoubleClick}:
            self.show_window()

    def capture_notification(self, tier, number):
        self.refresh()
        self.tray.showMessage("RNGdle Roller", f"{number:,} ({tier}). Screenshot saved.")

    def closeEvent(self, event):
        if WINDOWS and self.worker.isRunning():
            event.ignore()
            if self.tray.isVisible() and self.tray.isSystemTrayAvailable():
                self.hide()
            else:
                self.quit_windows()
            return
        super().closeEvent(event)

    def command_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.show_error(self.command.errorString())

    def show_error(self, message):
        self.error.setText(message)
        self.error.show()

    def open_folder(self):
        try:
            SCREENSHOTS.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            self.show_error(str(error))
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(SCREENSHOTS))):
            self.show_error("Could not open the screenshots folder.")

    def open_screenshot(self):
        if self.latest and not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.latest))):
            self.show_error("Could not open the screenshot.")

    def update_preview(self):
        if not self.picture.isNull():
            self.preview.setPixmap(self.picture.scaled(
                self.preview.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            ))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update_preview()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setApplicationName("RNGdle Roller")
    app.setWindowIcon(QIcon(str(ICON)))
    if WINDOWS:
        DATA.mkdir(parents=True, exist_ok=True)
        app_lock = QLockFile(str(DATA / "rngdle-app.lock"))
        app_lock.setStaleLockTime(0)
        if not app_lock.tryLock(0):
            QMessageBox.information(
                None, "RNGdle Roller", "RNGdle Roller is already open. Check the system tray."
            )
            sys.exit(0)
    window = RollerWindow()
    window.show()
    sys.exit(app.exec())
