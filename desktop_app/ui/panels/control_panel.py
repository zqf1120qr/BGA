# -*- coding: utf-8 -*-
"""
🌟 待检工件管理与任务执行面板 (Control & Action Panel)
------------------------------------------------------
完全与右侧看板对齐的工业级圆角矩形体系：
1. 顶部卡片：【待检工件与图像输入】(Card 1 - ImageCard)
2. 运算引擎与质检维度 (Card 2 - EngineCard)
3. 算法判废门限微调 (Card 3 - ThreshCard)
4. 任务执行与报告交付 (Card 4 - ActionCard)
全部独立卡片拥有与右侧看板 100% 相同的圆角、深色背景、描边与悬浮高光反馈。
"""
from __future__ import annotations

import os
from typing import Optional
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class ControlActionPanel(QFrame):
    sig_open_image = Signal(str)           # 打开单图 (文件路径)
    sig_open_folder = Signal(str)          # 打开批量目录 (文件夹路径)
    sig_append_images = Signal(list)       # 追加图像到当前批次 (文件路径列表)
    sig_save_project = Signal()            # 保存质检工程包 (.bga)
    sig_save_project_as = Signal()         # 另存为质检工程包 (.bga)
    sig_open_project = Signal(str)         # 打开质检工程包 (.bga)
    sig_enter_crop = Signal()              # 请求进入裁剪模式
    sig_confirm_crop = Signal()            # 确认裁剪
    sig_cancel_crop = Signal()             # 取消裁剪
    sig_reset_image = Signal()             # 重置回原始图像
    sig_supplement_toggled = Signal(bool)  # 进入/退出画布点选+框选补检模式
    sig_batch_review_toggled = Signal(str) # 进入/退出画布框选排除模式 ('PASS' | 'IGNORED' | '')
    sig_start_inspection = Signal()        # 开始质检任务
    sig_stop_inspection = Signal()         # 停止质检任务
    sig_export_pdf = Signal()              # 导出 PDF 报告
    sig_export_excel = Signal()            # 导出 Excel 报表

    def __init__(self, param_panel: Optional[QWidget] = None, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("ControlActionPanel")
        self.param_panel = param_panel

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(8)

        # ==========================================================
        # 1. 顶部卡片：待检工件与图像输入 (Card 1)
        # ==========================================================
        self.card_image = QFrame()
        self.card_image.setObjectName("ImageCard")
        card_image_layout = QVBoxLayout(self.card_image)
        card_image_layout.setContentsMargins(12, 10, 12, 10)
        card_image_layout.setSpacing(8)

        lbl_data = QLabel("待检图像与板卡导入")
        lbl_data.setStyleSheet("font-weight: 700; font-size: 13px; color: #f1f5f9; padding: 2px 0 4px 0;")
        card_image_layout.addWidget(lbl_data)

        btn_row_img = QHBoxLayout()
        btn_row_img.setSpacing(8)
        self.btn_open_img = QPushButton("打开单张图片")
        self.btn_open_img.setMinimumHeight(32)
        self.btn_open_img.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_img.clicked.connect(self._select_image_file)

        self.btn_open_dir = QPushButton("批量检测目录")
        self.btn_open_dir.setMinimumHeight(32)
        self.btn_open_dir.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_dir.clicked.connect(self._select_folder)

        btn_row_img.addWidget(self.btn_open_img)
        btn_row_img.addWidget(self.btn_open_dir)
        card_image_layout.addLayout(btn_row_img)

        btn_row_proj = QHBoxLayout()
        btn_row_proj.setSpacing(6)
        self.btn_append_imgs = QPushButton("追加图像")
        self.btn_append_imgs.setMinimumHeight(30)
        self.btn_append_imgs.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_append_imgs.setToolTip("向当前批次队列追加新板卡图像（单图模式下追加会自动升级为批次队列；保留已有检测与人工复核结果）")
        self.btn_append_imgs.clicked.connect(self._select_append_images)

        self.btn_open_proj = QPushButton("打开工程")
        self.btn_open_proj.setMinimumHeight(30)
        self.btn_open_proj.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_proj.setToolTip("打开 .bga 质检工程包，恢复历史检测与复核进度（支持跨电脑迁移）")
        self.btn_open_proj.clicked.connect(self._select_open_project)

        self.btn_save_proj = QPushButton("保存工程")
        self.btn_save_proj.setMinimumHeight(30)
        self.btn_save_proj.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_save_proj.setToolTip("保存为 .bga 工程文件 (Ctrl+S 保存 / Ctrl+Shift+S 或右键另存为)")
        self.btn_save_proj.clicked.connect(self.sig_save_project.emit)
        self.btn_save_proj.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.btn_save_proj.customContextMenuRequested.connect(self._show_save_project_menu)

        btn_row_proj.addWidget(self.btn_append_imgs)
        btn_row_proj.addWidget(self.btn_open_proj)
        btn_row_proj.addWidget(self.btn_save_proj)
        card_image_layout.addLayout(btn_row_proj)

        # 当前工件与硬件参数指标网格 (与右侧 ResultGridFrame 保持 100% 相同视觉质感)
        file_card = QFrame()
        file_card.setObjectName("FileInfoFrame")
        file_grid = QGridLayout(file_card)
        file_grid.setContentsMargins(10, 8, 10, 8)
        file_grid.setHorizontalSpacing(12)
        file_grid.setVerticalSpacing(6)

        def _mk_key(t: str) -> QLabel:
            l = QLabel(t)
            l.setStyleSheet("color: #94a3b8; font-size: 11px;")
            return l

        def _mk_input(placeholder: str) -> QLineEdit:
            """统一质感的报告信息输入框 (产品名称/客户名称/批次号/产品编号)"""
            e = QLineEdit()
            e.setPlaceholderText(placeholder)
            e.setStyleSheet("""
                QLineEdit {
                    background-color: #0b1120;
                    color: #f1f5f9;
                    border: 1px solid #334155;
                    border-radius: 4px;
                    font-size: 12px;
                    padding: 3px 6px;
                }
                QLineEdit:hover {
                    border: 1px solid #475569;
                }
                QLineEdit:focus {
                    border: 1px solid #38bdf8;
                    background-color: #0f172a;
                }
            """)
            return e

        file_grid.addWidget(_mk_key("当前板卡/图片:"), 0, 0)
        self.lbl_current_file = QLabel("(未加载)")
        self.lbl_current_file.setStyleSheet("color: #f1f5f9; font-weight: bold; font-size: 12px;")
        file_grid.addWidget(self.lbl_current_file, 0, 1)

        file_grid.addWidget(_mk_key("图像尺寸:"), 1, 0)
        self.lbl_file_dim = QLabel("-- × -- px")
        self.lbl_file_dim.setStyleSheet("color: #38bdf8; font-weight: bold; font-size: 12px;")
        file_grid.addWidget(self.lbl_file_dim, 1, 1)

        # ---- 报告抬头信息 (直接写入 PDF 报告首页与单工件详情页) ----
        # 排列顺序：客户名称 -> 产品名称 -> 批次号 -> 产品编号
        file_grid.addWidget(_mk_key("客户名称:"), 2, 0)
        self.edit_customer_name = _mk_input("如：XX 电子科技有限公司")
        self.edit_customer_name.setToolTip("客户名称：仅写入 PDF 报告首页【客户名称】栏；留空打印为 /")
        file_grid.addWidget(self.edit_customer_name, 2, 1)

        file_grid.addWidget(_mk_key("产品名称:"), 3, 0)
        self.edit_product_name = _mk_input("留空默认文件夹/图片名")
        self.edit_product_name.setToolTip("产品名称：写入 PDF 报告首页与每个工件详情页的【产品名称】栏；留空则自动取文件夹名/图片名")
        file_grid.addWidget(self.edit_product_name, 3, 1)

        file_grid.addWidget(_mk_key("批次号:"), 4, 0)
        self.edit_batch_no = _mk_input("如：20261201-A")
        self.edit_batch_no.setToolTip("批次号：写入 PDF 报告首页与每个工件详情页的【批次号】栏；留空打印为 /")
        file_grid.addWidget(self.edit_batch_no, 4, 1)

        file_grid.addWidget(_mk_key("产品编号:"), 5, 0)
        self.edit_product_no = _mk_input("如：PN-BGA-001")
        self.edit_product_no.setToolTip("产品编号：写入 PDF 报告首页与每个工件详情页的【产品编号】栏；留空打印为 /")
        file_grid.addWidget(self.edit_product_no, 5, 1)

        card_image_layout.addWidget(file_card)

        # 裁剪交互控制
        self.btn_crop = QPushButton("框选局部区域裁剪 (ROI)")
        self.btn_crop.setMinimumHeight(32)
        self.btn_crop.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_crop.clicked.connect(self._on_enter_crop)
        card_image_layout.addWidget(self.btn_crop)

        # 裁剪操作确认/取消栏 (平时隐藏)
        self.crop_action_frame = QFrame()
        crop_action_layout = QHBoxLayout(self.crop_action_frame)
        crop_action_layout.setContentsMargins(0, 0, 0, 0)
        crop_action_layout.setSpacing(8)

        self.btn_confirm_crop = QPushButton("确认裁剪")
        self.btn_confirm_crop.setObjectName("BtnConfirm")
        self.btn_confirm_crop.setMinimumHeight(32)
        self.btn_confirm_crop.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_confirm_crop.clicked.connect(self.sig_confirm_crop.emit)

        self.btn_cancel_crop = QPushButton("取消")
        self.btn_cancel_crop.setObjectName("BtnCancel")
        self.btn_cancel_crop.setMinimumHeight(32)
        self.btn_cancel_crop.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel_crop.clicked.connect(self.sig_cancel_crop.emit)

        crop_action_layout.addWidget(self.btn_confirm_crop)
        crop_action_layout.addWidget(self.btn_cancel_crop)
        self.crop_action_frame.hide()
        card_image_layout.addWidget(self.crop_action_frame)

        self.btn_reset_img = QPushButton("恢复完整大图")
        self.btn_reset_img.setMinimumHeight(32)
        self.btn_reset_img.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reset_img.clicked.connect(self.sig_reset_image.emit)
        self.btn_reset_img.hide()
        card_image_layout.addWidget(self.btn_reset_img)

        self.btn_supplement = QPushButton("智能补检焊点 (点选/框选)")
        self.btn_supplement.setCheckable(True)
        self.btn_supplement.setMinimumHeight(32)
        self.btn_supplement.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_supplement.setToolTip("开启后：左键单击漏检焊球中心补检单颗，或拉框一次性补检区域内漏检焊球（右键/ESC退出）")
        self.btn_supplement.toggled.connect(self._on_supplement_toggled)
        card_image_layout.addWidget(self.btn_supplement)

        # 一键框选批量排除误检 / 软件误检控制栏
        btn_row_review = QHBoxLayout()
        btn_row_review.setSpacing(6)

        self.btn_batch_pass = QPushButton("框选排除误检")
        self.btn_batch_pass.setCheckable(True)
        self.btn_batch_pass.setMinimumHeight(30)
        self.btn_batch_pass.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_batch_pass.setToolTip(
            "开启后：拉框或单击将区域内不良焊点/桥连标记为【排除误检(合格)】（报告保留显示）；\n"
            "按住 Shift 拉框/单击可一键撤销恢复（右键 / ESC 退出）"
        )
        self.btn_batch_pass.toggled.connect(lambda checked: self._on_batch_review_btn_toggled("PASS", checked))

        self.btn_batch_ignore = QPushButton("框选软件误检")
        self.btn_batch_ignore.setCheckable(True)
        self.btn_batch_ignore.setMinimumHeight(30)
        self.btn_batch_ignore.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_batch_ignore.setToolTip(
            "开启后：拉框或单击将区域内过孔/干扰误检标为【软件误检(隐藏)】（统计与报告中移除）；\n"
            "按住 Shift 拉框/单击可一键撤销恢复（右键 / ESC 退出）"
        )
        self.btn_batch_ignore.toggled.connect(lambda checked: self._on_batch_review_btn_toggled("IGNORED", checked))

        btn_row_review.addWidget(self.btn_batch_pass)
        btn_row_review.addWidget(self.btn_batch_ignore)
        card_image_layout.addLayout(btn_row_review)

        main_layout.addWidget(self.card_image)

        # ==========================================================
        # 2. 中间卡片区：运算引擎 (Card 2) 与算法判废 (Card 3)
        # ==========================================================
        if self.param_panel is not None:
            main_layout.addWidget(self.param_panel, stretch=1)
            if hasattr(self.param_panel, "sig_hardware_updated"):
                self.param_panel.sig_hardware_updated.connect(self._on_hardware_updated)

        # ==========================================================
        # 3. 底部独立卡片：任务执行与报告交付 (Card 4)
        # ==========================================================
        self.card_action = QFrame()
        self.card_action.setObjectName("ActionCard")
        action_layout = QVBoxLayout(self.card_action)
        action_layout.setContentsMargins(12, 10, 12, 10)
        action_layout.setSpacing(8)

        self.btn_start = QPushButton("开始执行质检任务")
        self.btn_start.setObjectName("BtnPrimary")
        self.btn_start.setMinimumHeight(42)
        self.btn_start.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_start.clicked.connect(self.sig_start_inspection.emit)
        action_layout.addWidget(self.btn_start)

        self.btn_stop = QPushButton("终止任务")
        self.btn_stop.setObjectName("BtnCancel")
        self.btn_stop.setMinimumHeight(36)
        self.btn_stop.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_stop.clicked.connect(self.sig_stop_inspection.emit)
        self.btn_stop.hide()
        action_layout.addWidget(self.btn_stop)

        btn_row_rep = QHBoxLayout()
        btn_row_rep.setSpacing(8)
        self.btn_export_pdf = QPushButton("导出 PDF 报告")
        self.btn_export_pdf.setMinimumHeight(32)
        self.btn_export_pdf.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_export_pdf.clicked.connect(self.sig_export_pdf.emit)

        self.btn_export_excel = QPushButton("导出 Excel 报表")
        self.btn_export_excel.setMinimumHeight(32)
        self.btn_export_excel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_export_excel.clicked.connect(self.sig_export_excel.emit)

        btn_row_rep.addWidget(self.btn_export_pdf)
        btn_row_rep.addWidget(self.btn_export_excel)
        action_layout.addLayout(btn_row_rep)

        main_layout.addWidget(self.card_action)

    def _on_hardware_updated(self, status_text: str, color: str):
        pass

    def set_current_filename(self, name: str, width: int = 0, height: int = 0):
        self.lbl_current_file.setText(name)
        if width > 0 and height > 0:
            self.lbl_file_dim.setText(f"{width} × {height} px")
        else:
            self.lbl_file_dim.setText("-- × -- px")

    def get_product_name(self) -> str:
        """获取用户在左侧输入的产品名称（去除首尾空白）"""
        return self.edit_product_name.text().strip()

    def get_customer_name(self) -> str:
        """获取客户名称（写入 PDF 首页客户名称栏）"""
        return self.edit_customer_name.text().strip()

    def get_batch_no(self) -> str:
        """获取批次号（写入 PDF 首页与工件详情页批次号栏）"""
        return self.edit_batch_no.text().strip()

    def get_product_no(self) -> str:
        """获取产品编号（写入 PDF 首页与工件详情页产品编号栏）"""
        return self.edit_product_no.text().strip()

    def get_report_meta(self) -> dict:
        """一次性取出报告抬头四项信息"""
        return {
            "product_name": self.get_product_name(),
            "customer_name": self.get_customer_name(),
            "batch_no": self.get_batch_no(),
            "product_no": self.get_product_no(),
        }

    def set_report_meta(self, meta: dict):
        """回填报告抬头信息（打开工程包时恢复）"""
        if not meta:
            return
        if "product_name" in meta:
            self.edit_product_name.setText(str(meta.get("product_name") or ""))
        if "customer_name" in meta:
            self.edit_customer_name.setText(str(meta.get("customer_name") or ""))
        if "batch_no" in meta:
            self.edit_batch_no.setText(str(meta.get("batch_no") or ""))
        if "product_no" in meta:
            self.edit_product_no.setText(str(meta.get("product_no") or ""))

    def show_crop_actions(self, show: bool):
        if show:
            self.crop_action_frame.show()
            self.btn_crop.hide()
        else:
            self.crop_action_frame.hide()
            self.btn_crop.show()

    def set_running_state(self, running: bool):
        self.btn_start.setVisible(not running)
        self.btn_stop.setVisible(running)
        self.btn_open_img.setEnabled(not running)
        self.btn_open_dir.setEnabled(not running)
        self.btn_append_imgs.setEnabled(not running)
        self.btn_open_proj.setEnabled(not running)
        self.btn_save_proj.setEnabled(not running)
        self.btn_crop.setEnabled(not running)
        self.btn_supplement.setEnabled(not running)
        self.btn_batch_pass.setEnabled(not running)
        self.btn_batch_ignore.setEnabled(not running)

    def set_dirty_state(self, dirty: bool):
        """设置算法模型参数变更后的待重新检测状态 (脏状态反馈)"""
        if dirty:
            self.btn_start.setText("重新执行质检 (参数已修改)")
            self.btn_start.setStyleSheet("""
                QPushButton#BtnPrimary {
                    background-color: #b45309;
                    border: 1px solid #f59e0b;
                    color: #ffffff;
                    font-weight: bold;
                    border-radius: 6px;
                }
                QPushButton#BtnPrimary:hover {
                    background-color: #92400e;
                    border-color: #fbbf24;
                }
            """)
            self.btn_start.setToolTip("质检模式或置信度已修改，当前视口显示的是历史结果，请点击重新执行质检")
        else:
            self.btn_start.setText("开始执行质检任务")
            self.btn_start.setStyleSheet("")
            self.btn_start.setToolTip("")

    def _select_image_file(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "选择待检测的 X射线 图像",
            "",
            "图像文件 (*.jpg *.jpeg *.png *.bmp *.tif);;所有文件 (*.*)"
        )
        if file_path:
            self.sig_open_image.emit(file_path)

    def _select_folder(self):
        folder_path = QFileDialog.getExistingDirectory(
            self,
            "选择包含 X射线 图像的待检目录"
        )
        if folder_path:
            self.sig_open_folder.emit(folder_path)

    def _select_append_images(self):
        file_paths, _ = QFileDialog.getOpenFileNames(
            self,
            "选择要追加到当前批次的 X射线 图像",
            "",
            "图像文件 (*.jpg *.jpeg *.png *.bmp *.tif);;所有文件 (*.*)"
        )
        if file_paths:
            self.sig_append_images.emit(file_paths)

    def _select_open_project(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "打开 BGA 质检工程包",
            "",
            "BGA 质检工程 (*.bga *.zip);;所有文件 (*.*)"
        )
        if file_path:
            self.sig_open_project.emit(file_path)

    def _show_save_project_menu(self, pos):
        from PySide6.QtWidgets import QMenu
        menu = QMenu(self)
        act_save = menu.addAction("保存工程 (Ctrl+S)")
        act_save_as = menu.addAction("工程另存为... (Ctrl+Shift+S)")
        chosen = menu.exec(self.btn_save_proj.mapToGlobal(pos))
        if chosen == act_save:
            self.sig_save_project.emit()
        elif chosen == act_save_as:
            self.sig_save_project_as.emit()

    def _on_enter_crop(self):
        self.show_crop_actions(True)
        self.sig_enter_crop.emit()

    def _on_supplement_toggled(self, checked: bool):
        if checked:
            self.set_batch_review_active("", emit_signal=False)
        self.set_supplement_active(checked, emit_signal=False)
        self.sig_supplement_toggled.emit(checked)

    def _on_batch_review_btn_toggled(self, mode: str, checked: bool):
        target_mode = mode if checked else ""
        if target_mode:
            self.set_supplement_active(False, emit_signal=False)
        self.set_batch_review_active(target_mode, emit_signal=False)
        self.sig_batch_review_toggled.emit(target_mode)

    def set_supplement_active(self, active: bool, emit_signal: bool = False):
        """同步补检按钮的视觉与选中状态"""
        if not emit_signal:
            self.btn_supplement.blockSignals(True)
        self.btn_supplement.setChecked(active)
        if active:
            self.btn_supplement.setText("退出补检模式 (ESC / 右键)")
            self.btn_supplement.setStyleSheet("""
                QPushButton {
                    background-color: #0369a1;
                    border: 1px solid #38bdf8;
                    color: #ffffff;
                    font-weight: bold;
                    border-radius: 6px;
                }
                QPushButton:hover {
                    background-color: #0284c7;
                }
            """)
        else:
            self.btn_supplement.setText("智能补检焊点 (点选/框选)")
            self.btn_supplement.setStyleSheet("")
        if not emit_signal:
            self.btn_supplement.blockSignals(False)

    def set_batch_review_active(self, mode: str, emit_signal: bool = False):
        """同步【框选排除误检】与【框选软件误检】按钮的视觉与互斥状态"""
        mode_u = (mode or "").upper()
        is_pass = (mode_u == "PASS")
        is_ignored = (mode_u == "IGNORED")

        if not emit_signal:
            self.btn_batch_pass.blockSignals(True)
            self.btn_batch_ignore.blockSignals(True)

        self.btn_batch_pass.setChecked(is_pass)
        if is_pass:
            self.btn_batch_pass.setText("退出排除误检")
            self.btn_batch_pass.setStyleSheet("""
                QPushButton {
                    background-color: #047857;
                    border: 1px solid #10b981;
                    color: #ffffff;
                    font-weight: bold;
                    border-radius: 6px;
                }
                QPushButton:hover {
                    background-color: #059669;
                }
            """)
        else:
            self.btn_batch_pass.setText("框选排除误检")
            self.btn_batch_pass.setStyleSheet("")

        self.btn_batch_ignore.setChecked(is_ignored)
        if is_ignored:
            self.btn_batch_ignore.setText("退出软件误检")
            self.btn_batch_ignore.setStyleSheet("""
                QPushButton {
                    background-color: #b91c1c;
                    border: 1px solid #f87171;
                    color: #ffffff;
                    font-weight: bold;
                    border-radius: 6px;
                }
                QPushButton:hover {
                    background-color: #dc2626;
                }
            """)
        else:
            self.btn_batch_ignore.setText("框选软件误检")
            self.btn_batch_ignore.setStyleSheet("")

        if not emit_signal:
            self.btn_batch_pass.blockSignals(False)
            self.btn_batch_ignore.blockSignals(False)
