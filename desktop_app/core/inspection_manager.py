# -*- coding: utf-8 -*-
"""
质检数据与会话管理器 (Inspection Manager)
--------------------------------------------
负责缓存当前检测结果、统一整合焊球/缺陷数据，并支持【动态阈值毫秒重算】与【双向联动检索】。
"""
from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional
import numpy as np


def _pin_sort_key(rec: 'SolderBallRecord'):
    """按 JEDEC/IPC 标准 BGA 位号自然排序 (A1..A9, A10.., B1.., AA1..)，散点按坐标排在末尾"""
    pin = getattr(rec, "pin_name", "") or ""
    m = re.fullmatch(r"([A-Za-z]+)(\d+)", pin)
    if m:
        letters, num = m.group(1).upper(), int(m.group(2))
        return (0, len(letters), letters, num, rec.cy, rec.cx)
    return (1, 0, "", 0, rec.cy, rec.cx)


def format_bga_pin_name(row_idx: int, col_idx: int) -> str:
    """
    依据 JEDEC / IPC 工业标准生成 BGA 阵列引脚位号：
    - 行使用英文字母，跳过易混淆字母 I, O, Q, S, X, Z (有效 20 个字母: A, B, C, D, E, F, G, H, J, K, L, M, N, P, R, T, U, V, W, Y)
    - 超出 20 行时采用双字母: AA, AB, AC... AY, BA, BB...
    - 列使用从 1 开始的阿拉伯数字: 1, 2, 3...
    """
    if row_idx is None or col_idx is None or row_idx < 0 or col_idx < 0:
        return ""
    letters = ["A", "B", "C", "D", "E", "F", "G", "H", "J", "K", "L", "M", "N", "P", "R", "T", "U", "V", "W", "Y"]
    if row_idx < 20:
        row_str = letters[row_idx]
    else:
        q = (row_idx // 20) - 1
        r = row_idx % 20
        row_str = (letters[q] if q < len(letters) else "Z") + letters[r]
    col_str = str(col_idx + 1)
    return f"{row_str}{col_str}"


def derive_bga_pin_names(records: List['SolderBallRecord']):
    """
    为所有焊球推导并分配标准 BGA 工业位号 (如 A1, B12):
    1. 优先使用拓扑网格给出的 grid_row, grid_col；
    2. 若未提取网格，通过空间坐标行列聚类自适应推导行与列。
    """
    if not records:
        return

    has_grid = any(r.grid_row is not None and r.grid_col is not None for r in records)
    if has_grid:
        valid_rows = [r.grid_row for r in records if r.grid_row is not None]
        valid_cols = [r.grid_col for r in records if r.grid_col is not None]
        min_r = min(valid_rows, default=0)
        min_c = min(valid_cols, default=0)
        for r in records:
            if r.grid_row is not None and r.grid_col is not None:
                norm_r = r.grid_row - min_r
                norm_c = r.grid_col - min_c
                r.pin_name = format_bga_pin_name(norm_r, norm_c)
            else:
                r.pin_name = f"#{r.index}"
    else:
        sorted_by_y = sorted(records, key=lambda x: x.cy)
        avg_r = float(np.median([r.radius for r in records])) if records else 10.0
        row_tol = avg_r * 1.2

        rows = []
        for rec in sorted_by_y:
            placed = False
            for row in rows:
                row_mean_y = sum(x.cy for x in row) / len(row)
                if abs(rec.cy - row_mean_y) <= row_tol:
                    row.append(rec)
                    placed = True
                    break
            if not placed:
                rows.append([rec])

        rows.sort(key=lambda row: sum(x.cy for x in row) / len(row))

        for r_idx, row in enumerate(rows):
            row.sort(key=lambda x: x.cx)
            for c_idx, rec in enumerate(row):
                rec.grid_row = r_idx
                rec.grid_col = c_idx
                rec.pin_name = format_bga_pin_name(r_idx, c_idx)


class SolderBallRecord:
    """单个焊球的完整物理与质检状态"""
    def __init__(
        self,
        index: int,
        cx: float,
        cy: float,
        radius: float,
        void_circles: List[Dict[str, Any]],
        void_rate: float,
        confidence: float = 0.80,
        grid_row: Optional[int] = None,
        grid_col: Optional[int] = None,
        pin_name: str = "",
        solder_area_px: Optional[int] = None,
        void_area_px: Optional[int] = None,
    ):
        self.index = index
        self.cx = cx
        self.cy = cy
        self.radius = radius
        self.void_circles = void_circles
        self.void_rate = void_rate
        self.confidence = confidence
        self.grid_row = grid_row
        self.grid_col = grid_col
        self.pin_name = pin_name or f"#{index}"

        # 像素级面积指标 (优先采用后端真实二值掩膜像素计数，保证 void_area_px / solder_area_px == void_rate)
        self.area = math.pi * (radius ** 2)
        self.solder_area_px = int(solder_area_px) if (solder_area_px is not None and solder_area_px > 0) else int(round(self.area))
        self.void_area_px = int(void_area_px) if (void_area_px is not None and void_area_px >= 0) else int(round(self.solder_area_px * void_rate))
        # 虚焊指标
        self.area_ratio = 1.0
        self.reduction_percent = 0.0
        self.is_insufficient = False

        # 桥连指标
        self.is_bridge = False
        self.bridge_partners: List[int] = []
        self.bridge_indices: List[int] = [] # 关联的桥连缺陷索引
        self.has_active_bridge = False      # 当前是否仍连接着未排除的真实有效桥连
        self.is_bridge_cleared = False      # 桥连短路是否已被人工复核排除

        # 质检状态
        self.is_void_ng = False
        self.is_ng = False
        self.status = "PASS"
        self.ng_reasons: List[str] = []

        # 交互状态 (工人是否手动消隐标注)
        self.is_user_hidden = False

        # 人工复核属性 (支持误检单点消除与审计追踪)
        # manual_status 取值:
        #   - "PASS": 真正的误检（如非短路桥连、空洞检测过大等），人工排除后判合格，在报告中显示
        #   - "IGNORED": 软件误检（如非焊点/背景/过孔干扰），人工排除后不计入统计且不在报告中显示
        self.is_manually_reviewed = False
        self.manual_status: Optional[str] = None
        self.review_reason: str = ""
        self.review_timestamp: str = ""

    @property
    def is_ignored(self) -> bool:
        """是否为软件误检（非焊点/干扰误检，报告中隐藏且不计入统计）"""
        return self.is_manually_reviewed and self.manual_status == "IGNORED"

    @property
    def is_reviewed_pass(self) -> bool:
        """是否为人工复核排除误检判合格（报告中显示）"""
        return self.is_manually_reviewed and self.manual_status == "PASS"

    @property
    def final_is_ng(self) -> bool:
        """考虑人工复核覆盖后的最终不良判定"""
        if self.is_ignored or self.is_reviewed_pass:
            return False
        return self.is_ng

    @property
    def final_status(self) -> str:
        """考虑人工复核覆盖后的单点最终结论"""
        if self.is_ignored:
            return "软件误检(已隐藏)"
        if self.is_reviewed_pass:
            return "PASS (复核)"
        if self.is_bridge_cleared and not self.is_ng:
            return "PASS (桥连排除)"
        return self.status

    def re_evaluate(self, ng_void_thresh: float, undersize_thresh: float):
        """根据最新阈值进行毫秒级状态重判"""
        self.ng_reasons.clear()
        self.is_void_ng = self.void_rate > ng_void_thresh
        if self.is_void_ng:
            self.ng_reasons.append(f"空洞超标({self.void_rate * 100:.1f}%>{ng_void_thresh * 100:.1f}%)")

        self.is_insufficient = (self.reduction_percent / 100.0) > undersize_thresh
        if self.is_insufficient:
            self.ng_reasons.append(f"少锡虚焊(缩小{self.reduction_percent:.1f}%>{undersize_thresh * 100:.1f}%)")

        # 核心联动：只有当前仍存在有效未排除桥连时才判桥连短路NG
        active_bridge = getattr(self, "has_active_bridge", self.is_bridge)
        if active_bridge:
            self.ng_reasons.append("桥连短路")

        self.is_ng = self.is_void_ng or self.is_insufficient or active_bridge
        self.status = "NG" if self.is_ng else "PASS"




class InspectionSession:
    """单次质检会话管理"""
    def __init__(self):
        self.image_path: str = ""
        self.raw_image_mat: Optional[np.ndarray] = None
        self.inspected_image_path: Optional[str] = None
        self.solder_records: List[SolderBallRecord] = []
        self.bridge_defects: List[Dict[str, Any]] = []
        self.raw_pipeline_result: Optional[Dict[str, Any]] = None
        
        # 整体判定
        self.board_status: str = "READY"
        self.ng_reasons: List[str] = []
        self.elapsed_ms: float = 0.0

    def load_from_pipeline_result(
        self,
        image_path: str,
        raw_mat: np.ndarray,
        result: Dict[str, Any],
        ng_void_thresh: float = 0.25,
        undersize_thresh: float = 0.20,
    ):
        self.image_path = image_path
        self.raw_image_mat = raw_mat
        self.raw_pipeline_result = result
        self.inspected_image_path = result.get("visual_output_path")
        self.solder_records.clear()

        # 1. 解析所有焊球及气泡
        void_details = result.get("void_details", [])
        for idx, item in enumerate(void_details, start=1):
            sc = item.get("solder_circle", {})
            center = sc.get("center", (0.0, 0.0))
            radius = float(sc.get("radius", 10.0))
            void_circles = item.get("void_circle", [])
            void_rate = float(item.get("void_rate", 0.0))
            conf = float(item.get("confidence", 0.80))

            grid_row = item.get("grid_row")
            grid_col = item.get("grid_col")
            solder_area_px = item.get("solder_area_px")
            void_area_px = item.get("void_area_px")
            record = SolderBallRecord(
                index=idx,
                cx=float(center[0]),
                cy=float(center[1]),
                radius=radius,
                void_circles=void_circles,
                void_rate=void_rate,
                confidence=conf,
                grid_row=grid_row,
                grid_col=grid_col,
                solder_area_px=solder_area_px,
                void_area_px=void_area_px,
            )
            self.solder_records.append(record)

        # 保存每个焊球校正前的真实物理面积（用于全量计算缺锡缩减率）
        raw_areas = [
            float(r.solder_area_px) if getattr(r, "solder_area_px", 0) and r.solder_area_px > 0 else (math.pi * (r.radius ** 2))
            for r in self.solder_records
        ]

        # 1.5 显示轮廓离群校正：个别焊球的径向梯度拟合会误锁定到焊球外围的暗晕/焊盘边缘，
        #     导致绘制轮廓明显大于真实焊球（如 11.jpg 中 +12%~+24% 的离群半径）。
        #     BGA 阵列焊球物理尺寸一致，故以全阵列中位半径为基准对【显示半径】做校正；
        #     注意仅校正绘制用途的 rec.radius / rec.area，不影响管线输出的空洞率、少锡等判定数据。
        if self.solder_records:
            med_r = float(np.median([r.radius for r in self.solder_records]))
            if med_r > 0:
                r_lo = med_r * 0.75   # 保留下向偏差空间，真实少锡缩小的焊球仍需可见收缩
                r_hi = med_r * 1.05   # 上向容差仅 5%，超出即判定为暗晕误锁
                for rec in self.solder_records:
                    if rec.radius > r_hi:
                        rec.radius = med_r  # 上向离群直接吸附到阵列标称半径，保证视觉一致
                        rec.area = math.pi * (rec.radius ** 2)
                    elif rec.radius < r_lo:
                        rec.radius = float(r_lo)
                        rec.area = math.pi * (rec.radius ** 2)

        derive_bga_pin_names(self.solder_records)

        # 2. 关联虚焊缺陷数据 (先为全量焊球计算相对基准面积的真实缺锡缩减率，再用后端超标明细精确覆盖)
        insufficient_stats = result.get("insufficient_stats", {}) or {}
        ref_area = float(insufficient_stats.get("reference_area") or 0.0)
        if ref_area <= 0.0 and raw_areas:
            from backend.xray_insufficient_detect import compute_reference_area
            ref_area = compute_reference_area(np.array(raw_areas, dtype=np.float64), "trimmed_mean")
        if ref_area > 0.0:
            for rec, raw_a in zip(self.solder_records, raw_areas):
                ratio = float(raw_a / ref_area)
                rec.area_ratio = round(ratio, 4)
                rec.reduction_percent = round(max(0.0, (1.0 - ratio) * 100.0), 1)

        insufficient_details = result.get("insufficient_details", [])
        for defect in insufficient_details:
            s_idx = defect.get("solder_index", -1)
            if 1 <= s_idx <= len(self.solder_records):
                rec = self.solder_records[s_idx - 1]
                rec.reduction_percent = float(defect.get("reduction_percent", 0.0))
                rec.area_ratio = float(defect.get("area_ratio", 1.0))
                rec.area = float(defect.get("area", rec.area))

        # 2.5 按标准引脚位号自然排序并重新编号 (表格、Excel/PDF 报表自动全局同步有序)
        if self.solder_records:
            self.solder_records.sort(key=_pin_sort_key)
            for new_idx, rec in enumerate(self.solder_records, start=1):
                old_fallback = f"#{rec.index}"
                rec.index = new_idx
                if not rec.pin_name or rec.pin_name == old_fallback:
                    rec.pin_name = f"#{new_idx}"

        # 3. 关联桥连缺陷数据
        self.bridge_defects = result.get("bridge_details", [])
        
        def _match_solder(ball_info: dict) -> Optional[SolderBallRecord]:
            if not ball_info:
                return None
            idx = ball_info.get("index", ball_info.get("orig_index", -1))
            center = ball_info.get("center")
            if center is None and "x" in ball_info and "y" in ball_info:
                center = (ball_info["x"], ball_info["y"])

            # 优先检查 1-based 索引
            if 1 <= idx <= len(self.solder_records):
                candidate = self.solder_records[idx - 1]
                if center is None or math.hypot(candidate.cx - center[0], candidate.cy - center[1]) < candidate.radius * 2.0:
                    return candidate

            # 其次检查 0-based 索引
            if 0 <= idx < len(self.solder_records):
                candidate = self.solder_records[idx]
                if center is None or math.hypot(candidate.cx - center[0], candidate.cy - center[1]) < candidate.radius * 2.0:
                    return candidate

            # 最后按坐标最近距离吸附匹配
            if center:
                cx, cy = center
                best = min(self.solder_records, key=lambda r: math.hypot(r.cx - cx, r.cy - cy), default=None)
                if best and math.hypot(best.cx - cx, best.cy - cy) <= max(25.0, best.radius * 2.5):
                    return best
            return None

        for b_idx, b in enumerate(self.bridge_defects):
            recA = _match_solder(b.get("ball_A", {}))
            recB = _match_solder(b.get("ball_B", {}))
            b_indices = []
            if recA:
                recA.is_bridge = True
                if b_idx not in recA.bridge_indices:
                    recA.bridge_indices.append(b_idx)
                b_indices.append(recA.index)
                if recB and recB.index not in recA.bridge_partners:
                    recA.bridge_partners.append(recB.index)
            if recB:
                recB.is_bridge = True
                if b_idx not in recB.bridge_indices:
                    recB.bridge_indices.append(b_idx)
                b_indices.append(recB.index)
                if recA and recA.index not in recB.bridge_partners:
                    recB.bridge_partners.append(recA.index)
            b["ball_indices"] = b_indices

        # 4. 执行初始判定
        self.re_evaluate(ng_void_thresh, undersize_thresh)

    def manual_review_ball(
        self,
        ball_index: int,
        new_status: Optional[str] = "PASS",
        reason: str = "",
        timestamp: str = "",
    ):
        """人工复核单个焊球状态。new_status 可为 'PASS'(真误检)、'IGNORED'(软件误检/非焊点) 或 None(撤销)"""
        if 1 <= ball_index <= len(self.solder_records):
            rec = self.solder_records[ball_index - 1]
            if new_status is None or new_status == "RESTORE":
                rec.is_manually_reviewed = False
                rec.manual_status = None
                rec.review_reason = ""
                rec.review_timestamp = ""
            else:
                rec.is_manually_reviewed = True
                rec.manual_status = new_status
                if reason:
                    rec.review_reason = reason
                elif new_status == "IGNORED":
                    rec.review_reason = "软件误检 (非焊点/干扰)"
                else:
                    rec.review_reason = "人工复核排除误检"
                if timestamp:
                    rec.review_timestamp = timestamp
                else:
                    import datetime
                    rec.review_timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def apply_ball_review(self, ball_index: int, mode: Optional[str], reason: str = "") -> Optional[str]:
        """显式设置焊球复核模式: 'PASS' / 'IGNORED' / 'RESTORE'(或 None)"""
        if not (1 <= ball_index <= len(self.solder_records)):
            return None
        rec = self.solder_records[ball_index - 1]
        if mode is None or mode == "RESTORE":
            self.manual_review_ball(ball_index, None)
            if rec.is_bridge_cleared or getattr(rec, "bridge_indices", None):
                for b_idx in getattr(rec, "bridge_indices", []):
                    self.manual_review_bridge(b_idx, False, False)
            return None
        elif mode == "IGNORED":
            self.manual_review_ball(ball_index, "IGNORED", reason)
            # 若关联桥连的所有焊球均已被标记为非焊点，则同步将桥连标记为软件误检
            for b_idx in getattr(rec, "bridge_indices", []):
                if 0 <= b_idx < len(self.bridge_defects):
                    b_balls = self.bridge_defects[b_idx].get("ball_indices", [])
                    all_ignored = all(
                        (1 <= bid <= len(self.solder_records) and self.solder_records[bid - 1].is_ignored)
                        for bid in b_balls
                    )
                    if all_ignored:
                        self.manual_review_bridge(b_idx, True, is_ignored=True)
            return "IGNORED"
        else:
            self.manual_review_ball(ball_index, "PASS", reason)
            if getattr(rec, "has_active_bridge", False) or getattr(rec, "bridge_indices", None):
                for b_idx in getattr(rec, "bridge_indices", []):
                    self.manual_review_bridge(b_idx, True, is_ignored=False)
            return "PASS"

    def toggle_ball_review(self, ball_index: int, reason: str = "") -> bool:
        """快速切换焊球复核状态（若未复核则标记为PASS，若已复核则撤销），返回切换后是否处于复核状态"""
        if 1 <= ball_index <= len(self.solder_records):
            rec = self.solder_records[ball_index - 1]
            is_reviewed = rec.is_reviewed_pass or rec.is_ignored or rec.is_bridge_cleared
            if is_reviewed:
                self.apply_ball_review(ball_index, "RESTORE")
                return False
            else:
                self.apply_ball_review(ball_index, "PASS", reason)
                return True
        return False

    def manual_review_bridge(self, bridge_index: int, is_cleared: bool = True, is_ignored: bool = False):
        """复核桥连短路缺陷 (is_ignored=True 表示软件误检/干扰误框，报告隐藏；False 表示真误检，报告显示)"""
        if 0 <= bridge_index < len(self.bridge_defects):
            self.bridge_defects[bridge_index]["is_reviewed_pass"] = is_cleared
            self.bridge_defects[bridge_index]["is_ignored"] = bool(is_cleared and is_ignored)

    def batch_review_in_roi(
        self,
        roi_box: tuple,
        mode: str = "IGNORED",
        reason: str = "",
    ) -> Dict[str, int]:
        """
        框选区域批量人工复核：
        - mode == "IGNORED": 将框内所有未忽略焊点及桥连标记为软件误检（非焊点/干扰，统计与报告中隐藏）；
        - mode == "PASS": 将框内所有有效不良焊点及桥连标记为排除误检（人工判合格，报告中保留显示）；
        - mode == "RESTORE": 将框内所有已人工复核/已忽略的焊点及桥连恢复为 AI 原始判定。
        返回实际变更的数量 {"balls": int, "bridges": int}。
        """
        x1, y1, x2, y2 = [float(v) for v in roi_box]
        x1, x2 = min(x1, x2), max(x1, x2)
        y1, y2 = min(y1, y2), max(y1, y2)
        mode_u = (mode or "IGNORED").upper()

        ball_cnt = 0
        for rec in self.solder_records:
            if not (x1 <= rec.cx <= x2 and y1 <= rec.cy <= y2):
                continue
            if mode_u == "IGNORED":
                if not rec.is_ignored:
                    self.apply_ball_review(rec.index, "IGNORED", reason)
                    ball_cnt += 1
            elif mode_u == "PASS":
                if not rec.is_ignored and not rec.is_reviewed_pass and (rec.is_ng or getattr(rec, "has_active_bridge", False)):
                    self.apply_ball_review(rec.index, "PASS", reason)
                    ball_cnt += 1
            elif mode_u == "RESTORE":
                if rec.is_manually_reviewed or rec.is_bridge_cleared:
                    self.apply_ball_review(rec.index, "RESTORE")
                    ball_cnt += 1

        bridge_cnt = 0
        for b_idx, b in enumerate(self.bridge_defects):
            bx, by, bw, bh = b.get("roi_box", (0, 0, 0, 0))
            bcx = float(bx) + float(bw) * 0.5
            bcy = float(by) + float(bh) * 0.5
            if not (x1 <= bcx <= x2 and y1 <= bcy <= y2):
                continue
            if mode_u == "IGNORED":
                if not b.get("is_ignored", False):
                    self.manual_review_bridge(b_idx, True, is_ignored=True)
                    bridge_cnt += 1
            elif mode_u == "PASS":
                if not b.get("is_ignored", False) and not b.get("is_reviewed_pass", False):
                    self.manual_review_bridge(b_idx, True, is_ignored=False)
                    bridge_cnt += 1
            elif mode_u == "RESTORE":
                if b.get("is_reviewed_pass", False) or b.get("is_ignored", False):
                    self.manual_review_bridge(b_idx, False, is_ignored=False)
                    bridge_cnt += 1

        return {"balls": ball_cnt, "bridges": bridge_cnt}

    def batch_review_at_point(
        self,
        cx: float,
        cy: float,
        mode: str = "IGNORED",
        reason: str = "",
    ) -> Dict[str, int]:
        """在批量排除模式下支持单击快速标记/撤销单颗焊点或单个桥连框。"""
        mode_u = (mode or "IGNORED").upper()
        best_rec = None
        best_dist = 1e9
        for rec in self.solder_records:
            if mode_u == "IGNORED" and rec.is_ignored:
                continue
            if mode_u == "PASS" and (rec.is_ignored or rec.is_reviewed_pass or not (rec.is_ng or getattr(rec, "has_active_bridge", False))):
                continue
            if mode_u == "RESTORE" and not (rec.is_manually_reviewed or rec.is_bridge_cleared):
                continue
            d = math.hypot(rec.cx - cx, rec.cy - cy)
            hit_r = max(rec.radius * 1.25, 10.0)
            if d <= hit_r and d < best_dist:
                best_dist = d
                best_rec = rec

        if best_rec is not None:
            self.apply_ball_review(best_rec.index, mode_u, reason)
            return {"balls": 1, "bridges": 0}

        for b_idx, b in enumerate(self.bridge_defects):
            bx, by, bw, bh = b.get("roi_box", (0, 0, 0, 0))
            if not (bx - 4 <= cx <= bx + bw + 4 and by - 4 <= cy <= by + bh + 4):
                continue
            if mode_u == "IGNORED" and not b.get("is_ignored", False):
                self.manual_review_bridge(b_idx, True, is_ignored=True)
                return {"balls": 0, "bridges": 1}
            if mode_u == "PASS" and not b.get("is_ignored", False) and not b.get("is_reviewed_pass", False):
                self.manual_review_bridge(b_idx, True, is_ignored=False)
                return {"balls": 0, "bridges": 1}
            if mode_u == "RESTORE" and (b.get("is_reviewed_pass", False) or b.get("is_ignored", False)):
                self.manual_review_bridge(b_idx, False, is_ignored=False)
                return {"balls": 0, "bridges": 1}

        return {"balls": 0, "bridges": 0}

    def re_evaluate(self, ng_void_thresh: float, undersize_thresh: float):
        """纯内存毫秒重算（支持算法判废与人工局部按需复核双轨融合）"""
        # 1. 搜集所有未被排除误检的有效桥连所关联的焊球
        active_bridge_ball_indices = set()
        active_bridge_count = 0
        raw_bridge_count = 0
        for b in self.bridge_defects:
            if b.get("is_ignored", False):
                continue
            raw_bridge_count += 1
            if not b.get("is_reviewed_pass", False):
                active_bridge_count += 1
                for b_idx in b.get("ball_indices", []):
                    active_bridge_ball_indices.add(b_idx)

        board_has_active_ng = False
        board_has_raw_ng = False
        reasons_set = set()

        # 2. 联动重算所有焊球
        for rec in self.solder_records:
            rec.has_active_bridge = (rec.index in active_bridge_ball_indices)
            rec.is_bridge_cleared = (rec.is_bridge and not rec.has_active_bridge)
            rec.re_evaluate(ng_void_thresh, undersize_thresh)

            # 软件误检（非焊点）彻底不参与板卡 NG/PASS 判定
            if rec.is_ignored:
                continue

            if rec.is_ng:
                board_has_raw_ng = True
                if not rec.is_reviewed_pass:
                    board_has_active_ng = True
                    for r in rec.ng_reasons:
                        reasons_set.add(r)
            elif rec.is_reviewed_pass or rec.is_bridge_cleared:
                board_has_raw_ng = True

        if active_bridge_count > 0:
            board_has_active_ng = True
            board_has_raw_ng = True
            reasons_set.add(f"桥连短路缺陷 ({active_bridge_count}处)")
        elif raw_bridge_count > 0:
            board_has_raw_ng = True

        if board_has_active_ng:
            self.board_status = "NG"
        elif board_has_raw_ng:
            self.board_status = "PASS (人工复核)"
        else:
            self.board_status = "PASS"

        self.ng_reasons = sorted(list(reasons_set))


    def get_summary_stats(self) -> Dict[str, Any]:
        """返回看板汇总统计（彻底剔除软件误检/非焊点，保留真误检用于审计追踪）"""
        valid_records = [r for r in self.solder_records if not r.is_ignored]
        valid_bridges = [b for b in self.bridge_defects if not b.get("is_ignored", False)]

        total = len(valid_records)
        raw_void_ng_count = sum(1 for r in valid_records if r.is_void_ng)
        raw_insuff_count = sum(1 for r in valid_records if r.is_insufficient)
        raw_bridge_count = len(valid_bridges)
        raw_total_ng = sum(1 for r in valid_records if r.is_ng) + raw_bridge_count

        # 人工排除统计 (仅统计报告中显示的真误检：单点焊球误检处数 + 桥连短路误检处数)
        manual_cleared_balls = sum(1 for r in valid_records if r.is_reviewed_pass)
        manual_cleared_bridges = sum(1 for b in valid_bridges if b.get("is_reviewed_pass", False))
        total_manual_cleared = manual_cleared_balls + manual_cleared_bridges

        # 当前有效真实不良数
        active_void_ng_count = sum(
            1 for r in valid_records
            if r.is_void_ng and not r.is_reviewed_pass
        )
        active_insuff_count = sum(
            1 for r in valid_records
            if r.is_insufficient and not r.is_reviewed_pass
        )
        active_bridge_count = sum(1 for b in valid_bridges if not b.get("is_reviewed_pass", False))
        active_total_ng_balls = sum(1 for r in valid_records if r.final_is_ng)

        max_void = max((r.void_rate for r in valid_records), default=0.0)
        max_reduct = max((r.reduction_percent for r in valid_records), default=0.0)

        return {
            "total_solders": total,
            "board_status": self.board_status,
            "ng_reasons": self.ng_reasons,
            "total_ng_balls": active_total_ng_balls,
            "raw_total_ng_balls": raw_total_ng,
            "manual_cleared_count": total_manual_cleared,
            "void_ng_count": active_void_ng_count,
            "bridge_count": active_bridge_count,
            "insufficient_count": active_insuff_count,
            "raw_void_ng_count": raw_void_ng_count,
            "raw_bridge_count": raw_bridge_count,
            "raw_insuff_count": raw_insuff_count,
            "max_void_rate": max_void,
            "max_reduction_percent": max_reduct,
            "elapsed_ms": self.elapsed_ms,
        }


    def toggle_ball_visibility(self, ball_index: int) -> bool:
        """切换单个焊点的标注显隐状态，返回切换后的显隐状态 (True为隐藏)"""
        if 1 <= ball_index <= len(self.solder_records):
            rec = self.solder_records[ball_index - 1]
            rec.is_user_hidden = not rec.is_user_hidden
            return rec.is_user_hidden
        return False

    def add_supplemented_solders(
        self,
        pred_results: List[Dict[str, Any]],
        ng_void_thresh: float,
        undersize_thresh: float,
        reference_area: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """
        将点选/框选补检出的焊球结果合并入当前会话，并自动重算缺锡率、空洞率与全局引脚位号。
        返回实际新增（未与现有焊球重叠）的原始 PredictionResult 列表。
        """
        if not pred_results:
            return []

        # 仅与未忽略的有效焊球做重叠检测，避免已忽略的误检过孔阻挡紧邻真焊球的补检合并
        valid_recs = [r for r in self.solder_records if not getattr(r, "is_ignored", False)]
        existing_pts = [(r.cx, r.cy, r.radius) for r in valid_recs]
        med_r = float(np.median([r.radius for r in valid_recs])) if valid_recs else 15.0

        # 确定基准面积用于计算补检焊球的缺锡缩减率
        ref_area = float(reference_area or 0.0)
        if ref_area <= 0.0 and self.raw_pipeline_result:
            ref_area = float((self.raw_pipeline_result.get("insufficient_stats") or {}).get("reference_area") or 0.0)
        if ref_area <= 0.0 and valid_recs:
            from backend.xray_insufficient_detect import compute_reference_area
            raw_a = np.array([
                float(r.solder_area_px) if getattr(r, "solder_area_px", 0) and r.solder_area_px > 0 else r.area
                for r in valid_recs
            ], dtype=np.float64)
            ref_area = compute_reference_area(raw_a, "trimmed_mean")

        added_items: List[Dict[str, Any]] = []
        for item in pred_results:
            sc = item.get("solder_circle", {})
            cx, cy = float(sc.get("center", (0.0, 0.0))[0]), float(sc.get("center", (0.0, 0.0))[1])
            rad = float(sc.get("radius", med_r))
            # 防与现有有效焊球交叉重叠（d < 0.82 * (r1 + r2) 视为重叠，但不阻挡相邻真焊球）
            if any(math.hypot(cx - ex, cy - ey) < max(6.0, (rad + er) * 0.82) for ex, ey, er in existing_pts):
                continue

            new_idx = len(self.solder_records) + 1
            solder_area_px = item.get("solder_area_px")
            void_area_px = item.get("void_area_px")
            rec = SolderBallRecord(
                index=new_idx,
                cx=cx,
                cy=cy,
                radius=rad,
                void_circles=item.get("void_circle", []),
                void_rate=float(item.get("void_rate", 0.0)),
                confidence=float(item.get("confidence", 1.0)),
                solder_area_px=solder_area_px,
                void_area_px=void_area_px,
            )
            ball_area = float(solder_area_px) if solder_area_px and solder_area_px > 0 else rec.area
            if ref_area > 0.0:
                rec.area_ratio = round(ball_area / ref_area, 4)
                rec.reduction_percent = round(max(0.0, (1.0 - rec.area_ratio) * 100.0), 1)
            self.solder_records.append(rec)
            existing_pts.append((cx, cy, rad))
            added_items.append(item)

        if added_items:
            derive_bga_pin_names(self.solder_records)
            self.solder_records.sort(key=_pin_sort_key)
            for new_idx, rec in enumerate(self.solder_records, start=1):
                old_fallback = f"#{rec.index}"
                rec.index = new_idx
                if not rec.pin_name or rec.pin_name == old_fallback:
                    rec.pin_name = f"#{new_idx}"
            self.re_evaluate(ng_void_thresh, undersize_thresh)

        return added_items

    def reset_all_visibility(self):
        """恢复所有焊点的标注显示"""
        for rec in self.solder_records:
            rec.is_user_hidden = False
