"""旧版 ``echo_cave.json`` 迁移与归档。

v1.4.2 的 ``echo_cave.json`` 同时包含 ``users`` 与 ``echoes``：

- 积分插件首次启动读取 ``users`` 写入 ``points.json``；
- 回声洞插件首次启动读取 ``echoes`` 写入 ``echoes.json``；
- 两边的新文件都存在后，任意一方都可以把旧文件改名为
  ``echo_cave.json.migrated-<时间戳>`` 归档。

迁移只读旧文件，不覆盖、不删除；幂等标记是「自己的新文件是否已经存在」。
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from astrbot.api import logger

LEGACY_FILE_NAME = "echo_cave.json"
ARCHIVE_PREFIX = f"{LEGACY_FILE_NAME}.migrated-"
POINTS_PLUGIN_NAME = "astrbot_plugin_points"


def legacy_file_path(data_dir: Path) -> Path:
    return Path(data_dir) / LEGACY_FILE_NAME


def echoes_file_path(data_dir: Path) -> Path:
    return Path(data_dir) / "echoes.json"


def points_file_path(data_dir: Path) -> Path:
    return Path(data_dir).parent / POINTS_PLUGIN_NAME / "points.json"


def _quarantine_broken(path: Path) -> Path:
    target = path.with_name(
        f"{path.name}.broken-{datetime.now().strftime('%Y%m%d%H%M%S')}"
    )
    try:
        os.replace(path, target)
    except OSError:
        logger.exception("回声洞：备份损坏的旧数据文件失败：%s", path)
        return path
    logger.error("回声洞：旧数据文件已损坏，已备份为 %s，迁移中止。", target)
    return target


def read_legacy(path: Path) -> dict[str, Any] | None:
    """读取旧数据文件；损坏时隔离并返回 ``None``。"""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        logger.exception("回声洞：读取旧数据文件失败：%s", path)
        return None
    except json.JSONDecodeError:
        _quarantine_broken(path)
        return None
    return raw if isinstance(raw, dict) else None


async def migrate_legacy_echoes(store: Any, data_dir: Path) -> int:
    """把旧文件的 ``echoes`` 迁移进 ``echoes.json``。

    Returns:
        迁移的回声条数；未迁移（新文件已存在 / 旧文件不存在或损坏）时返回 0。
    """
    if store.path.exists():
        return 0
    old_path = legacy_file_path(data_dir)
    if not old_path.exists():
        return 0
    raw = read_legacy(old_path)
    if raw is None:
        return 0
    echoes = raw.get("echoes")
    if not isinstance(echoes, dict):
        return 0

    migrated = 0
    async with store.transaction() as data:
        for key, item in echoes.items():
            if not isinstance(item, dict):
                continue
            try:
                echo_id = int(key)
            except (TypeError, ValueError):
                continue
            echo = dict(item)
            echo.setdefault("mode", "anonymous")
            echo.setdefault("nickname", "")
            echo["id"] = echo_id
            # 历史投稿不追溯扣分，统一按免费处理
            echo["payment"] = {"mode": "free", "status": "none"}
            data["echoes"][str(echo_id)] = echo
            migrated += 1
        try:
            old_next = int(raw.get("next_id", 1))
        except (TypeError, ValueError):
            old_next = 1
        data["next_id"] = max(int(data.get("next_id", 1)), old_next)

    if migrated:
        logger.info("回声洞：已从旧数据迁移 %s 条回声。", migrated)
    return migrated


def archive_legacy_file(data_dir: Path) -> Path | None:
    """当 ``points.json`` 与 ``echoes.json`` 同时存在时归档旧文件。

    Returns:
        归档后的路径；未满足条件或旧文件已不存在时返回 ``None``。
    """
    data_dir = Path(data_dir)
    old_path = legacy_file_path(data_dir)
    if not old_path.exists():
        return None
    if not echoes_file_path(data_dir).exists():
        return None
    if not points_file_path(data_dir).exists():
        return None

    target = old_path.with_name(
        f"{ARCHIVE_PREFIX}{datetime.now().strftime('%Y%m%d%H%M%S')}"
    )
    try:
        os.replace(old_path, target)
    except FileNotFoundError:  # pragma: no cover - 并发归档视为已完成
        return None
    except OSError:
        logger.exception("回声洞：归档旧数据文件失败：%s", old_path)
        return None
    logger.info("回声洞：旧数据文件已归档为 %s。", target.name)
    return target
