"""回声洞积分对外接口。

作者：涨伥子

其他插件通过 AstrBot 的插件注册表取得本插件实例，再访问 ``points_api``::

    meta = context.get_registered_star("astrbot_plugin_echo_cave")
    api = meta.star_cls.points_api if meta and meta.star_cls else None
    if api is not None:
        balance = await api.get_points("123456")

也可以用本模块的 ``get_points_api``：

    from astrbot_plugin_echo_cave.main import get_points_api

    api = get_points_api(context)

接口保证：

- 与插件指令共用同一个数据文件和同一把 ``asyncio.Lock``，不会出现并发覆盖；
- 每次读写都直接落盘，没有内存缓存；
- 参数错误抛出 ``PointsAPIError``，不会写坏数据。

版本：``API_VERSION = 1``。新增方法只做向后兼容的扩展。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

API_VERSION = 1
"""当前积分接口的版本号。"""

DEFAULT_PLATFORM = "aiocqhttp"
"""``user_id`` 不带平台前缀时默认使用的平台。"""

DEFAULT_MAX_POINTS = 1_000_000
"""单个用户的积分上限。"""

MAX_USER_ID_LENGTH = 64


class PointsAPIError(ValueError):
    """积分接口的参数或状态错误。"""


def _system_today() -> str:
    """按服务器本地时区返回今天的日期字符串。"""
    return datetime.now().astimezone().strftime("%Y-%m-%d")


def _coerce_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _validate_user_id(user_id: str) -> None:
    if not user_id:
        raise PointsAPIError("user_id 不能为空")
    if len(user_id) > MAX_USER_ID_LENGTH:
        raise PointsAPIError(f"user_id 不能超过 {MAX_USER_ID_LENGTH} 个字符")
    if any(char.isspace() for char in user_id) or any(
        ord(char) < 32 for char in user_id
    ):
        raise PointsAPIError("user_id 不能包含空白或控制字符")


def user_record(data: dict[str, Any], key: str) -> dict[str, Any]:
    """取出并规范化某个用户的积分记录（就地修改并返回）。"""
    users = data.setdefault("users", {})
    if not isinstance(users, dict):
        users = {}
        data["users"] = users

    user = users.get(key)
    if not isinstance(user, dict):
        user = {}
        users[key] = user

    user["points"] = max(0, _coerce_int(user.get("points")))
    user["streak"] = max(0, _coerce_int(user.get("streak")))
    user["total_checkin"] = max(0, _coerce_int(user.get("total_checkin")))
    if not isinstance(user.get("last_checkin"), str):
        user["last_checkin"] = ""
    return user


@dataclass(frozen=True)
class PointsChange:
    """一次积分调整的结果。"""

    key: str
    """用户键，形如 ``aiocqhttp:123456``。"""

    action: str
    """``add`` / ``reduce`` / ``set``。"""

    requested: int
    """调用方请求的数量。"""

    before: int
    """调整前积分。"""

    after: int
    """调整后积分。"""

    @property
    def delta(self) -> int:
        """实际变化量（可能因下限 0 或上限截断而与请求值不同）。"""
        return self.after - self.before


class EchoCavePointsAPI:
    """回声洞积分接口。

    由 ``EchoCavePlugin`` 在初始化时创建并挂到 ``self.points_api``，
    外部插件应通过插件注册表获取这个对象，而不要自己新建实例，
    否则会拿到另一把锁。所有方法都是协程。
    """

    API_VERSION = API_VERSION

    def __init__(
        self,
        store: Any,
        *,
        max_points: int = DEFAULT_MAX_POINTS,
        today: Callable[[], str] | None = None,
    ) -> None:
        """
        Args:
            store: 插件的数据仓库，需要提供 ``read()`` 与 ``transaction()``。
            max_points: 单用户积分上限。
            today: 返回“今天”日期字符串的函数，默认使用服务器本地日期。
        """
        self._store = store
        self._max_points = max(0, _coerce_int(max_points, DEFAULT_MAX_POINTS))
        self._today = today or _system_today

    @property
    def max_points(self) -> int:
        """单用户积分上限。"""
        return self._max_points

    # ------------------------------------------------------------------
    # 用户键
    # ------------------------------------------------------------------
    def resolve_key(self, user_id: str | int, platform: str = DEFAULT_PLATFORM) -> str:
        """把 ``用户ID`` + ``平台`` 解析为用户键。

        也接受已经拼好的完整键（如 ``aiocqhttp:123456``），此时忽略 ``platform``。

        Raises:
            PointsAPIError: 用户 ID 或平台名非法。
        """
        raw = str(user_id if user_id is not None else "").strip()
        if ":" in raw:
            platform_name, _, inner_id = raw.partition(":")
            platform_name, inner_id = platform_name.strip(), inner_id.strip()
            if not platform_name or not inner_id or ":" in inner_id:
                raise PointsAPIError(
                    "user_id 的完整键格式应为「平台:用户ID」，例如 aiocqhttp:123456"
                )
            _validate_user_id(inner_id)
            return f"{platform_name}:{inner_id}"

        _validate_user_id(raw)
        platform_name = str(platform or "").strip() or DEFAULT_PLATFORM
        if ":" in platform_name:
            raise PointsAPIError("platform 不能包含「:」")
        return f"{platform_name}:{raw}"

    def _validate_amount(self, amount: int) -> int:
        if isinstance(amount, bool):
            raise PointsAPIError("积分数量必须是整数")
        try:
            value = int(amount)
        except (TypeError, ValueError) as exc:
            raise PointsAPIError("积分数量必须是整数") from exc
        if value < 0:
            raise PointsAPIError("积分数量不能为负数")
        if value > self._max_points:
            raise PointsAPIError(f"积分数量不能超过 {self._max_points}")
        return value

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    async def get_points(
        self, user_id: str | int, platform: str = DEFAULT_PLATFORM
    ) -> int:
        """返回某个用户的当前积分；没有记录时返回 0。"""
        key = self.resolve_key(user_id, platform)
        data = await self._store.read()
        users = data.get("users") or {}
        user = users.get(key)
        if not isinstance(user, dict):
            return 0
        return max(0, _coerce_int(user.get("points")))

    async def get_profile(
        self, user_id: str | int, platform: str = DEFAULT_PLATFORM
    ) -> dict[str, Any]:
        """返回某个用户的积分档案。

        Returns:
            ``points`` / ``last_checkin`` / ``streak`` / ``total_checkin`` /
            ``checked_in_today``，以及 ``key``、``platform``、``user_id``。
        """
        key = self.resolve_key(user_id, platform)
        platform_name, _, inner_id = key.partition(":")
        data = await self._store.read()
        users = data.get("users") or {}
        raw_user = users.get(key)
        user = raw_user if isinstance(raw_user, dict) else {}

        last_checkin = (
            user.get("last_checkin")
            if isinstance(user.get("last_checkin"), str)
            else ""
        )
        return {
            "key": key,
            "platform": platform_name,
            "user_id": inner_id,
            "points": max(0, _coerce_int(user.get("points"))),
            "last_checkin": last_checkin,
            "streak": max(0, _coerce_int(user.get("streak"))),
            "total_checkin": max(0, _coerce_int(user.get("total_checkin"))),
            "checked_in_today": last_checkin == self._today(),
        }

    async def get_leaderboard(
        self, limit: int = 10, platform: str | None = None
    ) -> list[dict[str, Any]]:
        """按积分从高到低返回排行榜。

        Args:
            limit: 返回条数，1-100，默认 10。
            platform: 只统计某个平台；``None`` 表示全部平台。

        Returns:
            形如 ``{"key", "platform", "user_id", "points"}`` 的列表，只含正积分用户。
        """
        try:
            count = int(limit)
        except (TypeError, ValueError) as exc:
            raise PointsAPIError("limit 必须是整数") from exc
        count = max(1, min(count, 100))

        data = await self._store.read()
        rows: list[dict[str, Any]] = []
        for key, user in (data.get("users") or {}).items():
            if not isinstance(user, dict):
                continue
            points = max(0, _coerce_int(user.get("points")))
            if points <= 0:
                continue
            platform_name, _, inner_id = str(key).partition(":")
            if not inner_id:
                platform_name, inner_id = "", str(key)
            if platform is not None and platform_name != platform:
                continue
            rows.append(
                {
                    "key": str(key),
                    "platform": platform_name,
                    "user_id": inner_id,
                    "points": points,
                }
            )
        rows.sort(key=lambda row: (-row["points"], row["key"]))
        return rows[:count]

    # ------------------------------------------------------------------
    # 修改
    # ------------------------------------------------------------------
    async def add_points(
        self, user_id: str | int, amount: int, platform: str = DEFAULT_PLATFORM
    ) -> PointsChange:
        """增加积分（超过上限时截断）。"""
        key = self.resolve_key(user_id, platform)
        value = self._validate_amount(amount)
        return await self._apply(key, value, "add")

    async def reduce_points(
        self, user_id: str | int, amount: int, platform: str = DEFAULT_PLATFORM
    ) -> PointsChange:
        """减少积分（最低扣到 0）。"""
        key = self.resolve_key(user_id, platform)
        value = self._validate_amount(amount)
        return await self._apply(key, value, "reduce")

    async def set_points(
        self, user_id: str | int, amount: int, platform: str = DEFAULT_PLATFORM
    ) -> PointsChange:
        """直接把积分设置为指定值。"""
        key = self.resolve_key(user_id, platform)
        value = self._validate_amount(amount)
        return await self._apply(key, value, "set")

    async def _apply(self, key: str, amount: int, action: str) -> PointsChange:
        async with self._store.transaction() as data:
            user = user_record(data, key)
            before = int(user["points"])
            if action == "add":
                after = min(before + amount, self._max_points)
            elif action == "reduce":
                after = max(0, before - amount)
            else:
                after = amount
            user["points"] = after
        return PointsChange(
            key=key,
            action=action,
            requested=amount,
            before=before,
            after=after,
        )
