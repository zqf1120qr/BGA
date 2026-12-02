# -*- coding: utf-8 -*-
"""
质检工程归档与迁移管理器 (Project Archive Manager)
-------------------------------------------------
负责将当前批次的原始图像、算法检测结果、人工复核记录、阈值配置与报告版本状态
打包为自包含的 `.bga` 单文件工程归档（标准 ZIP 格式，亦兼容 `.zip` 打开），支持：
1. 本机断点保存与下次打开继续审核；
2. 跨电脑完整迁移（内嵌原始图像，不依赖原电脑绝对路径）；
3. 增量复测、槽位级物理隔离（防止同名/同路径板卡串台）与报告版本状态持久化。
"""
from __future__ import annotations

import datetime
import json
import os
import tempfile
import uuid
import zipfile
from typing import Any, Dict, List, Optional

import cv2
import numpy as np


ARCHIVE_FORMAT_VERSION = "1.1"
ARCHIVE_EXT = ".bga"


def new_slot_id() -> str:
    """生成批次内板卡槽位的全局唯一标识"""
    return uuid.uuid4().hex[:12]


def to_json_safe(obj: Any) -> Any:
    """递归将 numpy 标量/数组及路径等对象转换为标准 JSON 可序列化类型"""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.floating):
        val = float(obj)
        return 0.0 if (np.isnan(val) or np.isinf(val)) else val
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, dict):
        return {str(k): to_json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [to_json_safe(v) for v in obj]
    return str(obj)


def _norm_path(p: str) -> str:
    return os.path.normcase(os.path.abspath(p)) if p else ""


def _build_slot_archive_map(batch_files: List[str], batch_slots: Optional[List[str]] = None) -> List[Dict[str, str]]:
    """
    为批次中的每个槽位生成唯一的归档相对文件名（如 board.jpg, 002_board.jpg），
    即使同一磁盘路径被多次替换或在不同目录存在同名文件，也能严格隔离。
    """
    slots = (
        list(batch_slots)
        if batch_slots and len(batch_slots) == len(batch_files)
        else [new_slot_id() for _ in batch_files]
    )
    used = set()
    entries: List[Dict[str, str]] = []
    for idx, (fp, sid) in enumerate(zip(batch_files, slots), start=1):
        base = os.path.basename(fp) or f"image_{idx}.jpg"
        candidate = base
        if candidate.lower() in used:
            stem, ext = os.path.splitext(base)
            candidate = f"{idx:03d}_{stem}{ext}"
            while candidate.lower() in used:
                candidate = f"{idx:03d}_{stem}_{len(used)}{ext}"
        used.add(candidate.lower())
        entries.append({"slot_id": sid, "file_path": fp, "arc_name": candidate})
    return entries


def save_project_archive(
    archive_path: str,
    batch_files: List[str],
    batch_results: Dict[str, Dict[str, Any]],
    batch_review_overrides: Dict[str, Dict[str, Any]],
    project_state: Dict[str, Any],
    config_snapshot: Optional[Dict[str, Any]] = None,
    active_cropped_mat: Optional[np.ndarray] = None,
    active_cropped_slot_id: str = "",
    active_cropped_path: str = "",
    batch_slots: Optional[List[str]] = None,
    cropped_mats: Optional[Dict[str, np.ndarray]] = None,
) -> str:
    """
    将当前全部质检数据打包保存为自包含 `.bga` 工程文件。
    支持以 slot_id（推荐）或 file_path 作为 batch_results / batch_review_overrides 的 Key。

    cropped_mats: {slot_id: 裁剪后的图像矩阵}。裁剪板卡存档时以裁剪图替代原图，
                  确保工程再次打开后检测结果坐标与图像几何完全一致。
    """
    if not archive_path.lower().endswith(ARCHIVE_EXT) and not archive_path.lower().endswith(".zip"):
        archive_path = archive_path + ARCHIVE_EXT

    os.makedirs(os.path.dirname(os.path.abspath(archive_path)), exist_ok=True)
    slot_entries = _build_slot_archive_map(batch_files, batch_slots)

    # 构建快速查找映射（兼容 slot_id Key 与 norm_path Key）
    norm_results = {_norm_path(k): v for k, v in batch_results.items() if k}
    norm_reviews = {_norm_path(k): v for k, v in batch_review_overrides.items() if k}

    serialized_results: Dict[str, Any] = {}
    serialized_reviews: Dict[str, Any] = {}

    for ent in slot_entries:
        sid = ent["slot_id"]
        fp = ent["file_path"]
        arc_name = ent["arc_name"]

        res = batch_results.get(sid)
        if res is None:
            res = norm_results.get(_norm_path(fp))
        if isinstance(res, dict):
            clean_res = to_json_safe(res)
            clean_res["input_image_path"] = arc_name
            clean_res["slot_id"] = sid
            clean_res.pop("visual_output_path", None)
            serialized_results[arc_name] = clean_res

        rev = batch_review_overrides.get(sid)
        if rev is None:
            rev = norm_reviews.get(_norm_path(fp))
        if isinstance(rev, dict):
            serialized_reviews[arc_name] = to_json_safe(rev)

    # 待复测列表（兼容 slot_id 与文件路径）
    raw_pending = set(project_state.get("pending_retest_slots") or project_state.get("pending_retest_files") or [])
    norm_pending = {_norm_path(p) for p in raw_pending}
    pending_arc_names = []
    for ent in slot_entries:
        if ent["slot_id"] in raw_pending or _norm_path(ent["file_path"]) in norm_pending:
            pending_arc_names.append(ent["arc_name"])

    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    manifest = {
        "format_version": ARCHIVE_FORMAT_VERSION,
        "project_name": project_state.get("project_name") or os.path.splitext(os.path.basename(archive_path))[0],
        "created_at": project_state.get("created_at") or now_str,
        "updated_at": now_str,
        "image_order": [ent["arc_name"] for ent in slot_entries],
        "slot_order": [{"slot_id": ent["slot_id"], "arc_name": ent["arc_name"]} for ent in slot_entries],
        "report_version": int(project_state.get("report_version", 0)),
        "dirty_since_last_report": bool(project_state.get("dirty_since_last_report", False)),
        "pending_retest_files": pending_arc_names,
        "retest_notes": list(project_state.get("retest_notes", []) or []),
        "report_history": to_json_safe(project_state.get("report_history", []) or []),
        "config_snapshot": to_json_safe(config_snapshot or {}),
    }

    tmp_archive = archive_path + ".tmp"
    try:
        with zipfile.ZipFile(tmp_archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2), compress_type=zipfile.ZIP_DEFLATED)
            zf.writestr("results.json", json.dumps(serialized_results, ensure_ascii=False), compress_type=zipfile.ZIP_DEFLATED)
            zf.writestr("reviews.json", json.dumps(serialized_reviews, ensure_ascii=False, indent=2), compress_type=zipfile.ZIP_DEFLATED)

            for ent in slot_entries:
                sid = ent["slot_id"]
                fp = ent["file_path"]
                arc_name = ent["arc_name"]
                arc_img_path = f"images/{arc_name}"

                # 1. 优先使用该槽位登记的裁剪图（多槽位裁剪 / 整批统一裁剪）
                slot_crop_mat = (cropped_mats or {}).get(sid)
                if slot_crop_mat is not None:
                    ext = os.path.splitext(arc_name)[1] or ".png"
                    ok, buf = cv2.imencode(ext, slot_crop_mat)
                    if ok:
                        zf.writestr(arc_img_path, buf.tobytes(), compress_type=zipfile.ZIP_STORED)
                        continue

                # 2. 兼容旧的单张 active 裁剪参数
                is_cropped_target = active_cropped_mat is not None and (
                    (active_cropped_slot_id and sid == active_cropped_slot_id)
                    or (active_cropped_path and _norm_path(fp) == _norm_path(active_cropped_path))
                )
                if is_cropped_target:
                    ext = os.path.splitext(arc_name)[1] or ".jpg"
                    ok, buf = cv2.imencode(ext, active_cropped_mat)
                    if ok:
                        zf.writestr(arc_img_path, buf.tobytes(), compress_type=zipfile.ZIP_STORED)
                        continue
                if os.path.isfile(fp):
                    zf.write(fp, arcname=arc_img_path, compress_type=zipfile.ZIP_STORED)

        if os.path.exists(archive_path):
            os.replace(tmp_archive, archive_path)
        else:
            os.rename(tmp_archive, archive_path)
    finally:
        if os.path.exists(tmp_archive):
            try:
                os.remove(tmp_archive)
            except OSError:
                pass

    return archive_path


def load_project_archive(archive_path: str, extract_dir: Optional[str] = None) -> Dict[str, Any]:
    """
    解包并还原 `.bga` / `.zip` 工程文件。
    返回包含 work_dir、batch_slots、batch_files、batch_results(按slot_id)、
    batch_review_overrides(按slot_id)、project_state、config_snapshot 的字典。
    """
    if not os.path.isfile(archive_path):
        raise FileNotFoundError(f"工程文件不存在: {archive_path}")

    work_dir = extract_dir or tempfile.mkdtemp(prefix="bga_project_")
    images_dir = os.path.join(work_dir, "images")
    os.makedirs(images_dir, exist_ok=True)

    with zipfile.ZipFile(archive_path, "r") as zf:
        names = set(zf.namelist())
        if "manifest.json" not in names:
            raise ValueError("无效的 BGA 工程文件：缺少 manifest.json")

        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        raw_results = json.loads(zf.read("results.json").decode("utf-8")) if "results.json" in names else {}
        raw_reviews = json.loads(zf.read("reviews.json").decode("utf-8")) if "reviews.json" in names else {}

        for item in zf.infolist():
            if not item.filename.startswith("images/") or item.is_dir():
                continue
            rel_name = item.filename[len("images/"):]
            safe_name = os.path.basename(rel_name)
            if not safe_name:
                continue
            target_fp = os.path.join(images_dir, safe_name)
            with zf.open(item, "r") as src, open(target_fp, "wb") as dst:
                dst.write(src.read())

    # 兼容 v1.0 (仅有 image_order) 与 v1.1 (有 slot_order)
    slot_order = manifest.get("slot_order")
    if not slot_order:
        slot_order = [
            {"slot_id": new_slot_id(), "arc_name": arc}
            for arc in (manifest.get("image_order") or [])
        ]

    batch_slots: List[str] = []
    batch_files: List[str] = []
    arc_to_slot: Dict[str, str] = {}
    arc_to_local: Dict[str, str] = {}

    for ent in slot_order:
        arc_name = ent.get("arc_name", "")
        sid = ent.get("slot_id") or new_slot_id()
        safe_name = os.path.basename(arc_name)
        local_fp = os.path.join(images_dir, safe_name)
        if os.path.isfile(local_fp):
            batch_slots.append(sid)
            batch_files.append(local_fp)
            arc_to_slot[arc_name] = sid
            arc_to_local[arc_name] = local_fp

    batch_results: Dict[str, Dict[str, Any]] = {}
    for arc_name, res in raw_results.items():
        sid = arc_to_slot.get(arc_name)
        local_fp = arc_to_local.get(arc_name)
        if not sid or not local_fp or not isinstance(res, dict):
            continue
        res["input_image_path"] = local_fp
        res["slot_id"] = sid
        batch_results[sid] = res

    batch_review_overrides: Dict[str, Dict[str, Any]] = {}
    for arc_name, rev in raw_reviews.items():
        sid = arc_to_slot.get(arc_name)
        if not sid or not isinstance(rev, dict):
            continue
        batch_review_overrides[sid] = rev

    pending_retest_slots = [
        arc_to_slot[a]
        for a in (manifest.get("pending_retest_files") or [])
        if a in arc_to_slot
    ]

    project_state = {
        "project_name": manifest.get("project_name", ""),
        "created_at": manifest.get("created_at", ""),
        "updated_at": manifest.get("updated_at", ""),
        "report_version": int(manifest.get("report_version", 0)),
        "dirty_since_last_report": bool(manifest.get("dirty_since_last_report", False)),
        "pending_retest_slots": pending_retest_slots,
        "retest_notes": list(manifest.get("retest_notes") or []),
        "report_history": list(manifest.get("report_history") or []),
    }

    return {
        "work_dir": work_dir,
        "batch_slots": batch_slots,
        "batch_files": batch_files,
        "batch_results": batch_results,
        "batch_review_overrides": batch_review_overrides,
        "project_state": project_state,
        "config_snapshot": manifest.get("config_snapshot") or {},
    }
