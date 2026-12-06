"""回声洞插件（astrbot_plugin_echo_cave）。

作者：涨伥子

功能概览：
- 每日签到领取积分（同一自然日仅一次）；
- 积分达到配置值后可投稿，分「匿名投稿」与「公开投稿」两种方式；
- 公开投稿展示昵称，可在消息末尾自定义，不填则使用原昵称；
- 投稿会发送到配置的审核 QQ / 审核群，由管理员审核；
- 审核通过后进入回声洞，任何人都可以随机抽取一条；
- 用户可以查询、删除自己的投稿；管理员可以查询、删除全部投稿；
- 通过 ``points_api`` 向其他插件提供积分查询与调整接口（见 README「对外积分接口」）。

关于「不破坏缓存」：
1. 提示词缓存：本插件只注册普通指令处理器，不注册 on_llm_request 等钩子，
   也不会修改 system_prompt / extra_user_content_parts / 对话上下文，
   因此不会让模型服务端的提示词缓存失效（不会造成价格与首字延迟飙升）。
2. 数据缓存：插件不在内存中长期持有数据副本。每次读写都从磁盘读取最新文件，
   写入使用「临时文件 + os.replace 原子替换」，并在 asyncio.Lock 下串行执行，
   因此不会出现脏缓存、半截文件或并发覆盖。
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star

try:  # 正常安装时，AstrBot 以 data.plugins.<插件名>.main 的方式导入
    from .echo_cave_points import (
        EchoCavePointsAPI,
        PointsAPIError,
        user_record,
    )
except ImportError:  # pragma: no cover - 以顶层模块加载时（例如单元测试）
    import sys as _sys

    _sys.path.insert(0, str(Path(__file__).resolve().parent))
    from echo_cave_points import EchoCavePointsAPI, PointsAPIError, user_record

PLUGIN_NAME = "astrbot_plugin_echo_cave"
DATA_FILE_NAME = "echo_cave.json"
SCHEMA_VERSION = 2

STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"

MODE_ANONYMOUS = "anonymous"
MODE_PUBLIC = "public"

STATUS_LABELS = {
    STATUS_PENDING: "待审核",
    STATUS_APPROVED: "已通过",
    STATUS_REJECTED: "已拒绝",
}

STATUS_FILTER_ALIASES: dict[str, str] = {
    "全部": "",
    "所有": "",
    "all": "",
    "*": "",
    "待审核": STATUS_PENDING,
    "待审": STATUS_PENDING,
    "pending": STATUS_PENDING,
    "已通过": STATUS_APPROVED,
    "通过": STATUS_APPROVED,
    "approved": STATUS_APPROVED,
    "已拒绝": STATUS_REJECTED,
    "拒绝": STATUS_REJECTED,
    "rejected": STATUS_REJECTED,
}

APPROVE_WORDS = {"通过", "同意", "批准", "approve", "pass", "ok", "yes", "y", "1"}
REJECT_WORDS = {"拒绝", "驳回", "reject", "deny", "no", "n", "0"}

MAX_PREVIEW_LEN = 36
# 单用户积分上限，避免管理员误操作写入过大的数值
MAX_USER_POINTS = 1_000_000

# 公开投稿时，最后一行写「昵称：xxx」即可自定义昵称
NICKNAME_LINE_RE = re.compile(
    r"^(?:昵称|nickname|nick)\s*[:：]\s*(.*)$",
    re.IGNORECASE,
)


def _resolve_data_dir() -> Path:
    """返回插件数据目录 ``data/plugin_data/<插件名>``。

    数据放在 AstrBot 的 data 目录下，而不是插件自身目录，
    这样插件更新或重装时数据不会丢失。
    """
    try:
        from astrbot.core.utils.astrbot_path import get_astrbot_data_path
    except ImportError:  # pragma: no cover - 仅用于脱离 AstrBot 的单元测试
        root = Path("data")
    else:
        root = Path(get_astrbot_data_path())
    return root / "plugin_data" / PLUGIN_NAME


def _sanitize_content(text: str) -> str:
    """清理投稿内容中的控制字符，避免破坏消息结构。

    - 保留换行与制表符；
    - 去除零宽字符（如 \\u200b）及其他 C0 控制字符；
    - 去除首尾空白。
    """
    kept = []
    for char in text:
        if char in ("\n", "\t"):
            kept.append(char)
        elif char == "\u200b" or char == "\ufeff" or ord(char) < 32 or ord(char) == 127:
            continue
        else:
            kept.append(char)
    return "".join(kept).strip()


class EchoCaveStore:
    """回声洞 JSON 数据仓库（无内存缓存）。

    每次操作都会从磁盘读取最新内容，写入时先写临时文件再原子替换目标文件，
    因此不会出现「内存里是新数据、磁盘上是旧数据」这类缓存不一致问题。

    数据结构::

        {
            "schema_version": 1,
            "next_id": 3,
            "users": {"<平台>:<用户>": {"points": 10, "last_checkin": "2026-11-03",
                                       "streak": 1, "total_checkin": 1}},
            "echoes": {"1": {"id": 1, "content": "...", "status": "approved", ...}}
        }
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = asyncio.Lock()

    @staticmethod
    def _empty() -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "next_id": 1,
            "users": {},
            "echoes": {},
        }

    def _normalize(self, raw: Any) -> dict[str, Any]:
        """把任意读到的 JSON 内容规范化为预期结构。"""
        data = dict(raw) if isinstance(raw, dict) else self._empty()

        users = data.get("users")
        data["users"] = users if isinstance(users, dict) else {}

        echoes = data.get("echoes")
        data["echoes"] = echoes if isinstance(echoes, dict) else {}

        # 旧版本数据没有投稿方式/昵称字段，这里补默认值（按匿名处理）
        for item in data["echoes"].values():
            if isinstance(item, dict):
                item.setdefault("mode", MODE_ANONYMOUS)
                item.setdefault("nickname", "")

        try:
            next_id = int(data.get("next_id", 1))
        except (TypeError, ValueError):
            next_id = 1

        max_id = 0
        for key in data["echoes"]:
            try:
                max_id = max(max_id, int(key))
            except (TypeError, ValueError):
                continue

        data["next_id"] = max(1, next_id, max_id + 1)
        data["schema_version"] = SCHEMA_VERSION
        return data

    def _quarantine_sync(self) -> None:
        """把损坏的数据文件改名备份，避免下次读取继续报错。"""
        target = self._path.with_name(
            f"{self._path.name}.broken-{datetime.now().strftime('%Y%m%d%H%M%S')}"
        )
        try:
            os.replace(self._path, target)
        except OSError:
            logger.exception("回声洞：备份损坏的数据文件失败：%s", self._path)
            return
        logger.error("回声洞：数据文件已损坏，已备份为 %s，将使用空数据启动。", target)

    def _load_sync(self) -> dict[str, Any]:
        if not self._path.exists():
            return self._empty()
        try:
            text = self._path.read_text(encoding="utf-8")
        except OSError:
            logger.exception("回声洞：读取数据文件失败：%s", self._path)
            return self._empty()
        if not text.strip():
            return self._empty()
        try:
            raw = json.loads(text)
        except json.JSONDecodeError:
            self._quarantine_sync()
            return self._empty()
        return self._normalize(raw)

    def _save_sync(self, data: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, ensure_ascii=False, indent=2)
        tmp_path = self._path.with_name(f"{self._path.name}.{os.getpid()}.tmp")
        try:
            tmp_path.write_text(payload, encoding="utf-8")
            os.replace(tmp_path, self._path)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    logger.warning("回声洞：清理临时文件失败：%s", tmp_path)

    async def read(self) -> dict[str, Any]:
        """读取一份数据快照（每次都读磁盘，不使用内存缓存）。"""
        async with self._lock:
            return await asyncio.to_thread(self._load_sync)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[dict[str, Any]]:
        """读-改-写事务：正常退出时原子落盘，异常时放弃本次修改。

        事务内不要执行网络请求等耗时操作，以免长时间占用数据锁。
        """
        async with self._lock:
            data = await asyncio.to_thread(self._load_sync)
            yield data
            await asyncio.to_thread(self._save_sync, data)


class EchoCavePlugin(Star):
    """回声洞插件主类。"""

    def __init__(self, context: Context, config: AstrBotConfig | None = None):
        super().__init__(context, config)
        # 保留配置对象引用（AstrBotConfig 是 dict 子类，WebUI 修改后即时生效）
        self.config: dict[str, Any] = config if config is not None else {}
        self._data_dir = _resolve_data_dir()
        self._store = EchoCaveStore(self._data_dir / DATA_FILE_NAME)
        # 对外积分接口：其他插件通过 star_cls.points_api 调用，与指令共用同一份数据
        self.points_api = EchoCavePointsAPI(
            self._store,
            max_points=MAX_USER_POINTS,
            today=self._today,
        )

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    async def initialize(self) -> None:
        """插件激活时准备数据目录，并检查必要的配置。"""
        self._data_dir.mkdir(parents=True, exist_ok=True)
        if not self._admin_targets():
            logger.warning(
                "回声洞：尚未配置「审核 QQ」或「审核群」，投稿将无法发送给管理员审核。",
            )
        logger.info("回声洞插件已加载，数据目录：%s", self._data_dir)

    async def terminate(self) -> None:
        """插件卸载/重载时调用。数据均即时落盘，无需额外处理。"""
        logger.info("回声洞插件已卸载。")

    # ------------------------------------------------------------------
    # 配置读取（每次读取，避免配置缓存过期）
    # ------------------------------------------------------------------
    def _cfg_int(self, key: str, default: int, minimum: int = 0) -> int:
        try:
            value = int(self.config.get(key, default))
        except (TypeError, ValueError):
            value = default
        return max(minimum, value)

    def _checkin_points(self) -> int:
        return self._cfg_int("checkin_points", 10)

    def _submit_cost(self) -> int:
        return self._cfg_int("submit_cost", 30)

    def _min_length(self) -> int:
        return self._cfg_int("min_length", 1)

    def _max_length(self) -> int:
        max_length = self._cfg_int("max_length", 200, minimum=1)
        return max(max_length, self._min_length())

    def _page_size(self) -> int:
        return min(self._cfg_int("page_size", 5, minimum=1), 20)

    def _notify_submitter(self) -> bool:
        return bool(self.config.get("notify_submitter", True))

    def _max_nickname_length(self) -> int:
        return min(self._cfg_int("max_nickname_length", 12, minimum=1), 30)

    def _resolve_platform_id(self, event: AstrMessageEvent | None = None) -> str:
        """找出 OneBot(aiocqhttp) 平台实例 ID，用于按 QQ 号/群号发送。

        审核目标配置的是 QQ 号与群号，因此优先选择 aiocqhttp 适配器实例；
        找不到时退回当前事件的平台，最后退回约定的 ``aiocqhttp``。
        """
        try:
            instances = self.context.platform_manager.get_insts()
        except Exception:
            instances = []
        for instance in instances:
            try:
                meta = instance.meta()
            except Exception:
                continue
            if getattr(meta, "name", "") == "aiocqhttp":
                return str(getattr(meta, "id", "") or "aiocqhttp")
        if event is not None:
            return event.get_platform_id() or event.get_platform_name()
        return "aiocqhttp"

    @staticmethod
    def _digits(value: Any) -> str:
        """只保留纯数字配置值，非法内容按未配置处理。"""
        text = str(value or "").strip()
        return text if text.isdigit() else ""

    def _admin_config_present(self) -> bool:
        """配置里是否填写了审核 QQ 或审核群（不校验格式）。"""
        return bool(
            str(self.config.get("admin_qq") or "").strip()
            or str(self.config.get("admin_group") or "").strip()
        )

    def _admin_targets(self, event: AstrMessageEvent | None = None) -> list[str]:
        """根据配置的审核 QQ 号与审核群号生成主动消息目标。"""
        raw_qq = str(self.config.get("admin_qq") or "").strip()
        raw_group = str(self.config.get("admin_group") or "").strip()
        qq = self._digits(raw_qq)
        group = self._digits(raw_group)
        invalid = bool((raw_qq and not qq) or (raw_group and not group))
        # 格式错误只提示一次，避免每条指令都刷日志
        if invalid and not getattr(self, "_admin_config_warned", False):
            self._admin_config_warned = True
            logger.warning("回声洞：审核 QQ/群号必须是纯数字，当前配置已被忽略。")
        if not qq and not group:
            return []

        platform_id = self._resolve_platform_id(event)
        targets: list[str] = []
        if qq:
            targets.append(f"{platform_id}:FriendMessage:{qq}")
        if group:
            targets.append(f"{platform_id}:GroupMessage:{group}")
        return targets

    def _tz(self) -> tzinfo:
        name = str(self.config.get("timezone") or "").strip()
        local_tz = datetime.now().astimezone().tzinfo or timezone.utc
        if not name:
            return local_tz
        try:
            return ZoneInfo(name)
        except Exception:
            # 只提示一次，避免每条指令都刷日志（这里记录的是配置值，不是业务缓存）
            if getattr(self, "_tz_warned", None) != name:
                self._tz_warned = name
                logger.warning(
                    "回声洞：时区 %s 无法解析，已回退到系统时区。"
                    "Windows 部署可安装 tzdata 后使用 IANA 时区名。",
                    name,
                )
            return local_tz

    def _now(self) -> datetime:
        return datetime.now(self._tz())

    def _today(self) -> str:
        return self._now().strftime("%Y-%m-%d")

    def _yesterday(self) -> str:
        return (self._now().date() - timedelta(days=1)).strftime("%Y-%m-%d")

    def _timestamp(self) -> str:
        return self._now().isoformat(timespec="seconds")

    def _command_prefix(self) -> str:
        """尽量取用 AstrBot 配置的唤醒前缀，取不到时退回 ``/``。"""
        try:
            prefixes = self.context.get_config().get("wake_prefix") or []
        except Exception:
            return "/"
        for prefix in prefixes:
            if isinstance(prefix, str) and prefix:
                return prefix
        return "/"

    # ------------------------------------------------------------------
    # 通用小工具
    # ------------------------------------------------------------------
    @staticmethod
    def _user_key(event: AstrMessageEvent) -> str:
        """用户唯一键：同一平台内跨群共享积分。"""
        platform = event.get_platform_id() or event.get_platform_name()
        return f"{platform}:{event.get_sender_id()}"

    @staticmethod
    def _is_admin(event: AstrMessageEvent) -> bool:
        try:
            return bool(event.is_admin())
        except Exception:  # pragma: no cover - 兜底，避免事件对象异常导致崩溃
            return str(getattr(event, "role", "")).lower() == "admin"

    @staticmethod
    def _payload(event: AstrMessageEvent, names: tuple[str, ...]) -> str:
        """从消息中取出指令后面的原始内容（保留换行）。

        与 AstrBot 的指令匹配规则保持一致：指令名后需跟空白或直接结束。
        """
        text = (event.message_str or "").lstrip()
        for name in sorted(names, key=len, reverse=True):
            if text == name:
                return ""
            if text.startswith(name):
                rest = text[len(name) :]
                if rest[:1].isspace():
                    return rest.strip()
        return ""

    @staticmethod
    def _parse_id(token: str) -> int | None:
        """把 ``#12`` / ``１２`` / ``12`` 解析为整数 ID。"""
        cleaned = token.strip().lstrip("#＃").strip()
        if not cleaned.isdigit():
            return None
        value = int(cleaned)
        return value if value > 0 else None

    @staticmethod
    def _parse_page(token: str) -> int | None:
        return int(token) if token.isdigit() else None

    @staticmethod
    def _preview(text: str, limit: int = MAX_PREVIEW_LEN) -> str:
        flat = " ".join(str(text).split())
        if len(flat) <= limit:
            return flat
        return flat[: limit - 1] + "…"

    def _fmt_time(self, value: Any) -> str:
        try:
            moment = datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            return str(value) if value else "未知"
        return moment.astimezone(self._tz()).strftime("%m-%d %H:%M")

    @staticmethod
    def _describe_umo(umo: str) -> str:
        """把 unified_msg_origin 转成易读的来源描述。"""
        parts = str(umo).split(":", 2)
        if len(parts) != 3:
            return str(umo)
        _, message_type, session_id = parts
        label = "群聊" if "Group" in message_type else "私聊"
        return f"{label} {session_id}"

    @staticmethod
    def _echo_mode_label(echo: dict[str, Any]) -> str:
        """列表里展示的投稿方式标签。"""
        if echo.get("mode") == MODE_PUBLIC:
            nickname = echo.get("nickname") or echo.get("author_name") or "匿名"
            return f"公开·{nickname}"
        return "匿名"

    @staticmethod
    def _paginate(
        items: list[dict[str, Any]], page: int, page_size: int
    ) -> tuple[list[dict[str, Any]], int, int]:
        total_pages = max(1, (len(items) + page_size - 1) // page_size)
        page = min(max(1, page), total_pages)
        start = (page - 1) * page_size
        return items[start : start + page_size], page, total_pages

    async def _send_text(self, umo: str, text: str) -> bool:
        """向指定会话主动发送一条文本消息。"""
        try:
            sent = await self.context.send_message(umo, MessageChain().message(text))
        except Exception:
            logger.exception("回声洞：向会话 %s 发送消息失败。", umo)
            return False
        if sent is False:
            logger.warning("回声洞：未找到会话 %s 对应的平台适配器。", umo)
            return False
        return True

    async def _send_to_admins(
        self, text: str, event: AstrMessageEvent | None = None
    ) -> tuple[int, int]:
        """把文本发送到所有审核目标，返回 (成功数, 失败数)。"""
        ok = 0
        failed = 0
        for umo in self._admin_targets(event):
            if await self._send_text(umo, text):
                ok += 1
            else:
                failed += 1
        return ok, failed

    # ------------------------------------------------------------------
    # 签到
    # ------------------------------------------------------------------
    @filter.command("签到", alias={"打卡"})
    async def cmd_checkin(self, event: AstrMessageEvent):
        """每日签到，领取积分。"""
        key = self._user_key(event)
        today = self._today()
        points = self._checkin_points()

        state = ""
        balance = 0
        streak = 0
        async with self._store.transaction() as data:
            user = user_record(data, key)
            if user["last_checkin"] == today:
                state = "repeat"
                balance = user["points"]
                streak = user["streak"]
            else:
                streak = 1
                if user["last_checkin"] == self._yesterday():
                    streak = user["streak"] + 1
                user["last_checkin"] = today
                user["streak"] = streak
                user["total_checkin"] = user["total_checkin"] + 1
                user["points"] = user["points"] + points
                state = "ok"
                balance = user["points"]

        if state == "repeat":
            yield event.plain_result(
                f"今天已经签到过啦～\n"
                f"当前积分：{balance}\n"
                f"连续签到：{streak} 天\n"
                f"明天再来吧！"
            )
            return

        cost = self._submit_cost()
        tip = (
            f"再攒 {(cost - balance)} 分就可以投稿回声洞啦！"
            if balance < cost
            else "积分已达标，发送「回声投稿 内容」即可投稿。"
        )
        yield event.plain_result(
            f"✅ 签到成功，获得 {points} 积分！\n"
            f"当前积分：{balance}\n"
            f"连续签到：{streak} 天\n"
            f"{tip}"
        )

    # ------------------------------------------------------------------
    # 投稿（匿名 / 公开）
    # ------------------------------------------------------------------
    @filter.command("回声投稿", alias={"投稿回声"})
    async def cmd_submit(self, event: AstrMessageEvent):
        """匿名投稿回声洞，投稿会先进入审核。"""
        yield event.plain_result(await self._submit(event, MODE_ANONYMOUS))

    @filter.command("公开投稿", alias={"公开回声"})
    async def cmd_submit_public(self, event: AstrMessageEvent):
        """公开投稿回声洞，展示昵称（可在末尾自定义），投稿会先进入审核。"""
        yield event.plain_result(await self._submit(event, MODE_PUBLIC))

    async def _submit(self, event: AstrMessageEvent, mode: str) -> str:
        """处理一次投稿，返回回复文本（匿名/公开共用）。"""
        commands = (
            ("回声投稿", "投稿回声")
            if mode == MODE_ANONYMOUS
            else ("公开投稿", "公开回声")
        )
        raw = self._payload(event, commands)
        if mode == MODE_PUBLIC:
            content, nickname = self._split_public_payload(raw)
        else:
            content, nickname = raw, ""

        content = _sanitize_content(content)
        nickname = self._sanitize_nickname(nickname)
        min_length = self._min_length()
        max_length = self._max_length()
        max_nickname = self._max_nickname_length()

        if not content:
            return self._submit_usage(mode)
        if len(content) < min_length:
            return f"内容太短啦：当前 {len(content)} 字，至少需要 {min_length} 字。"
        if len(content) > max_length:
            return (
                f"内容太长啦：当前 {len(content)} 字，最多允许 {max_length} 字，"
                f"请删减 {len(content) - max_length} 字后重试。"
            )
        if mode == MODE_PUBLIC and len(nickname) > max_nickname:
            return (
                f"昵称太长啦：当前 {len(nickname)} 字，最多 {max_nickname} 字。\n"
                f"写法：{self._command_prefix()}公开投稿 内容 | 昵称"
            )

        if not self._admin_targets(event):
            if self._admin_config_present():
                return (
                    "审核 QQ/群号配置有误（需要纯数字），暂时无法投稿。\n"
                    "请联系管理员检查插件配置。"
                )
            return (
                "管理员还没有配置「审核 QQ」或「审核群」，暂时无法投稿。\n"
                "请在插件配置中填写审核 QQ 号和/或审核群号。"
            )

        key = self._user_key(event)
        cost = self._submit_cost()
        if mode == MODE_PUBLIC and not nickname:
            nickname = self._sanitize_nickname(self._default_nickname(event))
        balance = 0
        echo: dict[str, Any] | None = None

        async with self._store.transaction() as data:
            user = user_record(data, key)
            balance = user["points"]
            if balance >= cost:
                user["points"] = balance - cost
                balance = user["points"]
                echo_id = int(data["next_id"])
                data["next_id"] = echo_id + 1
                echo = {
                    "id": echo_id,
                    "content": content,
                    "mode": mode,
                    "nickname": nickname if mode == MODE_PUBLIC else "",
                    "author_key": key,
                    "author_id": str(event.get_sender_id()),
                    "author_name": event.get_sender_name()
                    or str(event.get_sender_id()),
                    "platform": event.get_platform_name(),
                    "source_umo": event.unified_msg_origin,
                    "status": STATUS_PENDING,
                    "created_at": self._timestamp(),
                    "reviewed_at": "",
                    "reviewed_by": "",
                    "reject_reason": "",
                }
                data["echoes"][str(echo_id)] = echo

        if echo is None:
            return (
                f"积分不足：投稿需要 {cost} 积分，当前只有 {balance} 积分。\n"
                f"发送「签到」可以每天领取 {self._checkin_points()} 积分。"
            )

        sent, failed = await self._send_to_admins(
            self._render_review_message(echo), event
        )

        mode_text = f"公开（{echo['nickname']}）" if mode == MODE_PUBLIC else "匿名"
        lines = [
            f"📨 投稿成功！编号 #{echo['id']}，已扣除 {cost} 积分。",
            f"投稿方式：{mode_text}",
            f"当前积分：{balance}",
            "投稿已提交给管理员审核，通过后会进入回声洞。",
        ]
        if sent == 0:
            lines.append(
                "⚠️ 暂时未能通知到审核目标，管理员可发送「回声管理」查看待审核投稿。"
            )
        elif failed:
            lines.append(f"⚠️ 有 {failed} 个审核目标通知失败，其余已送达。")
        return "\n".join(lines)

    def _submit_usage(self, mode: str) -> str:
        prefix = self._command_prefix()
        if mode == MODE_PUBLIC:
            return (
                f"用法：{prefix}公开投稿 <内容> [| 昵称]\n"
                "昵称也可以写在最后一行：昵称：xxx（不填则使用你的群昵称）\n"
                f"字数限制：{self._min_length()}-{self._max_length()} 字，"
                f"昵称最多 {self._max_nickname_length()} 字，"
                f"需要 {self._submit_cost()} 积分。"
            )
        return (
            f"用法：{prefix}回声投稿 <内容>\n"
            f"字数限制：{self._min_length()}-{self._max_length()} 字，"
            f"需要 {self._submit_cost()} 积分。"
        )

    def _split_public_payload(self, raw: str) -> tuple[str, str]:
        """拆分公开投稿的正文与自定义昵称。

        支持两种写法：

        1. 最后一行写 ``昵称：xxx``（也接受 ``nick:xxx``）；
        2. 末尾用 ``|`` 或 ``｜`` 分隔，例如 ``内容 | 昵称``。

        没有指定昵称时昵称为空字符串，由调用方补默认昵称。
        """
        text = raw.strip()
        if not text:
            return "", ""

        lines = text.splitlines()
        if len(lines) >= 2:
            match = NICKNAME_LINE_RE.match(lines[-1].strip())
            if match:
                return "\n".join(lines[:-1]).strip(), match.group(1).strip()

        last_sep = max(text.rfind("｜"), text.rfind("|"))
        if last_sep > 0:
            content = text[:last_sep].strip()
            nickname = text[last_sep + 1 :].strip()
            if content and nickname and "\n" not in nickname:
                return content, nickname
        return text, ""

    @staticmethod
    def _sanitize_nickname(text: str) -> str:
        cleaned = _sanitize_content(str(text or "")).replace("\n", " ")
        return " ".join(cleaned.split())

    @staticmethod
    def _default_nickname(event: AstrMessageEvent) -> str:
        name = (event.get_sender_name() or "").strip()
        return name or str(event.get_sender_id())

    def _render_review_message(self, echo: dict[str, Any]) -> str:
        prefix = self._command_prefix()
        if echo.get("mode") == MODE_PUBLIC:
            nickname = echo.get("nickname") or echo.get("author_name") or "匿名"
            mode_text = f"公开（昵称：{nickname}）"
        else:
            mode_text = "匿名"
        return "\n".join(
            [
                "📥 收到一条回声洞投稿，请审核",
                f"编号：#{echo['id']}",
                f"方式：{mode_text}",
                f"投稿人：{echo['author_name']}（{echo['author_id']}）",
                f"来源：{self._describe_umo(echo['source_umo'])}",
                f"时间：{self._fmt_time(echo['created_at'])}",
                f"字数：{len(echo['content'])}/{self._max_length()}",
                "────────",
                echo["content"],
                "────────",
                f"通过：{prefix}回声审核 通过 {echo['id']}",
                f"拒绝：{prefix}回声审核 拒绝 {echo['id']} 理由",
            ]
        )

    # ------------------------------------------------------------------
    # 随机抽取
    # ------------------------------------------------------------------
    @filter.command("回声", alias={"随机回声", "来一条回声"})
    async def cmd_random(self, event: AstrMessageEvent):
        """随机抽取一条已通过审核的回声。"""
        data = await self._store.read()
        approved = [
            item
            for item in data["echoes"].values()
            if isinstance(item, dict)
            and item.get("status") == STATUS_APPROVED
            and str(item.get("content", "")).strip()
        ]
        if not approved:
            yield event.plain_result(
                "回声洞里还空空的～\n等第一条回声通过审核后就能抽到啦。"
            )
            return

        echo = random.choice(approved)
        if echo.get("mode") == MODE_PUBLIC:
            author_line = (
                f"—— {echo.get('nickname') or echo.get('author_name') or '匿名'}"
            )
        else:
            author_line = "—— 匿名"
        yield event.plain_result(
            f"📜 回声洞 #{echo['id']}\n{echo['content']}\n{author_line}"
        )

    # ------------------------------------------------------------------
    # 我的投稿
    # ------------------------------------------------------------------
    @filter.command("我的回声", alias={"我的投稿", "投稿查询"})
    async def cmd_mine(self, event: AstrMessageEvent):
        """查询自己投稿的回声洞及审核状态。"""
        payload = self._payload(event, ("我的回声", "我的投稿", "投稿查询"))
        tokens = payload.split()
        page = (self._parse_page(tokens[0]) if tokens else None) or 1

        key = self._user_key(event)
        data = await self._store.read()
        items = [
            item
            for item in data["echoes"].values()
            if isinstance(item, dict) and item.get("author_key") == key
        ]
        if not items:
            yield event.plain_result(
                "你还没有投稿过回声洞～\n"
                f"匿名投稿：{self._command_prefix()}回声投稿 内容\n"
                f"公开投稿：{self._command_prefix()}公开投稿 内容 | 昵称\n"
                f"每次消耗 {self._submit_cost()} 积分。"
            )
            return

        items.sort(key=lambda item: int(item.get("id", 0)), reverse=True)
        page_items, page, total_pages = self._paginate(items, page, self._page_size())

        lines = [f"📚 我的回声洞投稿（共 {len(items)} 条，第 {page}/{total_pages} 页）"]
        for item in page_items:
            status = STATUS_LABELS.get(
                str(item.get("status", "")), str(item.get("status", "未知"))
            )
            lines.append(
                f"#{item.get('id')} [{status}] [{self._echo_mode_label(item)}] "
                f"{self._fmt_time(item.get('created_at'))} "
                f"{self._preview(item.get('content', ''))}"
            )
            reason = str(item.get("reject_reason") or "").strip()
            if item.get("status") == STATUS_REJECTED and reason:
                lines.append(f"    理由：{reason}")
        lines.append(f"删除自己的投稿：{self._command_prefix()}删除回声 编号")
        yield event.plain_result("\n".join(lines))

    # ------------------------------------------------------------------
    # 删除（本人；管理员可删除任意）
    # ------------------------------------------------------------------
    @filter.command("删除回声", alias={"回声删除"})
    async def cmd_delete(self, event: AstrMessageEvent):
        """删除自己的投稿；管理员可以删除任意投稿。"""
        payload = self._payload(event, ("删除回声", "回声删除"))
        tokens = payload.split()
        echo_id = self._parse_id(tokens[0]) if tokens else None
        prefix = self._command_prefix()
        if echo_id is None:
            yield event.plain_result(
                f"用法：{prefix}删除回声 编号\n例如：{prefix}删除回声 12"
            )
            return

        key = self._user_key(event)
        is_admin = self._is_admin(event)
        removed: dict[str, Any] | None = None
        denied = False
        missing = False

        async with self._store.transaction() as data:
            echo = data["echoes"].get(str(echo_id))
            if not isinstance(echo, dict):
                missing = True
            elif echo.get("author_key") != key and not is_admin:
                denied = True
            else:
                data["echoes"].pop(str(echo_id), None)
                removed = echo

        if missing:
            yield event.plain_result(f"没有找到编号为 #{echo_id} 的回声洞投稿。")
            return
        if denied:
            yield event.plain_result(
                f"#{echo_id} 不是你投稿的，只有投稿人或管理员才能删除。"
            )
            return
        if removed is None:  # pragma: no cover - 理论上不可达，兜底避免异常
            yield event.plain_result(f"删除 #{echo_id} 失败，请稍后重试。")
            return

        by_admin = removed.get("author_key") != key
        tip = "（管理员操作）" if by_admin else ""
        yield event.plain_result(
            f"🗑️ 已删除回声洞 #{echo_id}{tip}。\n"
            f"内容：{self._preview(removed.get('content', ''))}"
        )

    # ------------------------------------------------------------------
    # 审核（管理员）
    # ------------------------------------------------------------------
    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("回声审核", alias={"审核回声"})
    async def cmd_review(self, event: AstrMessageEvent):
        """审核回声洞投稿：通过或拒绝。"""
        payload = self._payload(event, ("回声审核", "审核回声"))
        tokens = payload.split()
        if len(tokens) < 2:
            yield event.plain_result(self._review_usage())
            return

        action, id_token = tokens[0], tokens[1]
        # 兼容「回声审核 12 通过」的写法
        if self._parse_id(action) and not self._parse_id(id_token):
            action, id_token = id_token, action

        echo_id = self._parse_id(id_token)
        if echo_id is None:
            yield event.plain_result(self._review_usage())
            return

        action_key = action.lower()
        approve = action in APPROVE_WORDS or action_key in APPROVE_WORDS
        reject = action in REJECT_WORDS or action_key in REJECT_WORDS
        if not approve and not reject:
            yield event.plain_result(self._review_usage())
            return

        reason = " ".join(tokens[2:]).strip()
        reviewer = (
            f"{event.get_sender_name() or event.get_sender_id()}"
            f"（{event.get_sender_id()}）"
        )
        updated: dict[str, Any] | None = None
        error = ""

        async with self._store.transaction() as data:
            echo = data["echoes"].get(str(echo_id))
            if not isinstance(echo, dict):
                error = f"没有找到编号为 #{echo_id} 的回声洞投稿。"
            elif approve and echo.get("status") == STATUS_APPROVED:
                error = f"#{echo_id} 已经是「已通过」状态，无需重复审核。"
            elif approve:
                echo["status"] = STATUS_APPROVED
                echo["reviewed_at"] = self._timestamp()
                echo["reviewed_by"] = reviewer
                echo["reject_reason"] = ""
                updated = dict(echo)
            else:
                echo["status"] = STATUS_REJECTED
                echo["reviewed_at"] = self._timestamp()
                echo["reviewed_by"] = reviewer
                echo["reject_reason"] = reason
                updated = dict(echo)

        if error:
            yield event.plain_result(error)
            return

        if updated is None:  # pragma: no cover - 理论上不可达，兜底避免异常
            yield event.plain_result(f"审核 #{echo_id} 失败，请稍后重试。")
            return

        # 先通知投稿人，再回复审核管理员，避免依赖生成器的消费方式
        await self._notify_review_result(updated)

        if approve:
            yield event.plain_result(f"✅ 已通过 #{echo_id}，已进入回声洞。")
            return
        if reason:
            yield event.plain_result(f"❌ 已拒绝 #{echo_id}，理由：{reason}")
            return
        yield event.plain_result(
            f"❌ 已拒绝 #{echo_id}（未填写理由）。\n"
            f"提示：{self._command_prefix()}回声审核 拒绝 {echo_id} 理由 "
            f"可以附带拒绝原因。"
        )

    def _review_usage(self) -> str:
        prefix = self._command_prefix()
        return f"用法：\n{prefix}回声审核 通过 编号\n{prefix}回声审核 拒绝 编号 [理由]"

    async def _notify_review_result(self, echo: dict[str, Any]) -> None:
        """把审核结果通知给投稿人（结果不影响审核本身）。"""
        if not self._notify_submitter():
            return
        umo = str(echo.get("source_umo") or "")
        if not umo or umo.count(":") < 2:
            return

        if echo.get("status") == STATUS_APPROVED:
            text = (
                f"🎉 好消息！你的回声洞投稿 #{echo['id']} 已通过审核，"
                f"已经进入回声洞啦～\n"
                f"发送「回声」就能随机抽取到它。"
            )
        else:
            reason = str(echo.get("reject_reason") or "").strip()
            text = f"😢 你的回声洞投稿 #{echo['id']} 未通过审核。"
            text += f"\n理由：{reason}" if reason else "\n管理员未填写理由。"
            text += "\n修改后可以重新投稿。"

        await self._send_text(umo, text)

    # ------------------------------------------------------------------
    # 管理（管理员）：查询全部
    # ------------------------------------------------------------------
    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("回声管理", alias={"管理回声"})
    async def cmd_admin_list(self, event: AstrMessageEvent):
        """管理员查询全部回声洞投稿。"""
        payload = self._payload(event, ("回声管理", "管理回声"))
        status_filter = ""
        page = 1
        for token in payload.split():
            parsed_status = STATUS_FILTER_ALIASES.get(token)
            if parsed_status is None:
                parsed_status = STATUS_FILTER_ALIASES.get(token.lower())
            if parsed_status is not None:
                status_filter = parsed_status
                continue
            page_number = self._parse_page(token)
            if page_number:
                page = page_number

        data = await self._store.read()
        items = [item for item in data["echoes"].values() if isinstance(item, dict)]
        if status_filter:
            items = [item for item in items if item.get("status") == status_filter]
        label = STATUS_LABELS.get(status_filter, "全部") if status_filter else "全部"

        if not items:
            yield event.plain_result(f"回声洞（{label}）暂时没有投稿。")
            return

        items.sort(key=lambda item: int(item.get("id", 0)), reverse=True)
        page_items, page, total_pages = self._paginate(items, page, self._page_size())

        lines = [
            f"🗂️ 回声洞管理（{label}，共 {len(items)} 条，第 {page}/{total_pages} 页）"
        ]
        for item in page_items:
            status = STATUS_LABELS.get(
                str(item.get("status", "")), str(item.get("status", "未知"))
            )
            lines.append(
                f"#{item.get('id')} [{status}] [{self._echo_mode_label(item)}] "
                f"{item.get('author_name', '未知')} "
                f"{self._fmt_time(item.get('created_at'))}"
            )
            lines.append(f"    {self._preview(item.get('content', ''))}")
        prefix = self._command_prefix()
        lines.append(
            f"删除：{prefix}删除回声 编号 ｜ 审核：{prefix}回声审核 通过|拒绝 编号"
        )
        yield event.plain_result("\n".join(lines))

    # ------------------------------------------------------------------
    # 管理（管理员）：调整积分
    # ------------------------------------------------------------------
    _POINTS_COMMANDS = {
        "add": ("积分增加", "增加积分", "加积分"),
        "reduce": ("积分减少", "减少积分", "减积分"),
        "set": ("积分设置", "设置积分", "设积分"),
    }

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("积分增加", alias={"增加积分", "加积分"})
    async def cmd_points_add(self, event: AstrMessageEvent):
        """给指定 QQ 号增加积分；不填 QQ 号时默认给自己。"""
        yield event.plain_result(await self._change_points(event, "add"))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("积分减少", alias={"减少积分", "减积分"})
    async def cmd_points_reduce(self, event: AstrMessageEvent):
        """给指定 QQ 号减少积分；不填 QQ 号时默认给自己。"""
        yield event.plain_result(await self._change_points(event, "reduce"))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("积分设置", alias={"设置积分", "设积分"})
    async def cmd_points_set(self, event: AstrMessageEvent):
        """把指定 QQ 号的积分设置为指定值；不填 QQ 号时默认给自己。"""
        yield event.plain_result(await self._change_points(event, "set"))

    async def _change_points(self, event: AstrMessageEvent, mode: str) -> str:
        """执行加/减/设积分，返回给管理员的结果文本。"""
        if not self._is_admin(event):
            return "只有管理员才能调整积分。"

        payload = self._payload(event, self._POINTS_COMMANDS[mode])
        tokens = payload.split()
        if not tokens:
            return self._points_usage(mode)

        raw_amount = tokens[0].strip().lstrip("+")
        amount = self._parse_amount(raw_amount)
        if amount is None:
            if raw_amount.isdigit():
                return f"数量不能超过 {MAX_USER_POINTS}。"
            return self._points_usage(mode)

        target_key = self._resolve_target_key(
            event, tokens[1] if len(tokens) > 1 else ""
        )
        if target_key is None:
            return (
                "QQ 号格式不正确，可以是数字或「平台:号码」，"
                f"例如 {self._command_prefix()}积分增加 10 123456。"
            )

        capped = False
        try:
            if mode == "add":
                change = await self.points_api.add_points(target_key, amount)
            elif mode == "reduce":
                change = await self.points_api.reduce_points(target_key, amount)
            else:
                change = await self.points_api.set_points(target_key, amount)
        except PointsAPIError as exc:
            return f"调整积分失败：{exc}"
        before, after = change.before, change.after
        if mode == "add" and before + amount > MAX_USER_POINTS:
            capped = True

        label = self._target_label(event, target_key)
        note = f"（积分上限 {MAX_USER_POINTS}）" if capped else ""
        if mode == "add":
            return f"✅ 已为「{label}」增加 {amount} 积分：{before} → {after}{note}"
        if mode == "reduce":
            return f"✅ 已为「{label}」减少 {amount} 积分：{before} → {after}"
        return f"✅ 已将「{label}」的积分设置为 {amount}：{before} → {after}{note}"

    def _points_usage(self, mode: str) -> str:
        prefix = self._command_prefix()
        name = {"add": "积分增加", "reduce": "积分减少", "set": "积分设置"}[mode]
        return (
            f"用法：{prefix}{name} <数量> [QQ号]\n"
            "不填 QQ 号时，默认修改你自己的积分。\n"
            f"数量范围 0-{MAX_USER_POINTS}。"
        )

    @staticmethod
    def _parse_amount(token: str) -> int | None:
        """解析积分数量，非法或超出上限时返回 None。"""
        cleaned = token.strip().lstrip("+").replace("，", "").replace(",", "")
        if not cleaned.isdigit():
            return None
        value = int(cleaned)
        return value if 0 <= value <= MAX_USER_POINTS else None

    def _resolve_target_key(self, event: AstrMessageEvent, token: str) -> str | None:
        """把「QQ号」或「平台:号码」解析为用户键；留空表示管理员自己。"""
        token = token.strip().lstrip("@").strip().replace("：", ":")
        if not token or token in {"我", "自己", "me", "self"}:
            return self._user_key(event)
        if ":" in token:
            platform, _, uid = token.partition(":")
            platform, uid = platform.strip(), uid.strip()
            if not platform or not uid:
                return None
            return f"{platform}:{uid}"
        return f"{event.get_platform_id() or event.get_platform_name()}:{token}"

    def _target_label(self, event: AstrMessageEvent, key: str) -> str:
        """把用户键转成回复里易读的称呼。"""
        if key == self._user_key(event):
            return "你"
        platform, _, uid = key.partition(":")
        current = event.get_platform_id() or event.get_platform_name()
        if platform == "aiocqhttp":
            return f"QQ {uid}"
        if platform == current:
            return f"用户 {uid}"
        return f"用户 {uid}（{platform}）"

    # ------------------------------------------------------------------
    # 积分查询
    # ------------------------------------------------------------------
    @filter.command("积分", alias={"我的积分", "查询积分"})
    async def cmd_points(self, event: AstrMessageEvent):
        """查询自己的积分与今日签到状态。"""
        profile = await self.points_api.get_profile(self._user_key(event))
        points = int(profile["points"])
        streak = int(profile["streak"])
        checked_in = bool(profile["checked_in_today"])
        cost = self._submit_cost()

        lines = [
            f"💰 我的积分：{points}",
            f"投稿消耗：{cost} 积分/条",
            f"今日签到：{'已签到 ✅' if checked_in else '未签到'}",
            f"连续签到：{streak} 天",
        ]
        if checked_in:
            lines.append(f"签到奖励：{self._checkin_points()} 积分/天")
        else:
            lines.append(f"发送「签到」领取 {self._checkin_points()} 积分。")
        yield event.plain_result("\n".join(lines))

    # ------------------------------------------------------------------
    # 帮助
    # ------------------------------------------------------------------
    @filter.command("回声帮助", alias={"回声洞帮助"})
    async def cmd_help(self, event: AstrMessageEvent):
        """查看回声洞插件指令说明。"""
        prefix = self._command_prefix()
        min_length = self._min_length()
        max_length = self._max_length()
        text = "\n".join(
            [
                "📖 回声洞指令说明",
                f"{prefix}签到 —— 每日签到领取 {self._checkin_points()} 积分",
                f"{prefix}积分 —— 查看积分与签到状态",
                "",
                f"{prefix}回声投稿 内容 —— 匿名投稿（{self._submit_cost()} 积分）",
                f"{prefix}公开投稿 内容 [| 昵称] —— 公开昵称投稿",
                f"    字数要求：{min_length}-{max_length} 字，"
                f"昵称最多 {self._max_nickname_length()} 字",
                f"{prefix}回声 —— 随机抽取一条回声洞",
                f"{prefix}我的回声 [页码] —— 查询自己的投稿",
                f"{prefix}删除回声 编号 —— 删除自己的投稿",
                "",
                "管理员指令：",
                f"{prefix}回声审核 通过|拒绝 编号 [理由] —— 审核投稿",
                f"{prefix}回声管理 [全部|待审核|已通过|已拒绝] [页码] —— 查询全部投稿",
                f"{prefix}删除回声 编号 —— 删除任意投稿",
                f"{prefix}积分增加|减少|设置 数量 [QQ号] —— 调整积分",
                "    不填 QQ 号时，默认修改你自己的积分。",
            ]
        )
        yield event.plain_result(text)


def get_points_api(context: Context) -> EchoCavePointsAPI | None:
    """从 AstrBot 的 Context 取出回声洞积分接口。

    其他插件可以直接调用本函数，也可以按同样的方式自行从插件注册表获取::

        meta = context.get_registered_star("astrbot_plugin_echo_cave")
        api = meta.star_cls.points_api if meta and meta.star_cls else None

    Returns:
        积分接口；插件未加载、被禁用或尚未初始化时返回 ``None``。
    """
    try:
        metadata = context.get_registered_star(PLUGIN_NAME)
    except Exception:
        return None
    if metadata is None or getattr(metadata, "activated", True) is False:
        return None
    star = getattr(metadata, "star_cls", None)
    if star is None:
        return None
    return getattr(star, "points_api", None)
