# -*- coding: utf-8 -*-
"""
🌟 全局对话框中文化
=====================================================================
Qt 标准对话框 (QMessageBox / QProgressDialog / QFileDialog ...) 的按钮文字
来自 Qt 自带翻译文件，未安装 QTranslator 时会回落到英文 (OK / Cancel / Yes / No)。

本模块在 QApplication 创建后调用 install_dialog_i18n(app)：
1. 从 PySide6 安装目录 / PyInstaller 解包目录加载 qtbase_zh_CN 官方中文翻译，
   使「确定 / 取消 / 是 / 否 / 关闭 / 打开 / 保存」等标准按钮统一为中文；
2. 附加一个轻量事件过滤器，把中文翻译里的快捷键标记 "是(&Y)" 规范为 "是(Y)"，
   避免暗黑工业风样式下出现裸露的 & 符号。
"""

from __future__ import annotations

import os
import re
import sys

from PySide6.QtCore import QEvent, QLibraryInfo, QObject, QTranslator
from PySide6.QtWidgets import QAbstractButton, QApplication, QDialog

# "是(&Y)" -> "是(Y)" ; 行首 "&Yes" -> "Yes"
_ACCEL_PAREN_RE = re.compile(r"\(&([A-Za-z0-9])\)")
_ACCEL_LEADING_RE = re.compile(r"^&([A-Za-z0-9])")

_accel_filter: "_AccelNormalizeFilter | None" = None


def _candidate_translation_dirs() -> list:
    """收集可能存放 Qt 翻译文件的目录 (源码运行 / PyInstaller 单目录 / 单文件)。"""
    dirs = []

    try:
        dirs.append(QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath))
    except Exception:
        pass

    try:
        import PySide6  # noqa: WPS433

        dirs.append(os.path.join(os.path.dirname(PySide6.__file__), "translations"))
    except Exception:
        pass

    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        dirs.append(os.path.join(meipass, "PySide6", "translations"))
        dirs.append(os.path.join(meipass, "translations"))

    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(sys.executable)
        dirs.append(os.path.join(exe_dir, "PySide6", "translations"))
        dirs.append(os.path.join(exe_dir, "_internal", "PySide6", "translations"))
        dirs.append(os.path.join(exe_dir, "_internal", "translations"))

    unique = []
    for d in dirs:
        if d and os.path.isdir(d) and d not in unique:
            unique.append(d)
    return unique


def _normalize_button_text(text: str) -> str:
    if "&" not in text:
        return text
    fixed = _ACCEL_PAREN_RE.sub(r"(\1)", text)
    fixed = _ACCEL_LEADING_RE.sub(r"\1", fixed)
    return fixed


def _normalize_dialog_buttons(dialog) -> None:
    for btn in dialog.findChildren(QAbstractButton):
        try:
            old = btn.text()
            new = _normalize_button_text(old)
            if new and new != old:
                btn.setText(new)
        except Exception:
            continue


class _AccelNormalizeFilter(QObject):
    """在对话框显示前规范化按钮上的快捷键标记。"""

    def eventFilter(self, obj, event):  # noqa: N802
        try:
            if event.type() == QEvent.Type.Show and isinstance(obj, QDialog):
                _normalize_dialog_buttons(obj)
        except Exception:
            pass
        return False


def install_dialog_i18n(app: QApplication | None = None) -> list:
    """安装中文翻译与按钮文字规范化过滤器，返回已安装的 QTranslator 列表。"""
    global _accel_filter

    app = app or QApplication.instance()
    if app is None:
        return []

    installed = []
    dirs = _candidate_translation_dirs()

    for name in ("qtbase_zh_CN", "qt_zh_CN"):
        translator = QTranslator(app)
        for directory in dirs:
            if translator.load(name, directory):
                if app.installTranslator(translator):
                    installed.append(translator)
                break
        if installed:
            break

    if _accel_filter is None:
        _accel_filter = _AccelNormalizeFilter(app)
        app.installEventFilter(_accel_filter)

    # 保持 Python 侧引用，防止翻译器被垃圾回收导致按钮又变回英文
    app._dialog_i18n_translators = installed  # type: ignore[attr-defined]
    return installed
