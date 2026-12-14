# -*- coding: utf-8 -*-
"""
🌟 X射线智能工业质检工作站主窗口 (Main Window)
----------------------------------------------
现代化 Slate/Zinc 工业旗舰重构版：
1. 原生无边框窗口 (Frameless Window) 支持顶部平滑拖拽与双击最大化；
2. 左侧升级为紧凑高效的 Tab 分页架构 (【质检任务】与【参数配置】双卡片)；
3. 全面剔除所有 Emoji 符号，采用极简几何状态点与工程字体；
4. 顶部视口采用现代分段式胶囊选择器 (Segmented Pills) 控制低遮挡模式；
5. 修复桥连缺陷联动与高亮定位。
"""
from __future__ import annotations

import datetime
import os
import shutil
import subprocess
import sys
import tempfile
import cv2
import numpy as np

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QKeyEvent, QKeySequence, QMouseEvent, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QAbstractSlider,
    QAbstractSpinBox,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizeGrip,
    QSlider,
    QSplitter,
    QStatusBar,
    QTextEdit,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from desktop_app.ui.frameless_resizer import FramelessResizer

from desktop_app.app_config import app_config_mgr
from desktop_app.core.hardware_sniff import hardware_sniffer
from desktop_app.core.image_converter import crop_image_rect, load_image_unicode
from desktop_app.core.inspection_manager import InspectionSession
from desktop_app.core.project_archive import ARCHIVE_EXT, load_project_archive, new_slot_id, save_project_archive
from desktop_app.core.worker_thread import InspectionWorker
from desktop_app.ui.panels.control_panel import ControlActionPanel
from desktop_app.ui.panels.defect_table import DefectTablePanel
from desktop_app.ui.panels.param_panel import HorizontalNumericStepper, ParamPanel
from desktop_app.ui.panels.result_panel import ResultSummaryPanel
from desktop_app.ui.panels.thumbnail_bar import BatchThumbnailBar
from desktop_app.ui.viewports.image_canvas import ImageCanvasView
from desktop_app.utils.excel_reporter import (
    export_inspection_excel,
    export_batch_inspection_excel,
)
from desktop_app.utils.pdf_reporter import (
    export_inspection_pdf,
    export_batch_inspection_pdf,
)
from desktop_app.ui.splash_screen import get_app_icon_path


class WindowControlButton(QPushButton):
    """
    🌟 标题栏窗口控制按钮 (最小化 / 最大化·还原 / 关闭)
    ---------------------------------------------------------
    1. 不用系统字体字符 (— □ ❐ ✕) 做图标: 这些字符在不同字体下字宽、字重、
       基线位置各不相同, 三个按钮放在一起会明显不对齐、大小不一;
    2. 改为 QPainter 矢量绘制, 线宽统一 1.4px、图标外框统一 10×10、几何中心严格对齐,
       三个按钮尺寸同为 44×30、圆角 6px, 视觉上完全成套;
    3. 交互: 悬停/按下绘制浅色底, 关闭按钮悬停转为告警红; 图标颜色随悬停由灰转白。
    """
    _KINDS = {"min", "max", "restore", "close"}

    def __init__(self, kind: str, parent: QWidget | None = None):
        super().__init__(parent)
        self._kind = kind if kind in self._KINDS else "max"
        self._hovered = False
        self.setFixedSize(44, 30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setObjectName("BtnClose" if self._kind == "close" else "BtnWinCtrl")
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.pressed.connect(self.update)
        self.released.connect(self.update)
        self._sync_tooltip()

    # ---------------- 状态 ----------------
    def _sync_tooltip(self):
        self.setToolTip({
            "min": "最小化",
            "max": "最大化",
            "restore": "向下还原",
            "close": "关闭工作站",
        }.get(self._kind, ""))

    def set_kind(self, kind: str):
        if kind in self._KINDS and kind != self._kind:
            self._kind = kind
            self._sync_tooltip()
            self.update()

    @property
    def kind(self) -> str:
        return self._kind

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    # ---------------- 绘制 ----------------
    def _bg_for_state(self) -> QColor | None:
        pressed = self.isDown()
        active = self._hovered or pressed
        if self._kind == "close":
            if pressed:
                return QColor("#be123c")
            return QColor("#e11d48") if active else None
        if pressed:
            return QColor("#334155")
        return QColor("#1e293b") if active else None

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        active = self._hovered or self.isDown()

        # 1) 圆角底色 (悬停 / 按下), 三个按钮同一半径与内缩量
        bg = self._bg_for_state()
        if bg is not None:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg)
            painter.drawRoundedRect(
                QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0), 6.0, 6.0
            )

        # 2) 矢量图标: 统一线宽 1.4px, 统一 10×10 视觉外框, 严格几何居中
        pen = QPen(QColor("#ffffff") if active else QColor("#94a3b8"))
        pen.setWidthF(1.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        cx = self.width() / 2.0
        cy = self.height() / 2.0
        half = 5.0  # 图标半幅 -> 统一 10×10 视觉外框

        if self._kind == "min":
            painter.drawLine(QPointF(cx - half, cy), QPointF(cx + half, cy))
        elif self._kind == "max":
            painter.drawRect(QRectF(cx - half, cy - half, half * 2, half * 2))
        elif self._kind == "restore":
            # 后方窗口 (右上) 完整方框
            back_rect = QRectF(cx - 0.5, cy - 5.0, 6.8, 6.8)
            front_rect = QRectF(cx - 5.0, cy - 1.8, 6.8, 6.8)
            painter.drawRect(back_rect)
            # 前方窗口 (左下): 先用底色遮住被压住的部分, 再描边, 避免线条穿插
            painter.save()
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg if bg is not None else QColor("#0b0f19"))
            painter.drawRect(front_rect.adjusted(0.9, 0.9, -0.9, -0.9))
            painter.restore()
            painter.drawRect(front_rect)
        else:  # close: 略小 (9.6) 以抵消斜线的视觉膨胀感, 与方框视觉等重
            half_d = 4.8
            painter.drawLine(QPointF(cx - half_d, cy - half_d), QPointF(cx + half_d, cy + half_d))
            painter.drawLine(QPointF(cx + half_d, cy - half_d), QPointF(cx - half_d, cy + half_d))

        painter.end()


class CustomTitleBar(QFrame):
    """现代化原生无边框窗口自定义标题栏 (支持平滑拖动与双击最大化)"""
    def __init__(self, parent_window: QMainWindow):
        super().__init__(parent_window)
        self.win = parent_window
        self.drag_start_pos: QPoint | None = None
        self.setFixedHeight(38)
        self.setObjectName("CustomTitleBar")
        self.setStyleSheet("""
            QFrame#CustomTitleBar {
                background-color: #0b0f19;
                border-bottom: 1px solid #1e293b;
            }
            QLabel {
                font-family: "Microsoft YaHei", "Segoe UI", sans-serif;
            }
            QPushButton#BtnWinCtrl, QPushButton#BtnClose {
                background: transparent;
                border: none;
                padding: 0px;
            }
        """)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 0, 8, 0)
        layout.setSpacing(10)

        # 应用图标与标题
        icon_path = get_app_icon_path()
        if icon_path and os.path.exists(icon_path):
            self.lbl_icon = QLabel()
            self.lbl_icon.setPixmap(QIcon(icon_path).pixmap(18, 18))
            self.lbl_icon.setStyleSheet("border: none; background: transparent;")
            layout.addWidget(self.lbl_icon)
        else:
            self.lbl_dot = QLabel("●")
            self.lbl_dot.setStyleSheet("color: #38bdf8; font-size: 12px;")
            layout.addWidget(self.lbl_dot)

        self.lbl_title = QLabel("X射线智能工业质检工作站")
        self.lbl_title.setStyleSheet("font-weight: 800; font-size: 12px; color: #f8fafc; letter-spacing: 0.5px;")
        layout.addWidget(self.lbl_title)

        self.lbl_sub = QLabel("| X-ray AI Inspector v1.0")
        self.lbl_sub.setStyleSheet("color: #64748b; font-size: 11px;")
        layout.addWidget(self.lbl_sub)

        layout.addStretch()

        # 窗口控制按钮组 (最小化 / 最大化·还原 / 关闭) —— 统一的矢量图标, 独立紧凑排布
        self.btn_min = WindowControlButton("min")
        self.btn_min.setToolTip("最小化")
        self.btn_min.clicked.connect(self.win.showMinimized)

        self.btn_max = WindowControlButton("max")
        self.btn_max.clicked.connect(self._toggle_maximize)

        self.btn_close = WindowControlButton("close")
        self.btn_close.clicked.connect(self.win.close)

        ctrl_layout = QHBoxLayout()
        ctrl_layout.setContentsMargins(0, 0, 0, 0)
        ctrl_layout.setSpacing(2)
        ctrl_layout.addWidget(self.btn_min)
        ctrl_layout.addWidget(self.btn_max)
        ctrl_layout.addWidget(self.btn_close)
        layout.addLayout(ctrl_layout)

    def update_max_button(self, is_maximized: bool):
        # 最大化时切换为「还原」图标, 常规态为「最大化」方框
        self.btn_max.set_kind("restore" if is_maximized else "max")

    def _toggle_maximize(self):
        if self.win.isMaximized():
            self.win.showNormal()
        else:
            self.win.showMaximized()
        self.update_max_button(self.win.isMaximized())

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            if sys.platform == "win32":
                try:
                    import ctypes
                    ctypes.windll.user32.ReleaseCapture()
                    ctypes.windll.user32.SendMessageW(int(self.win.winId()), 0x0112, 0xF012, 0)
                    event.accept()
                    return
                except Exception:
                    pass
            self.drag_start_pos = event.globalPosition().toPoint() - self.win.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent):
        if self.drag_start_pos and not self.win.isMaximized():
            self.win.move(event.globalPosition().toPoint() - self.drag_start_pos)
            event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent):
        self.drag_start_pos = None

    def mouseDoubleClickEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            self._toggle_maximize()


class CornerGripWidget(QWidget):
    """
    🌟 工业级无边框窗口右下角专用缩放手柄 (Corner Size Grip)
    ---------------------------------------------------------
    1. 视觉标识：绘制 3 道精致 45° 科技感防滑斜线纹理，平时深灰 #64748b，悬停/拖拽时高亮青蓝 #38bdf8；
    2. 鼠标状态：鼠标悬停、划入、拖拽全生命周期锁定为 Qt.CursorShape.SizeFDiagCursor (双向对角箭头 ↘↖)；
    3. 自由拉伸：鼠标左键按住拖拽即可同步平滑调整主窗口的宽度 (Width) 与高度 (Height)，并受最小限制保护；
    4. 自动互斥：主窗口最大化时自动消隐，还原窗口时自动显现。
    """
    def __init__(self, parent_window: QMainWindow, parent: QWidget | None = None):
        super().__init__(parent)
        self.win = parent_window
        self.setFixedSize(18, 18)
        self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        self.setToolTip("按住拖拽调整窗口大小 (宽高)")
        self._dragging = False
        self._start_global_pos = QPoint()
        self._start_win_size = QPoint()
        self._is_hovered = False

    def enterEvent(self, event):
        self._is_hovered = True
        self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._is_hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        if self.win.isMaximized():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        color = QColor("#38bdf8") if (self._is_hovered or self._dragging) else QColor("#64748b")
        pen = QPen(color, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)

        w, h = self.width(), self.height()
        # 绘制三道平行的对角防滑斜纹 (45度倾斜，贴合右下角)
        painter.drawLine(w - 3, h - 6, w - 6, h - 3)
        painter.drawLine(w - 3, h - 10, w - 10, h - 3)
        painter.drawLine(w - 3, h - 14, w - 14, h - 3)

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton and not self.win.isMaximized():
            self._dragging = True
            self._start_global_pos = event.globalPosition().toPoint()
            self._start_win_size = QPoint(self.win.width(), self.win.height())
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            self.grabMouse()
            self.update()
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent):
        if self._dragging:
            cur_pos = event.globalPosition().toPoint()
            dx = cur_pos.x() - self._start_global_pos.x()
            dy = cur_pos.y() - self._start_global_pos.y()

            min_w = self.win.minimumWidth()
            min_h = self.win.minimumHeight()

            new_w = max(min_w, self._start_win_size.x() + dx)
            new_h = max(min_h, self._start_win_size.y() + dy)

            self.win.resize(new_w, new_h)
            event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            self.releaseMouse()
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            self.update()
            event.accept()


def _same_file_path(p1: str, p2: str) -> bool:
    """跨平台规范化路径一致性判定"""
    if not p1 or not p2:
        return False
    try:
        return os.path.normcase(os.path.abspath(p1)) == os.path.normcase(os.path.abspath(p2))
    except Exception:
        return p1 == p2


def _apply_win32_window_icon(widget: QWidget, icon_path: str) -> tuple[int, int]:
    """在 Windows 下强制通过 Win32 API 绑定窗口与窗口类图标，避免无边框窗口在任务栏回退为默认图标"""
    if sys.platform != "win32" or not icon_path or not os.path.exists(icon_path):
        return (0, 0)
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.LoadImageW.restype = wintypes.HANDLE

        user32.SendMessageW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        user32.SendMessageW.restype = ctypes.c_ssize_t

        set_class_long = getattr(user32, "SetClassLongPtrW", None) or user32.SetClassLongW
        set_class_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        set_class_long.restype = ctypes.c_ssize_t

        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x0010
        LR_DEFAULTSIZE = 0x0040
        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_BIG = 1
        GCLP_HICON = -14
        GCLP_HICONSM = -34

        # 获取系统大/小图标推荐尺寸，兼顾高 DPI 任务栏
        big_cx = user32.GetSystemMetrics(11) or 32    # SM_CXICON
        big_cy = user32.GetSystemMetrics(12) or 32    # SM_CYICON
        small_cx = user32.GetSystemMetrics(49) or 16  # SM_CXSMICON
        small_cy = user32.GetSystemMetrics(50) or 16  # SM_CYSMICON

        hicon_big = user32.LoadImageW(
            None, icon_path, IMAGE_ICON, big_cx, big_cy, LR_LOADFROMFILE
        ) or user32.LoadImageW(
            None, icon_path, IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE
        )
        hicon_small = user32.LoadImageW(
            None, icon_path, IMAGE_ICON, small_cx, small_cy, LR_LOADFROMFILE
        ) or hicon_big

        hwnd = int(widget.winId())
        if hicon_big:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, int(hicon_big))
            set_class_long(hwnd, GCLP_HICON, int(hicon_big))
        if hicon_small:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, int(hicon_small))
            set_class_long(hwnd, GCLP_HICONSM, int(hicon_small))
        return (int(hicon_big or 0), int(hicon_small or 0))
    except Exception:
        return (0, 0)


def _reveal_win32(path: str) -> bool:
    """Windows 下通过 Shell API 打开文件夹并选中文件（可自动滚动到该项）。

    不使用 explorer /select,"path" 的原因：该命令行参数在目标文件夹内容较多、
    或该文件夹窗口已存在时，经常只打开文件夹而丢失选中/滚动定位动作。
    SHOpenFolderAndSelectItems 是资源管理器自身的定位入口，行为稳定且会滚动到可视区。
    """
    try:
        import ctypes
        from ctypes import wintypes

        # SHParseDisplayName 不接受正斜杠，必须使用 Windows 反斜杠路径
        path = os.path.normpath(os.path.abspath(path))

        ole32 = ctypes.windll.ole32
        shell32 = ctypes.windll.shell32

        shell32.SHParseDisplayName.argtypes = [
            wintypes.LPCWSTR,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        shell32.SHParseDisplayName.restype = ctypes.c_long
        shell32.SHOpenFolderAndSelectItems.argtypes = [
            ctypes.c_void_p,
            wintypes.UINT,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long
        ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]

        ole32.CoInitialize(None)
        try:
            pidl = ctypes.c_void_p()
            attrs = wintypes.DWORD()
            hr = shell32.SHParseDisplayName(path, None, ctypes.byref(pidl), 0, ctypes.byref(attrs))
            if hr != 0 or not pidl:
                return False
            try:
                # 0 = 无特殊标志；资源管理器会打开父目录、选中该项并滚动到可视位置
                hr = shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
                return hr == 0
            finally:
                ole32.CoTaskMemFree(pidl)
        finally:
            ole32.CoUninitialize()
    except Exception:
        return False


def reveal_in_file_manager(target_path: str) -> bool:
    """在系统文件管理器中定位并选中目标文件（跨平台），成功返回 True。

    选择"打开所在文件夹并选中文件"而非直接打开文件的原因：
    1. 不依赖 .pdf / .xlsx 的默认关联程序，工业现场机器上关联缺失也能用；
    2. 不会占用/锁定导出文件，避免同名版本再次导出时提示文件被占用；
    3. 文件已处于选中状态，双击即可打开，比直接打开只多一步。
    """
    if not target_path:
        return False
    try:
        path = os.path.abspath(target_path)
        if not os.path.exists(path):
            return False
        folder = os.path.dirname(path)

        if sys.platform.startswith("win"):
            if _reveal_win32(os.path.normpath(path)):
                return True
            # 兜底：Shell API 异常时退回命令行方式（可能丢失选中动作）
            try:
                subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"')
                return True
            except Exception:
                return False
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-R", path])
            return True

        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        return QDesktopServices.openUrl(QUrl.fromLocalFile(folder))
    except Exception:
        return False


def show_export_success_dialog(parent, message: str, file_path: str, title: str = "导出成功") -> None:
    """导出成功提示框：在「确定」右侧追加「打开所在文件夹」按钮（资源管理器中定位该文件）"""
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setIcon(QMessageBox.Icon.Information)
    box.setText(message)

    btn_ok = box.addButton("确定", QMessageBox.ButtonRole.AcceptRole)
    btn_open = box.addButton("打开所在文件夹", QMessageBox.ButtonRole.ActionRole)
    btn_open.setToolTip("在文件资源管理器中定位该导出文件")
    box.setDefaultButton(btn_ok)
    box.setEscapeButton(btn_ok)

    def _on_open_folder() -> None:
        if not reveal_in_file_manager(file_path):
            QMessageBox.information(
                parent,
                "提示",
                f"未能定位到该文件，可能已被移动或删除，请手动前往:\n{file_path}",
            )

    btn_open.clicked.connect(_on_open_folder)
    box.exec()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        # 启用无边框现代化原生窗口
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        self.config = app_config_mgr.config
        init_w = max(1120, int(getattr(self.config, "window_width", 1460)))
        init_h = max(720, int(getattr(self.config, "window_height", 920)))
        self.resize(init_w, init_h)
        self.setMinimumSize(1120, 720)

        # 绑定应用与窗口专属图标与标题 (确保任务栏与系统原生显示)
        self.setWindowTitle("X射线智能工业质检工作站")
        self._app_icon_path = get_app_icon_path()
        self._win32_icon_applied = False
        if self._app_icon_path and os.path.exists(self._app_icon_path):
            self.setWindowIcon(QIcon(self._app_icon_path))
            _apply_win32_window_icon(self, self._app_icon_path)

        self.config = app_config_mgr.config
        self.session = InspectionSession()
        self.worker: InspectionWorker | None = None

        # 图像状态与批量质检缓存
        self.current_img_path = ""
        self.original_cv_mat: np.ndarray | None = None
        self.active_cv_mat: np.ndarray | None = None
        self.is_image_cropped: bool = False

        # ---- ROI 裁剪状态 (全部以【原图坐标系】记录，按 slot_id 隔离) ----
        # slot_crop_rects: slot_id -> (x1, y1, x2, y2) 原图坐标系裁剪框
        # slot_crop_sizes: slot_id -> (原图宽, 原图高)，用于校验"整批统一裁剪"只作用于同尺寸图像
        self.slot_crop_rects: dict[str, tuple[int, int, int, int]] = {}
        self.slot_crop_sizes: dict[str, tuple[int, int]] = {}
        # 裁剪缓存文件 -> 原始图像路径 (仅用于状态栏/报告显示原始文件名)
        self.crop_file_to_orig: dict[str, str] = {}
        self.crop_cache_dir: str = ""
        self.batch_files: list[str] = []
        self.batch_slots: list[str] = []
        self.batch_results: dict[str, dict] = {}
        self.batch_review_overrides: dict[str, dict] = {}
        self.current_batch_index: int = -1
        self.is_auto_follow_inspection: bool = True
        self.current_inspecting_index: int = -1

        # 工程持久化、局部复测与报告版本状态
        self.current_project_path: str = ""
        self.project_work_dir: str = ""
        self.project_created_at: str = ""
        self.report_version: int = 0
        self.dirty_since_last_report: bool = False
        self.has_unsaved_project_changes: bool = False
        self.pending_retest_slots: set[str] = set()
        self.retest_notes: list[str] = []
        self.report_history: list[dict] = []

        self._setup_ui()
        self._load_stylesheet()
        self._connect_signals()
        # 🌟 启动时把持久化的视图模式同步到单选按钮 + 画布，
        # 否则会出现「按钮显示 全部细轮廓、画面却按 纯原图 不画任何标注」的错位假象
        self._sync_view_mode_from_config()
        self._apply_toolbar_responsive(self.width())

        # 应用级事件过滤：让 ← / → 在任何焦点控件下都能切图（见 eventFilter）
        _app_inst = QApplication.instance()
        if _app_inst is not None:
            _app_inst.installEventFilter(self)


        # 4. 后台静默预热深度学习模型 (预热 GPU/CPU，消除首次点击的冷启动等待)
        from PySide6.QtCore import QTimer
        QTimer.singleShot(200, self._start_background_model_preload)

    # ==============================================================
    # ================= 🌟 [UI 界面构建与布局] ======================
    # ==============================================================
    def _setup_ui(self):
        # 顶级容器 (给无边框窗体添加精致 1px 边框)
        root_container = QWidget(self)
        root_container.setObjectName("RootContainer")
        root_container.setStyleSheet("QWidget#RootContainer { background-color: #0b0f19; border: 1px solid #273449; }")
        root_layout = QVBoxLayout(root_container)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # 1. 现代化无边框自定义标题栏
        self.custom_titlebar = CustomTitleBar(self)
        root_layout.addWidget(self.custom_titlebar)

        # 2. 顶部视口控制与防遮挡模式工具条
        self._create_top_toolbar(root_layout)

        # 3. 核心中央画布与子组件
        self.canvas = ImageCanvasView(self)
        self.panel_param = ParamPanel(self.config, self)
        self.panel_control = ControlActionPanel(param_panel=self.panel_param, parent=self)
        self.panel_result = ResultSummaryPanel(self)
        self.panel_defect_table = DefectTablePanel(self)

        # 4. 主体左右三栏布局 (QSplitter)
        main_splitter = QSplitter(Qt.Orientation.Horizontal)
        main_splitter.setHandleWidth(2)

        # 4.1 左侧面板：质检任务与算法参数一体化排布
        left_scroll = QScrollArea()
        left_scroll.setObjectName("LeftScrollArea")
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QFrame.Shape.NoFrame)
        left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        left_container = QWidget()
        left_container.setObjectName("LeftScrollContainer")
        left_layout = QVBoxLayout(left_container)
        left_layout.setContentsMargins(6, 6, 6, 6)
        left_layout.setSpacing(0)

        left_layout.addWidget(self.panel_control, stretch=1)

        left_scroll.setWidget(left_container)
        left_scroll.setMinimumWidth(360)
        left_scroll.setMaximumWidth(500)

        # 4.2 中央视口画布与批量缩略图组合容器
        center_container = QWidget()
        center_container.setObjectName("CenterViewportContainer")
        center_layout = QVBoxLayout(center_container)
        center_layout.setContentsMargins(0, 0, 0, 0)
        center_layout.setSpacing(0)

        self.thumbnail_bar = BatchThumbnailBar(self)
        self.thumbnail_bar.hide()  # 默认单图模式下隐藏，批量目录载入后显现

        center_layout.addWidget(self.canvas, stretch=1)
        center_layout.addWidget(self.thumbnail_bar, stretch=0)

        # 4.3 右侧看板 (PASS/NG 状态大卡片 + 缺陷明细表)
        right_container = QWidget()
        right_layout = QVBoxLayout(right_container)
        right_layout.setContentsMargins(6, 6, 6, 6)
        right_layout.setSpacing(10)

        right_layout.addWidget(self.panel_result)
        right_layout.addWidget(self.panel_defect_table, stretch=1)
        right_container.setMinimumWidth(420)
        right_container.setMaximumWidth(560)

        # 将三部分装入 Splitter
        main_splitter.addWidget(left_scroll)
        main_splitter.addWidget(center_container)
        main_splitter.addWidget(right_container)

        # 优化宽度配比：左翼展开容纳全部控制参数 (370px)，中央视口居中舒展 (690px)，右侧面板舒展容纳表格 (400px)
        main_splitter.setStretchFactor(0, 0)
        main_splitter.setStretchFactor(1, 1)
        main_splitter.setStretchFactor(2, 0)
        main_splitter.setSizes([370, 650, 440])

        root_layout.addWidget(main_splitter, stretch=1)

        # 5. 底部状态栏与进度条
        self._create_status_bar(root_layout)

        # 统一全局交互控件鼠标悬停手型光标 (PointingHandCursor)
        for cls in (QPushButton, QComboBox, QSlider, QRadioButton):
            for w in self.findChildren(cls):
                w.setCursor(Qt.CursorShape.PointingHandCursor)

        self.setCentralWidget(root_container)

        # 安装 8 向平滑窗口缩放手柄与边缘捕获器
        self.resizer = FramelessResizer(self)
        self.resizer.attach(self)
        self.resizer.attach(root_container)

    def showEvent(self, event):
        super().showEvent(event)
        if not getattr(self, "_win32_icon_applied", False):
            self._win32_icon_applied = True
            if getattr(self, "_app_icon_path", ""):
                _apply_win32_window_icon(self, self._app_icon_path)

    def changeEvent(self, event):
        if event.type() == QEvent.Type.WindowStateChange:
            is_max = self.isMaximized()
            if hasattr(self, "custom_titlebar") and self.custom_titlebar:
                self.custom_titlebar.update_max_button(is_max)
            if hasattr(self, "size_grip") and self.size_grip:
                self.size_grip.setVisible(not is_max)
        super().changeEvent(event)

    def nativeEvent(self, eventType, message):
        if hasattr(self, "resizer") and self.resizer:
            max_btn = getattr(self.custom_titlebar, "btn_max", None) if hasattr(self, "custom_titlebar") else None
            handled, result = self.resizer.handle_native_event(eventType, message, max_btn=max_btn)
            if handled:
                return True, result
        return super().nativeEvent(eventType, message)

    def closeEvent(self, event):
        if getattr(self, "has_unsaved_project_changes", False) and (self.batch_results or self.batch_review_overrides):
            reply = QMessageBox.question(
                self,
                "保存质检工程",
                "当前批次有尚未保存的检测结果或人工复核记录。\n是否打包保存为 .bga 工程文件以便下次继续或迁移查看？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Yes,
            )
            if reply == QMessageBox.StandardButton.Cancel:
                event.ignore()
                return
            if reply == QMessageBox.StandardButton.Yes:
                if not self.save_project():
                    event.ignore()
                    return

        # 🌟 方案 C: 记忆保存窗口状态与尺寸
        try:
            is_max = self.isMaximized()
            self.config.window_maximized = is_max
            if not is_max:
                # 仅在非最大化常规窗口下记录具体长宽，避免全屏分辨率污染常规还原尺寸
                self.config.window_width = int(self.width())
                self.config.window_height = int(self.height())
            app_config_mgr.save()
        except Exception as e:
            print(f"[WARN] 记忆保存窗口状态失败: {e}")

        self._cleanup_project_work_dir()
        self._cleanup_crop_cache()
        if hasattr(self, "resizer") and self.resizer:
            self.resizer.cleanup()
        super().closeEvent(event)

    def _create_top_toolbar(self, parent_layout: QVBoxLayout):
        toolbar_frame = QFrame()
        toolbar_frame.setObjectName("TopToolbarFrame")
        toolbar_frame.setStyleSheet("""
            QFrame#TopToolbarFrame {
                background-color: #111726;
                border-bottom: 1px solid #1e293b;
                padding: 4px 8px;
            }
            QPushButton#BtnTool {
                background-color: #141d2d;
                border: 1px solid #243044;
                border-radius: 5px;
                padding: 5px 10px;
                font-family: "Microsoft YaHei", "Segoe UI", sans-serif;
                font-size: 11px;
                font-weight: 500;
                color: #cbd5e1;
            }
            QPushButton#BtnTool:hover {
                background-color: #1e293b;
                border: 1px solid #38bdf8;
                font-family: "Segoe UI", "Microsoft YaHei", sans-serif;
                font-size: 11px;
                font-weight: 500;
                color: #ffffff;
            }
        """)

        layout = QHBoxLayout(toolbar_frame)
        layout.setContentsMargins(10, 4, 10, 4)
        layout.setSpacing(12)
        # 供响应式布局 (_apply_toolbar_responsive) 访问
        self._toolbar_frame = toolbar_frame
        self._toolbar_layout = layout

        # 视图模式独立分段控制胶囊容器 (高对比深色卡片底座，绝不与顶栏背景混淆)
        self.view_mode_frame = QFrame()
        self.view_mode_frame.setObjectName("ViewModeFrame")
        view_layout = QHBoxLayout(self.view_mode_frame)
        view_layout.setContentsMargins(8, 2, 8, 2)
        view_layout.setSpacing(10)

        lbl_mode = QLabel("视图模式:")
        self.lbl_mode_prefix = lbl_mode
        view_layout.addWidget(lbl_mode)

        self.btn_view_outline = QRadioButton("全部细轮廓 (默认)")
        self.btn_view_outline.setChecked(True)
        self.btn_view_outline.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_view_outline.toggled.connect(lambda: self._on_view_mode_changed("all_outline"))

        self.btn_view_defect = QRadioButton("仅高亮缺陷")
        self.btn_view_defect.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_view_defect.toggled.connect(lambda: self._on_view_mode_changed("defect_only"))

        self.btn_view_raw = QRadioButton("纯原图")
        self.btn_view_raw.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_view_raw.toggled.connect(lambda: self._on_view_mode_changed("raw_image"))

        self.view_btn_group = QButtonGroup(self)
        self.view_btn_group.addButton(self.btn_view_outline)
        self.view_btn_group.addButton(self.btn_view_defect)
        self.view_btn_group.addButton(self.btn_view_raw)

        view_layout.addWidget(self.btn_view_outline)
        view_layout.addWidget(self.btn_view_defect)
        view_layout.addWidget(self.btn_view_raw)

        layout.addWidget(self.view_mode_frame)

        # 标注透明度调节 (保留在顶栏原本位置，支持滑块、键盘手输具体数值与加减步进微调)
        self.lbl_alpha = QLabel("| 标注透明度:")
        self.lbl_alpha.setStyleSheet("font-size: 11px; color: #94a3b8; margin-left: 6px;")
        layout.addWidget(self.lbl_alpha)

        self.slider_alpha = QSlider(Qt.Orientation.Horizontal)
        self.slider_alpha.setRange(10, 100)
        self.slider_alpha.setValue(int(self.config.overlay_alpha * 100))
        self.slider_alpha.setFixedWidth(75)
        self.slider_alpha.setCursor(Qt.CursorShape.PointingHandCursor)
        self.slider_alpha.valueChanged.connect(self._on_alpha_slider_changed)
        layout.addWidget(self.slider_alpha)

        self.spin_alpha = HorizontalNumericStepper(
            min_val=10.0, max_val=100.0, step=5.0, decimals=0, color_hex="#38bdf8"
        )
        self.spin_alpha.setValue(self.config.overlay_alpha * 100.0)
        self.spin_alpha.valueChanged.connect(self._on_alpha_spin_changed)
        layout.addWidget(self.spin_alpha)

        # 🌟 窄窗口折叠入口：视口辅助按钮收进「更多」下拉菜单，避免顶栏被挤压溢出/文字被裁切
        self.btn_more = QToolButton()
        self.btn_more.setText("更多")
        self.btn_more.setToolTip("更多视口操作 (窗口较窄时自动收起的按钮)")
        self.btn_more.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_more.setStyleSheet("""
            QToolButton {
                background-color: #141d2d;
                color: #cbd5e1;
                border: 1px solid #243044;
                border-radius: 4px;
                padding: 3px 6px 3px 8px;
                font-family: "Microsoft YaHei", "Segoe UI", sans-serif;
                font-size: 11px;
                font-weight: 500;
                min-height: 20px;
            }
            QToolButton:hover {
                background-color: #243044;
                border: 1px solid #38bdf8;
                color: #ffffff;
            }
        """)
        self._menu_more = QMenu(self.btn_more)
        self._menu_more.setStyleSheet(
            "QMenu { background-color: #141d2d; color: #cbd5e1; border: 1px solid #243044; padding: 4px; }"
            "QMenu::item { padding: 5px 22px 5px 14px; border-radius: 4px; font-size: 11px; }"
            "QMenu::item:selected { background-color: #1e293b; color: #ffffff; }"
        )
        self._menu_more.addAction("适应窗口").triggered.connect(lambda: self.canvas.fit_in_view())
        self._menu_more.addAction("1:1 原尺寸").triggered.connect(lambda: self.canvas.zoom_1to1())
        self._menu_more.addAction("放大 +").triggered.connect(lambda: self.canvas.zoom_in())
        self._menu_more.addAction("缩小 -").triggered.connect(lambda: self.canvas.zoom_out())
        self._menu_more.addSeparator()
        self._menu_more.addAction("恢复显示标注").triggered.connect(self._handle_restore_annotations)
        self.btn_more.setMenu(self._menu_more)
        self.btn_more.hide()
        layout.addWidget(self.btn_more)

        # 视口辅助控制分隔器
        self.lbl_sep = QLabel("|")
        self.lbl_sep.setStyleSheet("color: #475569; margin: 0 4px;")
        layout.addWidget(self.lbl_sep)

        # 视口辅助控制 (锁定文字字号/字重/边距，悬浮仅改背景色，彻底杜绝文字抖动跳跃)
        btn_tool_qss = """
            QPushButton {
                background-color: #141d2d;
                color: #cbd5e1;
                border: 1px solid #243044;
                border-radius: 4px;
                padding: 3px 8px;
                font-family: "Microsoft YaHei", "Segoe UI", sans-serif;
                font-size: 11px;
                font-weight: 500;
                min-height: 20px;
            }
            QPushButton:hover {
                background-color: #243044;
                color: #cbd5e1;
                border: 1px solid #243044;
                padding: 3px 8px;
                font-family: "Microsoft YaHei", "Segoe UI", sans-serif;
                font-size: 11px;
                font-weight: 500;
            }
            QPushButton:pressed {
                background-color: #0b1120;
                color: #cbd5e1;
                border: 1px solid #243044;
                padding: 3px 8px;
                font-family: "Microsoft YaHei", "Segoe UI", sans-serif;
                font-size: 11px;
                font-weight: 500;
            }
        """

        self.btn_fit = QPushButton("适应窗口")
        self.btn_fit.setObjectName("BtnTool")
        self.btn_fit.setStyleSheet(btn_tool_qss)
        self.btn_fit.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_fit.clicked.connect(lambda: self.canvas.fit_in_view())
        layout.addWidget(self.btn_fit)

        self.btn_1to1 = QPushButton("1:1 原尺寸")
        self.btn_1to1.setObjectName("BtnTool")
        self.btn_1to1.setStyleSheet(btn_tool_qss)
        self.btn_1to1.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_1to1.clicked.connect(lambda: self.canvas.zoom_1to1())
        layout.addWidget(self.btn_1to1)

        self.btn_zoom_in = QPushButton("放大 +")
        self.btn_zoom_in.setObjectName("BtnTool")
        self.btn_zoom_in.setStyleSheet(btn_tool_qss)
        self.btn_zoom_in.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_zoom_in.setToolTip("放大视口 (快捷键: 鼠标滚轮向上滚动)")
        self.btn_zoom_in.clicked.connect(lambda: self.canvas.zoom_in())
        layout.addWidget(self.btn_zoom_in)

        self.btn_zoom_out = QPushButton("缩小 -")
        self.btn_zoom_out.setObjectName("BtnTool")
        self.btn_zoom_out.setStyleSheet(btn_tool_qss)
        self.btn_zoom_out.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_zoom_out.setToolTip("缩小视口 (快捷键: 鼠标滚轮向下滚动)")
        self.btn_zoom_out.clicked.connect(lambda: self.canvas.zoom_out())
        layout.addWidget(self.btn_zoom_out)

        # 视口辅助控制分隔器
        self.lbl_sep2 = QLabel("|")
        self.lbl_sep2.setStyleSheet("color: #475569; margin: 0 4px;")
        layout.addWidget(self.lbl_sep2)

        # 一键恢复所有被隐藏标注的快捷按钮
        self.btn_restore_visible = QPushButton("恢复显示标注")
        self.btn_restore_visible.setObjectName("BtnTool")
        self.btn_restore_visible.setStyleSheet(btn_tool_qss)
        self.btn_restore_visible.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_restore_visible.setToolTip(
            "【一键恢复所有标注显示】\n"
            "• 功能: 恢复所有被临时隐藏/消隐的焊点与桥连缺陷标注\n"
            "• 快捷键: 键盘按 Esc 键亦可随时一键恢复全部显示\n"
            "• 说明: 双击焊球或 Alt+单击 可单独隐藏标注以透视底图，点击此按钮可全部复原"
        )
        self.btn_restore_visible.clicked.connect(self._handle_restore_annotations)
        layout.addWidget(self.btn_restore_visible)

        layout.addStretch()

        # 视口快捷操作指南 (精炼提示 + 悬停完整手势浮窗，彻底消除右侧边界截断)
        self.lbl_hint = QLabel("提示: 单击焊球定位明细 | 双击/Alt+点隐藏标注 | 空格对比原图 | Esc恢复")
        self.lbl_hint.setStyleSheet("font-size: 11px; color: #38bdf8; font-weight: 500; padding-right: 6px;")
        self.lbl_hint.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lbl_hint.setToolTip(
            "【视口核心快捷操作指南】\n"
            "• 鼠标滚轮 / 顶栏按钮: 缩放画面 (支持 0.1x ~ 10.0x)\n"
            "• 鼠标左键 / 右键按住拖拽: 自由平移画布\n"
            "• 空格键 (按住/松开): 极速闪现对比 X 光纯净原图\n"
            "• 鼠标左键单击任意焊球: 高亮显示定位准星并同步跳转右侧明细表对应行\n"
            "• 双击焊球 / Alt+左键单击: 独立切换该焊点标注隐藏/显示\n"
            "• 顶栏【恢复显示标注】或按 Esc 键: 一键恢复所有被隐藏的标注\n"
            "• 选中缺陷焊点按 R 键: 极速排除误检或恢复"
        )
        layout.addWidget(self.lbl_hint)

        parent_layout.addWidget(toolbar_frame)

    # ==============================================================
    # ================= 🌟 [顶栏响应式自适应] ======================
    # ==============================================================
    def _set_toolbar_tier(self, tier: str):
        """应用顶栏显示档位: "wide" 全量 / "mid" 收起提示 / "narrow" 折叠按钮+短语"""
        wide = tier == "wide"
        mid = tier in ("wide", "mid")

        # 1. 右侧快捷提示（占宽最大，优先收起）
        self.lbl_hint.setVisible(wide)

        # 2. 视口辅助按钮：常用缩放类始终保留，低频项在窄带折叠进「更多 ▾」
        for btn in (self.btn_fit, self.btn_zoom_in, self.btn_zoom_out):
            btn.setVisible(True)
        for btn in (self.btn_1to1, self.btn_restore_visible):
            btn.setVisible(mid)
        self.lbl_sep.setVisible(True)
        self.lbl_sep2.setVisible(mid)
        self.btn_more.setVisible(not mid)

        # 3. 文案长短自适应（窄带用短语，杜绝单选文字被裁切）
        self.lbl_mode_prefix.setVisible(mid)
        if mid:
            self.btn_view_outline.setText("全部细轮廓 (默认)")
            self.btn_view_defect.setText("仅高亮缺陷")
            self.btn_view_raw.setText("纯原图")
            self.lbl_alpha.setText("| 标注透明度:")
        else:
            self.btn_view_outline.setText("细轮廓")
            self.btn_view_defect.setText("高亮缺陷")
            self.btn_view_raw.setText("纯原图")
            self.lbl_alpha.setText("| 透明度:")

    def _apply_toolbar_responsive(self, width: int = None):
        """按当前宽度自动挑选最合适的顶栏档位：从最全开始逐级降级，直到放得下为止。"""
        if not hasattr(self, "btn_more"):
            return
        w = int(width if width is not None else self.width())
        for tier in ("wide", "mid", "narrow"):
            self._set_toolbar_tier(tier)
            # activate() 强制重算布局，否则 totalSizeHint 会返回上一档的缓存值
            self._toolbar_layout.activate()
            if self._toolbar_layout.totalSizeHint().width() <= w - 4:
                break

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_toolbar_responsive(event.size().width())


    def _create_status_bar(self, parent_layout: QVBoxLayout):
        status_frame = QFrame()
        status_frame.setObjectName("BottomStatusBar")
        status_frame.setStyleSheet("""
            QFrame#BottomStatusBar {
                background-color: #0b0f19;
                border-top: 1px solid #1e293b;
                padding: 4px 10px;
            }
        """)

        layout = QHBoxLayout(status_frame)
        layout.setContentsMargins(10, 2, 2, 2)
        layout.setSpacing(10)

        self.lbl_status_msg = QLabel("系统就绪: 请导入待检图片...")
        self.lbl_status_msg.setStyleSheet("color: #94a3b8; font-size: 11px;")
        layout.addWidget(self.lbl_status_msg, stretch=1)

        # 工程与报告版本常驻胶囊指示器
        self.lbl_project_badge = QLabel("未加载工程 | 报告: 未导出")
        self.lbl_project_badge.setStyleSheet(
            "color: #94a3b8; font-size: 11px; font-weight: 600; padding: 2px 8px; "
            "background-color: #161e31; border-radius: 4px; border: 1px solid #1e293b;"
        )
        self.lbl_project_badge.setToolTip("当前质检工程保存状态与报告版本 (Ctrl+S 保存 / Ctrl+Shift+S 另存为)")
        layout.addWidget(self.lbl_project_badge)

        # 硬件状态常驻胶囊指示器
        self.lbl_hw_badge = QLabel("硬件自适应中...")
        self.lbl_hw_badge.setStyleSheet("color: #10b981; font-size: 11px; font-weight: bold; padding: 2px 8px; background-color: #161e31; border-radius: 4px; border: 1px solid #1e293b;")
        self.lbl_hw_badge.setToolTip("计算硬件状态 (系统全自动智能感知调度)")
        layout.addWidget(self.lbl_hw_badge)

        self.lbl_zoom = QLabel("缩放: --%")
        self.lbl_zoom.setStyleSheet("color: #64748b; font-size: 11px; min-width: 70px;")
        layout.addWidget(self.lbl_zoom)

        # 批量进度条
        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedWidth(160)
        self.progress_bar.hide()
        layout.addWidget(self.progress_bar)

        # 6. 专属高灵敏右下角缩放手柄 (CornerGripWidget)
        self.size_grip = CornerGripWidget(self, status_frame)
        if self.isMaximized():
            self.size_grip.hide()
        layout.addWidget(self.size_grip, 0, Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight)

        parent_layout.addWidget(status_frame)

    def _load_stylesheet(self):
        # 兼容源码与打包冻结环境的多路径回退探测
        search_dirs = []
        if getattr(sys, "frozen", False):
            meipass = getattr(sys, "_MEIPASS", "")
            if meipass:
                search_dirs.append(os.path.join(meipass, "desktop_app", "ui", "styles"))
                search_dirs.append(os.path.join(meipass, "styles"))
            exe_dir = os.path.dirname(sys.executable)
            search_dirs.append(os.path.join(exe_dir, "styles"))
            search_dirs.append(os.path.join(exe_dir, "desktop_app", "ui", "styles"))
        search_dirs.append(os.path.join(os.path.dirname(__file__), "styles"))

        target_qss = None
        target_dir = None
        for d in search_dirs:
            candidate = os.path.join(d, "dark_industrial.qss")
            if os.path.exists(candidate):
                target_qss = candidate
                target_dir = d
                break

        if target_qss and os.path.exists(target_qss):
            try:
                with open(target_qss, "r", encoding="utf-8") as f:
                    content = f.read()
                    arrow_icon = os.path.join(target_dir, "arrow_down.png").replace("\\", "/")
                    content = content.replace("url(arrow_down.png)", f"url({arrow_icon})")
                    app_inst = QApplication.instance()
                    if app_inst:
                        app_inst.setStyleSheet(content)
                    self.setStyleSheet(content)
            except Exception as e:
                print(f"[WARN] 加载样式表异常: {e}")

    # ==============================================================
    # ================= 🌟 [信号槽事件绑定] =========================
    # ==============================================================
    def _connect_signals(self):
        # 视口与缩放联动
        self.canvas.sig_zoom_changed.connect(lambda z: self.lbl_zoom.setText(f"缩放: {int(z * 100)}%"))
        self.canvas.sig_ball_selected.connect(self.panel_defect_table.select_ball)
        self.canvas.sig_crop_confirmed.connect(self._handle_crop_confirmed)
        self.canvas.sig_crop_cancelled.connect(lambda: self.panel_control.show_crop_actions(False))

        # 批量图像胶卷选择与右键局部复测联动
        self.thumbnail_bar.sig_image_selected.connect(self._handle_user_selected_image)
        self.thumbnail_bar.sig_retest_requested.connect(self._handle_retest_single)
        self.thumbnail_bar.sig_replace_image_requested.connect(self._handle_replace_image)
        self.thumbnail_bar.sig_remove_image_requested.connect(self._handle_remove_image)
        self.thumbnail_bar.sig_retest_all_ng.connect(self._handle_retest_all_ng)
        self.thumbnail_bar.sig_batch_replace_requested.connect(self._handle_batch_replace_images)
        self.thumbnail_bar.sig_clear_all_requested.connect(self._handle_clear_batch)

        # 控制面板交互
        self.panel_control.sig_open_image.connect(self.load_image)
        self.panel_control.sig_open_folder.connect(self.load_folder)
        self.panel_control.sig_append_images.connect(self.append_images)
        self.panel_control.sig_save_project.connect(lambda: self.save_project(save_as=False))
        self.panel_control.sig_save_project_as.connect(lambda: self.save_project(save_as=True))
        self.panel_control.sig_open_project.connect(self.open_project)
        QShortcut(QKeySequence("Ctrl+S"), self, activated=lambda: self.save_project(save_as=False))
        QShortcut(QKeySequence("Ctrl+Shift+S"), self, activated=lambda: self.save_project(save_as=True))
        self.panel_control.sig_enter_crop.connect(self._handle_enter_crop)
        self.panel_control.sig_confirm_crop.connect(self.canvas.confirm_crop)
        self.panel_control.sig_cancel_crop.connect(self.canvas.cancel_crop)
        self.panel_control.sig_reset_image.connect(self._reset_to_original_image)
        self.panel_control.sig_supplement_toggled.connect(self._handle_supplement_toggled)
        self.panel_control.sig_batch_review_toggled.connect(self._handle_batch_review_toggled)
        self.panel_control.sig_start_inspection.connect(self.start_inspection)
        self.panel_control.sig_stop_inspection.connect(self.stop_inspection)
        self.panel_control.sig_export_pdf.connect(self.export_pdf)
        self.panel_control.sig_export_excel.connect(self.export_excel)

        # 参数面板动态重算与硬件联动
        self.panel_param.sig_threshold_changed.connect(self._handle_threshold_changed)
        self.panel_param.sig_alpha_synced.connect(self._sync_alpha_from_config)
        self.panel_param.sig_config_changed.connect(self._handle_model_config_changed)
        self.panel_param.sig_hardware_updated.connect(self._on_hardware_updated)
        self.panel_param._refresh_hardware_status()

        # 表格联动聚焦 (单击立即平移居中定位并显示超醒目金黄十字准星，若-1则取消；双击深度特写放大)
        self.panel_defect_table.sig_ball_selected.connect(
            lambda idx: self.canvas.highlight_ball(idx, zoom_to=True, min_zoom=1.2)
        )
        self.panel_defect_table.sig_ball_focus_requested.connect(
            lambda idx: self.canvas.highlight_ball(idx, zoom_to=True, min_zoom=1.8)
        )

        # 人工复核交互信号联动 (画布图元右键/快捷键R/表格操作按钮/表格右键)
        self.canvas.sig_ball_review_toggled.connect(self._handle_ball_review_toggled)
        self.canvas.sig_ball_review_mode.connect(self._handle_ball_review_mode)
        self.canvas.sig_bridge_review_toggled.connect(self._handle_bridge_review_toggled)
        self.canvas.sig_bridge_review_mode.connect(self._handle_bridge_review_mode)
        self.panel_defect_table.sig_ball_review_toggled.connect(self._handle_ball_review_toggled)
        self.panel_defect_table.sig_ball_review_mode.connect(self._handle_ball_review_mode)
        self.canvas.sig_annotations_restored.connect(lambda n: self._handle_restore_annotations())
        self.canvas.sig_supplement_point.connect(self._handle_supplement_point)
        self.canvas.sig_supplement_roi.connect(self._handle_supplement_roi)
        self.canvas.sig_supplement_cancelled.connect(lambda: self.panel_control.set_supplement_active(False))
        self.canvas.sig_batch_review_point.connect(self._handle_batch_review_point)
        self.canvas.sig_batch_review_roi.connect(self._handle_batch_review_roi)
        self.canvas.sig_batch_review_cancelled.connect(self._handle_batch_review_cancelled)


    def _on_hardware_updated(self, text: str, color: str):
        """同步硬件感知状态至底部状态栏常驻指示器"""
        if hasattr(self, "lbl_hw_badge"):
            self.lbl_hw_badge.setText(text)
            self.lbl_hw_badge.setStyleSheet(
                f"color: {color}; font-size: 11px; font-weight: bold; padding: 2px 8px; "
                f"background-color: #161e31; border-radius: 4px; border: 1px solid #1e293b;"
            )

    # ==============================================================
    # ================= 🌟 [业务功能实现] ===========================
    # ==============================================================
    def _current_slot_id(self) -> str:
        if 0 <= self.current_batch_index < len(self.batch_slots):
            return self.batch_slots[self.current_batch_index]
        return ""

    def _index_of_slot(self, slot_id: str) -> int:
        if slot_id and slot_id in self.batch_slots:
            return self.batch_slots.index(slot_id)
        return -1

    def _refresh_project_status_badge(self):
        """刷新底部状态栏的工程保存状态与报告版本胶囊"""
        if not hasattr(self, "lbl_project_badge"):
            return
        if not self.batch_files:
            self.lbl_project_badge.setText("未加载工程 | 报告: 未导出")
            self.lbl_project_badge.setStyleSheet(
                "color: #94a3b8; font-size: 11px; font-weight: 600; padding: 2px 8px; "
                "background-color: #161e31; border-radius: 4px; border: 1px solid #1e293b;"
            )
            return

        proj_name = os.path.basename(self.current_project_path) if self.current_project_path else "临时批次"
        dirty_mark = "*" if self.has_unsaved_project_changes else ""
        if self.report_version > 0:
            ver_txt = f"v{self.report_version}.0"
            if self.dirty_since_last_report:
                ver_txt += f" (已复测·待出 v{self.report_version + 1}.0)"
                color = "#fbbf24"
            else:
                color = "#34d399"
        else:
            ver_txt = "未导出"
            color = "#38bdf8" if self.batch_results else "#94a3b8"

        self.lbl_project_badge.setText(f"工程: {proj_name}{dirty_mark} | 报告: {ver_txt}")
        self.lbl_project_badge.setStyleSheet(
            f"color: {color}; font-size: 11px; font-weight: 600; padding: 2px 8px; "
            "background-color: #161e31; border-radius: 4px; border: 1px solid #1e293b;"
        )

    def _reset_project_state(self):
        """切换全新单图/目录时重置工程持久化与报告版本状态"""
        self._cleanup_project_work_dir()
        self.current_project_path = ""
        self.project_created_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.report_version = 0
        self.dirty_since_last_report = False
        self.has_unsaved_project_changes = False
        self.pending_retest_slots.clear()
        self.retest_notes.clear()
        self.report_history.clear()
        self._refresh_project_status_badge()

    def _cleanup_project_work_dir(self):
        if getattr(self, "project_work_dir", "") and os.path.isdir(self.project_work_dir):
            try:
                shutil.rmtree(self.project_work_dir, ignore_errors=True)
            except Exception:
                pass
        self.project_work_dir = ""

    def load_image(self, file_path: str):
        """加载单张 X-Ray 图像"""
        if not os.path.exists(file_path):
            QMessageBox.warning(self, "错误", f"图片不存在: {file_path}")
            return

        mat = load_image_unicode(file_path)
        if mat is None:
            QMessageBox.critical(self, "读取失败", f"无法解析图像文件: {file_path}")
            return

        self._reset_project_state()
        self.batch_files = [file_path]
        self.batch_slots = [new_slot_id()]
        self.batch_results.clear()
        self.batch_review_overrides.clear()
        self._cleanup_crop_cache()
        self.is_image_cropped = False
        self.current_batch_index = 0
        self.thumbnail_bar.clear()
        self.thumbnail_bar.hide()

        self.current_img_path = file_path
        self.original_cv_mat = mat.copy()
        self.active_cv_mat = mat.copy()

        self.canvas.set_image_mat(self.active_cv_mat)
        h, w = mat.shape[:2]
        self.panel_control.set_current_filename(os.path.basename(file_path), width=w, height=h)
        self.panel_control.btn_reset_img.hide()
        self.panel_control.show_crop_actions(False)

        # 清空上一张的统计与明细
        self.session = InspectionSession()
        self.panel_result.update_summary(self.session.get_summary_stats())
        self.panel_defect_table.load_data([])
        self.panel_control.set_dirty_state(False)
        self.lbl_status_msg.setText(f"已加载单张图片: {os.path.basename(file_path)} ({w} x {h} px)")

    def load_folder(self, folder_path: str):
        """导入整个文件夹进行批量质检"""
        exts = (".jpg", ".jpeg", ".png", ".bmp", ".tif")
        all_files = [
            os.path.join(folder_path, f)
            for f in sorted(os.listdir(folder_path))
            if f.lower().endswith(exts)
        ]
        if not all_files:
            QMessageBox.information(self, "提示", "所选目录中未找到支持的图像文件")
            return

        self._reset_project_state()
        self.current_folder_name = os.path.basename(os.path.abspath(folder_path))
        self.batch_files = all_files
        self.batch_slots = [new_slot_id() for _ in all_files]
        self.batch_results.clear()
        self.batch_review_overrides.clear()

        self._cleanup_crop_cache()
        self.is_image_cropped = False
        self.thumbnail_bar.show()
        self.thumbnail_bar.load_images(self.batch_files)
        self.navigate_to_image(0)
        self.lbl_status_msg.setText(f"已就绪批量检测队列: 共 {len(all_files)} 张图像 (支持点击胶卷或键盘 ← / → 快速切图)")

    def _restore_thumbnail_statuses(self):
        """按 slot_id 回填胶卷卡片状态（PASS / NG / 复核 / 待复测 / 待检）"""
        if not hasattr(self, "thumbnail_bar"):
            return
        for idx, (fp, sid) in enumerate(zip(self.batch_files, self.batch_slots)):
            if idx >= len(self.thumbnail_bar.cards):
                break
            if sid in self.pending_retest_slots:
                self.thumbnail_bar.set_item_status(idx, "RETEST")
                continue
            res = self.batch_results.get(sid)
            if res is None:
                continue
            try:
                tmp = InspectionSession()
                tmp.load_from_pipeline_result(
                    image_path=fp,
                    raw_mat=None,
                    result=res,
                    ng_void_thresh=self.config.ng_void_threshold,
                    undersize_thresh=self.config.undersize_threshold,
                )
                rev = self.batch_review_overrides.get(sid, {})
                if rev:
                    self._apply_cached_reviews(tmp, rev)
                    tmp.re_evaluate(self.config.ng_void_threshold, self.config.undersize_threshold)
                self.thumbnail_bar.set_item_status(idx, tmp.board_status)
            except Exception:
                # 状态回填失败不影响队列本身，卡片保持"待检"外观
                pass

    def append_images(self, file_paths: list[str]):
        """向当前批次队列追加新图像（保留已有检测结果与人工复核状态）

        支持两种入口：
        1. 单图模式（未打开胶卷栏）→ 追加后自动升级为批次队列并显示缩略图胶卷；
        2. 批次模式 → 直接接在当前胶卷末尾，已有板卡的结果与复核状态完整保留。
        """
        if not file_paths:
            return

        # 尚未载入任何图像时，第一张按"打开单图"处理，其余继续追加
        if not self.batch_files:
            self.load_image(file_paths[0])
            file_paths = file_paths[1:]
            if not file_paths:
                return

        valid_new = []
        for fp in file_paths:
            if not os.path.isfile(fp):
                continue
            if any(_same_file_path(fp, existing) for existing in self.batch_files):
                continue
            valid_new.append(fp)

        if not valid_new:
            QMessageBox.information(self, "提示", "所选图像已存在于当前批次中或文件无效")
            return

        for fp in valid_new:
            # 新增板卡只入队并标为待检：不再写入 pending_retest_slots，
            # 否则卡片会被渲染成"待复测"，与真实语义（从未检测过）不符。
            # 检测范围判定依赖 "sid not in batch_results"，新增图天然属于待检项。
            sid = new_slot_id()
            self.batch_files.append(fp)
            self.batch_slots.append(sid)
            if self.report_version > 0:
                self.retest_notes.append(f"新增板卡: {os.path.basename(fp)}")

        self.has_unsaved_project_changes = True

        # 同步胶卷：条带与批次文件数量不一致（刚由单图模式升级、或历史遗留卡片）时整体重建，
        # 否则只做增量追加，避免新旧索引错位导致点击缩略图跳到别的板卡。
        expected_old = len(self.batch_files) - len(valid_new)
        if expected_old > 0 and len(self.thumbnail_bar.cards) == expected_old:
            self.thumbnail_bar.append_images(valid_new)
        else:
            self.thumbnail_bar.load_images(self.batch_files)
            self._restore_thumbnail_statuses()

        self.thumbnail_bar.show()
        if 0 <= self.current_batch_index < len(self.batch_files):
            self.thumbnail_bar.set_current_index(self.current_batch_index, scroll_to=False)

        self._refresh_project_status_badge()
        self.lbl_status_msg.setText(
            f"已追加 {len(valid_new)} 张图像至批次队列（共 {len(self.batch_files)} 张），点击【开始执行质检任务】可仅检测新增图像"
        )

    def _build_config_snapshot(self) -> dict:
        return {
            "ng_void_threshold": float(self.config.ng_void_threshold),
            "undersize_threshold": float(self.config.undersize_threshold),
            "inspection_mode": str(self.config.inspection_mode),
            "conf_threshold": float(self.config.conf_threshold),
            "view_mode": str(self.config.view_mode),
            "overlay_alpha": float(self.config.overlay_alpha),
            "product_name": self.panel_control.get_product_name() if hasattr(self, "panel_control") else "",
            "customer_name": self.panel_control.get_customer_name() if hasattr(self, "panel_control") else "",
            "batch_no": self.panel_control.get_batch_no() if hasattr(self, "panel_control") else "",
            "product_no": self.panel_control.get_product_no() if hasattr(self, "panel_control") else "",
        }

    def _collect_cropped_mats(self) -> dict:
        """收集所有已裁剪槽位的裁剪后图像矩阵，供工程归档写入（保证结果坐标与图像几何一致）"""
        mats: dict[str, np.ndarray] = {}
        for idx, sid in enumerate(self.batch_slots):
            rect = self._crop_rect_of_slot(sid)
            if not rect or idx >= len(self.batch_files):
                continue
            fp = self.batch_files[idx]
            if idx == self.current_batch_index and self.is_image_cropped and self.active_cv_mat is not None:
                mats[sid] = self.active_cv_mat
                continue
            orig = load_image_unicode(fp)
            if orig is None:
                continue
            h, w = orig.shape[:2]
            if self._crop_rect_fit_image(sid, w, h) is None:
                continue
            mats[sid] = crop_image_rect(orig, rect)
        return mats

    def save_project(self, save_as: bool = False) -> bool:
        """保存当前批次全部原图、检测结果、人工复核与报告版本为自包含 .bga 工程文件"""
        if not self.batch_files:
            QMessageBox.information(self, "提示", "当前没有可保存的图像或质检数据")
            return False

        save_path = "" if save_as else self.current_project_path
        if not save_path:
            default_base = (
                (self.panel_control.get_product_name() if hasattr(self, "panel_control") else "")
                or getattr(self, "current_folder_name", "")
                or (os.path.splitext(os.path.basename(self.current_img_path))[0] if self.current_img_path else "BGA质检工程")
            )
            now_tag = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            default_name = f"{default_base}_{now_tag}{ARCHIVE_EXT}"
            save_path, _ = QFileDialog.getSaveFileName(
                self,
                "保存 BGA 质检工程包 (可跨电脑迁移/下次继续审核)",
                default_name,
                f"BGA 质检工程 (*{ARCHIVE_EXT})"
            )
            if not save_path:
                return False

        # 确保当前视口的最新复核状态已写入缓存
        if self.session and self.session.solder_records and self.current_img_path:
            self._sync_review_ui_and_cache()

        project_state = {
            "project_name": (self.panel_control.get_product_name() if hasattr(self, "panel_control") else "") or getattr(self, "current_folder_name", ""),
            "created_at": self.project_created_at or datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "report_version": self.report_version,
            "dirty_since_last_report": self.dirty_since_last_report,
            "pending_retest_slots": list(self.pending_retest_slots),
            "retest_notes": list(self.retest_notes),
            "report_history": list(self.report_history),
        }

        try:
            saved_path = save_project_archive(
                archive_path=save_path,
                batch_files=self.batch_files,
                batch_slots=self.batch_slots,
                batch_results=self.batch_results,
                batch_review_overrides=self.batch_review_overrides,
                project_state=project_state,
                config_snapshot=self._build_config_snapshot(),
                cropped_mats=self._collect_cropped_mats(),
                active_cropped_mat=self.active_cv_mat if self.is_image_cropped else None,
                active_cropped_slot_id=self._current_slot_id() if self.is_image_cropped else "",
                active_cropped_path=self.current_img_path if self.is_image_cropped else "",
            )
            self.current_project_path = saved_path
            self.has_unsaved_project_changes = False
            self._refresh_project_status_badge()
            ver_info = f" | 当前报告版本: v{self.report_version}.0" if self.report_version > 0 else ""
            self.lbl_status_msg.setText(f"工程已保存: {os.path.basename(saved_path)}{ver_info}")
            return True
        except Exception as e:
            QMessageBox.critical(self, "保存失败", f"保存质检工程包失败: {e}")
            return False

    def open_project(self, archive_path: str):
        """打开 .bga 工程包，完整恢复原图、检测结果、人工复核与报告版本"""
        try:
            loaded = load_project_archive(archive_path)
        except Exception as e:
            QMessageBox.critical(self, "打开工程失败", f"无法解析 BGA 工程文件:\n{e}")
            return

        if not loaded["batch_files"]:
            QMessageBox.warning(self, "打开工程失败", "工程文件中未包含有效图像")
            return

        self._cleanup_project_work_dir()
        self.project_work_dir = loaded["work_dir"]
        self.current_project_path = archive_path
        self._cleanup_crop_cache()
        self.is_image_cropped = False

        pstate = loaded["project_state"]
        self.project_created_at = pstate.get("created_at", "")
        self.report_version = int(pstate.get("report_version", 0))
        self.dirty_since_last_report = bool(pstate.get("dirty_since_last_report", False))
        self.pending_retest_slots = set(pstate.get("pending_retest_slots") or [])
        self.retest_notes = list(pstate.get("retest_notes") or [])
        self.report_history = list(pstate.get("report_history") or [])
        self.has_unsaved_project_changes = False

        snap = loaded.get("config_snapshot") or {}
        if "ng_void_threshold" in snap:
            self.config.ng_void_threshold = float(snap["ng_void_threshold"])
        if "undersize_threshold" in snap:
            self.config.undersize_threshold = float(snap["undersize_threshold"])
        if "inspection_mode" in snap:
            self.config.inspection_mode = str(snap["inspection_mode"])
        if "conf_threshold" in snap:
            self.config.conf_threshold = float(snap["conf_threshold"])
        if "product_name" in snap and hasattr(self, "panel_control"):
            self.panel_control.edit_product_name.setText(str(snap["product_name"]))
        if hasattr(self, "panel_control"):
            self.panel_control.set_report_meta({
                "customer_name": snap.get("customer_name", ""),
                "batch_no": snap.get("batch_no", ""),
                "product_no": snap.get("product_no", ""),
            })
        if hasattr(self, "panel_param") and hasattr(self.panel_param, "sync_from_config"):
            self.panel_param.sync_from_config()

        self.current_folder_name = pstate.get("project_name") or os.path.splitext(os.path.basename(archive_path))[0]
        self.batch_files = loaded["batch_files"]
        self.batch_slots = loaded["batch_slots"]
        self.batch_results = loaded["batch_results"]
        self.batch_review_overrides = loaded["batch_review_overrides"]

        if len(self.batch_files) > 1:
            self.thumbnail_bar.load_images(self.batch_files)
            # 恢复每张卡片的状态（PASS / NG / 复核 / 待复测 / 待检）
            self._restore_thumbnail_statuses()
            self.thumbnail_bar.show()
        else:
            self.thumbnail_bar.clear()
            self.thumbnail_bar.hide()

        self.navigate_to_image(0)
        self._refresh_project_status_badge()
        ver_str = f"v{self.report_version}.0" if self.report_version > 0 else "未出报告"
        self.lbl_status_msg.setText(
            f"已打开工程: {os.path.basename(archive_path)} | 共 {len(self.batch_files)} 张 | 已检 {len(self.batch_results)} 张 | 报告版本: {ver_str}"
        )

    def _handle_retest_single(self, index: int):
        """右键菜单：仅对单张板卡执行局部复测"""
        if not (0 <= index < len(self.batch_files)):
            return
        target_path = self._input_path_for_index(index)
        sid = self.batch_slots[index]
        self.navigate_to_image(index)
        self.pending_retest_slots.add(sid)
        self.thumbnail_bar.set_item_status(index, "RETEST")
        self._run_inspection_queue([target_path], slot_ids=[sid], start_index=index)

    def _handle_replace_image(self, index: int):
        """右键菜单：替换指定板卡图像并分配新槽位ID彻底隔离旧数据，可选立即重测"""
        if not (0 <= index < len(self.batch_files)):
            return
        old_path = self.batch_files[index]
        old_sid = self.batch_slots[index]
        new_path, _ = QFileDialog.getOpenFileName(
            self,
            f"替换板卡 [{os.path.basename(old_path)}] 的图像",
            os.path.dirname(old_path),
            "图像文件 (*.jpg *.jpeg *.png *.bmp *.tif);;所有文件 (*.*)"
        )
        if not new_path or not os.path.isfile(new_path):
            return

        # 清理旧槽位的结果与人工复核记录（含裁剪记录），并分配全新槽位 ID，彻底杜绝同名/同路径文件串台
        self.batch_results.pop(old_sid, None)
        self.batch_review_overrides.pop(old_sid, None)
        self.slot_crop_rects.pop(old_sid, None)
        self.slot_crop_sizes.pop(old_sid, None)
        self.pending_retest_slots.discard(old_sid)

        new_sid = new_slot_id()
        self.batch_slots[index] = new_sid
        self.batch_files[index] = new_path
        self.pending_retest_slots.add(new_sid)
        if self.report_version > 0:
            self.retest_notes.append(f"替换重测: {os.path.basename(old_path)} -> {os.path.basename(new_path)}")
        self.has_unsaved_project_changes = True
        self._refresh_project_status_badge()

        self.thumbnail_bar.replace_image(index, new_path)
        self.navigate_to_image(index)

        reply = QMessageBox.question(
            self,
            "立即复测",
            f"已替换板卡图像为 {os.path.basename(new_path)}。\n是否立即对这张新图像执行检测？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._run_inspection_queue([new_path], slot_ids=[new_sid], start_index=index)
        else:
            self.lbl_status_msg.setText(f"已替换 {os.path.basename(new_path)}（待复测），点击【开始执行质检任务】可只测待检图像")

    def _handle_remove_image(self, index: int):
        """右键菜单：从当前批次移除指定板卡"""
        if not (0 <= index < len(self.batch_files)):
            return
        if len(self.batch_files) <= 1:
            QMessageBox.information(self, "提示", "批次中至少需要保留 1 张图像")
            return
        target_path = self.batch_files[index]
        reply = QMessageBox.question(
            self,
            "确认移除",
            f"确定要从当前批次移除 {os.path.basename(target_path)} 吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self.batch_files.pop(index)
        sid = self.batch_slots.pop(index)
        self.batch_results.pop(sid, None)
        self.batch_review_overrides.pop(sid, None)
        self.slot_crop_rects.pop(sid, None)
        self.slot_crop_sizes.pop(sid, None)
        self.pending_retest_slots.discard(sid)

        if self.report_version > 0:
            self.dirty_since_last_report = True
            self.retest_notes.append(f"移除板卡: {os.path.basename(target_path)}")
        self.has_unsaved_project_changes = True
        self._refresh_project_status_badge()

        self.thumbnail_bar.remove_image(index)
        next_idx = min(index, len(self.batch_files) - 1)
        self.navigate_to_image(next_idx)
        self._refresh_project_status_badge()

    def _handle_clear_batch(self):
        """一键清空当前批次全部已选图像，回到可重新选图/选目录的空状态"""
        if not self.batch_files:
            self.lbl_status_msg.setText("当前没有已加载图像，可直接打开单张图片或批量检测目录")
            return
        if self.worker and self.worker.isRunning():
            QMessageBox.information(self, "提示", "质检任务正在执行，请先点击【终止任务】后再清空图像")
            return

        need_confirm = bool(self.batch_results) or self.has_unsaved_project_changes
        if need_confirm:
            reply = QMessageBox.question(
                self,
                "清空图像",
                f"确定清空当前批次队列中的全部 {len(self.batch_files)} 张图像吗？\n"
                "已检测结果、人工复核记录与待复测标记将一并清除"
                + ("，且当前工程有未保存的改动。" if self.has_unsaved_project_changes else "。"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        # 1. 工程与报告状态复位 (同时清理解包出来的临时工作目录)
        self._reset_project_state()

        # 2. 队列与缓存复位
        self.batch_files.clear()
        self.batch_slots.clear()
        self.batch_results.clear()
        self.batch_review_overrides.clear()
        self._cleanup_crop_cache()
        self.pending_retest_slots.clear()
        self.retest_notes.clear()
        self.report_history.clear()
        self.current_batch_index = -1
        self.current_folder_name = ""

        # 3. 视口与图像状态复位
        self.current_img_path = ""
        self.original_cv_mat = None
        self.active_cv_mat = None
        self.is_image_cropped = False
        self.canvas.set_image_mat(None)
        self.panel_control.set_current_filename("(未加载)")
        self.panel_control.btn_reset_img.hide()
        self.panel_control.show_crop_actions(False)

        # 4. 看板与明细复位
        self.session = InspectionSession()
        self.panel_result.update_summary(self.session.get_summary_stats())
        self.panel_defect_table.load_data([])
        self.panel_control.set_dirty_state(False)

        # 5. 胶卷栏复位并收起
        self.thumbnail_bar.clear()
        self.thumbnail_bar.hide()

        self._refresh_project_status_badge()
        self.lbl_status_msg.setText("已清空全部图像，请重新选择单张图片、批量目录或追加图像")

    def _handle_retest_all_ng(self):
        """一键复测当前批次中所有判定为 NG 的板卡"""
        if not self.batch_files:
            return
        ng_pairs = []
        for idx, (fp, sid) in enumerate(zip(self.batch_files, self.batch_slots)):
            if idx < len(self.thumbnail_bar.cards) and self.thumbnail_bar.cards[idx].status == "NG":
                ng_pairs.append((idx, fp, sid))

        if not ng_pairs:
            QMessageBox.information(self, "提示", "当前批次中没有判定为 NG 的板卡")
            return

        reply = QMessageBox.question(
            self,
            "复测 NG 板卡",
            f"检测到当前共有 {len(ng_pairs)} 张 NG 板卡。\n是否仅对这 {len(ng_pairs)} 张板卡重新执行检测？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        for idx, _, sid in ng_pairs:
            self.pending_retest_slots.add(sid)
            self.thumbnail_bar.set_item_status(idx, "RETEST")
        self._refresh_project_status_badge()
        self._run_inspection_queue(
            [self._input_path_for_index(p[0]) for p in ng_pairs],
            slot_ids=[p[2] for p in ng_pairs],
            start_index=ng_pairs[0][0],
        )

    def _handle_batch_replace_images(self):
        """选择返修图像文件夹，按文件名自动匹配替换当前批次对应板卡并设为待复测"""
        if not self.batch_files:
            return
        folder = QFileDialog.getExistingDirectory(self, "选择包含返修后图像的文件夹 (按文件名自动匹配替换)")
        if not folder:
            return

        exts = (".jpg", ".jpeg", ".png", ".bmp", ".tif")
        repaired_map: dict[str, str] = {}
        for f in os.listdir(folder):
            if f.lower().endswith(exts):
                repaired_map[f.lower()] = os.path.join(folder, f)

        if not repaired_map:
            QMessageBox.information(self, "提示", "所选文件夹中未找到支持的图像文件")
            return

        matched_indices: list[tuple[int, str]] = []
        for idx, fp in enumerate(self.batch_files):
            bname = os.path.basename(fp).lower()
            if bname in repaired_map:
                matched_indices.append((idx, repaired_map[bname]))

        if not matched_indices:
            QMessageBox.information(self, "提示", "返修文件夹中没有与当前批次文件名匹配的图像")
            return

        reply = QMessageBox.question(
            self,
            "确认批量替换",
            f"在所选文件夹中匹配到 {len(matched_indices)} 张同名板卡图像。\n"
            "替换后将清除这几张板卡的旧结果并标记为【待复测】，其余板卡保留不变。\n\n是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        for idx, new_path in matched_indices:
            old_sid = self.batch_slots[idx]
            self.batch_results.pop(old_sid, None)
            self.batch_review_overrides.pop(old_sid, None)
            self.slot_crop_rects.pop(old_sid, None)
            self.slot_crop_sizes.pop(old_sid, None)
            self.pending_retest_slots.discard(old_sid)

            new_sid = new_slot_id()
            self.batch_slots[idx] = new_sid
            self.batch_files[idx] = new_path
            self.pending_retest_slots.add(new_sid)
            if self.report_version > 0:
                self.retest_notes.append(f"批量替换返修: {os.path.basename(new_path)}")
            self.thumbnail_bar.replace_image(idx, new_path)

        self.has_unsaved_project_changes = True
        self._refresh_project_status_badge()
        self.navigate_to_image(matched_indices[0][0])
        self._refresh_project_status_badge()
        self.lbl_status_msg.setText(
            f"已批量替换 {len(matched_indices)} 张返修图像（已标为待复测），点击【开始执行质检任务】即可局部检测"
        )

    def navigate_to_image(self, index: int, during_inspection: bool = False):
        """平滑切换至指定序号的工件图像及检测结果（自动套用该板卡已登记的裁剪区域）"""
        if index < 0 or index >= len(self.batch_files):
            return

        prev_index = self.current_batch_index
        prev_path = self.current_img_path
        same_slot = (
            prev_index == index
            and prev_path
            and _same_file_path(prev_path, self.batch_files[index])
            and self.original_cv_mat is not None
        )

        self.current_batch_index = index
        target_path = self.batch_files[index]
        self.current_img_path = target_path
        cur_sid = self.batch_slots[index] if index < len(self.batch_slots) else ""

        if same_slot:
            # 同一张图（例如质检开始时自动跟随到当前正在质检的板卡）：
            # 不重新解码、不重设底图，避免裁剪状态被冲掉、也避免标注被清空后闪一下
            mat = self.original_cv_mat
        else:
            mat = load_image_unicode(target_path)
            if mat is None:
                return
            self.original_cv_mat = mat.copy()
            self.active_cv_mat = mat.copy()

        # 套用该槽位登记的裁剪框（裁剪框以原图坐标系存储）
        h, w = mat.shape[:2]
        crop_rect = self._crop_rect_fit_image(cur_sid, w, h)
        if crop_rect:
            self.active_cv_mat = crop_image_rect(self.original_cv_mat, crop_rect)
            self.is_image_cropped = True
            ch, cw = self.active_cv_mat.shape[:2]
        else:
            self.active_cv_mat = self.original_cv_mat.copy()
            self.is_image_cropped = False
            cw, ch = w, h

        if self.is_image_cropped:
            self.panel_control.set_current_filename(
                f"{os.path.basename(target_path)} (已裁剪)", width=cw, height=ch
            )
            self.panel_control.btn_reset_img.show()
        else:
            self.panel_control.set_current_filename(os.path.basename(target_path), width=w, height=h)
            self.panel_control.btn_reset_img.hide()
        self.panel_control.show_crop_actions(False)

        # 设置底图 (Canvas 会自动触发 fit_in_view，无滚动条舒展全屏)
        if not same_slot:
            self.canvas.set_image_mat(self.active_cv_mat)

        # 判断该图像槽位是否已有检测结果（严格按 slot_id 匹配，彻底隔离同名/同路径文件）
        matched_result = self.batch_results.get(cur_sid)

        if matched_result is not None:
            self.session.load_from_pipeline_result(
                image_path=target_path,
                raw_mat=self.active_cv_mat,
                result=matched_result,
                ng_void_thresh=self.config.ng_void_threshold,
                undersize_thresh=self.config.undersize_threshold,
            )
            self.session.elapsed_ms = matched_result.get("elapsed_ms", 0.0)

            # 恢复当前工件历史人工复核记录 (严格按 slot_id 匹配)
            cached_rev = self.batch_review_overrides.get(cur_sid, {})
            if cached_rev:
                self._apply_cached_reviews(self.session, cached_rev)
                self.session.re_evaluate(self.config.ng_void_threshold, self.config.undersize_threshold)

            # 视口加载矢量标注
            self.canvas.load_inspection_overlay(
                records=self.session.solder_records,
                bridge_defects=self.session.bridge_defects,
                view_mode=self.config.view_mode,
                alpha=self.config.overlay_alpha,
            )
            # 刷新看板与明细表格
            self.panel_result.update_summary(self.session.get_summary_stats())
            self.panel_defect_table.load_data(self.session.solder_records)
            # 保证该卡片状态与 session.board_status 保持严格一致
            self.thumbnail_bar.set_item_status(index, self.session.board_status)

        else:
            # 尚未检测完成（待检状态或质检进行中尚未出结果）
            self.session = InspectionSession()
            self.panel_result.update_summary(self.session.get_summary_stats())
            self.panel_defect_table.load_data([])

        self.thumbnail_bar.set_current_index(index, scroll_to=True)
        if not during_inspection:
            if self.worker and self.worker.isRunning():
                self.lbl_status_msg.setText(
                    f"已锁定浏览 [{index + 1}/{len(self.batch_files)}]: {os.path.basename(target_path)} (后台批量质检运行中)"
                )
            else:
                self.lbl_status_msg.setText(f"已切换图像 [{index + 1}/{len(self.batch_files)}]: {os.path.basename(target_path)}")

    def _handle_user_selected_image(self, index: int):
        """处理用户在胶卷栏中手动点击卡片切图 (用户主动切图即锁定视口，不再自动跳转)"""
        if self.worker and self.worker.isRunning():
            # 若用户主动点击的是当前正处于 inspecting 状态的卡片，恢复跟随；否则锁定在用户所选工件上，绝不自动切走
            self.is_auto_follow_inspection = (index == self.current_inspecting_index)
        self.navigate_to_image(index, during_inspection=False)

    def keyPressEvent(self, event: QKeyEvent):
        """全局键盘切图快捷键支持 (← 上一张, → 下一张, Esc 恢复隐藏标注)"""
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            delta = -1 if event.key() == Qt.Key.Key_Left else 1
            if self._switch_image_by_delta(delta):
                event.accept()
                return
        elif event.key() == Qt.Key.Key_Escape:
            self._handle_restore_annotations()
            event.accept()
            return
        super().keyPressEvent(event)

    # ==============================================================
    # ========== 🌟 [方向键全局切图: 应用级事件过滤] ================
    # ==============================================================
    # 之前只在主窗口/画布的 keyPressEvent 里处理 ← / →，实际焦点常落在
    # 视图模式 QRadioButton（同一按钮组内方向键会被消费）或表格/滚动区上，
    # 事件根本传不到窗口，表现为"按左右键不切图"。
    # 改为在 QApplication 层拦截，仅让文本输入类控件保留原生光标移动能力。
    def _arrow_key_blocked_widget_types(self) -> tuple:
        return (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox, QComboBox, QAbstractSlider)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            if self._can_intercept_arrow_key():
                delta = -1 if event.key() == Qt.Key.Key_Left else 1
                if self._switch_image_by_delta(delta):
                    event.accept()
                    return True
        return super().eventFilter(obj, event)

    def _can_intercept_arrow_key(self) -> bool:
        """判断当前是否应由主窗口接管方向键做切图"""
        if len(self.batch_files) < 2:
            return False
        # 有模态对话框（保存/提示/进度）时把方向键还给对话框按钮导航
        if QApplication.activeModalWidget() is not None:
            return False
        focus_w = QApplication.focusWidget()
        if focus_w is None:
            return self.isActiveWindow()
        if focus_w is not self and not self.isAncestorOf(focus_w):
            return False
        # 文本输入 / 数值微调 / 下拉框 / 滑块需要方向键完成光标与取值操作
        if isinstance(focus_w, self._arrow_key_blocked_widget_types()):
            return False
        # 正在编辑的单元格编辑器（内嵌 QLineEdit 已在上方拦截，这里再兜底判断一次）
        if focus_w.parent() is not None and isinstance(focus_w.parent(), self._arrow_key_blocked_widget_types()):
            return False
        return True

    def _switch_image_by_delta(self, delta: int) -> bool:
        """按步长切换当前查看的板卡图像；越界时不做处理（把方向键留给控件原生行为）"""
        if len(self.batch_files) < 2:
            return False
        target = self.current_batch_index + delta
        if target < 0 or target >= len(self.batch_files):
            return False
        if self.worker and self.worker.isRunning():
            self.is_auto_follow_inspection = False
        self.navigate_to_image(target)
        return True

    def _handle_restore_annotations(self):
        """一键恢复所有被手动点击消隐的缺陷标注显示"""
        restored = self.canvas.restore_all_annotations_visibility()
        if hasattr(self, "session"):
            self.session.reset_all_visibility()
        if restored > 0:
            self.lbl_status_msg.setText(f"已恢复 {restored} 处手动消隐的缺陷标注显示 (所有标注已就绪)")
        else:
            self.lbl_status_msg.setText("所有焊点与缺陷标注均已处于显示状态")

    # ==============================================================
    # ========== 🌟 [ROI 裁剪状态管理 (按 slot 隔离 + 原图坐标系)] =========
    # ==============================================================
    def _ensure_crop_cache_dir(self) -> str:
        """惰性创建本次会话的裁剪临时目录 (会话结束/切换批次时整体清理)"""
        if not self.crop_cache_dir or not os.path.isdir(self.crop_cache_dir):
            base = os.path.join(tempfile.gettempdir(), f"bga_crop_{os.getpid()}")
            os.makedirs(base, exist_ok=True)
            self.crop_cache_dir = base
        return self.crop_cache_dir

    def _cleanup_crop_cache(self):
        """清理裁剪缓存目录与全部裁剪状态"""
        self._reset_crop_state()
        if self.crop_cache_dir and os.path.isdir(self.crop_cache_dir):
            try:
                shutil.rmtree(self.crop_cache_dir, ignore_errors=True)
            except Exception:
                pass
        self.crop_cache_dir = ""

    def _reset_crop_state(self):
        """清空所有槽位的裁剪记录 (切换单图/目录/工程/清空批次时调用)"""
        self.slot_crop_rects.clear()
        self.slot_crop_sizes.clear()
        self.crop_file_to_orig.clear()
        self.is_image_cropped = False

    def _crop_rect_of_slot(self, slot_id: str) -> tuple[int, int, int, int] | None:
        if not slot_id:
            return None
        rect = self.slot_crop_rects.get(slot_id)
        if not rect:
            return None
        return tuple(int(v) for v in rect)

    def _crop_rect_fit_image(self, slot_id: str, img_w: int, img_h: int) -> tuple[int, int, int, int] | None:
        """取出该槽位的裁剪框；若图像尺寸与记录尺寸不一致则视为不适用 (避免整批统一裁剪错切)"""
        rect = self._crop_rect_of_slot(slot_id)
        if not rect:
            return None
        ref = self.slot_crop_sizes.get(slot_id)
        if ref and (int(ref[0]), int(ref[1])) != (int(img_w), int(img_h)):
            return None
        return rect

    def _display_path_of(self, path: str) -> str:
        """把裁剪缓存文件路径还原为原始图像路径 (用于状态栏与报告中的文件名)"""
        if not path:
            return path
        mapped = self.crop_file_to_orig.get(path)
        if mapped:
            return mapped
        norm = os.path.normcase(os.path.abspath(path))
        for k, v in self.crop_file_to_orig.items():
            if os.path.normcase(os.path.abspath(k)) == norm:
                return v
        return path

    def _write_crop_file(self, slot_id: str, orig_path: str, mat: np.ndarray) -> str:
        """把裁剪后的图像无损落盘 (供算法读取)，并返回缓存文件路径"""
        cache_dir = self._ensure_crop_cache_dir()
        stem = os.path.splitext(os.path.basename(orig_path))[0] or "image"
        safe_stem = "".join(ch for ch in stem if ch not in '\\/:*?"<>|')[:48]
        out_path = os.path.join(cache_dir, f"crop_{slot_id}_{safe_stem}.png")
        try:
            ok, buf = cv2.imencode(".png", mat)
            if ok:
                buf.tofile(out_path)
                self.crop_file_to_orig[out_path] = orig_path
                return out_path
        except Exception as e:
            print(f"[WARN] 写出裁剪缓存失败: {e}")
        return ""

    def _input_path_for_index(self, index: int) -> str:
        """返回该槽位送入算法的实际图像路径：有裁剪则用裁剪后的无损缓存图，否则用原图"""
        if not (0 <= index < len(self.batch_files)):
            return ""
        fp = self.batch_files[index]
        sid = self.batch_slots[index] if index < len(self.batch_slots) else ""
        rect = self._crop_rect_of_slot(sid)
        if not rect:
            return fp

        if index == self.current_batch_index and self.original_cv_mat is not None:
            orig = self.original_cv_mat
        else:
            orig = load_image_unicode(fp)
        if orig is None:
            return fp

        h, w = orig.shape[:2]
        if self._crop_rect_fit_image(sid, w, h) is None:
            return fp

        cropped = crop_image_rect(orig, rect)
        cached = self._write_crop_file(sid, fp, cropped)
        return cached or fp

    def _invalidate_slot_inspection(self, slot_id: str):
        """裁剪改变了几何尺寸，旧的检测结果与复核记录全部失效，需重新质检"""
        if not slot_id:
            return
        had_result = slot_id in self.batch_results
        self.batch_results.pop(slot_id, None)
        self.batch_review_overrides.pop(slot_id, None)
        self.pending_retest_slots.discard(slot_id)

        idx = self._index_of_slot(slot_id)
        if idx >= 0:
            self.thumbnail_bar.set_item_status(idx, "pending")

        if had_result:
            self.has_unsaved_project_changes = True
            if self.report_version > 0:
                self.dirty_since_last_report = True
                msg = f"重新裁剪: {os.path.basename(self.batch_files[idx]) if idx >= 0 else slot_id}"
                if msg not in self.retest_notes:
                    self.retest_notes.append(msg)
            self._refresh_project_status_badge()

    def _apply_crop_rect_to_slots(self, rect: tuple[int, int, int, int], ref_size: tuple[int, int], slot_ids: list[str]):
        """把同一裁剪框登记到指定槽位 (仅对与原图同尺寸的板卡生效)"""
        for sid in slot_ids:
            self.slot_crop_rects[sid] = rect
            self.slot_crop_sizes[sid] = ref_size
            self._invalidate_slot_inspection(sid)

    def _ask_crop_scope(self) -> str:
        """批量模式下询问裁剪应用范围，返回 'single' | 'batch' | ''(取消)"""
        remembered = str(getattr(self.config, "crop_apply_scope", "ask") or "ask").lower()
        if remembered in ("single", "batch"):
            return remembered

        box = QMessageBox(self)
        box.setWindowTitle("裁剪应用范围")
        box.setIcon(QMessageBox.Icon.Question)
        box.setText(
            f"当前为批量检测队列（共 {len(self.batch_files)} 张图像）。\n"
            "本次框选的裁剪区域要应用到哪些板卡？"
        )
        box.setInformativeText(
            "应用到整批同尺寸图像：适用于同一工装/同一拍摄位置拍摄的整批 X 光片（推荐）；\n"
            "仅裁剪当前这一张：只对正在查看的板卡生效。\n\n"
            "注意：裁剪会改变图像几何尺寸，被裁剪板卡的旧检测结果将作废，需要重新执行质检。"
        )
        btn_batch = box.addButton("应用到整批同尺寸图像", QMessageBox.ButtonRole.AcceptRole)
        btn_single = box.addButton("仅裁剪当前这一张", QMessageBox.ButtonRole.ActionRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        chk = QCheckBox("记住我的选择（可在参数设置中重置）")
        box.setCheckBox(chk)
        box.exec()

        clicked = box.clickedButton()
        if clicked not in (btn_batch, btn_single):
            return ""
        scope = "batch" if clicked == btn_batch else "single"
        if chk.isChecked():
            self.config.crop_apply_scope = scope
            app_config_mgr.save()
        return scope

    def _handle_enter_crop(self):
        """进入 ROI 裁剪模式前安全检查"""
        if self.active_cv_mat is None:
            QMessageBox.information(self, "提示", "请先打开待检测的 X射线 图像，再进行 ROI 裁剪")
            self.panel_control.show_crop_actions(False)
            return
        self.canvas.enter_crop_mode()
        self.panel_control.show_crop_actions(True)

    def _handle_crop_confirmed(self, crop_rect: tuple[int, int, int, int]):
        """执行图像裁剪：以原图坐标系登记到当前槽位（可选整批同尺寸），并作废旧检测结果"""
        if self.original_cv_mat is None or self.active_cv_mat is None:
            return

        sid = self._current_slot_id() or "single"

        # 1. 把"显示坐标系"的选框换算回"原图坐标系"（已在裁剪图上再次裁剪时做偏移叠加）
        x1, y1, x2, y2 = (int(v) for v in crop_rect)
        base = self._crop_rect_fit_image(sid, *self.original_cv_mat.shape[:2][::-1]) or None
        ox, oy = (base[0], base[1]) if base else (0, 0)
        orig_h, orig_w = self.original_cv_mat.shape[:2]
        abs_rect = (
            max(0, min(ox + x1, orig_w - 1)),
            max(0, min(oy + y1, orig_h - 1)),
            max(1, min(ox + x2, orig_w)),
            max(1, min(oy + y2, orig_h)),
        )
        if abs_rect[2] - abs_rect[0] < 8 or abs_rect[3] - abs_rect[1] < 8:
            QMessageBox.information(self, "提示", "裁剪区域过小，请重新框选")
            return

        # 2. 决定裁剪范围：单图模式只作用于本张；批量模式询问一次
        scope = "single"
        if len(self.batch_files) > 1:
            scope = self._ask_crop_scope()
            if not scope:
                self.panel_control.show_crop_actions(False)
                self.lbl_status_msg.setText("已取消本次裁剪")
                return

        ref_size = (orig_w, orig_h)
        if scope == "batch":
            target_slots = list(self.batch_slots)
            self._apply_crop_rect_to_slots(abs_rect, ref_size, target_slots)
        else:
            self.slot_crop_rects[sid] = abs_rect
            self.slot_crop_sizes[sid] = ref_size
            self._invalidate_slot_inspection(sid)

        # 3. 刷新当前视口为裁剪后的图像
        cropped = crop_image_rect(self.original_cv_mat, abs_rect)
        self.active_cv_mat = cropped
        self.is_image_cropped = True
        self.canvas.set_image_mat(cropped)
        self._write_crop_file(sid, self.current_img_path, cropped)

        # 4. 清空旧结果展示（几何尺寸已变，旧标注与统计均不可用）
        self.session = InspectionSession()
        self.panel_result.update_summary(self.session.get_summary_stats())
        self.panel_defect_table.load_data([])

        self.panel_control.show_crop_actions(False)
        self.panel_control.btn_reset_img.show()
        cw, ch = abs_rect[2] - abs_rect[0], abs_rect[3] - abs_rect[1]
        self.panel_control.set_current_filename(
            f"{os.path.basename(self.current_img_path)} (已裁剪)", width=cw, height=ch
        )

        if scope == "batch":
            affected = len(self.batch_slots)
            self.lbl_status_msg.setText(
                f"已对整批 {affected} 张图像应用统一裁剪区域 {cw} × {ch} px（尺寸不一致的板卡自动跳过），"
                "原检测结果已作废，请重新执行质检"
            )
        else:
            self.lbl_status_msg.setText(f"裁剪完成: {cw} × {ch} px（仅当前板卡），原检测结果已作废，请重新执行质检")

    def _reset_to_original_image(self):
        """撤销裁剪：恢复当前板卡（可选连同其他已裁剪板卡）为完整原始全图"""
        if self.original_cv_mat is None:
            return
        sid = self._current_slot_id()

        other_cropped = [s for s in self.slot_crop_rects if s != sid]
        restore_all = False
        if len(self.batch_files) > 1 and other_cropped:
            box = QMessageBox(self)
            box.setWindowTitle("恢复完整大图")
            box.setIcon(QMessageBox.Icon.Question)
            box.setText(
                f"当前批次中还有 {len(other_cropped)} 张板卡保留着裁剪区域。\n"
                "请选择恢复范围："
            )
            box.setInformativeText(
                "全部恢复：当前板卡 + 上述其他板卡一并恢复为完整原始全图；\n"
                "仅恢复当前这张：其他板卡的裁剪区域保持不变。"
            )
            btn_all = box.addButton("全部恢复", QMessageBox.ButtonRole.AcceptRole)
            btn_cur = box.addButton("仅恢复当前这张", QMessageBox.ButtonRole.ActionRole)
            box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_cur)
            box.exec()

            clicked = box.clickedButton()
            if clicked is None or clicked not in (btn_all, btn_cur):
                return
            restore_all = clicked == btn_all
            if restore_all:
                for s in other_cropped:
                    self.slot_crop_rects.pop(s, None)
                    self.slot_crop_sizes.pop(s, None)
                    self._invalidate_slot_inspection(s)

        self.slot_crop_rects.pop(sid, None)
        self.slot_crop_sizes.pop(sid, None)
        self._invalidate_slot_inspection(sid)

        self.active_cv_mat = self.original_cv_mat.copy()
        self.is_image_cropped = False
        self.canvas.set_image_mat(self.active_cv_mat)
        self.session = InspectionSession()
        self.panel_result.update_summary(self.session.get_summary_stats())
        self.panel_defect_table.load_data([])
        self.panel_control.btn_reset_img.hide()
        h, w = self.original_cv_mat.shape[:2]
        self.panel_control.set_current_filename(os.path.basename(self.current_img_path), width=w, height=h)
        if restore_all:
            self.lbl_status_msg.setText(
                f"已恢复当前板卡及另外 {len(other_cropped)} 张板卡的完整原始全图，请重新执行质检"
            )
        else:
            self.lbl_status_msg.setText("已恢复当前板卡为完整原始全图，请重新执行质检")

    def start_inspection(self):
        """触发深度学习质检（支持全批检测与局部增量复测）"""
        if self.active_cv_mat is None:
            QMessageBox.warning(self, "提示", "请先打开待检测的 X射线 图像")
            return

        if len(self.batch_files) > 1:
            pending_pairs = [
                (idx, sid) for idx, sid in enumerate(self.batch_slots)
                if sid in self.pending_retest_slots or sid not in self.batch_results
            ]
            completed_count = len(self.batch_files) - len(pending_pairs)

            if 0 < len(pending_pairs) < len(self.batch_files) and completed_count > 0:
                msg_box = QMessageBox(self)
                msg_box.setWindowTitle("选择检测范围")
                msg_box.setText(
                    f"当前批次共 {len(self.batch_files)} 张图像：\n"
                    f"• 已检测保留: {completed_count} 张\n"
                    f"• 新增/待复测: {len(pending_pairs)} 张\n\n"
                    "请选择本次质检范围："
                )
                btn_inc = msg_box.addButton(f"仅检测新增/待复测 ({len(pending_pairs)} 张)", QMessageBox.ButtonRole.AcceptRole)
                btn_all = msg_box.addButton(f"全部重新检测 ({len(self.batch_files)} 张)", QMessageBox.ButtonRole.ActionRole)
                btn_cancel = msg_box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
                msg_box.setDefaultButton(btn_inc)
                msg_box.exec()

                clicked = msg_box.clickedButton()
                if clicked == btn_cancel:
                    return
                if clicked == btn_inc:
                    target_indices = [p[0] for p in pending_pairs]
                else:
                    target_indices = list(range(len(self.batch_files)))
            else:
                target_indices = list(range(len(self.batch_files)))
        else:
            target_indices = [self.current_batch_index] if self.current_batch_index >= 0 else [0]

        # 统一按"每张图自己的裁剪状态"构建送检队列：已裁剪的板卡送入无损裁剪缓存图，
        # 未裁剪的板卡送入原图，单图 / 批量逻辑完全一致。
        queue, slot_ids = [], []
        for idx in target_indices:
            if not (0 <= idx < len(self.batch_files)):
                continue
            queue.append(self._input_path_for_index(idx))
            slot_ids.append(self.batch_slots[idx] if idx < len(self.batch_slots) else "")

        if not queue:
            QMessageBox.information(self, "提示", "当前没有待检测的图像")
            return

        crop_count = sum(
            1 for i in target_indices
            if self._crop_rect_of_slot(self.batch_slots[i] if i < len(self.batch_slots) else "")
        )
        if crop_count:
            self.lbl_status_msg.setText(f"质检启动：{len(queue)} 张图像，其中 {crop_count} 张按 ROI 裁剪后的区域检测")

        self._run_inspection_queue(queue, slot_ids=slot_ids, start_index=(target_indices[0] if target_indices else 0))

    def _run_inspection_queue(self, queue: list[str], slot_ids: list[str] | None = None, start_index: int = 0):
        """统一启动质检工作线程"""
        if not queue:
            return
        self.panel_control.set_running_state(True)
        self.panel_control.set_dirty_state(False)
        self.progress_bar.show()
        self.progress_bar.setRange(0, len(queue))
        self.progress_bar.setValue(0)
        self.is_auto_follow_inspection = True
        self.current_inspecting_index = start_index

        # 启动工作线程
        self.worker = InspectionWorker(queue, self.config, self, slot_ids=slot_ids)
        self.worker.sig_started_slot.connect(self._handle_worker_started_slot)
        self.worker.sig_progress.connect(self._handle_worker_progress)
        self.worker.sig_single_finished.connect(self._handle_single_result)
        self.worker.sig_batch_finished.connect(self._handle_batch_finished)
        self.worker.sig_error.connect(lambda f, e: QMessageBox.critical(self, "质检出错", f"{f} 发生错误: {e}"))
        self.worker.sig_log.connect(lambda m: self.lbl_status_msg.setText(m))
        self.worker.start()

    def stop_inspection(self):
        if self.worker and self.worker.isRunning():
            self.worker.cancel()
            self.is_auto_follow_inspection = False

    def _handle_worker_started_slot(self, slot_id: str, img_path: str):
        orig_path = self._display_path_of(img_path)
        idx = self._index_of_slot(slot_id)
        if idx < 0:
            for i, fp in enumerate(self.batch_files):
                if _same_file_path(fp, orig_path):
                    idx = i
                    break
        if idx >= 0:
            self.current_inspecting_index = idx
            self.thumbnail_bar.set_item_status(idx, "inspecting")
            if self.is_auto_follow_inspection:
                self.navigate_to_image(idx, during_inspection=True)

        if self.is_auto_follow_inspection:
            self.lbl_status_msg.setText(f"正在质检: {os.path.basename(orig_path)}...")
        else:
            cur_name = os.path.basename(self.current_img_path) if self.current_img_path else ""
            self.lbl_status_msg.setText(
                f"后台正在质检: {os.path.basename(orig_path)} | 视口已锁定查看: {cur_name}"
            )

    def _handle_worker_progress(self, current: int, total: int, filename: str):
        self.progress_bar.setValue(current)

    def _handle_single_result(self, result: dict):
        """单张质检完成，保存结果并动态刷新（按 slot_id 精确写入，避免同名文件串台）"""
        raw_path = result.get("input_image_path", self.current_img_path)
        # 送检路径可能是裁剪缓存图，这里保留其真实路径（报告渲染依赖裁剪后的几何尺寸），
        # 仅单独取原始文件名用于状态提示。
        img_path = raw_path
        result["input_image_path"] = img_path
        display_name = os.path.basename(self._display_path_of(img_path))

        slot_id = result.get("slot_id") or ""
        idx = self._index_of_slot(slot_id)
        if idx < 0:
            orig_path = self._display_path_of(img_path)
            for i, fp in enumerate(self.batch_files):
                if _same_file_path(fp, orig_path):
                    idx = i
                    slot_id = self.batch_slots[i] if i < len(self.batch_slots) else ""
                    break
        if slot_id:
            self.batch_results[slot_id] = result
            was_pending_retest = slot_id in self.pending_retest_slots
            self.pending_retest_slots.discard(slot_id)
        else:
            was_pending_retest = False

        self.has_unsaved_project_changes = True
        self._refresh_project_status_badge()
        if self.report_version > 0:
            self.dirty_since_last_report = True
            note = f"{'复测' if was_pending_retest else '重测'}: {display_name}"
            if note not in self.retest_notes:
                self.retest_notes.append(note)
        else:
            self.dirty_since_last_report = True

        # 核心判定修复：根据当前设定的算法判废阈值，精确重算该图最终质量状态 (PASS / NG)
        temp_session = InspectionSession()
        is_current_slot = (slot_id == self._current_slot_id()) if slot_id else _same_file_path(
            self._display_path_of(img_path), self.current_img_path
        )
        temp_session.load_from_pipeline_result(
            image_path=img_path,
            raw_mat=self.active_cv_mat if is_current_slot else None,
            result=result,
            ng_void_thresh=self.config.ng_void_threshold,
            undersize_thresh=self.config.undersize_threshold,
        )
        status_str = temp_session.board_status  # "PASS" 或 "NG"，与看板结果 100% 严格一致

        if idx >= 0:
            self.thumbnail_bar.set_item_status(idx, status_str)

        # 如果当前视口正停留在该槽位上，立即渲染矢量标注与数据
        if is_current_slot:
            self.session = temp_session
            self.session.elapsed_ms = result.get("elapsed_ms", 0.0)

            # 1. 视口加载矢量图元 (低遮挡细轮廓)
            self.canvas.load_inspection_overlay(
                records=self.session.solder_records,
                bridge_defects=self.session.bridge_defects,
                view_mode=self.config.view_mode,
                alpha=self.config.overlay_alpha,
            )

            # 2. 刷新右侧 PASS/NG 胶囊卡片
            stats = self.session.get_summary_stats()
            self.panel_result.update_summary(stats)

            # 3. 刷新明细表格
            self.panel_defect_table.load_data(self.session.solder_records)
        self._refresh_project_status_badge()

    def _handle_batch_finished(self, results_list: list):
        self.panel_control.set_running_state(False)
        self.progress_bar.hide()
        self.is_auto_follow_inspection = False
        self.current_inspecting_index = -1

        # 若任务中途被终止，复位仍停留在 "inspecting" 的卡片状态
        for idx, card in enumerate(self.thumbnail_bar.cards):
            if card.status == "inspecting":
                sid = self.batch_slots[idx] if idx < len(self.batch_slots) else ""
                if sid in self.pending_retest_slots:
                    self.thumbnail_bar.set_item_status(idx, "RETEST")
                elif sid in self.batch_results:
                    res = self.batch_results[sid]
                    tmp = InspectionSession()
                    tmp.load_from_pipeline_result(
                        image_path=self.batch_files[idx],
                        raw_mat=None,
                        result=res,
                        ng_void_thresh=self.config.ng_void_threshold,
                        undersize_thresh=self.config.undersize_threshold,
                    )
                    rev = self.batch_review_overrides.get(sid, {})
                    if rev:
                        self._apply_cached_reviews(tmp, rev)
                        tmp.re_evaluate(self.config.ng_void_threshold, self.config.undersize_threshold)
                    self.thumbnail_bar.set_item_status(idx, tmp.board_status)
                else:
                    self.thumbnail_bar.set_item_status(idx, "pending")

        self._refresh_project_status_badge()
        pass_count = sum(1 for c in self.thumbnail_bar.cards if c.status.startswith("PASS"))
        ng_count = sum(1 for c in self.thumbnail_bar.cards if c.status == "NG")
        self.lbl_status_msg.setText(f"批量质检完成: 共 {len(self.thumbnail_bar.cards)} 张 | 合格 {pass_count} 张 | 缺陷 {ng_count} 张")

    # ==============================================================
    # ================= 🌟 [人工复核误检消除与闭环联动] =============
    # ==============================================================
    @staticmethod
    def _apply_cached_reviews(sess: InspectionSession, cached_rev: dict):
        """将缓存的复核状态（含 PASS 真误检、IGNORED 软件误检、复核原因/时间戳与隐藏状态）恢复到指定会话"""
        for b_idx_raw, val in cached_rev.get("balls", {}).items():
            try:
                b_idx = int(b_idx_raw)
            except (TypeError, ValueError):
                continue
            if isinstance(val, dict):
                sess.manual_review_ball(
                    b_idx,
                    val.get("status", "PASS"),
                    reason=val.get("reason", ""),
                    timestamp=val.get("timestamp", ""),
                )
            else:
                sess.manual_review_ball(b_idx, val)

        for hidden_idx_raw in cached_rev.get("hidden_balls", []):
            try:
                h_idx = int(hidden_idx_raw)
            except (TypeError, ValueError):
                continue
            if 1 <= h_idx <= len(sess.solder_records):
                sess.solder_records[h_idx - 1].is_user_hidden = True

        bridges_rev = cached_rev.get("bridges", {})
        if isinstance(bridges_rev, dict):
            for br_idx_raw, stat in bridges_rev.items():
                try:
                    br_idx = int(br_idx_raw)
                except (TypeError, ValueError):
                    continue
                sess.manual_review_bridge(br_idx, True, is_ignored=(stat == "IGNORED"))
        else:
            for br_idx_raw in bridges_rev:
                try:
                    br_idx = int(br_idx_raw)
                except (TypeError, ValueError):
                    continue
                sess.manual_review_bridge(br_idx, True, is_ignored=False)

    def _sync_review_ui_and_cache(self, status_msg: str = ""):
        """同步当前会话复核状态至缓存字典并刷新画布、看板、表格与缩略图（仅修改复核不触发报告版本升级）"""
        cur_sid = self._current_slot_id()
        balls_map = {}
        hidden_balls = []
        for r in self.session.solder_records:
            if r.is_manually_reviewed and r.manual_status in ("PASS", "IGNORED"):
                balls_map[str(r.index)] = {
                    "status": r.manual_status,
                    "reason": r.review_reason,
                    "timestamp": r.review_timestamp,
                }
            if getattr(r, "is_user_hidden", False):
                hidden_balls.append(r.index)
        bridges_map = {}
        for b_idx, b in enumerate(self.session.bridge_defects):
            if b.get("is_reviewed_pass", False):
                bridges_map[str(b_idx)] = "IGNORED" if b.get("is_ignored", False) else "PASS"
        if cur_sid:
            self.batch_review_overrides[cur_sid] = {
                "balls": balls_map,
                "bridges": bridges_map,
                "hidden_balls": hidden_balls,
            }
        self.has_unsaved_project_changes = True
        self._refresh_project_status_badge()

        self.canvas.refresh_solder_items()
        stats = self.session.get_summary_stats()
        self.panel_result.update_summary(stats)
        self.panel_defect_table.refresh_table()

        if 0 <= self.current_batch_index < len(self.thumbnail_bar.cards):
            self.thumbnail_bar.set_item_status(self.current_batch_index, self.session.board_status)

        if status_msg:
            self.lbl_status_msg.setText(
                f"{status_msg} | 当前有效不良: {stats['total_ng_balls']} 处 | 已排除误检: {stats['manual_cleared_count']} 处"
            )

    def _handle_ball_review_mode(self, ball_index: int, mode: str):
        """显式处理焊点复核模式: 'PASS'(真误检-报告显示) / 'IGNORED'(软件误检-报告隐藏) / 'RESTORE'(撤销)"""
        if not self.session.solder_records:
            return
        applied = self.session.apply_ball_review(ball_index, mode)
        self.session.re_evaluate(self.config.ng_void_threshold, self.config.undersize_threshold)
        if applied == "IGNORED":
            msg = f"焊球 #{ball_index} 已标记为软件误检 (非焊点/干扰，报告中不显示)"
        elif applied == "PASS":
            msg = f"焊球 #{ball_index} 已排除误检 (标记合格，报告中显示)"
        else:
            msg = f"焊球 #{ball_index} 已撤销复核 (恢复为AI判决)"
        self._sync_review_ui_and_cache(msg)

    def _handle_ball_review_toggled(self, ball_index: int):
        """处理焊点人工复核切换 (误检转合格 / 撤销恢复)"""
        if not self.session.solder_records:
            return

        is_now_pass = self.session.toggle_ball_review(ball_index)
        self.session.re_evaluate(self.config.ng_void_threshold, self.config.undersize_threshold)
        action_name = "已排除误检 (标记合格)" if is_now_pass else "已撤销复核 (恢复为AI判决)"
        self._sync_review_ui_and_cache(f"焊球 #{ball_index} {action_name}")

    def _handle_bridge_review_mode(self, bridge_index: int, mode: str):
        """显式处理桥连复核模式: 'PASS' / 'IGNORED' / 'RESTORE'"""
        if not self.session.bridge_defects or bridge_index >= len(self.session.bridge_defects):
            return
        if mode == "RESTORE":
            self.session.manual_review_bridge(bridge_index, False, is_ignored=False)
            msg = f"桥连 #{bridge_index + 1} 已撤销复核 (恢复判定)"
        elif mode == "IGNORED":
            self.session.manual_review_bridge(bridge_index, True, is_ignored=True)
            msg = f"桥连 #{bridge_index + 1} 已标记为软件误检 (报告中不显示)"
        else:
            self.session.manual_review_bridge(bridge_index, True, is_ignored=False)
            msg = f"桥连 #{bridge_index + 1} 已排除误检 (非短路桥连，报告中显示)"
        self.session.re_evaluate(self.config.ng_void_threshold, self.config.undersize_threshold)
        self._sync_review_ui_and_cache(msg)

    def _handle_bridge_review_toggled(self, bridge_index: int):
        """处理桥连短路缺陷人工复核 (误检排除 / 撤销恢复)"""
        if not self.session.bridge_defects or bridge_index >= len(self.session.bridge_defects):
            return

        b = self.session.bridge_defects[bridge_index]
        curr = b.get("is_reviewed_pass", False)
        new_state = not curr
        self.session.manual_review_bridge(bridge_index, new_state, is_ignored=False)
        self.session.re_evaluate(self.config.ng_void_threshold, self.config.undersize_threshold)
        msg = f"桥连 #{bridge_index + 1} {'已排除误检' if new_state else '已撤销复核'}"
        self._sync_review_ui_and_cache(msg)

    # ==============================================================
    # ================= 🌟 [点选 + 框选智能补检] =====================
    # ==============================================================
    def _handle_supplement_toggled(self, enabled: bool):
        if enabled and self.active_cv_mat is None:
            QMessageBox.information(self, "提示", "请先加载待检 X 射线图像后再进入补检模式")
            self.panel_control.set_supplement_active(False)
            return
        if enabled:
            self.panel_control.set_batch_review_active("", emit_signal=False)
        self.canvas.set_supplement_mode(enabled)
        if enabled:
            self.lbl_status_msg.setText("补检模式已开启：左键单击补检单颗焊球，或拉框批量补检区域（右键 / ESC 退出）")
        else:
            self.lbl_status_msg.setText("已退出补检模式")

    # ==============================================================
    # ============= 🌟 [一键框选批量排除误检 / 软件误检] ==============
    # ==============================================================
    def _handle_batch_review_toggled(self, mode: str):
        mode_u = (mode or "").upper()
        if mode_u:
            if self.active_cv_mat is None or (not self.session.solder_records and not self.session.bridge_defects):
                QMessageBox.information(self, "提示", "请先加载图像并完成质检后，再进行框选排除操作")
                self.panel_control.set_batch_review_active("", emit_signal=False)
                self.canvas.set_batch_review_mode(None)
                return
            self.panel_control.set_supplement_active(False, emit_signal=False)
            self.canvas.set_batch_review_mode(mode_u)
            if mode_u == "PASS":
                self.lbl_status_msg.setText(
                    "【框选排除误检(合格)】已开启：左键拉框或单击将区域内不良焊点/桥连标为合格（按住 Shift 框选撤销恢复，右键/ESC退出）"
                )
            else:
                self.lbl_status_msg.setText(
                    "【框选软件误检(隐藏)】已开启：左键拉框或单击将区域内过孔/干扰标为软件误检并在报告中隐藏（按住 Shift 框选撤销恢复，右键/ESC退出）"
                )
        else:
            self.canvas.set_batch_review_mode(None)
            self.lbl_status_msg.setText("已退出框选排除模式")

    def _handle_batch_review_cancelled(self):
        self.panel_control.set_batch_review_active("", emit_signal=False)
        self.lbl_status_msg.setText("已退出框选排除模式")

    def _apply_batch_review_counts(self, counts: dict, mode: str, source_desc: str):
        balls = int(counts.get("balls", 0))
        bridges = int(counts.get("bridges", 0))
        total_changed = balls + bridges
        mode_u = (mode or "").upper()
        if total_changed == 0:
            if mode_u == "PASS":
                self.lbl_status_msg.setText(f"{source_desc}：选区内未命中可排除的不良焊点或桥连")
            elif mode_u == "RESTORE":
                self.lbl_status_msg.setText(f"{source_desc}：选区内未命中可恢复的人工复核项")
            else:
                self.lbl_status_msg.setText(f"{source_desc}：选区内未命中可标记为软件误检的目标")
            return

        self.session.re_evaluate(self.config.ng_void_threshold, self.config.undersize_threshold)
        parts = []
        if balls > 0:
            parts.append(f"{balls} 颗焊点")
        if bridges > 0:
            parts.append(f"{bridges} 处桥连")
        target_str = "、".join(parts)

        if mode_u == "IGNORED":
            action_desc = f"{source_desc}：已将 {target_str} 标记为软件误检（报告隐藏）"
        elif mode_u == "PASS":
            action_desc = f"{source_desc}：已将 {target_str} 排除误检（标记合格）"
        else:
            action_desc = f"{source_desc}：已撤销复核，恢复 {target_str} 为 AI 判定"
        self._sync_review_ui_and_cache(action_desc)

    def _handle_batch_review_roi(self, roi_box: tuple, mode: str):
        if not self.session.solder_records and not self.session.bridge_defects:
            return
        counts = self.session.batch_review_in_roi(roi_box, mode=mode)
        self._apply_batch_review_counts(counts, mode, "框选批量复核")

    def _handle_batch_review_point(self, cx: float, cy: float, mode: str):
        if not self.session.solder_records and not self.session.bridge_defects:
            return
        counts = self.session.batch_review_at_point(cx, cy, mode=mode)
        self._apply_batch_review_counts(counts, mode, "单点快速复核")

    def _apply_supplement_results(self, pred_results: list, source_desc: str):
        if not pred_results:
            self.lbl_status_msg.setText(f"{source_desc}：未发现新的漏检焊球")
            return
        added_items = self.session.add_supplemented_solders(
            pred_results=pred_results,
            ng_void_thresh=self.config.ng_void_threshold,
            undersize_thresh=self.config.undersize_threshold,
        )
        if not added_items:
            self.lbl_status_msg.setText(f"{source_desc}：候选位置与现有焊球重叠，未新增")
            return

        # 同步追加到批量结果缓存，确保切图与批量导出不丢失补检焊球
        cur_sid = self._current_slot_id()
        res = self.batch_results.get(cur_sid)
        if isinstance(res, dict):
            res.setdefault("void_details", []).extend(added_items)
        self.has_unsaved_project_changes = True
        self._refresh_project_status_badge()

        self.canvas.load_inspection_overlay(
            records=self.session.solder_records,
            bridge_defects=self.session.bridge_defects,
            view_mode=self.config.view_mode,
            alpha=self.config.overlay_alpha,
        )
        stats = self.session.get_summary_stats()
        self.panel_result.update_summary(stats)
        self.panel_defect_table.load_data(self.session.solder_records)
        if 0 <= self.current_batch_index < len(self.thumbnail_bar.cards):
            self.thumbnail_bar.set_item_status(self.current_batch_index, self.session.board_status)
        self.lbl_status_msg.setText(
            f"{source_desc}：成功补检 {len(added_items)} 颗焊球 | 当前焊球总数: {stats['total_solders']}"
        )

    def _get_supplement_priors(self) -> tuple:
        """提取当前整板已有有效焊球的标称半径与典型灰度中位数作为补检先验"""
        import cv2
        import numpy as np

        valid_recs = [r for r in self.session.solder_records if not getattr(r, "is_ignored", False)]
        nominal_r = float(np.median([r.radius for r in valid_recs])) if valid_recs else 15.0
        ref_gray = None
        if valid_recs and self.active_cv_mat is not None:
            gray = cv2.cvtColor(self.active_cv_mat, cv2.COLOR_BGR2GRAY) if self.active_cv_mat.ndim == 3 else self.active_cv_mat
            h_img, w_img = gray.shape[:2]
            samples = []
            for r in valid_recs[:80]:
                xi, yi = int(round(r.cx)), int(round(r.cy))
                if 0 <= xi < w_img and 0 <= yi < h_img:
                    samples.append(float(gray[yi, xi]))
            if samples:
                ref_gray = float(np.median(samples))
        return nominal_r, ref_gray

    def _handle_supplement_point(self, cx: float, cy: float):
        if self.active_cv_mat is None:
            return
        from xray_void_seg import detect_single_solder_at_point

        nominal_r, ref_gray = self._get_supplement_priors()
        res = detect_single_solder_at_point(
            self.active_cv_mat,
            cx,
            cy,
            nominal_radius=nominal_r,
            ref_solder_gray=ref_gray,
        )
        self._apply_supplement_results([res] if res else [], "单点补检")

    def _handle_supplement_roi(self, roi_box: tuple):
        if self.active_cv_mat is None:
            return
        from xray_void_seg import detect_solders_in_roi

        nominal_r, ref_gray = self._get_supplement_priors()
        existing = [(r.cx, r.cy) for r in self.session.solder_records if not getattr(r, "is_ignored", False)]
        results = detect_solders_in_roi(
            self.active_cv_mat,
            roi_box=roi_box,
            existing_centers=existing,
            nominal_radius=nominal_r,
            ref_solder_gray=ref_gray,
        )
        self._apply_supplement_results(results, "框选补检")

    # ==============================================================
    # ================= 🌟 [动态阈值毫秒级重判] =====================
    # ==============================================================
    def _handle_threshold_changed(self, ng_void_thresh: float, undersize_thresh: float):

        if not self.session.solder_records:
            return
        # 1. 内存重算当前查看的图像会话
        self.session.re_evaluate(ng_void_thresh, undersize_thresh)
        self.canvas.refresh_solder_items()
        self.panel_result.update_summary(self.session.get_summary_stats())
        self.panel_defect_table.refresh_table()

        # 2. 联动刷新所有已完成检测的批量卡片 PASS/NG 状态
        for idx, (fp, sid) in enumerate(zip(self.batch_files, self.batch_slots)):
            cached_res = self.batch_results.get(sid)
            if cached_res is not None:
                tmp = InspectionSession()
                tmp.load_from_pipeline_result(
                    image_path=fp,
                    raw_mat=None,
                    result=cached_res,
                    ng_void_thresh=ng_void_thresh,
                    undersize_thresh=undersize_thresh,
                )
                # 恢复该工件的历史人工复核记录
                cached_rev = self.batch_review_overrides.get(sid, {})
                if cached_rev:
                    self._apply_cached_reviews(tmp, cached_rev)
                    tmp.re_evaluate(ng_void_thresh, undersize_thresh)

                self.thumbnail_bar.set_item_status(idx, tmp.board_status)

    def _handle_model_config_changed(self):
        """当模型置信度或检测模式发生修改时触发 (脏状态管理)"""
        if self.session.solder_records:
            self.panel_control.set_dirty_state(True)
            self.lbl_status_msg.setText("[提示] 质检模式或置信度已修改，当前显示为历史结果，请点击【重新执行质检】生效")
        else:
            self._handle_threshold_changed(self.config.ng_void_threshold, self.config.undersize_threshold)

    def _on_view_mode_changed(self, mode: str):
        self.config.view_mode = mode
        self.canvas.set_view_mode(mode)

    def _sync_view_mode_from_config(self):
        """启动时把 settings.json 里持久化的视图模式同步到单选按钮与画布，保证二者一致。"""
        mode = str(self.config.view_mode or "all_outline")
        btn = {
            "all_outline": self.btn_view_outline,
            "defect_only": self.btn_view_defect,
            "raw_image": self.btn_view_raw,
        }.get(mode)
        if btn is None:
            mode = "all_outline"
            btn = self.btn_view_outline
        if not btn.isChecked():
            btn.setChecked(True)   # 会触发 toggled -> _on_view_mode_changed
        self.canvas.set_view_mode(mode)
        self.config.view_mode = mode

    def _on_alpha_slider_changed(self, val: int):
        self.spin_alpha.blockSignals(True)
        self.spin_alpha.setValue(float(val))
        self.spin_alpha.blockSignals(False)

        alpha = val / 100.0
        self.config.overlay_alpha = alpha
        self.canvas.set_overlay_alpha(alpha)

    def _on_alpha_spin_changed(self, val: float):
        slider_val = int(round(val))
        self.slider_alpha.blockSignals(True)
        self.slider_alpha.setValue(slider_val)
        self.slider_alpha.blockSignals(False)

        alpha = slider_val / 100.0
        self.config.overlay_alpha = alpha
        self.canvas.set_overlay_alpha(alpha)

    def _sync_alpha_from_config(self, alpha: float):
        """当载入外部配方或重置默认配置时，自动同步更新顶栏透明度滑块与步进输入框"""
        self.slider_alpha.blockSignals(True)
        self.spin_alpha.blockSignals(True)
        self.slider_alpha.setValue(int(alpha * 100))
        self.spin_alpha.setValue(alpha * 100.0)
        self.slider_alpha.blockSignals(False)
        self.spin_alpha.blockSignals(False)
        self.canvas.set_overlay_alpha(alpha)

    # ==============================================================
    # ================= 🌟 [双模报告导出] ===========================
    # ==============================================================
    def _collect_completed_batch_items(self) -> list[dict]:
        """收集所有已完成质检的工件数据列表 (严格保持 batch_files 队列顺序与槽位隔离)"""
        items = []
        cur_sid = self._current_slot_id()
        for idx, (fp, sid) in enumerate(zip(self.batch_files, self.batch_slots)):
            # 裁剪板卡必须用裁剪后的图像渲染报告，否则标注坐标会与原图错位
            report_img_path = self._input_path_for_index(idx) or fp

            # 1. 若当前视口正停留在该槽位且已有结果，优先直接取当前活跃 session (包含最新交互复核修改)
            if (
                self.session
                and self.session.solder_records
                and sid == cur_sid
            ):
                items.append({
                    "image_name": os.path.basename(fp),
                    "image_path": report_img_path,
                    "summary_stats": self.session.get_summary_stats(),
                    "records": list(self.session.solder_records),
                    "bridge_defects": list(self.session.bridge_defects),
                    "preview_img_path": self.session.inspected_image_path or report_img_path,
                })
                continue

            # 2. 从 self.batch_results 按 slot_id 查找该槽位历史检测结果
            cached_res = self.batch_results.get(sid)

            if cached_res is not None:
                tmp_sess = InspectionSession()
                tmp_sess.load_from_pipeline_result(
                    image_path=report_img_path,
                    raw_mat=None,
                    result=cached_res,
                    ng_void_thresh=self.config.ng_void_threshold,
                    undersize_thresh=self.config.undersize_threshold,
                )
                tmp_sess.elapsed_ms = cached_res.get("elapsed_ms", 0.0)

                # 恢复该槽位的人工复核覆盖记录
                cached_rev = self.batch_review_overrides.get(sid, {})
                if cached_rev:
                    self._apply_cached_reviews(tmp_sess, cached_rev)
                    tmp_sess.re_evaluate(self.config.ng_void_threshold, self.config.undersize_threshold)

                preview_path = tmp_sess.inspected_image_path
                if not preview_path or not os.path.exists(preview_path):
                    preview_path = cached_res.get("visual_output_path")
                if not preview_path or not os.path.exists(preview_path):
                    preview_path = report_img_path

                items.append({
                    "image_name": os.path.basename(fp),
                    "image_path": report_img_path,
                    "summary_stats": tmp_sess.get_summary_stats(),
                    "records": list(tmp_sess.solder_records),
                    "bridge_defects": list(tmp_sess.bridge_defects),
                    "preview_img_path": preview_path,
                })

        return items

    def _resolve_export_version(self) -> tuple[int, str, str]:
        """
        计算本次导出报告的版本号与变更说明：
        - 首次导出 -> v1.0
        - 已有报告且发生过新检测/局部复测/替换/追加 -> 递增为 v2.0, v3.0 ...
        - 已有报告且未发生新检测/复测（含仅人工复核微调）-> 沿用当前版本号
        """
        if self.report_version <= 0:
            ver_num = 1
        elif self.dirty_since_last_report:
            ver_num = self.report_version + 1
        else:
            ver_num = self.report_version

        ver_tag = f"v{ver_num}.0"
        notes = list(dict.fromkeys(self.retest_notes))
        note_str = "；".join(notes[:5])
        if len(notes) > 5:
            note_str += f" 等共 {len(notes)} 项"
        return ver_num, ver_tag, note_str

    def _commit_report_exported(self, ver_num: int, ver_tag: str, report_type: str, save_path: str, note_str: str):
        """记录报告导出完成，锁定版本号并清空本轮变更摘要"""
        self.report_version = ver_num
        self.dirty_since_last_report = False
        self.retest_notes.clear()
        self.has_unsaved_project_changes = True
        self._refresh_project_status_badge()
        self.report_history.append({
            "version": ver_tag,
            "type": report_type,
            "exported_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "file_name": os.path.basename(save_path),
            "note": note_str,
        })

    def export_pdf(self):
        completed_items = self._collect_completed_batch_items()
        if not completed_items:
            # 兜底：若 batch_files 尚未同步但当前 session 已有数据
            if self.session and self.session.solder_records and self.current_img_path:
                completed_items = [{
                    "image_name": os.path.basename(self.current_img_path),
                    "image_path": self.current_img_path,
                    "summary_stats": self.session.get_summary_stats(),
                    "records": list(self.session.solder_records),
                    "bridge_defects": list(self.session.bridge_defects),
                    "preview_img_path": self.session.inspected_image_path or self.current_img_path,
                }]
            else:
                QMessageBox.information(self, "提示", "请先执行质检任务，产生结果后再导出报告")
                return

        # 判定是否为批量导出场景
        is_batch = len(self.batch_files) > 1 and len(completed_items) > 1
        if is_batch:
            msg_box = QMessageBox(self)
            msg_box.setWindowTitle("导出 PDF 质检单")
            msg_box.setText(
                f"当前批量检测队列共完成 {len(completed_items)} / {len(self.batch_files)} 张工件质检。\n\n"
                "请选择导出方式："
            )
            btn_batch = msg_box.addButton(f"批量合并导出 ({len(completed_items)} 张合并为单份 PDF)", QMessageBox.ButtonRole.AcceptRole)
            btn_single = msg_box.addButton("仅导出当前工件单图", QMessageBox.ButtonRole.ActionRole)
            btn_cancel = msg_box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            msg_box.setDefaultButton(btn_batch)
            msg_box.exec()

            clicked = msg_box.clickedButton()
            if clicked == btn_cancel:
                return
            export_as_batch = (clicked == btn_batch)
        else:
            export_as_batch = False

        if export_as_batch:
            ver_num, ver_tag, note_str = self._resolve_export_version()
            now_tag = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            default_name = f"X射线_Batch_Report_{ver_tag}_{now_tag}.pdf"
            save_path, _ = QFileDialog.getSaveFileName(
                self,
                "批量合并导出 PDF 工业质检单",
                default_name,
                "PDF 文档 (*.pdf)"
            )
            if save_path:
                from PySide6.QtWidgets import QApplication, QProgressDialog
                from PySide6.QtCore import Qt

                progress = QProgressDialog("正在准备导出批量 PDF 报告...", None, 0, len(completed_items) + 1, self)
                progress.setWindowTitle("导出 PDF 质检单")
                progress.setWindowModality(Qt.WindowModality.WindowModal)
                progress.setMinimumDuration(0)
                progress.setValue(0)
                progress.show()
                QApplication.processEvents()

                def on_pdf_progress(cur, total, msg):
                    progress.setMaximum(total)
                    progress.setValue(cur)
                    progress.setLabelText(msg)
                    self.lbl_status_msg.setText(msg)
                    QApplication.processEvents()

                try:
                    folder_name = getattr(self, "current_folder_name", "")
                    if not folder_name and self.batch_files:
                        folder_name = os.path.basename(os.path.dirname(os.path.abspath(self.batch_files[0])))
                    if not folder_name:
                        folder_name = "X射线 批量工件"

                    user_product_name = (
                        self.panel_control.get_product_name()
                        if hasattr(self, "panel_control") and self.panel_control
                        else ""
                    )
                    product_name = user_product_name or folder_name

                    # 报告抬头四项信息（产品名称/客户名称/批次号/产品编号）
                    report_meta = (
                        self.panel_control.get_report_meta()
                        if hasattr(self, "panel_control") and self.panel_control
                        else {"product_name": "", "customer_name": "", "batch_no": "", "product_no": ""}
                    )

                    # 注入当前判废门限参数
                    cur_params = self.param_panel.get_params() if hasattr(self, "param_panel") and self.param_panel else {}
                    v_th = cur_params.get("void_area_thresh", getattr(self.session, "void_thresh", 0.15))
                    r_th = cur_params.get("reduction_thresh", getattr(self.session, "reduction_thresh", 0.20))
                    for it in completed_items:
                        if "summary_stats" in it:
                            it["summary_stats"]["void_threshold"] = v_th
                            it["summary_stats"]["reduction_threshold"] = r_th

                    export_batch_inspection_pdf(
                        save_path=save_path,
                        batch_items=completed_items,
                        batch_product_name=product_name,
                        batch_folder_name=folder_name,
                        batch_customer_name=report_meta["customer_name"],
                        batch_no=report_meta["batch_no"],
                        batch_product_no=report_meta["product_no"],
                        progress_callback=on_pdf_progress,
                        report_version=ver_tag,
                        version_note=note_str or None,
                    )
                    self._commit_report_exported(ver_num, ver_tag, "PDF", save_path, note_str)
                    progress.close()
                    self.lbl_status_msg.setText(f"批量 PDF 报告 ({ver_tag}) 导出完成: {os.path.basename(save_path)}")
                    show_export_success_dialog(
                        self,
                        f"已成功将 {len(completed_items)} 张工件质检单合并导出至单份 PDF 文件 ({ver_tag}):\n{save_path}",
                        save_path,
                    )
                except Exception as e:
                    progress.close()
                    QMessageBox.critical(self, "导出失败", f"批量生成 PDF 报告失败: {e}")
        else:
            # 单图导出
            if not self.session.solder_records:
                QMessageBox.information(self, "提示", "当前工件尚未产生质检结果，请先执行质检")
                return
            ver_num, ver_tag, note_str = self._resolve_export_version()
            cur_name = os.path.splitext(os.path.basename(self.current_img_path))[0]
            default_name = f"X射线_Report_{cur_name}_{ver_tag}.pdf"
            save_path, _ = QFileDialog.getSaveFileName(
                self,
                "导出 PDF 工业质检单",
                default_name,
                "PDF 文档 (*.pdf)"
            )
            if save_path:
                from PySide6.QtWidgets import QApplication, QProgressDialog
                from PySide6.QtCore import Qt

                progress = QProgressDialog("正在生成单图 PDF 质检报告...", None, 0, 2, self)
                progress.setWindowTitle("导出 PDF 质检单")
                progress.setWindowModality(Qt.WindowModality.WindowModal)
                progress.setMinimumDuration(0)
                progress.setValue(0)
                progress.show()
                QApplication.processEvents()

                def on_single_pdf_progress(cur, total, msg):
                    progress.setMaximum(total)
                    progress.setValue(cur)
                    progress.setLabelText(msg)
                    self.lbl_status_msg.setText(msg)
                    QApplication.processEvents()

                try:
                    stats = self.session.get_summary_stats()
                    cur_params = self.param_panel.get_params() if hasattr(self, "param_panel") and self.param_panel else {}
                    stats["void_threshold"] = cur_params.get("void_area_thresh", getattr(self.session, "void_thresh", 0.15))
                    stats["reduction_threshold"] = cur_params.get("reduction_thresh", getattr(self.session, "reduction_thresh", 0.20))

                    user_product_name = (
                        self.panel_control.get_product_name()
                        if hasattr(self, "panel_control") and self.panel_control
                        else ""
                    )

                    export_inspection_pdf(
                        save_path=save_path,
                        image_name=os.path.basename(self.current_img_path),
                        summary_stats=stats,
                        records=self.session.solder_records,
                        preview_img_path=self.session.inspected_image_path,
                        image_path=self.current_img_path,
                        bridge_defects=self.session.bridge_defects,
                        product_name=user_product_name or None,
                        batch_no=(self.panel_control.get_batch_no() if hasattr(self, "panel_control") and self.panel_control else None),
                        product_no=(self.panel_control.get_product_no() if hasattr(self, "panel_control") and self.panel_control else None),
                        progress_callback=on_single_pdf_progress,
                        report_version=ver_tag,
                        version_note=note_str or None,
                    )
                    self._commit_report_exported(ver_num, ver_tag, "PDF(单图)", save_path, note_str)
                    progress.close()
                    show_export_success_dialog(self, f"PDF 质检单 ({ver_tag}) 已保存至:\n{save_path}", save_path)
                except Exception as e:
                    progress.close()
                    QMessageBox.critical(self, "导出失败", f"生成 PDF 报告失败: {e}")

    def export_excel(self):
        completed_items = self._collect_completed_batch_items()
        if not completed_items:
            # 兜底：若 batch_files 尚未同步但当前 session 已有数据
            if self.session and self.session.solder_records and self.current_img_path:
                completed_items = [{
                    "image_name": os.path.basename(self.current_img_path),
                    "image_path": self.current_img_path,
                    "summary_stats": self.session.get_summary_stats(),
                    "records": list(self.session.solder_records),
                    "preview_img_path": self.session.inspected_image_path or self.current_img_path,
                }]
            else:
                QMessageBox.information(self, "提示", "请先执行质检任务，产生结果后再导出表格")
                return

        # 判定是否为批量导出场景
        is_batch = len(self.batch_files) > 1 and len(completed_items) > 1
        if is_batch:
            msg_box = QMessageBox(self)
            msg_box.setWindowTitle("导出 Excel 报表")
            msg_box.setText(
                f"当前批量检测队列共完成 {len(completed_items)} / {len(self.batch_files)} 张工件质检。\n\n"
                "请选择导出方式："
            )
            btn_batch = msg_box.addButton(f"批量合并导出 ({len(completed_items)} 张多 Sheet 合并为单一 Excel)", QMessageBox.ButtonRole.AcceptRole)
            btn_single = msg_box.addButton("仅导出当前工件单表", QMessageBox.ButtonRole.ActionRole)
            btn_cancel = msg_box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            msg_box.setDefaultButton(btn_batch)
            msg_box.exec()

            clicked = msg_box.clickedButton()
            if clicked == btn_cancel:
                return
            export_as_batch = (clicked == btn_batch)
        else:
            export_as_batch = False

        if export_as_batch:
            ver_num, ver_tag, note_str = self._resolve_export_version()
            now_tag = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            default_name = f"X射线_Batch_Details_{ver_tag}_{now_tag}.xlsx"
            save_path, _ = QFileDialog.getSaveFileName(
                self,
                "批量合并导出 Excel 原始数据明细表",
                default_name,
                "Excel 工作簿 (*.xlsx)"
            )
            if save_path:
                from PySide6.QtWidgets import QApplication, QProgressDialog
                from PySide6.QtCore import Qt

                progress = QProgressDialog("正在准备导出批量 Excel 报表...", None, 0, len(completed_items) + 1, self)
                progress.setWindowTitle("导出 Excel 报表")
                progress.setWindowModality(Qt.WindowModality.WindowModal)
                progress.setMinimumDuration(0)
                progress.setValue(0)
                progress.show()
                QApplication.processEvents()

                def on_excel_progress(cur, total, msg):
                    progress.setMaximum(total)
                    progress.setValue(cur)
                    progress.setLabelText(msg)
                    self.lbl_status_msg.setText(msg)
                    QApplication.processEvents()

                try:
                    export_batch_inspection_excel(
                        save_path=save_path,
                        batch_items=completed_items,
                        progress_callback=on_excel_progress,
                        report_version=ver_tag,
                        version_note=note_str or None,
                    )
                    self._commit_report_exported(ver_num, ver_tag, "Excel", save_path, note_str)
                    progress.close()
                    self.lbl_status_msg.setText(f"批量 Excel 报表 ({ver_tag}) 导出完成: {os.path.basename(save_path)}")
                    show_export_success_dialog(
                        self,
                        f"已成功将 {len(completed_items)} 张工件质检数据合并导出至单一 Excel 文件 ({ver_tag}):\n{save_path}",
                        save_path,
                    )
                except Exception as e:
                    progress.close()
                    QMessageBox.critical(self, "导出失败", f"批量生成 Excel 表格失败: {e}")
        else:
            # 单图导出
            if not self.session.solder_records:
                QMessageBox.information(self, "提示", "当前工件尚未产生质检结果，请先执行质检")
                return
            ver_num, ver_tag, note_str = self._resolve_export_version()
            cur_name = os.path.splitext(os.path.basename(self.current_img_path))[0]
            default_name = f"X射线_Details_{cur_name}_{ver_tag}.xlsx"
            save_path, _ = QFileDialog.getSaveFileName(
                self,
                "导出 Excel 原始数据明细表",
                default_name,
                "Excel 工作簿 (*.xlsx)"
            )
            if save_path:
                from PySide6.QtWidgets import QApplication, QProgressDialog
                from PySide6.QtCore import Qt

                progress = QProgressDialog("正在生成单图 Excel 数据报表...", None, 0, 3, self)
                progress.setWindowTitle("导出 Excel 报表")
                progress.setWindowModality(Qt.WindowModality.WindowModal)
                progress.setMinimumDuration(0)
                progress.setValue(0)
                progress.show()
                QApplication.processEvents()

                def on_single_excel_progress(cur, total, msg):
                    progress.setMaximum(total)
                    progress.setValue(cur)
                    progress.setLabelText(msg)
                    self.lbl_status_msg.setText(msg)
                    QApplication.processEvents()

                try:
                    export_inspection_excel(
                        save_path=save_path,
                        image_name=os.path.basename(self.current_img_path),
                        summary_stats=self.session.get_summary_stats(),
                        records=self.session.solder_records,
                        progress_callback=on_single_excel_progress,
                        report_version=ver_tag,
                        version_note=note_str or None,
                    )
                    self._commit_report_exported(ver_num, ver_tag, "Excel(单图)", save_path, note_str)
                    progress.close()
                    show_export_success_dialog(self, f"Excel 数据表 ({ver_tag}) 已保存至:\n{save_path}", save_path)
                except Exception as e:
                    progress.close()
                    QMessageBox.critical(self, "导出失败", f"生成 Excel 表格失败: {e}")

    def _start_background_model_preload(self):
        """后台守护线程静默预加载检测器模型，消除首张图片的冷启动等待，且不阻塞 UI 交互"""
        import threading
        def _preload_worker():
            try:
                from xray_void_seg import get_detector_instance
                device, _, _ = hardware_sniffer.resolve_device(self.config.hardware_device)
                det = get_detector_instance(self.config.weights_path, device=device)
                # 🌟 交给检测器内部统一预热：使用与正式推理相同的 img_size，
                # 并与正式推理共用互斥锁，避免 640 空跑与 1280 质检并发踩踏 Detect.grid 缓存
                det.warmup()
            except Exception:
                pass

        t = threading.Thread(target=_preload_worker, daemon=True, name="ModelWarmupThread")
        t.start()
