"""Dashboard motion and the full-resolution capture viewer."""

from collections import OrderedDict
from math import exp

from PySide6.QtCore import (
    QAbstractListModel, QEasingCurve, QEvent, QModelIndex, QPointF, QRectF, QSize, Qt,
    QTimer, QVariantAnimation, Signal,
)
from PySide6.QtGui import QColor, QImageReader, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QStyle, QStyledItemDelegate, QWidget,
)


class CaptureListModel(QAbstractListModel):
    """Keep capture rows virtual and update metadata without resetting selection."""

    def __init__(self, scores, tier_colors, parent):
        super().__init__(parent)
        self.scores = scores
        self.tier_colors = tier_colors
        self.captures = []
        self.positions = {}

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.captures)

    def capture(self, index):
        return self.captures[index.row()] if index.isValid() else None

    def index_for_path(self, path):
        row = self.positions.get(path)
        return QModelIndex() if row is None else self.index(row, 0)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        capture = self.capture(index)
        if capture is None:
            return None
        if role == Qt.ItemDataRole.ForegroundRole:
            return QColor(self.tier_colors[capture.tier])
        if role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole,
                        Qt.ItemDataRole.ToolTipRole):
            return None
        title = f"{capture.number:,}  ·  {capture.tier}"
        score = self.scores.get(capture.path)
        if score is not None:
            detail = f"{score.score:,} EP · {score.rarity or 'Rarity unavailable'}"
        else:
            detail = "EP and rarity unavailable" if capture.path in self.scores else "Reading capture…"
        if role == Qt.ItemDataRole.ToolTipRole:
            return f"{title}\n{detail}\n{capture.time:%b %d, %Y · %H:%M}"
        return f"{title}\n{detail}"

    def replace(self, captures):
        if self.captures == captures:
            return
        added = len(captures) - len(self.captures)
        prepended = added > 0 and captures[added:] == self.captures
        if prepended:
            self.beginInsertRows(QModelIndex(), 0, added - 1)
        else:
            self.beginResetModel()
        self.captures = captures
        self.positions = {capture.path: row for row, capture in enumerate(captures)}
        if prepended:
            self.endInsertRows()
        else:
            self.endResetModel()

    def update_scores(self, paths):
        rows = [self.positions[path] for path in paths if path in self.positions]
        if rows:
            self.dataChanged.emit(self.index(min(rows), 0), self.index(max(rows), 0), [])


class CaptureTile(QStyledItemDelegate):
    """Draw a filmstrip cell, decoding only the thumbnails currently in view."""

    def __init__(self, view, fingerprint):
        super().__init__(view)
        self.view = view
        self.fingerprint = fingerprint
        self.thumbnails = OrderedDict()

    def sizeHint(self, option, index):
        grid = self.view.gridSize()
        return QSize(max(1, grid.width()), max(1, grid.height()))

    def thumbnail(self, path):
        key = (path, self.fingerprint(path))
        if key not in self.thumbnails:
            reader = QImageReader(str(path))
            size = reader.size()
            if size.isValid():
                size.scale(QSize(116, 82), Qt.AspectRatioMode.KeepAspectRatio)
                reader.setScaledSize(size)
            self.thumbnails[key] = QPixmap.fromImage(reader.read())
            if len(self.thumbnails) > 32:
                self.thumbnails.popitem(last=False)
        self.thumbnails.move_to_end(key)
        return self.thumbnails[key]

    def paint(self, painter, option, index):
        model = index.model()
        capture = model.capture(index)
        if capture is None:
            return
        rect = QRectF(option.rect).adjusted(2, 2, -4, -2)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        painter.save()
        painter.setClipRect(option.rect)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor("#3b3453" if selected else ("#2d3652" if hover else "#21273f")))
        painter.setPen(QColor("#feb5ae" if selected else "#3b4463"))
        painter.drawRoundedRect(rect, 6, 6)

        picture = self.thumbnail(capture.path)
        thumb = QRectF(rect.left() + 7, rect.center().y() - 20, 53, 40)
        painter.fillRect(thumb, QColor("#121627"))
        if not picture.isNull():
            size = picture.size()
            size.scale(thumb.size().toSize(), Qt.AspectRatioMode.KeepAspectRatio)
            target = QRectF(thumb.center().x() - size.width() / 2, thumb.center().y() - size.height() / 2,
                            size.width(), size.height())
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(target, picture, QRectF(picture.rect()))

        score = model.scores.get(capture.path)
        text = (f"{capture.number:,}",
                f"{score.score:,} EP" if score else capture.tier,
                score.rarity or "Rarity unavailable" if score else "—")
        colors = ("#f8f4ff", "#c8cee8", model.tier_colors[capture.tier])
        area = rect.adjusted(67, 5, -6, -3)
        font = painter.font()
        for row, value in enumerate(text):
            font.setPixelSize(13 if row == 0 else 11)
            font.setBold(row == 0)
            painter.setFont(font)
            painter.setPen(QColor(colors[row]))
            value = painter.fontMetrics().elidedText(value, Qt.TextElideMode.ElideRight, int(area.width()))
            painter.drawText(area.adjusted(0, 16 * row, 0, 0), Qt.AlignmentFlag.AlignTop, value)
        painter.restore()


class InstrumentPanel(QFrame):
    """A cached wallpaper crop behind the roll readout."""

    def __init__(self, wallpaper):
        super().__init__()
        reader = QImageReader(str(wallpaper))
        reader.setAutoTransform(True)
        reader.setScaledSize(reader.size().scaled(2560, 1440, Qt.AspectRatioMode.KeepAspectRatio))
        self.wallpaper = reader.read()
        self.backdrop = QPixmap()

    def paintEvent(self, event):
        ratio = self.devicePixelRatioF()
        if (self.backdrop.isNull() or self.backdrop.deviceIndependentSize().toSize() != self.size()
                or self.backdrop.devicePixelRatio() != ratio):
            self.backdrop = QPixmap(round(self.width() * ratio), round(self.height() * ratio))
            self.backdrop.setDevicePixelRatio(ratio)
            self.backdrop.fill(Qt.GlobalColor.transparent)
            painter = QPainter(self.backdrop)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            rect = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
            panel = QPainterPath()
            panel.addRoundedRect(rect, 13, 13)
            painter.fillPath(panel, QColor("#252943"))
            painter.setClipPath(panel)
            if not self.wallpaper.isNull():
                source = QRectF(self.wallpaper.rect())
                height = source.width() * rect.height() / rect.width()
                source.setRect(0, (source.height() - height) * .72, source.width(), height)
                painter.drawImage(rect, self.wallpaper, source)
            tint = QLinearGradient(rect.topLeft(), rect.topRight())
            tint.setColorAt(0, QColor(18, 22, 39, 249))
            tint.setColorAt(.22, QColor(21, 25, 43, 226))
            tint.setColorAt(.55, QColor(24, 26, 53, 83))
            tint.setColorAt(.8, QColor(22, 24, 48, 142))
            tint.setColorAt(1, QColor(18, 22, 39, 222))
            painter.fillPath(panel, tint)
            painter.setClipping(False)
            painter.strokePath(panel, QPen(QColor("#515775"), 1))
            painter.end()
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self.backdrop)


class PageBar(QWidget):
    """Fit whole rows to the viewport and keep longer lists reachable by page."""

    changed = Signal()

    def __init__(self, view, row_height, *, horizontal=False):
        super().__init__()
        self.view = view
        self.row_height = row_height
        self.horizontal = horizontal
        self.page = 0
        self.capacity = 1
        self.total = 0

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        self.previous = QPushButton("‹")
        self.next = QPushButton("›")
        self.caption = QLabel()
        self.caption.setProperty("role", "caption")
        self.caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.caption.setMinimumWidth(50)
        for button, title, step in ((self.previous, "Previous page", -1), (self.next, "Next page", 1)):
            button.setProperty("role", "compact")
            button.setAccessibleName(title)
            button.setToolTip(title)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda checked=False, change=step: self.move(change))
        layout.addWidget(self.previous)
        layout.addWidget(self.caption, 1)
        layout.addWidget(self.next)

        view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.measure = QTimer(self)
        self.measure.setSingleShot(True)
        self.measure.timeout.connect(self.measure_rows)
        view.viewport().installEventFilter(self)
        self.update_controls()

    @property
    def start(self):
        return self.page * self.capacity

    @property
    def stop(self):
        return min(self.total, self.start + self.capacity)

    def set_total(self, total):
        self.total = total
        self.page = min(self.page, max(0, total - 1) // self.capacity)
        self.update_controls()

    def reveal(self, index):
        if 0 <= index < self.total:
            self.page = index // self.capacity
            self.update_controls()

    def move(self, step):
        next_page = max(0, min(self.page + step, max(0, self.total - 1) // self.capacity))
        if next_page != self.page:
            self.page = next_page
            self.update_controls()
            self.changed.emit()

    def measure_rows(self):
        if not self.view.isVisible():
            return
        size = self.view.viewport().size()
        if self.horizontal:
            slots = max(1, size.width() // self.row_height)
            self.view.setGridSize(QSize(max(1, size.width() // slots), max(1, size.height())))
            self.set_capacity(slots)
        else:
            self.set_capacity(max(1, size.height() // self.row_height))

    def set_capacity(self, capacity):
        if capacity == self.capacity:
            return
        current_row = self.view.currentIndex().row()
        anchor = min(max(0, self.total - 1), self.start + max(0, current_row))
        self.capacity = capacity
        self.page = anchor // capacity
        self.update_controls()
        self.changed.emit()

    def update_controls(self):
        first = self.start + 1
        shown = str(first) if first == self.stop else f"{first}–{self.stop}"
        caption = f"{shown} / {self.total}" if self.total else "—"
        self.caption.setText(caption)
        self.caption.setToolTip(caption)
        self.previous.setEnabled(self.page > 0)
        self.next.setEnabled(self.stop < self.total)

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self.measure.start(0)
        return super().eventFilter(watched, event)


class CapturePreview(QWidget):
    zoom_changed = Signal(int)

    def __init__(self):
        super().__init__()
        self.setObjectName("capturePreview")
        self.setAccessibleName("Screenshot viewer")
        self.setAccessibleDescription("Scroll or pinch to zoom. Drag to pan. Press zero to fit the image.")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(120)
        self.path = None
        self.picture = QPixmap()
        self.scale = 1.0
        self.origin = QPointF()
        self.fit_mode = True
        self.detail_mode = False
        self.anchor = QPointF()
        self.image_anchor = QPointF()
        self.drag_point = None
        self.motion = QVariantAnimation(self)
        self.motion.setDuration(155)
        self.motion.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.motion.valueChanged.connect(self.animate_scale)

    def show_capture(self, path, *, detail=False):
        self.path = path
        self.picture = QPixmap(str(path)) if path else QPixmap()
        if detail:
            self.focus_result(False)
        else:
            self.fit(False)
        self.setCursor(Qt.CursorShape.ArrowCursor if self.picture.isNull() else Qt.CursorShape.OpenHandCursor)

    def viewport_center(self):
        return QPointF(self.width() / 2, self.height() / 2)

    def fit_scale(self):
        if self.picture.isNull():
            return 1.0
        return min(1.0, max(1, self.width() - 22) / self.picture.width(),
                   max(1, self.height() - 22) / self.picture.height())

    def fit(self, animated=True):
        self.fit_mode = True
        self.detail_mode = False
        target = self.fit_scale()
        if animated and not self.picture.isNull():
            self.anchor = self.viewport_center()
            self.image_anchor = QPointF(self.picture.width() / 2, self.picture.height() / 2)
            self.start_motion(target)
        else:
            self.motion.stop()
            self.scale = target
            self.origin = self.viewport_center() - QPointF(
                self.picture.width() * target / 2, self.picture.height() * target / 2
            )
            self.update_view()

    def focus_result(self, animated=True):
        if self.picture.size() != QSize(1280, 900):
            self.fit(animated)
            return
        # Browser captures use the same fixed viewport. Frame the score card
        # within the full screenshot, leaving Fit available for the whole page.
        region = QRectF(346, 66, 588, 330) if self.height() < 170 else QRectF(283, 55, 714, 530)
        scale = max(self.fit_scale(), min(self.width() / region.width(), self.height() / region.height()))
        self.fit_mode = False
        self.detail_mode = True
        self.anchor = self.viewport_center()
        self.image_anchor = region.center()
        if animated:
            self.start_motion(scale)
        else:
            self.motion.stop()
            self.animate_scale(scale)

    def zoom_by(self, factor, anchor=None):
        if self.picture.isNull():
            return
        base = self.motion.endValue() if self.motion.state() == self.motion.State.Running else self.scale
        self.zoom_to(base * factor, anchor)

    def zoom_to(self, value, anchor=None):
        if self.picture.isNull():
            return
        target = max(self.fit_scale(), min(5.0, value))
        self.detail_mode = False
        self.fit_mode = abs(target - self.fit_scale()) < 0.001
        self.anchor = self.viewport_center() if anchor is None else QPointF(anchor)
        self.image_anchor = (self.anchor - self.origin) / self.scale
        self.start_motion(target)

    def start_motion(self, target):
        self.motion.stop()
        if abs(self.scale - target) < 0.001:
            self.animate_scale(target)
            return
        self.motion.setStartValue(self.scale)
        self.motion.setEndValue(target)
        self.motion.start()

    def animate_scale(self, value):
        self.scale = float(value)
        self.origin = self.anchor - self.image_anchor * self.scale
        self.update_view()

    def update_view(self):
        # Clamp the pan to the image bounds, centering dimensions smaller than the viewport.
        width = self.picture.width() * self.scale
        height = self.picture.height() * self.scale
        x = (self.width() - width) / 2 if width <= self.width() else min(0, max(self.width() - width, self.origin.x()))
        y = (self.height() - height) / 2 if height <= self.height() else min(0, max(self.height() - height, self.origin.y()))
        self.origin = QPointF(x, y)
        self.zoom_changed.emit(round(self.scale * 100) if not self.picture.isNull() else 0)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#131729"))
        if self.picture.isNull():
            painter.setPen(QColor("#b5bad4"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                             "Preview unavailable" if self.path else "No capture selected")
            return
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        target = QRectF(self.origin.x(), self.origin.y(), self.picture.width() * self.scale,
                        self.picture.height() * self.scale)
        painter.drawPixmap(target, self.picture, QRectF(self.picture.rect()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.detail_mode:
            self.focus_result(False)
        elif self.fit_mode:
            self.fit(False)
        else:
            self.motion.stop()
            self.origin += QPointF((event.size().width() - event.oldSize().width()) / 2,
                                   (event.size().height() - event.oldSize().height()) / 2)
            self.update_view()

    def wheelEvent(self, event):
        delta = event.pixelDelta().y() / 90 if event.pixelDelta().y() else event.angleDelta().y() / 120
        if self.picture.isNull() or not delta:
            event.ignore()
            return
        self.zoom_by(1.25 ** delta, event.position())
        event.accept()

    def event(self, event):
        if (event.type() == QEvent.Type.NativeGesture and not self.picture.isNull()
                and event.gestureType() == Qt.NativeGestureType.ZoomNativeGesture):
            self.zoom_by(exp(event.value()), event.position())
            return True
        return super().event(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not self.picture.isNull():
            self.motion.stop()
            self.drag_point = QPointF(event.position())
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.drag_point is not None:
            self.detail_mode = False
            self.origin += event.position() - self.drag_point
            self.drag_point = QPointF(event.position())
            self.update_view()
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.drag_point is not None:
            self.drag_point = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not self.picture.isNull():
            if self.fit_mode:
                self.zoom_to(max(1.0, self.fit_scale() * 1.75), event.position())
            else:
                self.fit()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event):
        match event.key():
            case Qt.Key.Key_Plus | Qt.Key.Key_Equal:
                self.zoom_by(1.25)
            case Qt.Key.Key_Minus:
                self.zoom_by(0.8)
            case Qt.Key.Key_0:
                self.fit()
            case Qt.Key.Key_1:
                self.zoom_to(1.0)
            case _:
                super().keyPressEvent(event)
                return
        event.accept()
