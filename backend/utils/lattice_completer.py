# -*- coding: utf-8 -*-
"""
多尺度独立芯片 2D 仿射晶格拟合与行列查漏补缺引擎 (Affine Lattice Completer)
--------------------------------------------------------------------------
核心思路：
1. 异尺度多芯片解耦：按局部半径与局部最近邻间距独立聚类每个 BGA 芯片，
   彻底消除“全图共用单一全局 pitch”导致的次要芯片网格错位与大面积漏检；
2. 通用 2D 仿射晶格拟合：为每块芯片独立拟合 (origin, u, v)，天然兼容 0° 正交、
   微倾角超大芯片（44x46 累积误差归零）以及 45° 旋转斜拍 BGA；
3. 同芯片焊球外观原型建模：用该芯片已确认真焊球合成“专属标准平均焊球模板”
   与灰度/对比度统计基准，通过局部模板归一化互相关 (NCC) + 核心暗度分布，
   精准区分“真焊球（含叠加过孔/背面电容阴影）”与“纯白心过孔/空白缺角/设计空位”；
4. 行列外扩探测 + 分级查漏补缺：
   - 向外试探扩展整排/整列漏检（如 23.jpg 左下角第一排）；
   - 按 Strong Interior / Interior / Edge / Corner 四档分级补检，
     高召回找回漏检焊球（含 8.jpg 最右列最后一行、23.jpg 左下角与顶部漏球），
     同时严守 0 误检底线（绝不在无 BGA 图、外围过孔排、真实缺角与空白空位误补）。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

try:
    from utils.tool_kit import (
        evaluate_solder_ball_authenticity,
        filter_points_by_bga_cluster,
        is_solder_truncated_by_image_border,
    )
except ImportError:
    from .tool_kit import (
        evaluate_solder_ball_authenticity,
        filter_points_by_bga_cluster,
        is_solder_truncated_by_image_border,
    )

PointDict = Dict[str, Any]


@dataclass
class AffineLattice:
    """单个 BGA 芯片的 2D 仿射晶格模型: P(r, c) = origin + c * u + r * v"""
    grid_id: int
    origin: np.ndarray          # shape (2,), float64
    u: np.ndarray               # 列步进向量 (2,), float64
    v: np.ndarray               # 行步进向量 (2,), float64
    pitch_u: float
    pitch_v: float
    r_med: float
    min_row: int
    max_row: int
    min_col: int
    max_col: int
    node_to_idx: Dict[Tuple[int, int], int]
    idx_to_node: Dict[int, Tuple[int, int, float]]
    inlier_ratio: float

    def predict(self, row: int, col: int) -> Tuple[float, float]:
        pt = self.origin + float(col) * self.u + float(row) * self.v
        return float(pt[0]), float(pt[1])

    def project(self, x: float, y: float) -> Tuple[float, float]:
        """将像素坐标 (x, y) 投影到连续晶格坐标 (row_f, col_f)"""
        mat = np.array([[self.u[0], self.v[0]], [self.u[1], self.v[1]]], dtype=np.float64)
        det = mat[0, 0] * mat[1, 1] - mat[0, 1] * mat[1, 0]
        if abs(det) < 1e-6:
            return 0.0, 0.0
        dx = float(x) - float(self.origin[0])
        dy = float(y) - float(self.origin[1])
        col_f = (mat[1, 1] * dx - mat[0, 1] * dy) / det
        row_f = (-mat[1, 0] * dx + mat[0, 0] * dy) / det
        return float(row_f), float(col_f)


@dataclass
class ChipAppearancePrototype:
    """单个 BGA 芯片的外观统计与标准中位模板"""
    r_med: float
    patch_r: int
    template: np.ndarray        # float32, shape (2*patch_r+1, 2*patch_r+1)
    core_med: float
    core_p85: float
    core_p25_deep: float        # 主层（较深色）焊球实心锡体 25% 分位灰度基准（抗大空洞干扰）
    core_p25_iqr: float         # 主层深球核心离散度
    shallow_thr_edge: float     # 边沿/稀疏行/离网判定为浅层或过孔的 p25 灰度阈值
    shallow_thr_inner: float    # 内部节点判定为浅层非主层焊球的 p25 灰度阈值
    bg_med: float
    contrast_med: float
    ncc_p15: float
    ncc_med: float


def _pt_xy(p: PointDict) -> Tuple[float, float]:
    return float(p["CenterX"]), float(p["CenterY"])


def _pt_r(p: PointDict) -> float:
    if "Radius" in p and p["Radius"] is not None:
        return max(2.0, float(p["Radius"]))
    return max(2.0, 0.5 * min(float(p["Right"] - p["Left"]), float(p["Bottom"] - p["Top"])))


def recover_pregrid_bga_clusters(
    gray: np.ndarray,
    existing_points: List[PointDict],
    pregrid_points: List[PointDict],
    img_p15: float,
    img_p85: float,
    min_cluster_size: int = 6,
) -> Tuple[List[PointDict], int]:
    """
    从 detector.py 的 filtered_points_pregrid 中安全抢救被“全局单 pitch matrix_window”
    错杀的异尺度 BGA 芯片（如 31.jpg 右上角、23.jpg 左下角）。

    防误检三重铁闸（杜绝稀疏 SMD 贴片电容/电阻排混入）：
    1. 每个候选点必须近圆 (box_aspect <= 1.38) 且通过物理真实性校验 (evaluate_solder_ball_authenticity)；
    2. 按致密 BGA 间距 (<= 3.85 * r) 构建邻接关系：
       - 通道 A (归属已有确认芯片的邻接漏球)：与已有芯片球致密相连且半径相近；
       - 通道 B (独立异尺度完整 BGA 芯片，如 31.jpg 右上角)：自身致密连通分量点数 >= 15，
         且可拟合出合法 2D 仿射晶格 (rows >= 3, cols >= 3, pitch / r_med <= 3.85)；
    3. 仅放行通过通道 A 或通道 B 的点，彻底拦截 6~12 颗稀疏贴片元件伪簇。
    """
    if not pregrid_points:
        return list(existing_points), 0

    ex_xy = np.array([_pt_xy(p) for p in existing_points], dtype=np.float32) if existing_points else np.zeros((0, 2), dtype=np.float32)
    ex_rs = np.array([_pt_r(p) for p in existing_points], dtype=np.float32) if existing_points else np.zeros((0,), dtype=np.float32)

    extra_candidates: List[PointDict] = []
    for p in pregrid_points:
        cx, cy = _pt_xy(p)
        r = _pt_r(p)
        bw = float(p.get("Width", 2.0 * r) or 2.0 * r)
        bh = float(p.get("Height", 2.0 * r) or 2.0 * r)
        if max(bw, bh) / max(1.0, min(bw, bh)) > 1.38:
            continue
        if ex_xy.shape[0] > 0:
            d = np.hypot(ex_xy[:, 0] - cx, ex_xy[:, 1] - cy)
            min_sep = np.maximum(7.0, 0.90 * np.minimum(ex_rs, r))
            if np.any(d < min_sep):
                continue
        ok, _, _ = evaluate_solder_ball_authenticity(gray, cx, cy, r, img_p15=img_p15, img_p85=img_p85)
        if not ok:
            continue
        q = dict(p)
        q["_PregridRescued"] = True
        extra_candidates.append(q)

    if not extra_candidates:
        return list(existing_points), 0

    # 使用严格致密 BGA 尺度 (<= 3.85 * r) 构建全量点连通图
    n_ex = len(existing_points)
    combined = [dict(p) for p in existing_points] + extra_candidates
    n_tot = len(combined)
    xy = np.array([_pt_xy(p) for p in combined], dtype=np.float32)
    rs = np.array([_pt_r(p) for p in combined], dtype=np.float32)

    adj: List[List[int]] = [[] for _ in range(n_tot)]
    for i in range(n_tot):
        d = np.hypot(xy[:, 0] - xy[i, 0], xy[:, 1] - xy[i, 1])
        d[i] = 1e9
        r_ratio = rs / max(1e-6, rs[i])
        min_d = max(5.0, 1.32 * rs[i])
        max_d = max(14.0, 3.85 * rs[i])
        nbrs = np.where((d >= min_d) & (d <= max_d) & (r_ratio >= 0.72) & (r_ratio <= 1.38))[0]
        if nbrs.size > 0:
            order = nbrs[np.argsort(d[nbrs])[:6]]
            d0 = float(d[order[0]])
            for j in order.tolist():
                if float(d[j]) <= max(1.55 * d0, 2.2 * float(rs[i])):
                    adj[i].append(j)
                    adj[j].append(i)

    visited = np.zeros(n_tot, dtype=bool)
    accepted_extra_indices = set()
    for i in range(n_tot):
        if visited[i]:
            continue
        stack = [i]
        visited[i] = True
        comp: List[int] = []
        while stack:
            u = stack.pop()
            comp.append(u)
            for v in adj[u]:
                if not visited[v]:
                    visited[v] = True
                    stack.append(v)

        extra_in_comp = [idx for idx in comp if idx >= n_ex]
        if not extra_in_comp:
            continue
        ex_in_comp = [idx for idx in comp if idx < n_ex]

        if len(ex_in_comp) >= max(6, int(min_cluster_size)):
            # 通道 A：必须直接紧邻至少 2 颗已有确认芯片焊球（严禁通过额外点链式蔓延到芯片外孤立过孔）
            for idx in extra_in_comp:
                ex_direct = [nb for nb in set(adj[idx]) if nb < n_ex]
                if len(ex_direct) >= 2:
                    # 校验直接距离 <= 3.35 * r，确保真正位于已有芯片阵列内部或紧贴边沿
                    d_ex = [float(math.hypot(xy[idx, 0] - xy[nb, 0], xy[idx, 1] - xy[nb, 1])) for nb in ex_direct]
                    if sum(1 for dv in d_ex if dv <= max(12.0, 3.35 * float(rs[idx]))) >= 2:
                        accepted_extra_indices.add(idx)
        elif len(extra_in_comp) >= 15:
            # 通道 B：被全局单 pitch 误杀的独立异尺度完整 BGA 芯片（必须拟合出高致密 2D 规则晶格）
            lat = _fit_affine_lattice_for_cluster(combined, comp, grid_id=0)
            if lat is not None:
                rows_cnt = lat.max_row - lat.min_row + 1
                cols_cnt = lat.max_col - lat.min_col + 1
                max_pitch_ratio = max(lat.pitch_u, lat.pitch_v) / max(1e-6, lat.r_med)
                if rows_cnt >= 3 and cols_cnt >= 3 and max_pitch_ratio <= 3.85 and len(lat.node_to_idx) >= 14:
                    for idx in extra_in_comp:
                        if idx in lat.idx_to_node:
                            accepted_extra_indices.add(idx)

    if not accepted_extra_indices:
        return list(existing_points), 0

    out = list(existing_points)
    for idx in sorted(accepted_extra_indices):
        p = dict(combined[idx])
        p.pop("_PregridRescued", None)
        out.append(p)
    return out, len(accepted_extra_indices)


def _cluster_chips_adaptive(points: List[PointDict], min_chip_points: int = 6) -> List[List[int]]:
    """
    尺度自适应芯片聚类：仅根据每颗球自身的局部半径与局部最近邻距离建图。
    使用 min(d0_i, d0_j) 阈值避免不同间距的紧邻芯片粘连。
    """
    n = len(points)
    if n < min_chip_points:
        return []

    xy = np.array([_pt_xy(p) for p in points], dtype=np.float32)
    rs = np.array([_pt_r(p) for p in points], dtype=np.float32)

    d0 = np.full(n, np.inf, dtype=np.float32)
    nbr_lists: List[Tuple[np.ndarray, np.ndarray]] = []
    for i in range(n):
        d = np.hypot(xy[:, 0] - xy[i, 0], xy[:, 1] - xy[i, 1])
        d[i] = 1e9
        r_ratio = rs / max(1e-6, rs[i])
        min_d = max(5.0, 1.32 * rs[i])
        max_d = max(18.0, 6.0 * rs[i])
        valid = np.where((d >= min_d) & (d <= max_d) & (r_ratio >= 0.66) & (r_ratio <= 1.52))[0]
        if valid.size > 0:
            order = valid[np.argsort(d[valid])[:8]]
            # 防止双层板错位浅球或紧贴误检过孔（距离约为半个 pitch）把 d0[i] 拉低导致真焊球被主芯片撕裂
            if order.size >= 2 and float(d[order[0]]) < 0.72 * float(d[order[1]]):
                d0[i] = float(d[order[1]])
            else:
                d0[i] = float(d[order[0]])
            nbr_lists.append((order, d[order]))
        else:
            nbr_lists.append((np.zeros(0, dtype=np.int32), np.zeros(0, dtype=np.float32)))

    adj: List[List[int]] = [[] for _ in range(n)]
    for i in range(n):
        order, dists = nbr_lists[i]
        if order.size == 0 or not np.isfinite(d0[i]):
            continue
        for j, dist_ij in zip(order.tolist(), dists.tolist()):
            if not np.isfinite(d0[j]):
                continue
            ref_d = min(float(d0[i]), float(d0[j]))
            # 允许一定纵横比（如斜拍 BGA pitch_x / pitch_y ≈ 1.55）
            if dist_ij <= max(1.62 * ref_d, 2.2 * min(float(rs[i]), float(rs[j]))):
                adj[i].append(j)
                adj[j].append(i)

    visited = np.zeros(n, dtype=bool)
    comps: List[List[int]] = []
    for i in range(n):
        if visited[i]:
            continue
        stack = [i]
        visited[i] = True
        comp: List[int] = []
        while stack:
            u = stack.pop()
            comp.append(u)
            for v in adj[u]:
                if not visited[v]:
                    visited[v] = True
                    stack.append(v)
        if len(comp) >= min_chip_points:
            comps.append(comp)

    comps.sort(key=len, reverse=True)
    return comps


def _estimate_initial_basis(xy: np.ndarray, rs: np.ndarray) -> Optional[Tuple[np.ndarray, np.ndarray]]:
    """
    从簇内点集估计两个主晶格基向量 (u0, v0)，支持任意旋转角（含 0° 和 45°）
    以及斜拍纵横比压缩（如 pitch_x != pitch_y）。
    """
    m = xy.shape[0]
    if m < 6:
        return None
    r_med = float(np.median(rs))
    min_d = max(5.0, 1.32 * r_med)
    max_d_nn = max(18.0, 6.2 * r_med)

    # 抽样加速（超大芯片如 1900 颗球抽 280 颗即可极高精度估计基向量）
    if m > 280:
        step = max(1, m // 280)
        sample_idx = np.arange(0, m, step)[:280]
    else:
        sample_idx = np.arange(m)

    nn_dists = []
    vecs_all = []
    lens_all = []
    for i in sample_idx:
        dx = xy[:, 0] - xy[i, 0]
        dy = xy[:, 1] - xy[i, 1]
        d = np.hypot(dx, dy)
        d[i] = 1e9
        valid = np.where((d >= min_d) & (d <= max_d_nn))[0]
        if valid.size == 0:
            continue
        order = valid[np.argsort(d[valid])[:8]]
        nn_dists.append(float(d[order[0]]))
        for j in order:
            vecs_all.append((float(dx[j]), float(dy[j])))
            lens_all.append(float(d[j]))

    if len(nn_dists) < 4 or not vecs_all:
        return None

    d_med = float(np.median(nn_dists))
    vecs = np.array(vecs_all, dtype=np.float64)
    lens = np.array(lens_all, dtype=np.float64)

    # 仅保留近一跳向量来找第一主方向
    mask1 = (lens >= 0.72 * d_med) & (lens <= 1.38 * d_med)
    if np.count_nonzero(mask1) < 4:
        mask1 = (lens >= 0.65 * d_med) & (lens <= 1.55 * d_med)
    v1_pool = vecs[mask1]
    if v1_pool.shape[0] < 4:
        return None

    angles1 = (np.degrees(np.arctan2(v1_pool[:, 1], v1_pool[:, 0])) % 180.0)
    hist = np.zeros(180, dtype=np.float64)
    for a in angles1:
        hist[int(a) % 180] += 1.0
    # 环状高斯平滑（sigma ~ 2.5 deg）
    k_angles = np.arange(-8, 9)
    kern = np.exp(-0.5 * (k_angles / 2.5) ** 2)
    hist_pad = np.concatenate([hist[-8:], hist, hist[:8]])
    hist_smooth = np.convolve(hist_pad, kern, mode="valid")
    theta1 = float(np.argmax(hist_smooth))

    def _collect_basis_along(pool: np.ndarray, target_deg: float, tol_deg: float = 12.0) -> Optional[np.ndarray]:
        ang = np.degrees(np.arctan2(pool[:, 1], pool[:, 0])) % 180.0
        diff = np.abs(((ang - target_deg + 90.0) % 180.0) - 90.0)
        sel = pool[diff <= tol_deg]
        if sel.shape[0] < 3:
            return None
        # 统一指向 [target_deg - 90, target_deg + 90) 同一半平面
        rad = math.radians(target_deg)
        ref_dir = np.array([math.cos(rad), math.sin(rad)], dtype=np.float64)
        dots = sel @ ref_dir
        aligned = np.where(dots[:, None] >= 0.0, sel, -sel)
        # 先滤除明显倍频长度，取最短密集群的中位数
        alens = np.hypot(aligned[:, 0], aligned[:, 1])
        p25 = float(np.percentile(alens, 25))
        near = aligned[(alens >= 0.75 * p25) & (alens <= 1.35 * p25)]
        if near.shape[0] >= 3:
            aligned = near
        return np.median(aligned, axis=0)

    u0 = _collect_basis_along(v1_pool, theta1, tol_deg=12.0)
    if u0 is None or np.hypot(u0[0], u0[1]) < min_d * 0.8:
        return None

    # 寻找第二主方向：扩大距离池兼容斜拍长短轴差异（如 32x21）
    mask2 = (lens >= 0.68 * d_med) & (lens <= 2.35 * d_med)
    v2_pool = vecs[mask2]
    ang2 = np.degrees(np.arctan2(v2_pool[:, 1], v2_pool[:, 0])) % 180.0
    diff_to_u = np.abs(((ang2 - theta1 + 90.0) % 180.0) - 90.0)
    # 交角允许 62° ~ 118°（支持斜拍微剪切）
    ortho_mask = diff_to_u >= 62.0
    v2_ortho = v2_pool[ortho_mask]

    v0: Optional[np.ndarray] = None
    if v2_ortho.shape[0] >= 3:
        hist2 = np.zeros(180, dtype=np.float64)
        for a in ang2[ortho_mask]:
            hist2[int(a) % 180] += 1.0
        hist2_pad = np.concatenate([hist2[-8:], hist2, hist2[:8]])
        hist2_smooth = np.convolve(hist2_pad, kern, mode="valid")
        theta2 = float(np.argmax(hist2_smooth))
        v0 = _collect_basis_along(v2_ortho, theta2, tol_deg=14.0)

    if v0 is None or np.hypot(v0[0], v0[1]) < min_d * 0.8:
        # 兜底：将 u0 顺时针旋转 90°
        v0 = np.array([-u0[1], u0[0]], dtype=np.float64)

    # 规范化方向：让 u 尽量沿 x 正方向（列），v 尽量沿 y 正方向（行）
    if abs(u0[1]) > abs(u0[0]) and abs(v0[0]) > abs(v0[1]):
        u0, v0 = v0, u0
    if u0[0] < 0 or (abs(u0[0]) < 1e-3 and u0[1] < 0):
        u0 = -u0
    if v0[1] < 0 or (abs(v0[1]) < 1e-3 and v0[0] < 0):
        v0 = -v0
    # 若两向量接近共线，放弃
    cross = abs(float(u0[0] * v0[1] - u0[1] * v0[0]))
    if cross < 0.55 * float(np.hypot(*u0) * np.hypot(*v0)):
        return None
    return u0, v0


def _fit_affine_lattice_for_cluster(
    points: List[PointDict],
    indices: List[int],
    grid_id: int,
) -> Optional[AffineLattice]:
    """为单个芯片簇拟合精确 2D 仿射晶格 (origin, u, v) 与节点映射。"""
    if len(indices) < 6:
        return None
    xy = np.array([_pt_xy(points[i]) for i in indices], dtype=np.float64)
    rs = np.array([_pt_r(points[i]) for i in indices], dtype=np.float64)
    r_med = float(np.median(rs))

    basis = _estimate_initial_basis(xy, rs)
    if basis is None:
        return None
    u, v = basis
    pitch_u = float(np.hypot(u[0], u[1]))
    pitch_v = float(np.hypot(v[0], v[1]))
    min_pitch = min(pitch_u, pitch_v)

    # 选择局部邻居最密集的中心点作为 BFS 种子 (0, 0)
    m = len(indices)
    # 最多对中心附近抽样评估度数，避免超大阵列 O(M^2)
    center_xy = np.median(xy, axis=0)
    dist_c = np.hypot(xy[:, 0] - center_xy[0], xy[:, 1] - center_xy[1])
    cand_seeds = np.argsort(dist_c)[:min(m, 40)]
    best_seed = int(cand_seeds[0])
    best_deg = -1
    for si in cand_seeds:
        d = np.hypot(xy[:, 0] - xy[si, 0], xy[:, 1] - xy[si, 1])
        deg = int(np.count_nonzero((d > 0.65 * min_pitch) & (d < 1.38 * max(pitch_u, pitch_v))))
        if deg > best_deg:
            best_deg = deg
            best_seed = int(si)

    # BFS 分配初始整数 (row, col)
    mat = np.array([[u[0], v[0]], [u[1], v[1]]], dtype=np.float64)
    try:
        mat_inv = np.linalg.inv(mat)
    except np.linalg.LinAlgError:
        return None

    assigned_rc: Dict[int, Tuple[int, int]] = {best_seed: (0, 0)}
    used_nodes = {(0, 0): best_seed}
    queue = [best_seed]
    step_tol = 0.36 * min_pitch
    max_step_dist = 1.65 * max(pitch_u, pitch_v)

    head = 0
    while head < len(queue):
        cur = queue[head]
        head += 1
        r0, c0 = assigned_rc[cur]
        d = np.hypot(xy[:, 0] - xy[cur, 0], xy[:, 1] - xy[cur, 1])
        nbrs = np.where((d > 0.55 * min_pitch) & (d <= max_step_dist))[0]
        for j in nbrs.tolist():
            if j in assigned_rc:
                continue
            delta = xy[j] - xy[cur]
            dc_f, dr_f = mat_inv @ delta
            dc = int(round(dc_f))
            dr = int(round(dr_f))
            if abs(dc) > 1 or abs(dr) > 1 or (dc == 0 and dr == 0):
                continue
            pred = xy[cur] + dc * u + dr * v
            if float(np.hypot(xy[j, 0] - pred[0], xy[j, 1] - pred[1])) > step_tol:
                continue
            node = (r0 + dr, c0 + dc)
            if node in used_nodes:
                continue
            assigned_rc[j] = node
            used_nodes[node] = j
            queue.append(j)

    if len(assigned_rc) < 6:
        return None

    # 2 轮加权最小二乘 (IRLS) 精确拟合 (origin, u, v)
    origin = xy[best_seed].copy()
    for it in range(3):
        local_ids = list(assigned_rc.keys())
        A = np.array([[assigned_rc[k][1], assigned_rc[k][0], 1.0] for k in local_ids], dtype=np.float64)
        bx = xy[local_ids, 0]
        by = xy[local_ids, 1]
        if it == 0:
            w = np.ones(len(local_ids), dtype=np.float64)
        else:
            px = A @ np.array([u[0], v[0], origin[0]])
            py = A @ np.array([u[1], v[1], origin[1]])
            err = np.hypot(bx - px, by - py)
            delta = max(1.0, 1.5 * float(np.median(err)))
            w = np.where(err <= delta, 1.0, delta / (err + 1e-6))
        W = np.sqrt(w)[:, None]
        cx_coef, _, _, _ = np.linalg.lstsq(A * W, bx * W[:, 0], rcond=None)
        cy_coef, _, _, _ = np.linalg.lstsq(A * W, by * W[:, 0], rcond=None)
        u = np.array([cx_coef[0], cy_coef[0]], dtype=np.float64)
        v = np.array([cx_coef[1], cy_coef[1]], dtype=np.float64)
        origin = np.array([cx_coef[2], cy_coef[2]], dtype=np.float64)

        # 第 1 轮精修后，用新仿射矩阵一次性把全簇所有点重投影（可挽回跨间隙的点）
        if it == 1:
            mat2 = np.array([[u[0], v[0]], [u[1], v[1]]], dtype=np.float64)
            if abs(np.linalg.det(mat2)) < 1e-5:
                return None
            inv2 = np.linalg.inv(mat2)
            pitch_u = float(np.hypot(u[0], u[1]))
            pitch_v = float(np.hypot(v[0], v[1]))
            min_pitch = min(pitch_u, pitch_v)
            tol2 = 0.36 * min_pitch

            cand_assign = []
            for k in range(m):
                col_f, row_f = inv2 @ (xy[k] - origin)
                c_i, r_i = int(round(col_f)), int(round(row_f))
                pred = origin + c_i * u + r_i * v
                res = float(np.hypot(xy[k, 0] - pred[0], xy[k, 1] - pred[1]))
                if res <= tol2:
                    cand_assign.append((res, k, r_i, c_i))
            cand_assign.sort(key=lambda z: z[0])
            new_assigned: Dict[int, Tuple[int, int]] = {}
            new_used = set()
            for res, k, r_i, c_i in cand_assign:
                if k in new_assigned or (r_i, c_i) in new_used:
                    continue
                new_assigned[k] = (r_i, c_i)
                new_used.add((r_i, c_i))
            if len(new_assigned) >= 6:
                assigned_rc = new_assigned

    pitch_u = float(np.hypot(u[0], u[1]))
    pitch_v = float(np.hypot(v[0], v[1]))
    if pitch_u < max(5.0, 1.25 * r_med) or pitch_v < max(5.0, 1.25 * r_med):
        return None
    if pitch_u > max(20.0, 4.35 * r_med) or pitch_v > max(20.0, 4.35 * r_med):
        return None
    cross = abs(float(u[0] * v[1] - u[1] * v[0]))
    if cross < 0.55 * pitch_u * pitch_v:
        return None

    # 最终投影并构建全局点索引映射
    node_to_idx: Dict[Tuple[int, int], int] = {}
    idx_to_node: Dict[int, Tuple[int, int, float]] = {}
    mat_final = np.array([[u[0], v[0]], [u[1], v[1]]], dtype=np.float64)
    inv_final = np.linalg.inv(mat_final)
    assign_tol = 0.38 * min(pitch_u, pitch_v)

    final_cands = []
    for k in range(m):
        col_f, row_f = inv_final @ (xy[k] - origin)
        c_i, r_i = int(round(col_f)), int(round(row_f))
        pred = origin + c_i * u + r_i * v
        res = float(np.hypot(xy[k, 0] - pred[0], xy[k, 1] - pred[1]))
        if res <= assign_tol:
            final_cands.append((res, indices[k], r_i, c_i))
    final_cands.sort(key=lambda z: z[0])
    for res, g_idx, r_i, c_i in final_cands:
        if g_idx in idx_to_node or (r_i, c_i) in node_to_idx:
            continue
        node_to_idx[(r_i, c_i)] = g_idx
        idx_to_node[g_idx] = (r_i, c_i, res)

    inlier_ratio = float(len(node_to_idx)) / max(1.0, float(m))
    if len(node_to_idx) < 6 or inlier_ratio < 0.52:
        return None

    rows = [rc[0] for rc in node_to_idx.keys()]
    cols = [rc[1] for rc in node_to_idx.keys()]
    min_r, max_r = _robust_line_span(rows, cols, axis="row")
    min_c, max_c = _robust_line_span(rows, cols, axis="col")
    if min_r > max_r or min_c > max_c:
        min_r, max_r = min(rows), max(rows)
        min_c, max_c = min(cols), max(cols)

    return AffineLattice(
        grid_id=int(grid_id),
        origin=origin,
        u=u,
        v=v,
        pitch_u=pitch_u,
        pitch_v=pitch_v,
        r_med=r_med,
        min_row=int(min_r),
        max_row=int(max_r),
        min_col=int(min_c),
        max_col=int(max_c),
        node_to_idx=node_to_idx,
        idx_to_node=idx_to_node,
        inlier_ratio=inlier_ratio,
    )


def _robust_line_span(rows: List[int], cols: List[int], axis: str) -> Tuple[int, int]:
    """鲁棒计算晶格的有效行/列边界，避免边缘一两颗外围杂点撑大矩阵。"""
    vals_arr = np.array(rows if axis == "row" else cols, dtype=np.int32)
    uniq, cnts = np.unique(vals_arr, return_counts=True)
    if uniq.size <= 2:
        return int(uniq.min()), int(uniq.max())
    med = float(np.median(cnts))
    # 大中型阵列一条有效边沿行/列至少应有 >= max(3, 0.35 * med) 颗球，防止底边 2 个底座孔误扩整行
    min_floor = 3.0 if med >= 5.0 else 2.0
    thr = max(min_floor, 0.35 * med)
    active = uniq[cnts >= thr].astype(int).tolist()
    if len(active) < 2:
        return int(uniq.min()), int(uniq.max())
    # 允许内部最多空 2 行/列（兼容中间有整排空缺的 BGA）
    active.sort()
    best_s = cur_s = active[0]
    best_e = cur_e = active[0]
    for v in active[1:]:
        if v <= cur_e + 3:
            cur_e = v
        else:
            if (cur_e - cur_s) > (best_e - best_s):
                best_s, best_e = cur_s, cur_e
            cur_s = cur_e = v
    if (cur_e - cur_s) > (best_e - best_s):
        best_s, best_e = cur_s, cur_e
    return int(best_s), int(best_e)


def _merge_split_chip_clusters(
    points: List[PointDict],
    clusters: List[List[int]],
) -> List[AffineLattice]:
    """
    先为每个簇拟合仿射晶格；若同一芯片因中间大片漏检被切成两半，
    且基向量方向/步长一致、相位高度对齐、行列间距 <= 2 格，则合并重拟合。
    """
    lattices: List[Tuple[List[int], AffineLattice]] = []
    for cid, comp in enumerate(clusters):
        lat = _fit_affine_lattice_for_cluster(points, comp, grid_id=cid)
        if lat is not None:
            lattices.append((list(comp), lat))

    merged = True
    while merged and len(lattices) > 1:
        merged = False
        for i in range(len(lattices)):
            comp_a, lat_a = lattices[i]
            for j in range(i + 1, len(lattices)):
                comp_b, lat_b = lattices[j]
                # 1. 半径相近
                rr = lat_b.r_med / max(1e-6, lat_a.r_med)
                if not (0.80 <= rr <= 1.25):
                    continue
                # 2. 基向量一致
                du_len = abs(lat_b.pitch_u - lat_a.pitch_u) / max(1e-6, lat_a.pitch_u)
                dv_len = abs(lat_b.pitch_v - lat_a.pitch_v) / max(1e-6, lat_a.pitch_v)
                cos_u = abs(float(np.dot(lat_a.u, lat_b.u))) / max(1e-6, lat_a.pitch_u * lat_b.pitch_u)
                cos_v = abs(float(np.dot(lat_a.v, lat_b.v))) / max(1e-6, lat_a.pitch_v * lat_b.pitch_v)
                if du_len > 0.10 or dv_len > 0.10 or cos_u < 0.992 or cos_v < 0.992:
                    continue
                # 3. 投影相位对齐 & 晶格距离接近（间隙 <= 2 格，且另一轴有重叠）
                res_list = []
                b_rows, b_cols = [], []
                min_p = min(lat_a.pitch_u, lat_a.pitch_v)
                for idx in comp_b:
                    px, py = _pt_xy(points[idx])
                    rf, cf = lat_a.project(px, py)
                    ri, ci = int(round(rf)), int(round(cf))
                    gx, gy = lat_a.predict(ri, ci)
                    res_list.append(math.hypot(px - gx, py - gy))
                    b_rows.append(ri)
                    b_cols.append(ci)
                if not res_list or float(np.median(res_list)) > 0.20 * min_p:
                    continue
                r_gap = max(0, max(lat_a.min_row - max(b_rows), min(b_rows) - lat_a.max_row) - 1)
                c_gap = max(0, max(lat_a.min_col - max(b_cols), min(b_cols) - lat_a.max_col) - 1)
                if not ((r_gap <= 2 and c_gap == 0) or (c_gap <= 2 and r_gap == 0)):
                    continue
                # 合并并重新拟合
                new_comp = sorted(set(comp_a + comp_b))
                new_lat = _fit_affine_lattice_for_cluster(points, new_comp, grid_id=lat_a.grid_id)
                if new_lat is not None and len(new_lat.node_to_idx) >= len(lat_a.node_to_idx) + len(lat_b.node_to_idx) - 3:
                    lattices[i] = (new_comp, new_lat)
                    lattices.pop(j)
                    merged = True
                    break
            if merged:
                break

    out: List[AffineLattice] = []
    for new_gid, (_, lat) in enumerate(lattices):
        lat.grid_id = new_gid
        out.append(lat)
    return out


def _sample_ball_core_intensity(gray: np.ndarray, cx: float, cy: float, r: float) -> Tuple[float, float]:
    """采样候选焊球核心区 (d <= 0.58r) 的 25% 分位数与中位数。
    p25 代表实心锡球最暗主体，即使焊球存在 30%+ 大空洞，p25 仍与完好深球一致，
    而背面浅层焊球、浅色过孔或底座浅环的 p25 会显著偏亮。
    """
    h, w = gray.shape[:2]
    r_use = max(3.0, float(r))
    rc = max(2, int(round(0.60 * r_use)))
    x1, y1 = max(0, int(round(cx - rc))), max(0, int(round(cy - rc)))
    x2, y2 = min(w, int(round(cx + rc + 1))), min(h, int(round(cy + rc + 1)))
    roi = gray[y1:y2, x1:x2].astype(np.float32)
    if roi.size < 4:
        return 255.0, 255.0
    yy, xx = np.indices(roi.shape, dtype=np.float32)
    dist = np.hypot(xx + x1 - cx, yy + y1 - cy)
    vals = roi[dist <= 0.58 * r_use]
    if vals.size < 4:
        vals = roi.reshape(-1)
    return float(np.percentile(vals, 25)), float(np.median(vals))


def _build_chip_prototype(
    gray: np.ndarray,
    lattice: AffineLattice,
    points: List[PointDict],
) -> Optional[ChipAppearancePrototype]:
    """用芯片已确认的干净种子焊球构建专属中位灰度模板与主层深色暗度统计原型。"""
    h, w = gray.shape[:2]
    r_med = max(4.0, float(lattice.r_med))
    patch_r = max(6, int(round(1.38 * r_med)))
    psize = 2 * patch_r + 1

    # 按网格残差从小到大排序，最多取 80 颗干净代表球
    sorted_items = sorted(lattice.idx_to_node.items(), key=lambda kv: kv[1][2])[:80]

    yy, xx = np.indices((psize, psize), dtype=np.float32)
    dist = np.hypot(xx - patch_r, yy - patch_r)
    core_mask = dist <= 0.58 * r_med
    outer_mask = (dist > 1.12 * r_med) & (dist <= 1.38 * r_med)
    if np.count_nonzero(core_mask) < 6 or np.count_nonzero(outer_mask) < 6:
        return None

    patches: List[np.ndarray] = []
    core_meds: List[float] = []
    core_p25s: List[float] = []
    bg_meds: List[float] = []
    for idx, _ in sorted_items:
        cx, cy = _pt_xy(points[idx])
        ix, iy = int(round(cx)), int(round(cy))
        if ix - patch_r < 0 or iy - patch_r < 0 or ix + patch_r + 1 > w or iy + patch_r + 1 > h:
            continue
        patch = gray[iy - patch_r : iy + patch_r + 1, ix - patch_r : ix + patch_r + 1].astype(np.float32)
        if patch.shape != (psize, psize):
            continue
        core_vals = patch[core_mask]
        c_p25 = float(np.percentile(core_vals, 25))
        c_m = float(np.median(core_vals))
        b_m = float(np.percentile(patch[outer_mask], 70))
        patches.append(patch)
        core_p25s.append(c_p25)
        core_meds.append(c_m)
        bg_meds.append(b_m)

    if len(patches) < 4:
        return None

    # 仅用主层较深色球（剔除混入种子中的少量浅色外沿误检）合成标准中位模板
    p25_arr = np.array(core_p25s, dtype=np.float32)
    deep_p25_ref = float(np.percentile(p25_arr, 35))
    deep_q25, deep_q75 = np.percentile(p25_arr, [20, 70])
    core_p25_iqr = max(2.0, float(deep_q75 - deep_q25))

    deep_keep_idx = [k for k, v in enumerate(core_p25s) if v <= deep_p25_ref + max(12.0, 3.0 * core_p25_iqr)]
    if len(deep_keep_idx) >= 4:
        tpl_patches = [patches[k] for k in deep_keep_idx]
        use_core_meds = [core_meds[k] for k in deep_keep_idx]
        use_bg_meds = [bg_meds[k] for k in deep_keep_idx]
    else:
        tpl_patches = patches
        use_core_meds = core_meds
        use_bg_meds = bg_meds

    stack = np.stack(tpl_patches, axis=0)
    template = np.median(stack, axis=0).astype(np.float32)
    t_zero = template - float(np.mean(template))
    t_norm = float(np.linalg.norm(t_zero))
    if t_norm < 1e-4:
        return None

    # 计算种子球自身与模板的 NCC 分布
    nccs = []
    for patch in tpl_patches:
        p_zero = patch - float(np.mean(patch))
        p_norm = float(np.linalg.norm(p_zero))
        if p_norm > 1e-4:
            nccs.append(float(np.sum(p_zero * t_zero) / (p_norm * t_norm)))

    core_med = float(np.median(use_core_meds))
    core_p85 = float(np.percentile(use_core_meds, 85))
    bg_med = float(np.median(use_bg_meds))
    contrast_med = max(12.0, bg_med - core_med)
    ncc_p15 = float(np.percentile(nccs, 15)) if nccs else 0.50
    ncc_med = float(np.median(nccs)) if nccs else 0.70

    # 主层深球亮度上限：边沿/稀疏杂行严防浅层球与过孔，内部保留充足光照渐变容忍度
    shallow_thr_edge = deep_p25_ref + max(11.5, 0.22 * contrast_med, 3.5 * core_p25_iqr)
    shallow_thr_inner = deep_p25_ref + max(17.0, 0.34 * contrast_med, 4.5 * core_p25_iqr)

    return ChipAppearancePrototype(
        r_med=r_med,
        patch_r=patch_r,
        template=template,
        core_med=core_med,
        core_p85=core_p85,
        core_p25_deep=deep_p25_ref,
        core_p25_iqr=core_p25_iqr,
        shallow_thr_edge=float(shallow_thr_edge),
        shallow_thr_inner=float(shallow_thr_inner),
        bg_med=bg_med,
        contrast_med=contrast_med,
        ncc_p15=ncc_p15,
        ncc_med=ncc_med,
    )


def _evaluate_candidate_node(
    gray: np.ndarray,
    gx: float,
    gy: float,
    proto: ChipAppearancePrototype,
    min_pitch: float,
    raw_xy: np.ndarray,
    raw_confs: np.ndarray,
    raw_rs: np.ndarray,
    border_min_edge_ratio: float = 0.82,
) -> Optional[Dict[str, Any]]:
    """
    对单个网格预测坐标 (gx, gy) 进行：
    1. 图像边界截断过滤；
    2. 受限范围模板匹配微调中心（杜绝跳到邻球）；
    3. YOLO raw_points 命中共振查询；
    4. 实心暗球外观指标 + 纯白心过孔排斥 + 空白/均匀暗块空位排斥。
    """
    h, w = gray.shape[:2]
    r = proto.r_med
    if gx < 0 or gy < 0 or gx >= w or gy >= h:
        return None
    if is_solder_truncated_by_image_border(
        cx=gx, cy=gy, radius=r, img_w=w, img_h=h, ref_radius=r, min_edge_ratio=border_min_edge_ratio
    ):
        return None

    # 1. 受限局部模板匹配（最大偏移严格受限，绝不滑入相邻焊球）
    pr = proto.patch_r
    search_r = max(2, min(int(round(0.22 * min_pitch)), int(round(0.45 * r))))
    ix, iy = int(round(gx)), int(round(gy))
    x1 = ix - pr - search_r
    y1 = iy - pr - search_r
    x2 = ix + pr + search_r + 1
    y2 = iy + pr + search_r + 1

    best_ncc = -1.0
    tx, ty = float(gx), float(gy)
    if x1 >= 0 and y1 >= 0 and x2 <= w and y2 <= h:
        win = gray[y1:y2, x1:x2].astype(np.float32)
        res_map = cv2.matchTemplate(win, proto.template, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res_map)
        best_ncc = float(max_val)
        tx = float(x1 + max_loc[0] + pr)
        ty = float(y1 + max_loc[1] + pr)
    else:
        # 靠近图像边缘但未截断：直接在 (ix, iy) 计算裁剪模板 NCC
        px1, py1 = max(0, ix - pr), max(0, iy - pr)
        px2, py2 = min(w, ix + pr + 1), min(h, iy + pr + 1)
        ox1, oy1 = px1 - (ix - pr), py1 - (iy - pr)
        ox2, oy2 = ox1 + (px2 - px1), oy1 + (py2 - py1)
        sub_img = gray[py1:py2, px1:px2].astype(np.float32)
        sub_tpl = proto.template[oy1:oy2, ox1:ox2]
        if sub_img.size >= 25 and sub_img.shape == sub_tpl.shape:
            a = sub_img - float(np.mean(sub_img))
            b = sub_tpl - float(np.mean(sub_tpl))
            denom = float(np.linalg.norm(a) * np.linalg.norm(b))
            if denom > 1e-4:
                best_ncc = float(np.sum(a * b) / denom)

    # 2. 查询 YOLO raw_points 共振（含被前置过滤误杀的高置信框）
    raw_conf = 0.0
    raw_center = None
    if raw_xy.shape[0] > 0:
        d_raw = np.hypot(raw_xy[:, 0] - gx, raw_xy[:, 1] - gy)
        # 允许稍大搜索半径以捕获如 8.jpg 右下角因阴影略偏的 YOLO 框
        hit_idx = np.where(d_raw <= max(5.0, 0.36 * min_pitch))[0]
        if hit_idx.size > 0:
            # 优先高置信度且距离近的框
            scores = raw_confs[hit_idx] - 0.15 * (d_raw[hit_idx] / max(1.0, min_pitch))
            best_hi = int(hit_idx[int(np.argmax(scores))])
            raw_conf = float(raw_confs[best_hi])
            if 0.60 * r <= float(raw_rs[best_hi]) <= 1.55 * r:
                raw_center = (float(raw_xy[best_hi, 0]), float(raw_xy[best_hi, 1]))

    # 确定精修中心：优先采用高匹配模板峰值（抗阴影与过孔偏心能力最强）
    if best_ncc >= 0.28:
        cx, cy = tx, ty
    elif raw_center is not None and math.hypot(raw_center[0] - gx, raw_center[1] - gy) <= 0.28 * min_pitch:
        cx, cy = raw_center
    else:
        cx, cy = float(gx), float(gy)

    # 二次核验精修后中心未出图像截断边
    if is_solder_truncated_by_image_border(
        cx=cx, cy=cy, radius=r, img_w=w, img_h=h, ref_radius=r, min_edge_ratio=border_min_edge_ratio
    ):
        return None

    # 3. 提取物理特征（抗过孔叠加 & 抗背面黑电容阴影）
    pad = int(math.ceil(1.75 * r)) + 2
    rx1, ry1 = max(0, int(round(cx - pad))), max(0, int(round(cy - pad)))
    rx2, ry2 = min(w, int(round(cx + pad + 1))), min(h, int(round(cy + pad + 1)))
    roi = gray[ry1:ry2, rx1:rx2].astype(np.float32)
    if roi.size < 25:
        return None

    yy, xx = np.indices(roi.shape, dtype=np.float32)
    dist = np.hypot(xx + rx1 - cx, yy + ry1 - cy)
    inner35 = roi[dist <= 0.35 * r]
    core55 = roi[dist <= 0.55 * r]
    in75 = roi[dist <= 0.75 * r]
    wall = roi[(dist > 0.48 * r) & (dist <= 0.88 * r)]
    outer = roi[(dist > 1.12 * r) & (dist <= 1.65 * r)]
    if inner35.size < 4 or core55.size < 6 or wall.size < 6 or outer.size < 8:
        return None

    inner35_med = float(np.median(inner35))
    core_med_loc = float(np.median(core55))
    core_p25_loc = float(np.percentile(core55, 25))
    core_p30_loc = float(np.percentile(core55, 30))
    wall_p25 = float(np.percentile(wall, 25))
    bg_loc = float(np.percentile(outer, 70))

    local_contrast = bg_loc - core_med_loc
    local_contrast_p30 = bg_loc - core_p30_loc
    rel_dark = (proto.bg_med - core_med_loc) / max(12.0, proto.contrast_med)
    rel_dark_p30 = (proto.bg_med - core_p30_loc) / max(12.0, proto.contrast_med)

    # 16 方向径向边界梯度（外亮内暗的实心圆为显著正值；均匀黑块/空白趋近 0）
    angles = np.linspace(0.0, 2.0 * np.pi, 16, endpoint=False)
    cos_a, sin_a = np.cos(angles), np.sin(angles)
    in_xs = np.clip(np.rint(cx + 0.72 * r * cos_a - rx1).astype(int), 0, roi.shape[1] - 1)
    in_ys = np.clip(np.rint(cy + 0.72 * r * sin_a - ry1).astype(int), 0, roi.shape[0] - 1)
    out_xs = np.clip(np.rint(cx + 1.18 * r * cos_a - rx1).astype(int), 0, roi.shape[1] - 1)
    out_ys = np.clip(np.rint(cy + 1.18 * r * sin_a - ry1).astype(int), 0, roi.shape[0] - 1)
    grad_vals = roi[out_ys, out_xs] - roi[in_ys, in_xs]
    radial_edge = float(np.median(grad_vals))
    radial_edge_pos_ratio = float(np.mean(grad_vals > 4.0))

    # 4. 纯白心过孔专项排斥（绝不误补芯片外围白心过孔排！）
    center_bright_jump = inner35_med - wall_p25
    bright_core_ratio = float(np.mean(inner35 >= (bg_loc - 10.0)))
    is_pure_via = (
        (center_bright_jump >= 20.0 and inner35_med >= (bg_loc - 15.0) and core_p30_loc > proto.core_p85 + 14.0)
        or (bright_core_ratio >= 0.42 and best_ncc < 0.38 and core_p30_loc > proto.core_p85 + 10.0)
        or (best_ncc < 0.14 and center_bright_jump >= 14.0)
        or (center_bright_jump >= 28.0 and best_ncc < 0.48)
    )

    # 5. 纯空白 / 缺角 / 均匀背面暗块空位专项排斥
    is_blank = (
        (local_contrast < 7.0 and local_contrast_p30 < 12.0 and best_ncc < 0.34)
        or (core_med_loc >= proto.bg_med - 5.0 and best_ncc < 0.36)
        or (local_contrast < 6.0 and radial_edge < 4.0 and best_ncc < 0.36)
        or (rel_dark_p30 < 0.25 and local_contrast < 10.0 and best_ncc < 0.42)
    )

    return {
        "cx": float(cx),
        "cy": float(cy),
        "r": float(r),
        "best_ncc": float(best_ncc),
        "raw_conf": float(raw_conf),
        "core_med_loc": float(core_med_loc),
        "core_p25_loc": float(core_p25_loc),
        "core_p30_loc": float(core_p30_loc),
        "bg_loc": float(bg_loc),
        "local_contrast": float(local_contrast),
        "local_contrast_p30": float(local_contrast_p30),
        "rel_dark": float(rel_dark),
        "rel_dark_p30": float(rel_dark_p30),
        "radial_edge": float(radial_edge),
        "radial_edge_pos_ratio": float(radial_edge_pos_ratio),
        "center_bright_jump": float(center_bright_jump),
        "is_pure_via": bool(is_pure_via),
        "is_blank": bool(is_blank),
        "shallow_thr_edge": float(proto.shallow_thr_edge),
        "shallow_thr_inner": float(proto.shallow_thr_inner),
    }


def _passes_tier(ev: Dict[str, Any], tier: str) -> bool:
    """
    按行列位置分级核验候选空缺节点是否为真实漏检焊球：
    - strong_interior: 3~4 邻域直接被真焊球包围的内部空洞（高召回）
    - interior: 同行或同列被真焊球夹住且 >=2 邻域
    - edge: 四条外边沿非角点（含外扩整排/整列探测）
    - corner: 芯片四角（严格实心球验证，精准区分 8.jpg/9.jpg 漏检角球 vs 10/18/41.jpg 真实缺角）
    """
    if ev["is_pure_via"] or ev["is_blank"]:
        return False

    ncc = ev["best_ncc"]
    rc = ev["raw_conf"]
    lc = ev["local_contrast"]
    lc30 = ev["local_contrast_p30"]
    rd = ev["rel_dark"]
    rd30 = ev["rel_dark_p30"]
    re = ev["radial_edge"]
    re_r = ev["radial_edge_pos_ratio"]
    p25_loc = float(ev.get("core_p25_loc", 0.0))
    thr_edge = float(ev.get("shallow_thr_edge", 255.0))
    thr_inner = float(ev.get("shallow_thr_inner", 255.0))

    # 主层深色一致性守卫：双层立体 X-ray 仅补较深主层焊球，杜绝将浅色背面球/过孔补入阵列
    if tier in ("edge", "corner"):
        if p25_loc > thr_edge + 3.0:
            return False
    else:
        if p25_loc > thr_inner + 4.0:
            return False

    if tier == "strong_interior":
        # 四周全是真焊球：只要有 YOLO 共振或清晰暗圆盘特征即可救回
        if rc >= 0.18 and (ncc >= 0.24 or (lc30 >= 10.0 and rd30 >= 0.42)) and rd30 >= 0.34:
            return True
        if ncc >= 0.38 and lc30 >= 10.0 and rd30 >= 0.38 and re_r >= 0.50:
            return True
        if ncc >= 0.48 and lc >= 7.5 and rd >= 0.35:
            return True
        return False

    if tier == "interior":
        if rc >= 0.22 and ncc >= 0.28 and lc30 >= 11.0 and rd30 >= 0.40:
            return True
        if ncc >= 0.45 and lc >= 9.0 and rd30 >= 0.42 and re_r >= 0.55:
            return True
        return False

    if tier == "edge":
        # 边沿/外扩行要求较强的实心暗球证据，防止外围过孔或阴影混入
        if rc >= 0.26 and ncc >= 0.34 and lc30 >= 12.0 and rd30 >= 0.46 and re >= 4.0:
            return True
        if ncc >= 0.52 and lc >= 11.0 and rd >= 0.44 and re >= 5.0 and re_r >= 0.62:
            return True
        return False

    if tier == "corner":
        # 四角严格验证：既能稳稳补回 8.jpg 最右列最后一行，又绝不误补 10/18/41.jpg 的真实缺角
        if rc >= 0.30 and ncc >= 0.38 and lc30 >= 13.0 and rd30 >= 0.48 and re >= 4.5:
            return True
        if ncc >= 0.58 and lc >= 14.0 and rd >= 0.50 and re >= 6.0 and re_r >= 0.68:
            return True
        return False

    return False


def _make_lattice_added_point(
    ev: Dict[str, Any],
    gid: int,
    row: int,
    col: int,
    tier: str,
) -> PointDict:
    cx, cy, r = float(ev["cx"]), float(ev["cy"]), float(ev["r"])
    left = int(round(cx - r))
    top = int(round(cy - r))
    right = int(round(cx + r))
    bottom = int(round(cy + r))
    conf = max(float(ev["raw_conf"]), min(0.95, max(0.35, 0.55 * ev["best_ncc"] + 0.35)))
    return {
        "Left": left,
        "Top": top,
        "Right": right,
        "Bottom": bottom,
        "CenterX": cx,
        "CenterY": cy,
        "Radius": r,
        "DrawRadius": int(round(r)),
        "Width": max(1, right - left),
        "Height": max(1, bottom - top),
        "Conf": round(conf, 4),
        "ClassId": 0,
        "AddedByGrid": True,
        "AddedByGridNode": True,
        "AddedByLattice": True,
        "GridVerifiedSolder": True,
        "GridId": int(gid),
        "GridRow": int(row),
        "GridCol": int(col),
        "GridNodeLabel": "solder",
        "GridNodeVisualSolid": True,
        "GridNodeReason": f"lattice_{tier}_ncc{ev['best_ncc']:.2f}_rc{ev['raw_conf']:.2f}",
    }


def complete_bga_grids_by_affine_lattice(
    gray: np.ndarray,
    seed_points: List[PointDict],
    raw_points: Optional[List[PointDict]] = None,
    img_p15: float = 0.0,
    img_p85: float = 255.0,
    expand_border_rounds: int = 3,
    fill_rounds: int = 2,
    border_min_edge_ratio: float = 0.82,
    min_chip_points: int = 6,
) -> Tuple[List[PointDict], List[PointDict], List[PointDict], Dict[str, Any]]:
    """
    主入口：对已经过基础真实性清洗的 seed_points 执行：
    1. 异尺度独立芯片聚类与分裂合并；
    2. 逐芯片 2D 仿射晶格拟合与主层深色焊球外观原型学习；
    3. 收编被近距误检撕裂的同层真深球，先清障剔除“芯片邻域离网偏离点”与“明显偏浅的背面层/过孔误检”；
    4. 四周整行/整列漏检外扩探测与行列内部 / 边沿 / 四角迭代查漏补缺；
    5. 为所有已验证网格节点打上精准 (GridId, GridRow, GridCol, DrawRadius, GridVerifiedSolder)。
    """
    empty_meta = {
        "lattice_count": 0,
        "lattice_added": 0,
        "lattice_removed": 0,
        "expanded_lines": 0,
    }
    if len(seed_points) < min_chip_points:
        return list(seed_points), [], [], empty_meta

    working_points: List[PointDict] = [dict(p) for p in seed_points]
    clusters = _cluster_chips_adaptive(working_points, min_chip_points=min_chip_points)
    if not clusters:
        return working_points, [], [], empty_meta

    lattices = _merge_split_chip_clusters(working_points, clusters)
    if not lattices:
        return working_points, [], [], empty_meta

    # 预提取 raw_points 向量加速检索
    if raw_points:
        raw_xy = np.array([_pt_xy(p) for p in raw_points], dtype=np.float32)
        raw_confs = np.array([float(p.get("Conf", 0.0) or 0.0) for p in raw_points], dtype=np.float32)
        raw_rs = np.array([_pt_r(p) for p in raw_points], dtype=np.float32)
    else:
        raw_xy = np.zeros((0, 2), dtype=np.float32)
        raw_confs = np.zeros((0,), dtype=np.float32)
        raw_rs = np.zeros((0,), dtype=np.float32)

    # 清除上一阶段旧正交网格遗留的 GridId/GridRow/GridCol，
    # 防止未被新仿射晶格匹配的离网点与新坐标系 GridId 撞车，在 Pass 2 仿射纠偏时发生坐标漂移
    for p in working_points:
        p.pop("GridId", None)
        p.pop("GridRow", None)
        p.pop("GridCol", None)

    # 阶段 A：先为全部有效芯片构建主层深色外观原型
    protos: Dict[int, ChipAppearancePrototype] = {}
    for lat in lattices:
        pr = _build_chip_prototype(gray, lat, working_points)
        if pr is not None:
            protos[lat.grid_id] = pr

    # 阶段 B：全局对齐收编（挽回因紧邻背面浅球/过孔被聚类撕裂、但精准落在晶格上的同层真深球）
    assigned_gid: Dict[int, int] = {}
    for lat in lattices:
        for idx in lat.idx_to_node.keys():
            assigned_gid[idx] = lat.grid_id

    for lat in lattices:
        proto = protos.get(lat.grid_id)
        if proto is None:
            continue
        min_pitch = min(lat.pitch_u, lat.pitch_v)
        absorb_tol = 0.30 * min_pitch
        cands = []
        for idx, p in enumerate(working_points):
            if idx in assigned_gid:
                continue
            px, py = _pt_xy(p)
            rf, cf = lat.project(px, py)
            if not (lat.min_row - 1.5 <= rf <= lat.max_row + 1.5 and lat.min_col - 1.5 <= cf <= lat.max_col + 1.5):
                continue
            ri, ci = int(round(rf)), int(round(cf))
            if (ri, ci) in lat.node_to_idx:
                continue
            gx, gy = lat.predict(ri, ci)
            res = math.hypot(px - gx, py - gy)
            if res > absorb_tol:
                continue
            p25_v, _ = _sample_ball_core_intensity(gray, px, py, proto.r_med)
            if p25_v <= proto.shallow_thr_edge:
                cands.append((res, idx, ri, ci))
        cands.sort(key=lambda z: z[0])
        absorbed_any = False
        for res, idx, ri, ci in cands:
            if idx in assigned_gid or (ri, ci) in lat.node_to_idx:
                continue
            lat.node_to_idx[(ri, ci)] = idx
            lat.idx_to_node[idx] = (ri, ci, res)
            assigned_gid[idx] = lat.grid_id
            absorbed_any = True
        if absorbed_any:
            rows_now = [rc[0] for rc in lat.node_to_idx.keys()]
            cols_now = [rc[1] for rc in lat.node_to_idx.keys()]
            lat.min_row, lat.max_row = _robust_line_span(rows_now, cols_now, axis="row")
            lat.min_col, lat.max_col = _robust_line_span(rows_now, cols_now, axis="col")

    # 阶段 C：清障——剔除“明显偏浅的非主层背面球/过孔/稀疏底座孔”以及“芯片邻域内脱离行列的离网点”
    removed_reasons: Dict[int, str] = {}

    # C1. 剔除各芯片网格内明显偏浅的浅层/过孔伪点，以及主矩形外稀疏杂行/杂列中的浅灰伪点
    for lat in lattices:
        proto = protos.get(lat.grid_id)
        if proto is None or len(lat.node_to_idx) < 10:
            continue
        to_drop: List[Tuple[int, int, int, str]] = []
        for (ri, ci), idx in list(lat.node_to_idx.items()):
            px, py = _pt_xy(working_points[idx])
            p25_v, med_v = _sample_ball_core_intensity(gray, px, py, proto.r_med)
            outside_rect = (ri < lat.min_row or ri > lat.max_row or ci < lat.min_col or ci > lat.max_col)
            on_rect_edge = (not outside_rect) and (
                ri in (lat.min_row, lat.max_row) or ci in (lat.min_col, lat.max_col)
            )
            if outside_rect:
                # 稀疏外挂杂行/杂列：若明显比主层深球浅（如 9.jpg 底部 3 个底座孔、顶部过孔，8.jpg 底部 2 个底座孔与右侧孤立浅球），直接剔除
                line_cnt_r = sum(1 for (rr, _) in lat.node_to_idx.keys() if rr == ri)
                line_cnt_c = sum(1 for (_, cc) in lat.node_to_idx.keys() if cc == ci)
                is_very_sparse = (ri < lat.min_row or ri > lat.max_row) and line_cnt_r <= 2 or \
                                 (ci < lat.min_col or ci > lat.max_col) and line_cnt_c <= 2
                sparse_p25_thr = (
                    proto.core_p25_deep + max(9.5, 0.16 * proto.contrast_med, 2.8 * proto.core_p25_iqr)
                    if is_very_sparse else proto.shallow_thr_edge
                )
                sparse_med_thr = (
                    proto.core_med + max(11.0, 0.20 * proto.contrast_med)
                    if is_very_sparse else (proto.core_med + max(15.0, 0.28 * proto.contrast_med))
                )
                if p25_v > sparse_p25_thr or med_v > sparse_med_thr:
                    to_drop.append((ri, ci, idx, "lattice_sparse_shallow_outlier"))
            elif on_rect_edge:
                # 芯片最外侧边沿行/列（如 8.jpg 最右侧浅灰过孔列）：若实心核心明显偏浅，剔除
                if p25_v > proto.shallow_thr_edge and med_v > (proto.core_med + max(14.0, 0.25 * proto.contrast_med)):
                    to_drop.append((ri, ci, idx, "lattice_edge_shallow_outlier"))
            else:
                # 芯片内部：只有当实心核心比主层浅出一个层级（明显是无前层深球、仅存背面浅球或白过孔）才剔除
                if p25_v > proto.shallow_thr_inner:
                    to_drop.append((ri, ci, idx, "lattice_inner_shallow_outlier"))

        if to_drop:
            for ri, ci, idx, reason in to_drop:
                lat.node_to_idx.pop((ri, ci), None)
                lat.idx_to_node.pop(idx, None)
                if assigned_gid.get(idx) == lat.grid_id:
                    assigned_gid.pop(idx, None)
                removed_reasons[idx] = reason
            if lat.node_to_idx:
                rows_now = [rc[0] for rc in lat.node_to_idx.keys()]
                cols_now = [rc[1] for rc in lat.node_to_idx.keys()]
                lat.min_row, lat.max_row = _robust_line_span(rows_now, cols_now, axis="row")
                lat.min_col, lat.max_col = _robust_line_span(rows_now, cols_now, axis="col")
                # 清除噪声后刷新该芯片主层原型
                new_pr = _build_chip_prototype(gray, lat, working_points)
                if new_pr is not None:
                    protos[lat.grid_id] = new_pr

    # C2. 剔除落在任意高刚性芯片焊盘区（含外扩 1.40 格缓冲带）内、却脱离行列网格的离网误检点
    # （如 9.jpg 右上角间隙里的双层错位浅球、芯片左上角外沿过孔、11.jpg 底部脱离行列的白通孔）
    for idx, p in enumerate(working_points):
        if idx in assigned_gid or idx in removed_reasons:
            continue
        px, py = _pt_xy(p)
        for lat in lattices:
            if len(lat.node_to_idx) < 10:
                continue
            rf, cf = lat.project(px, py)
            if (lat.min_row - 1.40 <= rf <= lat.max_row + 1.40) and (lat.min_col - 1.40 <= cf <= lat.max_col + 1.40):
                removed_reasons[idx] = "lattice_offgrid_outlier"
                break

    # 维护全图当前有效（未删除）点坐标，障碍点已清除不再阻挡真实深球的行列补检！
    cur_xy_list: List[Tuple[float, float]] = [
        _pt_xy(p) for idx, p in enumerate(working_points) if idx not in removed_reasons
    ]

    all_added: List[PointDict] = []
    expanded_lines_total = 0
    lattice_summaries: List[Dict[str, Any]] = []

    def _is_too_close_to_existing(cx: float, cy: float, r_ref: float, min_pitch: float) -> bool:
        min_sep = max(1.32 * r_ref, 0.68 * min_pitch)
        for ex, ey in cur_xy_list:
            if abs(cx - ex) < min_sep and abs(cy - ey) < min_sep:
                if math.hypot(cx - ex, cy - ey) < min_sep:
                    return True
        return False

    for lat in lattices:
        proto = protos.get(lat.grid_id)
        if proto is None or len(lat.node_to_idx) < 6:
            continue

        gid = lat.grid_id
        min_pitch = min(lat.pitch_u, lat.pitch_v)
        r_med = proto.r_med

        # 刷新已有网格节点的 GridId/GridRow/GridCol/DrawRadius 与保护标记
        for (r_i, c_i), idx in lat.node_to_idx.items():
            p = working_points[idx]
            p["GridId"] = int(gid)
            p["GridRow"] = int(r_i)
            p["GridCol"] = int(c_i)
            p["DrawRadius"] = int(round(r_med))
            p["GridVerifiedSolder"] = True

        chip_added = 0
        chip_expanded = 0

        # --- Phase 1: 四周整行/整列外扩探测（解决 23.jpg 左下角第一排整排漏检等） ---
        for _ in range(max(0, int(expand_border_rounds))):
            expanded_this_round = False
            # 依次探测上、下、左、右四条紧邻边线
            directions = [
                ("top", lat.min_row - 1, lat.min_row),
                ("bottom", lat.max_row + 1, lat.max_row),
                ("left", lat.min_col - 1, lat.min_col),
                ("right", lat.max_col + 1, lat.max_col),
            ]
            for dname, new_line, adj_line in directions:
                is_row = dname in ("top", "bottom")
                if is_row:
                    span_vals = list(range(lat.min_col, lat.max_col + 1))
                    adj_active = [c for c in span_vals if (adj_line, c) in lat.node_to_idx]
                else:
                    span_vals = list(range(lat.min_row, lat.max_row + 1))
                    adj_active = [r for r in span_vals if (r, adj_line) in lat.node_to_idx]

                if len(adj_active) < 3:
                    continue

                hits: List[Tuple[int, int, Dict[str, Any]]] = []
                in_bounds_checked = 0
                for sv in span_vals:
                    nr, nc = (new_line, sv) if is_row else (sv, new_line)
                    if (nr, nc) in lat.node_to_idx:
                        continue
                    # 优先检测与邻近行活跃列对齐或左右相邻的位置
                    gx, gy = lat.predict(nr, nc)
                    if _is_too_close_to_existing(gx, gy, r_med, min_pitch):
                        continue
                    ev = _evaluate_candidate_node(
                        gray, gx, gy, proto, min_pitch, raw_xy, raw_confs, raw_rs,
                        border_min_edge_ratio=border_min_edge_ratio,
                    )
                    if ev is None:
                        continue
                    in_bounds_checked += 1
                    if _passes_tier(ev, "edge"):
                        hits.append((nr, nc, ev))

                # 要求外扩整行/整列有足够高比例命中（>= max(3, 45% * 邻近行有效点数)）
                req_hits = max(3, int(round(0.45 * min(len(adj_active), max(3, in_bounds_checked)))))
                if len(hits) >= req_hits:
                    for nr, nc, ev in hits:
                        if _is_too_close_to_existing(ev["cx"], ev["cy"], r_med, min_pitch):
                            continue
                        p_new = _make_lattice_added_point(ev, gid, nr, nc, "expand_" + dname)
                        new_idx = len(working_points)
                        working_points.append(p_new)
                        all_added.append(p_new)
                        lat.node_to_idx[(nr, nc)] = new_idx
                        cur_xy_list.append((ev["cx"], ev["cy"]))
                        chip_added += 1
                    if dname == "top":
                        lat.min_row = new_line
                    elif dname == "bottom":
                        lat.max_row = new_line
                    elif dname == "left":
                        lat.min_col = new_line
                    elif dname == "right":
                        lat.max_col = new_line
                    chip_expanded += 1
                    expanded_lines_total += 1
                    expanded_this_round = True
            if not expanded_this_round:
                break

        # --- Phase 2: 矩形范围内行列对比查漏补缺（迭代多轮，让先补出的点支持相邻点） ---
        total_grid_cells = (lat.max_row - lat.min_row + 1) * (lat.max_col - lat.min_col + 1)
        if total_grid_cells <= 8000:
            for _ in range(max(1, int(fill_rounds))):
                added_in_round = 0
                # 预统计每行、每列已有焊点数
                row_counts: Dict[int, int] = {}
                col_counts: Dict[int, int] = {}
                for (r_i, c_i) in lat.node_to_idx.keys():
                    row_counts[r_i] = row_counts.get(r_i, 0) + 1
                    col_counts[c_i] = col_counts.get(c_i, 0) + 1

                for r_i in range(lat.min_row, lat.max_row + 1):
                    for c_i in range(lat.min_col, lat.max_col + 1):
                        if (r_i, c_i) in lat.node_to_idx:
                            continue

                        # 4 邻域与行列包围统计
                        has_l = (r_i, c_i - 1) in lat.node_to_idx
                        has_r = (r_i, c_i + 1) in lat.node_to_idx
                        has_u = (r_i - 1, c_i) in lat.node_to_idx
                        has_d = (r_i + 1, c_i) in lat.node_to_idx
                        direct_ns = int(has_l) + int(has_r) + int(has_u) + int(has_d)
                        if direct_ns == 0:
                            # 孤立在大片空白中央且毫无直接邻居，再看同行列是否有足够远距夹击
                            has_row_bracket = any((r_i, c) in lat.node_to_idx for c in range(lat.min_col, c_i)) and \
                                              any((r_i, c) in lat.node_to_idx for c in range(c_i + 1, lat.max_col + 1))
                            has_col_bracket = any((r, c_i) in lat.node_to_idx for r in range(lat.min_row, r_i)) and \
                                              any((r, c_i) in lat.node_to_idx for r in range(r_i + 1, lat.max_row + 1))
                            if not (has_row_bracket and has_col_bracket and row_counts.get(r_i, 0) >= 3 and col_counts.get(c_i, 0) >= 3):
                                continue

                        is_corner = (r_i in (lat.min_row, lat.max_row)) and (c_i in (lat.min_col, lat.max_col))
                        is_edge = (r_i in (lat.min_row, lat.max_row)) or (c_i in (lat.min_col, lat.max_col))

                        # 判断几何档位
                        if not is_edge:
                            if direct_ns >= 3:
                                tier = "strong_interior"
                            elif direct_ns >= 2 and ((has_l and has_r) or (has_u and has_d) or (row_counts.get(r_i, 0) >= 3 and col_counts.get(c_i, 0) >= 3)):
                                tier = "interior"
                            elif direct_ns >= 1 and row_counts.get(r_i, 0) >= 3 and col_counts.get(c_i, 0) >= 3:
                                # 内部较宽缺口（如连续缺2~3颗），采用 edge 严格档避免误补设计空心区
                                tier = "edge"
                            else:
                                tier = "edge"
                        elif is_corner:
                            # 四角仅当两条相邻边都延伸至角部（direct_ns == 2）时才评估角球
                            if direct_ns < 2:
                                continue
                            tier = "corner"
                        else:
                            # 边沿非角点：严格要求至少 2 个直接邻居，防止在伪边沿列/行悬空蔓延误补
                            if direct_ns < 2:
                                continue
                            tier = "edge"

                        gx, gy = lat.predict(r_i, c_i)
                        if _is_too_close_to_existing(gx, gy, r_med, min_pitch):
                            continue

                        ev = _evaluate_candidate_node(
                            gray, gx, gy, proto, min_pitch, raw_xy, raw_confs, raw_rs,
                            border_min_edge_ratio=border_min_edge_ratio,
                        )
                        if ev is None:
                            continue
                        if not _passes_tier(ev, tier):
                            continue
                        if _is_too_close_to_existing(ev["cx"], ev["cy"], r_med, min_pitch):
                            continue

                        p_new = _make_lattice_added_point(ev, gid, r_i, c_i, tier)
                        new_idx = len(working_points)
                        working_points.append(p_new)
                        all_added.append(p_new)
                        lat.node_to_idx[(r_i, c_i)] = new_idx
                        cur_xy_list.append((ev["cx"], ev["cy"]))
                        row_counts[r_i] = row_counts.get(r_i, 0) + 1
                        col_counts[c_i] = col_counts.get(c_i, 0) + 1
                        chip_added += 1
                        added_in_round += 1

                if added_in_round == 0:
                    break

        lattice_summaries.append({
            "grid_id": int(gid),
            "pitch_u": round(float(lat.pitch_u), 2),
            "pitch_v": round(float(lat.pitch_v), 2),
            "r_med": round(float(r_med), 2),
            "rows": int(lat.max_row - lat.min_row + 1),
            "cols": int(lat.max_col - lat.min_col + 1),
            "nodes": int(len(lat.node_to_idx)),
            "added": int(chip_added),
            "expanded_lines": int(chip_expanded),
        })

    final_kept: List[PointDict] = []
    all_removed: List[PointDict] = []
    for idx, p in enumerate(working_points):
        if idx in removed_reasons:
            q = dict(p)
            q["RejectReason"] = removed_reasons[idx]
            all_removed.append(q)
        else:
            final_kept.append(p)

    return final_kept, all_added, all_removed, {
        "lattice_count": int(len(lattices)),
        "lattice_added": int(len(all_added)),
        "lattice_removed": int(len(all_removed)),
        "expanded_lines": int(expanded_lines_total),
        "lattices": lattice_summaries,
    }
