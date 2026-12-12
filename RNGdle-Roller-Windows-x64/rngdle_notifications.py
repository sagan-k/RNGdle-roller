"""Actionable screenshot notifications for the desktop roller."""

import shutil

from PySide6.QtCore import QObject, QProcess, Signal

from rngdle_settings import WINDOWS


class CaptureNotifications(QObject):
    opened = Signal(str, object)

    def __init__(self, tray, icon, parent):
        super().__init__(parent)
        self.tray = tray
        self.icon = str(icon)
        self.sender_path = None if WINDOWS else shutil.which("notify-send")
        self.use_token = True
        self.closing = False
        self.pending = set()
        self.tray_capture = None
        self.tray.messageClicked.connect(self.tray_clicked)

    def show_capture(self, body, path):
        if self.closing:
            return
        if self.sender_path:
            self.send_linux(body, path, self.use_token)
        else:
            self.show_tray(body, path)

    def show_tray(self, body, path):
        if not self.closing and self.tray.isVisible():
            self.tray_capture = path
            self.tray.showMessage("Screenshot saved", body)

    def tray_clicked(self):
        if not self.closing and self.tray_capture is not None:
            path, self.tray_capture = self.tray_capture, None
            self.opened.emit("", path)

    def send_linux(self, body, path, token_enabled):
        process = QProcess(self)
        self.pending.add(process)
        process.finished.connect(
            lambda code, _status: self.linux_finished(process, code, body, path, token_enabled)
        )
        process.errorOccurred.connect(
            lambda error: self.linux_finished(process, -1, body, path, token_enabled)
            if error == QProcess.ProcessError.FailedToStart else None
        )
        arguments = [
            "--app-name=RNGdle Roller", f"--icon={self.icon}", "--expire-time=30000",
            "--hint=string:desktop-entry:rngdle-roller", "--action=default=Open RNGdle Roller",
        ]
        if token_enabled:
            arguments.append("--activation-token-fd=2")
        process.start(self.sender_path, [*arguments, "--", "Screenshot saved", body])

    def linux_finished(self, process, code, body, path, token_enabled):
        if process not in self.pending:
            return
        self.pending.remove(process)
        stdout = bytes(process.readAllStandardOutput())
        stderr = bytes(process.readAllStandardError())
        process.deleteLater()
        if self.closing:
            return
        if code == 0 and b"default" in stdout.splitlines():
            token = stderr.decode("utf-8", errors="replace").strip() if token_enabled else ""
            # On success stderr carries the optional compositor token. Ignore any
            # diagnostic text rather than passing it to the window manager.
            if any(char.isspace() for char in token):
                token = ""
            self.opened.emit(token, path)
        elif code != 0 and token_enabled and b"--activation-token-fd" in stderr:
            self.use_token = False
            self.send_linux(body, path, False)
        elif code != 0:
            self.show_tray(body, path)

    def close(self):
        self.closing = True
        for process in tuple(self.pending):
            process.kill()
            process.waitForFinished(150)
