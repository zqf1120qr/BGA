# -*- coding: utf-8 -*-
"""
🌟 8 点自由交互式 ROI 裁剪选框图元 (Roi Crop Item)
--------------------------------------------------
完美对齐原有 Web 页面图 2 的裁剪交互形态：
1. 具备 8 个高亮橙色方块调节把手 (四角 + 四边中点)；
2. 鼠标悬停自动呈现相应方位的缩放光标；
3. 中心区域支持自由拖拽整体移动；
4. 边界吸附与有效范围约束；
5. 提供快捷接口输出标准整数坐标 (x1, y1, x2, y2)。

配色说明：X-Ray 底图为灰白系，原白色选框几乎不可见，现改为
「暗晕描边 + 亮橙虚框 + 四角 L 形角标」，在深灰基底与白亮焊盘上均高对比可辨。
"""
from __future__ import annotations

from typing import Optional
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QCursor, QPainter, QPen
from PySide6.QtWidgets import (
    QGraphicsItem,
    QStyleOptionGraphicsItem,
    QWidget,
)


class RoiCropGraphicsItem(QGraphicsItem):
    HANDLE_SIZE = 12.0

    # 裁剪选框主题色 (亮橙，与缺陷标注的 绿/黄/红/洋红/青 均不撞色)
    COLOR_ACCENT = QColor(255, 150, 20, 255)      # 主亮橙 (边框/把手)
    COLOR_ACCENT_LIGHT = QColor(255, 168, 40, 255)  # 四角角标
    COLOR_HALO = QColor(4, 8, 16, 210)            # 暗晕描边
    COLOR_FILL = QColor(255, 138, 0, 26)          # 选区蒙版

    # 8 个把手方位标识
    HANDLE_NONE = 0
    HANDLE_TOP_LEFT = 1
    HANDLE_TOP = 2
    HANDLE_TOP_RIGHT = 3
    HANDLE_RIGHT = 4
    HANDLE_BOTTOM_RIGHT = 5
    HANDLE_BOTTOM = 6
    HANDLE_BOTTOM_LEFT = 7
    HANDLE_LEFT = 8
    HANDLE_INSIDE = 9

    def __init__(self, initial_rect: QRectF, max_bounds: QRectF, parent=None):
        super().__init__(parent)
        self.rect = QRectF(initial_rect)
        self.max_bounds = QRectF(max_bounds)

        self.current_handle = self.HANDLE_NONE
        self.drag_start_pos = QPointF()
        self.drag_start_rect = QRectF()

        self.setAcceptHoverEvents(True)
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)
        self.setZValue(100.0)  # 置于标注图层上方

    def boundingRect(self) -> QRectF:
        m = self.HANDLE_SIZE + 4.0
        return self.rect.adjusted(-m, -m, m, m)

    def get_crop_rect(self) -> tuple[int, int, int, int]:
        """返回规整后的正向整数裁剪坐标 (x1, y1, x2, y2)"""
        norm = self.rect.normalized()
        x1 = max(0, int(round(norm.left())))
        y1 = max(0, int(round(norm.top())))
        x2 = min(int(round(self.max_bounds.width())), int(round(norm.right())))
        y2 = min(int(round(self.max_bounds.height())), int(round(norm.bottom())))
        return (x1, y1, x2, y2)

    def _get_handles(self) -> dict[int, QRectF]:
        s = self.HANDLE_SIZE
        r = self.rect
        return {
            self.HANDLE_TOP_LEFT: QRectF(r.left() - s / 2, r.top() - s / 2, s, s),
            self.HANDLE_TOP: QRectF(r.center().x() - s / 2, r.top() - s / 2, s, s),
            self.HANDLE_TOP_RIGHT: QRectF(r.right() - s / 2, r.top() - s / 2, s, s),
            self.HANDLE_RIGHT: QRectF(r.right() - s / 2, r.center().y() - s / 2, s, s),
            self.HANDLE_BOTTOM_RIGHT: QRectF(r.right() - s / 2, r.bottom() - s / 2, s, s),
            self.HANDLE_BOTTOM: QRectF(r.center().x() - s / 2, r.bottom() - s / 2, s, s),
            self.HANDLE_BOTTOM_LEFT: QRectF(r.left() - s / 2, r.bottom() - s / 2, s, s),
            self.HANDLE_LEFT: QRectF(r.left() - s / 2, r.center().y() - s / 2, s, s),
        }

    def _detect_handle(self, pos: QPointF) -> int:
        handles = self._get_handles()
        for h_type, h_rect in handles.items():
            if h_rect.contains(pos):
                return h_type
        if self.rect.contains(pos):
            return self.HANDLE_INSIDE
        return self.HANDLE_NONE

    def hoverMoveEvent(self, event):
        h = self._detect_handle(event.pos())
        if h in (self.HANDLE_TOP_LEFT, self.HANDLE_BOTTOM_RIGHT):
            self.setCursor(QCursor(Qt.CursorShape.SizeFDiagCursor))
        elif h in (self.HANDLE_TOP_RIGHT, self.HANDLE_BOTTOM_LEFT):
            self.setCursor(QCursor(Qt.CursorShape.SizeBDiagCursor))
        elif h in (self.HANDLE_TOP, self.HANDLE_BOTTOM):
            self.setCursor(QCursor(Qt.CursorShape.SizeVerCursor))
        elif h in (self.HANDLE_LEFT, self.HANDLE_RIGHT):
            self.setCursor(QCursor(Qt.CursorShape.SizeHorCursor))
        elif h == self.HANDLE_INSIDE:
            self.setCursor(QCursor(Qt.CursorShape.SizeAllCursor))
        else:
            self.setCursor(QCursor(Qt.CursorShape.ArrowCursor))
        super().hoverMoveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.current_handle = self._detect_handle(event.pos())
            self.drag_start_pos = event.pos()
            self.drag_start_rect = QRectF(self.rect)
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.current_handle == self.HANDLE_NONE:
            return

        delta = event.pos() - self.drag_start_pos
        r = QRectF(self.drag_start_rect)
        min_size = 40.0

        if self.current_handle == self.HANDLE_INSIDE:
            # 整体平移
            r.translate(delta.x(), delta.y())
            # 约束在 max_bounds 内
            if r.left() < self.max_bounds.left():
                r.moveLeft(self.max_bounds.left())
            if r.top() < self.max_bounds.top():
                r.moveTop(self.max_bounds.top())
            if r.right() > self.max_bounds.right():
                r.moveRight(self.max_bounds.right())
            if r.bottom() > self.max_bounds.bottom():
                r.moveBottom(self.max_bounds.bottom())

        else:
            # 8 点缩放拉伸
            if self.current_handle in (self.HANDLE_LEFT, self.HANDLE_TOP_LEFT, self.HANDLE_BOTTOM_LEFT):
                new_left = min(r.right() - min_size, r.left() + delta.x())
                r.setLeft(max(self.max_bounds.left(), new_left))

            if self.current_handle in (self.HANDLE_RIGHT, self.HANDLE_TOP_RIGHT, self.HANDLE_BOTTOM_RIGHT):
                new_right = max(r.left() + min_size, r.right() + delta.x())
                r.setRight(min(self.max_bounds.right(), new_right))

            if self.current_handle in (self.HANDLE_TOP, self.HANDLE_TOP_LEFT, self.HANDLE_TOP_RIGHT):
                new_top = min(r.bottom() - min_size, r.top() + delta.y())
                r.setTop(max(self.max_bounds.top(), new_top))

            if self.current_handle in (self.HANDLE_BOTTOM, self.HANDLE_BOTTOM_LEFT, self.HANDLE_BOTTOM_RIGHT):
                new_bottom = max(r.top() + min_size, r.bottom() + delta.y())
                r.setBottom(min(self.max_bounds.bottom(), new_bottom))

        self.prepareGeometryChange()
        self.rect = r
        self.update()
        event.accept()

    def mouseReleaseEvent(self, event):
        self.current_handle = self.HANDLE_NONE
        super().mouseReleaseEvent(event)

    def paint(self, painter: QPainter, option: QStyleOptionGraphicsItem, widget: Optional[QWidget] = None):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = self.rect

        # 选中区域的极淡暖色蒙版：与灰度底图形成色相区分，又不会遮盖焊点细节
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(self.COLOR_FILL))
        painter.drawRect(r)

        # 1. 双描边"暗晕 + 亮橙虚框"：暗晕保证在白亮焊盘上可见，亮橙保证在深灰基底上醒目，
        #    两条描边均使用 cosmetic 画笔，任意缩放下线宽恒定为屏幕像素，不会在自适应缩小时细到看不见。
        halo_pen = QPen(self.COLOR_HALO, 5.0, Qt.PenStyle.SolidLine)
        halo_pen.setCosmetic(True)
        halo_pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        painter.setPen(halo_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(r)

        core_pen = QPen(self.COLOR_ACCENT, 2.2, Qt.PenStyle.DashLine)
        core_pen.setCosmetic(True)
        core_pen.setDashPattern([6.0, 3.5])
        painter.setPen(core_pen)
        painter.drawRect(r)

        # 2. 四角加粗 L 形角标：边框被图像内容干扰时，四个角依然能一眼锁定裁剪范围
        bracket = max(10.0, min(r.width(), r.height()) * 0.12)
        bracket = min(bracket, r.width() * 0.4, r.height() * 0.4)
        corner_pen = QPen(self.COLOR_ACCENT_LIGHT, 3.4, Qt.PenStyle.SolidLine)
        corner_pen.setCosmetic(True)
        corner_pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        painter.setPen(corner_pen)
        painter.drawLine(QPointF(r.left(), r.top()), QPointF(r.left() + bracket, r.top()))
        painter.drawLine(QPointF(r.left(), r.top()), QPointF(r.left(), r.top() + bracket))
        painter.drawLine(QPointF(r.right(), r.top()), QPointF(r.right() - bracket, r.top()))
        painter.drawLine(QPointF(r.right(), r.top()), QPointF(r.right(), r.top() + bracket))
        painter.drawLine(QPointF(r.left(), r.bottom()), QPointF(r.left() + bracket, r.bottom()))
        painter.drawLine(QPointF(r.left(), r.bottom()), QPointF(r.left(), r.bottom() - bracket))
        painter.drawLine(QPointF(r.right(), r.bottom()), QPointF(r.right() - bracket, r.bottom()))
        painter.drawLine(QPointF(r.right(), r.bottom()), QPointF(r.right(), r.bottom() - bracket))

        # 3. 绘制 8 个高亮橙色把手 (深色描边确保亮区/暗区都能看清)
        handles = self._get_handles()
        handle_pen = QPen(QColor(6, 10, 18, 235), 1.2)
        handle_pen.setCosmetic(True)
        handle_brush = QBrush(self.COLOR_ACCENT)
        for h_rect in handles.values():
            painter.setPen(handle_pen)
            painter.setBrush(handle_brush)
            painter.drawRect(h_rect)
            # 把手中心小白点，进一步强化抓取点的视觉锚定
            cx, cy = h_rect.center().x(), h_rect.center().y()
            dot = h_rect.width() * 0.26
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(QColor(255, 255, 255, 235)))
            painter.drawRect(QRectF(cx - dot / 2, cy - dot / 2, dot, dot))
