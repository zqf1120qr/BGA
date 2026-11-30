# -*- coding: utf-8 -*-
"""
🌟 核心图像主视口交互画布 (Image Graphics Canvas)
--------------------------------------------------
基于 QGraphicsView + QGraphicsScene 实现的工业级主视口：
1. 底图与标注图层彻底解耦，矢量图元零延迟硬件加速；
2. 滚轮以鼠标指针为中心平滑缩放 (0.1x ~ 20.0x)；
3. 鼠标右键或中键丝滑拖拽平移视口；
4. 【空格键秒切透视】：按住空格键 0ms 瞬间透视纯净原图，松开瞬间恢复标注；
5. 交互式 8 点 ROI 自由拉伸裁剪模式无缝嵌入；
6. 悬停浮动数据微探针定位展示；
7. 视口与缺陷列表双向居中平移定位。
"""
from __future__ import annotations

from typing import List, Optional, Tuple
import numpy as np

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QPainter,
    QPen,
    QPixmap,
    QWheelEvent,
    QKeyEvent,
)
from PySide6.QtWidgets import (
    QGraphicsEllipseItem,
    QGraphicsItem,
    QGraphicsLineItem,
    QGraphicsPixmapItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
    QWidget,
)

from desktop_app.core.image_converter import cv_mat_to_qpixmap
from desktop_app.core.inspection_manager import SolderBallRecord
from desktop_app.ui.viewports.hover_hud import HoverHudWidget
from desktop_app.ui.viewports.roi_crop_item import RoiCropGraphicsItem
from desktop_app.ui.viewports.solder_item import SolderBallGraphicsItem
from desktop_app.ui.viewports.bridge_item import BridgeDefectGraphicsItem


class ImageCanvasView(QGraphicsView):
    sig_ball_selected = Signal(int)           # 焊球被点击选中信号 (传递 ball_index)
    sig_ball_review_toggled = Signal(int)     # 焊球复核切换信号 (传递 ball_index)
    sig_ball_review_mode = Signal(int, str)   # 焊球复核模式信号 (ball_index, 'PASS'|'IGNORED'|'RESTORE')
    sig_bridge_review_toggled = Signal(int)   # 桥连复核切换信号 (传递 bridge_index)
    sig_bridge_review_mode = Signal(int, str) # 桥连复核模式信号 (bridge_index, 'PASS'|'IGNORED'|'RESTORE')
    sig_crop_confirmed = Signal(tuple)        # 裁剪确认信号 (传递 (x1, y1, x2, y2))
    sig_crop_cancelled = Signal()             # 裁剪取消信号
    sig_zoom_changed = Signal(float)          # 缩放比例改变信号 (例如 1.25 即 125%)
    sig_annotations_restored = Signal(int)    # 一键恢复所有隐藏标注信号 (传递恢复数量)
    sig_supplement_point = Signal(float, float) # 补检单点点击 (cx, cy)
    sig_supplement_roi = Signal(tuple)        # 补检框选区域 (x1, y1, x2, y2)
    sig_supplement_cancelled = Signal()       # ESC/右键退出补检模式
    sig_batch_review_point = Signal(float, float, str)  # 批量排除模式单击 (cx, cy, 'PASS'|'IGNORED'|'RESTORE')
    sig_batch_review_roi = Signal(tuple, str)           # 批量排除模式框选 ((x1, y1, x2, y2), 'PASS'|'IGNORED'|'RESTORE')
    sig_batch_review_cancelled = Signal()               # ESC/右键退出批量排除模式


    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.scene = QGraphicsScene(self)
        self.setScene(self.scene)

        # 视口渲染参数配置
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setBackgroundBrush(QBrush(QColor(11, 15, 25)))  # 工业深色背景 (#0b0f19)

        # 内部核心图元与图层
        self.pixmap_item: Optional[QGraphicsPixmapItem] = None
        self.solder_items: List[SolderBallGraphicsItem] = []
        self.bridge_items: List[QGraphicsItem] = []
        self.crop_item: Optional[RoiCropGraphicsItem] = None
        self.hover_hud = HoverHudWidget(self.viewport())

        # 状态
        self.current_zoom = 1.0
        self._is_fit_mode = True                  # 是否处于随窗口自适应模式
        self.current_view_mode = "all_outline"
        self.current_alpha = 1.0
        self.is_space_pressed = False
        self.is_crop_mode = False
        self.is_supplement_mode = False
        self._supp_drawing = False
        self._supp_start_scene = QPointF()
        self._supp_rect_item: Optional[QGraphicsRectItem] = None
        self.batch_review_mode: Optional[str] = None
        self._review_drawing = False
        self._review_start_scene = QPointF()
        self._review_rect_item: Optional[QGraphicsRectItem] = None
        self._review_effective_mode: str = ""
        self.raw_image_width = 0
        self.raw_image_height = 0

        # 平移拖拽支持
        self._is_panning = False
        self._pan_start_pos = QPointF()

    # ==============================================================
    # ================= 🌟 [底图与标注装载] =========================
    # ==============================================================
    def set_image_mat(self, cv_img: np.ndarray):
        """设置并加载底图，清空历史图元"""
        self.scene.clear()
        self.solder_items.clear()
        self.bridge_items.clear()
        self.crop_item = None
        self._supp_rect_item = None
        self._supp_drawing = False
        self._review_rect_item = None
        self._review_drawing = False
        self.hover_hud.hide()

        if cv_img is None or cv_img.size == 0:
            self.pixmap_item = None
            self.raw_image_width = 0
            self.raw_image_height = 0
            self.scene.setSceneRect(0, 0, 10, 10)
            self.viewport().update()
            return

        h, w = cv_img.shape[:2]
        self.raw_image_width = w
        self.raw_image_height = h

        pixmap = cv_mat_to_qpixmap(cv_img)
        self.pixmap_item = QGraphicsPixmapItem(pixmap)
        self.pixmap_item.setZValue(0.0)  # 底图置于最底层
        self.scene.addItem(self.pixmap_item)
        self.scene.setSceneRect(0, 0, w, h)
        self.fit_in_view()

    def load_inspection_overlay(
        self,
        records: List[SolderBallRecord],
        bridge_defects: List[dict],
        view_mode: str = "all_outline",
        alpha: float = 1.0,
    ):
        """加载矢量焊球与桥连标注图元"""
        # 清除旧的矢量标注
        for item in self.solder_items:
            self.scene.removeItem(item)
        for item in self.bridge_items:
            self.scene.removeItem(item)
        self.solder_items.clear()
        self.bridge_items.clear()

        self.current_view_mode = view_mode
        self.current_alpha = alpha

        # 1. 批量构建焊球矢量图元
        for rec in records:
            item = SolderBallGraphicsItem(
                record=rec,
                on_clicked_callback=self._handle_ball_clicked,
                on_hover_enter_callback=self._handle_hover_enter,
                on_hover_leave_callback=self._handle_hover_leave,
                on_review_toggled_callback=self.sig_ball_review_toggled.emit,
                on_review_mode_callback=self.sig_ball_review_mode.emit,
            )
            item.setZValue(10.0)
            item.set_view_mode(self.current_view_mode)
            item.set_alpha(self.current_alpha)
            self.scene.addItem(item)
            self.solder_items.append(item)

        # 2. 批量构建桥连短路矢量图元 (无文字、无中心连线、无填充覆盖、仅描轮廓、可调透明度、点击独立消隐)
        for idx, b in enumerate(bridge_defects):
            b_item = BridgeDefectGraphicsItem(
                bridge_data=b,
                bridge_index=idx,
                on_review_toggled_callback=self.sig_bridge_review_toggled.emit,
                on_review_mode_callback=self.sig_bridge_review_mode.emit,
            )
            b_item.set_view_mode(self.current_view_mode)
            b_item.set_alpha(self.current_alpha)
            self.scene.addItem(b_item)
            self.bridge_items.append(b_item)

    # ==============================================================
    # ================= [视图模式与透明度控制] ====================
    # ==============================================================
    def set_view_mode(self, mode: str):
        self.current_view_mode = mode
        for item in self.solder_items:
            item.set_view_mode(mode)
        for b_item in self.bridge_items:
            b_item.set_view_mode(mode)

    def set_overlay_alpha(self, alpha: float):
        self.current_alpha = alpha
        for item in self.solder_items:
            item.set_alpha(alpha)
        for b_item in self.bridge_items:
            b_item.set_alpha(alpha)

    def refresh_solder_items(self):
        """通知所有焊球与桥连图元刷新自身重判颜色"""
        for item in self.solder_items:
            item.update()
        for b_item in self.bridge_items:
            b_item.update()


    def highlight_ball(self, ball_index: int, zoom_to: bool = True, min_zoom: float = 1.2):
        """在视口中高亮选中指定序号的焊球并平滑聚焦；若 ball_index < 0 则清除选中"""
        self._current_selected_ball_index = ball_index
        if ball_index < 0:
            self.clear_highlight()
            return

        target_item = None
        for item in self.solder_items:
            if item.record.index == ball_index:
                if zoom_to and getattr(item.record, "is_user_hidden", False):
                    item.record.is_user_hidden = False
                item.set_selected_highlight(True)
                target_item = item
            else:
                item.set_selected_highlight(False)

        if target_item and zoom_to:
            self.centerOn(target_item)
            if self.current_zoom < min_zoom:
                self.set_zoom(min_zoom)

    def clear_highlight(self):
        """清除全部焊球选中高亮与定位准星靶心"""
        self._current_selected_ball_index = -1
        for item in self.solder_items:
            if item.is_selected:
                item.set_selected_highlight(False)

    def restore_all_annotations_visibility(self) -> int:
        """一键恢复所有被手动点击隐藏/消隐的焊点与缺陷标注，返回恢复的数量"""
        restored_count = 0
        for item in self.solder_items:
            if getattr(item.record, "is_user_hidden", False):
                item.record.is_user_hidden = False
                item.update()
                restored_count += 1
        for b_item in self.bridge_items:
            if getattr(b_item, "is_user_hidden", False):
                b_item.is_user_hidden = False
                b_item.update()
                restored_count += 1
        self.viewport().update()
        return restored_count

    # ==============================================================
    # ================= 🌟 [ROI 裁剪选框控制] =======================
    # ==============================================================
    def enter_crop_mode(self):
        """进入 8 点自由拉伸交互裁剪模式"""
        if self.is_crop_mode or self.raw_image_width == 0:
            return
        if self.is_supplement_mode:
            self.set_supplement_mode(False)
            self.sig_supplement_cancelled.emit()
        if self.batch_review_mode:
            self.set_batch_review_mode(None)
            self.sig_batch_review_cancelled.emit()
        self.is_crop_mode = True

        # 默认裁剪框居中占图像 75% 区域
        w = self.raw_image_width
        h = self.raw_image_height
        cx1 = w * 0.12
        cy1 = h * 0.12
        cw = w * 0.76
        ch = h * 0.76

        self.crop_item = RoiCropGraphicsItem(
            initial_rect=QRectF(cx1, cy1, cw, ch),
            max_bounds=QRectF(0, 0, w, h)
        )
        self.scene.addItem(self.crop_item)

    def confirm_crop(self) -> Optional[Tuple[int, int, int, int]]:
        """确认裁剪并返回选框坐标"""
        if not self.is_crop_mode or not self.crop_item:
            return None
        rect = self.crop_item.get_crop_rect()
        self.exit_crop_mode()
        self.sig_crop_confirmed.emit(rect)
        return rect

    def cancel_crop(self):
        """取消裁剪选框"""
        self.exit_crop_mode()
        self.sig_crop_cancelled.emit()

    def exit_crop_mode(self):
        if self.crop_item and self.crop_item.scene():
            self.scene.removeItem(self.crop_item)
        self.crop_item = None
        self.is_crop_mode = False

    # ==============================================================
    # ================= 🌟 [滚轮缩放与平移事件] =====================
    # ==============================================================
    def wheelEvent(self, event: QWheelEvent):
        self.hover_hud.hide()
        zoom_in_factor = 1.15
        zoom_out_factor = 1.0 / zoom_in_factor

        if event.angleDelta().y() > 0:
            factor = zoom_in_factor
        else:
            factor = zoom_out_factor

        new_zoom = self.current_zoom * factor
        if 0.05 <= new_zoom <= 30.0:
            self._is_fit_mode = False  # 退出随窗口自适应模式，进入自由缩放
            self.scale(factor, factor)
            self.current_zoom = self.transform().m11()
            self.sig_zoom_changed.emit(self.current_zoom)

    def set_supplement_mode(self, enabled: bool):
        """开启/关闭画布点选+框选智能补检模式"""
        if enabled and self.batch_review_mode:
            self.set_batch_review_mode(None)
        self.is_supplement_mode = bool(enabled)
        self._supp_drawing = False
        if self._supp_rect_item is not None:
            if self._supp_rect_item.scene() is self.scene:
                self.scene.removeItem(self._supp_rect_item)
            self._supp_rect_item = None
        if self.is_supplement_mode:
            self.setCursor(Qt.CursorShape.CrossCursor)
        elif not self.batch_review_mode:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def set_batch_review_mode(self, mode: Optional[str]):
        """开启/关闭画布框选/点选批量排除误检模式 ('PASS' | 'IGNORED' | None)"""
        norm_mode = (mode or "").upper() or None
        if norm_mode and self.is_supplement_mode:
            self.set_supplement_mode(False)
        self.batch_review_mode = norm_mode
        self._review_drawing = False
        self._review_effective_mode = ""
        if self._review_rect_item is not None:
            if self._review_rect_item.scene() is self.scene:
                self.scene.removeItem(self._review_rect_item)
            self._review_rect_item = None
        if self.batch_review_mode:
            self.setCursor(Qt.CursorShape.CrossCursor)
        elif not self.is_supplement_mode:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def mousePressEvent(self, event):
        self.hover_hud.hide()
        pos = event.position().toPoint()

        # 0. 补检模式：左键点击(单点)或拖拽(框选)；右键取消退出补检
        if self.is_supplement_mode:
            if event.button() == Qt.MouseButton.LeftButton:
                scene_pt = self.mapToScene(pos)
                self._supp_drawing = True
                self._supp_start_scene = scene_pt
                if self._supp_rect_item is not None:
                    if self._supp_rect_item.scene() is self.scene:
                        self.scene.removeItem(self._supp_rect_item)
                self._supp_rect_item = QGraphicsRectItem(QRectF(scene_pt, scene_pt))
                pen = QPen(QColor(56, 189, 248), 1.8, Qt.PenStyle.DashLine)
                pen.setCosmetic(True)
                self._supp_rect_item.setPen(pen)
                self._supp_rect_item.setBrush(QBrush(QColor(56, 189, 248, 35)))
                self._supp_rect_item.setZValue(90.0)
                self.scene.addItem(self._supp_rect_item)
                event.accept()
                return
            elif event.button() == Qt.MouseButton.RightButton:
                self.set_supplement_mode(False)
                self.sig_supplement_cancelled.emit()
                event.accept()
                return

        # 0.5 批量框选排除误检/软件误检模式：左键点击或拖拽；按住 Shift 撤销恢复；右键退出
        if self.batch_review_mode:
            if event.button() == Qt.MouseButton.LeftButton:
                scene_pt = self.mapToScene(pos)
                self._review_drawing = True
                self._review_start_scene = scene_pt
                is_shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                self._review_effective_mode = "RESTORE" if is_shift else self.batch_review_mode
                if self._review_rect_item is not None:
                    if self._review_rect_item.scene() is self.scene:
                        self.scene.removeItem(self._review_rect_item)
                self._review_rect_item = QGraphicsRectItem(QRectF(scene_pt, scene_pt))
                if self._review_effective_mode == "RESTORE":
                    stroke, fill = QColor(245, 158, 11), QColor(245, 158, 11, 42)
                elif self._review_effective_mode == "PASS":
                    stroke, fill = QColor(16, 185, 129), QColor(16, 185, 129, 42)
                else:
                    stroke, fill = QColor(239, 68, 68), QColor(239, 68, 68, 42)
                pen = QPen(stroke, 1.8, Qt.PenStyle.DashLine)
                pen.setCosmetic(True)
                self._review_rect_item.setPen(pen)
                self._review_rect_item.setBrush(QBrush(fill))
                self._review_rect_item.setZValue(90.0)
                self.scene.addItem(self._review_rect_item)
                event.accept()
                return
            elif event.button() == Qt.MouseButton.RightButton:
                self.set_batch_review_mode(None)
                self.sig_batch_review_cancelled.emit()
                event.accept()
                return

        # 1. 鼠标中键或右键：在视口任意位置均可即时平移
        if event.button() in (Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton):
            self._is_panning = True
            self._pan_start_pos = pos
            self._pan_moved_total = 0
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return

        # 2. 鼠标左键：在底图、空白处或焊点间隙按住即可直接平移拖拽
        if event.button() == Qt.MouseButton.LeftButton:
            item = self.itemAt(pos)
            is_interactive = isinstance(item, (SolderBallGraphicsItem, BridgeDefectGraphicsItem, RoiCropGraphicsItem))
            if not is_interactive or item in (None, self.pixmap_item):
                self._is_panning = True
                self._pan_start_pos = pos
                self._pan_moved_total = 0
                self._clicked_blank_pos = pos
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                event.accept()
                return

        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.is_supplement_mode and self._supp_drawing and self._supp_rect_item is not None:
            cur_scene = self.mapToScene(event.position().toPoint())
            rect = QRectF(self._supp_start_scene, cur_scene).normalized()
            self._supp_rect_item.setRect(rect)
            event.accept()
            return
        if self.batch_review_mode and self._review_drawing and self._review_rect_item is not None:
            cur_scene = self.mapToScene(event.position().toPoint())
            rect = QRectF(self._review_start_scene, cur_scene).normalized()
            self._review_rect_item.setRect(rect)
            event.accept()
            return
        if self._is_panning:
            pos = event.position().toPoint()
            delta = pos - self._pan_start_pos
            self._pan_moved_total = getattr(self, "_pan_moved_total", 0) + abs(delta.x()) + abs(delta.y())
            self._pan_start_pos = pos
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.is_supplement_mode and self._supp_drawing and event.button() == Qt.MouseButton.LeftButton:
            self._supp_drawing = False
            cur_scene = self.mapToScene(event.position().toPoint())
            rect = QRectF(self._supp_start_scene, cur_scene).normalized()
            if self._supp_rect_item is not None:
                if self._supp_rect_item.scene() is self.scene:
                    self.scene.removeItem(self._supp_rect_item)
                self._supp_rect_item = None
            if rect.width() < 8.0 and rect.height() < 8.0:
                self.sig_supplement_point.emit(float(cur_scene.x()), float(cur_scene.y()))
            else:
                self.sig_supplement_roi.emit((float(rect.left()), float(rect.top()), float(rect.right()), float(rect.bottom())))
            event.accept()
            return
        if self.batch_review_mode and self._review_drawing and event.button() == Qt.MouseButton.LeftButton:
            self._review_drawing = False
            cur_scene = self.mapToScene(event.position().toPoint())
            rect = QRectF(self._review_start_scene, cur_scene).normalized()
            eff_mode = self._review_effective_mode or self.batch_review_mode
            self._review_effective_mode = ""
            if self._review_rect_item is not None:
                if self._review_rect_item.scene() is self.scene:
                    self.scene.removeItem(self._review_rect_item)
                self._review_rect_item = None
            if rect.width() < 8.0 and rect.height() < 8.0:
                self.sig_batch_review_point.emit(float(cur_scene.x()), float(cur_scene.y()), eff_mode)
            else:
                self.sig_batch_review_roi.emit(
                    (float(rect.left()), float(rect.top()), float(rect.right()), float(rect.bottom())),
                    eff_mode,
                )
            event.accept()
            return
        if self._is_panning:
            self._is_panning = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
            # 若移动总位移极小（< 5px），说明用户是在空白处轻微单击，触发取消选中与准星
            if getattr(self, "_pan_moved_total", 0) < 5 and hasattr(self, "_clicked_blank_pos"):
                self.clear_highlight()
                self.sig_ball_selected.emit(-1)
            self._clicked_blank_pos = None
            event.accept()
            return
        super().mouseReleaseEvent(event)

    # ==============================================================
    # ================= 🌟 [空格键秒切透视原图核心机制] =============
    # ==============================================================
    def keyPressEvent(self, event: QKeyEvent):
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self.is_space_pressed = True
            self.hover_hud.hide()
            # 瞬间隐藏所有标注图元，100% 露出纯净底层 X-ray 原图
            for item in self.solder_items:
                item.setVisible(False)
            for b_item in self.bridge_items:
                b_item.setVisible(False)
            event.accept()
            return
        elif event.key() == Qt.Key.Key_R and not event.isAutoRepeat():
            # R 键快捷切换当前选中焊球的复核状态 (排除误检 / 恢复)
            sel_idx = getattr(self, "_current_selected_ball_index", -1)
            if sel_idx > 0:
                self.sig_ball_review_toggled.emit(sel_idx)
                event.accept()
                return
        elif event.key() == Qt.Key.Key_Escape and not event.isAutoRepeat():
            if self.is_supplement_mode:
                self.set_supplement_mode(False)
                self.sig_supplement_cancelled.emit()
                event.accept()
                return
            if self.batch_review_mode:
                self.set_batch_review_mode(None)
                self.sig_batch_review_cancelled.emit()
                event.accept()
                return
            # Esc 键：一键恢复所有被手动点击隐藏/消隐的缺陷标注显示
            restored = self.restore_all_annotations_visibility()
            self.sig_annotations_restored.emit(restored)
            event.accept()
            return
        elif event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            event.ignore()
            return
        super().keyPressEvent(event)


    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._is_fit_mode and not self.is_crop_mode and self.pixmap_item:
            self.fit_in_view()

    def keyReleaseEvent(self, event: QKeyEvent):
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self.is_space_pressed = False
            # 松开空格键瞬间恢复所有标注图元
            for item in self.solder_items:
                item.setVisible(True)
            for b_item in self.bridge_items:
                b_item.setVisible(self.current_view_mode != "raw_image")
            event.accept()
            return
        super().keyReleaseEvent(event)

    # ==============================================================
    # ================= 🌟 [视口辅助缩放工具] =======================
    # ==============================================================
    def fit_in_view(self):
        """自适应窗口居中"""
        if self.pixmap_item:
            self._is_fit_mode = True
            self.resetTransform()
            self.fitInView(self.pixmap_item, Qt.AspectRatioMode.KeepAspectRatio)
            self.current_zoom = self.transform().m11()
            self.sig_zoom_changed.emit(self.current_zoom)

    def set_zoom(self, target_zoom: float):
        self._is_fit_mode = False
        ratio = target_zoom / (self.current_zoom if self.current_zoom > 0 else 1.0)
        self.scale(ratio, ratio)
        self.current_zoom = self.transform().m11()
        self.sig_zoom_changed.emit(self.current_zoom)

    def zoom_1to1(self):
        """1:1 像素真实还原"""
        self._is_fit_mode = False
        self.resetTransform()
        self.current_zoom = 1.0
        self.sig_zoom_changed.emit(self.current_zoom)

    def zoom_in(self, factor: float = 1.25):
        """视口放大"""
        self.hover_hud.hide()
        new_zoom = self.current_zoom * factor
        if new_zoom <= 30.0:
            self._is_fit_mode = False
            self.scale(factor, factor)
            self.current_zoom = self.transform().m11()
            self.sig_zoom_changed.emit(self.current_zoom)

    def zoom_out(self, factor: float = 1.25):
        """视口缩小"""
        self.hover_hud.hide()
        new_zoom = self.current_zoom / factor
        if new_zoom >= 0.05:
            self._is_fit_mode = False
            self.scale(1.0 / factor, 1.0 / factor)
            self.current_zoom = self.transform().m11()
            self.sig_zoom_changed.emit(self.current_zoom)

    def drawForeground(self, painter: QPainter, rect: QRectF):
        super().drawForeground(painter, rect)
        if self.pixmap_item is None:
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            vw = self.viewport().width()
            vh = self.viewport().height()

            painter.resetTransform()
            box_w, box_h = 380, 96
            bx = (vw - box_w) / 2
            by = (vh - box_h) / 2

            painter.setPen(QPen(QColor(39, 52, 73, 180), 1, Qt.PenStyle.DashLine))
            painter.setBrush(QBrush(QColor(17, 23, 38, 140)))
            painter.drawRoundedRect(QRectF(bx, by, box_w, box_h), 8, 8)

            painter.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
            painter.setPen(QColor(148, 163, 184))
            painter.drawText(QRectF(bx, by + 18, box_w, 24), Qt.AlignmentFlag.AlignCenter, "X射线 图像显示区域 (请先打开图片)")

            painter.setFont(QFont("Segoe UI", 9))
            painter.setPen(QColor(100, 116, 139))
            painter.drawText(QRectF(bx, by + 50, box_w, 20), Qt.AlignmentFlag.AlignCenter, "请点击左侧【打开单张图片】或【批量检测目录】载入图像")
            painter.restore()

    # ==============================================================
    # ================= 🌟 [事件回调处理] ===========================
    # ==============================================================
    def _handle_ball_clicked(self, ball_index: int):
        current_sel = getattr(self, "_current_selected_ball_index", -1)
        if current_sel == ball_index:
            # 再次点击同一焊球：取消选中并隐藏准星 (Toggle 取消)
            self._current_selected_ball_index = -1
            self.clear_highlight()
            self.sig_ball_selected.emit(-1)
        else:
            self._current_selected_ball_index = ball_index
            self.highlight_ball(ball_index, zoom_to=False)
            self.sig_ball_selected.emit(ball_index)

    def _handle_hover_enter(self, record: SolderBallRecord):
        center_view = self.mapFromScene(QPointF(record.cx, record.cy))
        radius_view = record.radius * self.transform().m11()
        is_rev = (record.is_manually_reviewed and record.manual_status == "PASS") or (record.is_bridge_cleared and not record.final_is_ng)
        rev_reason = record.review_reason or ("桥连短路误检已排除" if record.is_bridge_cleared else "")
        self.hover_hud.update_data(
            index=record.index,
            status=record.status,
            cx=record.cx,
            cy=record.cy,
            void_rate=record.void_rate,
            is_void_ng=record.is_void_ng,
            reduction_percent=record.reduction_percent,
            is_insuff=record.is_insufficient,
            is_bridge=record.is_bridge,
            is_reviewed=is_rev,
            review_reason=rev_reason,
            pin_name=getattr(record, "pin_name", ""),
            radius=record.radius,
            solder_area_px=getattr(record, "solder_area_px", int(round(record.area))),
            void_area_px=getattr(record, "void_area_px", int(round(record.area * record.void_rate))),
            void_count=len(record.void_circles) if record.void_circles else 0,
        )
        self.hover_hud.show_above_ball(center_view, radius_view, self.viewport().size())


    def _handle_hover_leave(self):
        self.hover_hud.hide()
