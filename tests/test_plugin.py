"""回声洞插件单元测试（不依赖 AstrBot 本体）。

运行方式：

    python tests/test_plugin.py -v
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import logging
import shutil
import sys
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))

import stub_astrbot

stub_astrbot.install()
logging.getLogger("astrbot-test").setLevel(logging.CRITICAL)

PLUGIN_DIR = Path(__file__).resolve().parents[1]
ADMIN_UMO = "aiocqhttp:FriendMessage:90000"
PRIVATE_UMO = "aiocqhttp:FriendMessage:10001"
GROUP_UMO = "aiocqhttp:GroupMessage:55555"

DEFAULT_CONFIG = {
    "admin_qq": "90000",
    "admin_group": "",
    "checkin_points": 100,
    "submit_cost": 10,
    "min_length": 3,
    "max_length": 30,
    "max_nickname_length": 12,
    "page_size": 5,
    "notify_submitter": True,
    "timezone": "Asia/Shanghai",
}


def load_plugin_module():
    spec = importlib.util.spec_from_file_location(
        "echo_cave_main", PLUGIN_DIR / "main.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["echo_cave_main"] = module
    spec.loader.exec_module(module)
    return module


main = load_plugin_module()


class FakeResult:
    def __init__(self, text: str) -> None:
        self.text = text


class FakeEvent:
    def __init__(
        self,
        message_str: str,
        sender_id: str = "10001",
        sender_name: str = "小明",
        umo: str = PRIVATE_UMO,
        admin: bool = False,
    ) -> None:
        self.message_str = message_str
        self._sender_id = sender_id
        self._sender_name = sender_name
        self._umo = umo
        self._admin = admin
        self.role = "admin" if admin else "member"

    def get_sender_id(self) -> str:
        return self._sender_id

    def get_sender_name(self) -> str:
        return self._sender_name

    def get_platform_name(self) -> str:
        return "aiocqhttp"

    def get_platform_id(self) -> str:
        return "aiocqhttp"

    def get_group_id(self) -> str:
        return self._umo.split(":", 2)[2] if "GroupMessage" in self._umo else ""

    @property
    def unified_msg_origin(self) -> str:
        return self._umo

    def is_admin(self) -> bool:
        return self._admin

    def plain_result(self, text: str) -> FakeResult:
        return FakeResult(text)


class FakeMeta:
    def __init__(self, platform_id: str = "aiocqhttp", name: str = "aiocqhttp"):
        self.id = platform_id
        self.name = name


class FakePlatform:
    def __init__(self, platform_id: str = "aiocqhttp", name: str = "aiocqhttp"):
        self._meta = FakeMeta(platform_id, name)

    def meta(self) -> FakeMeta:
        return self._meta


class FakePlatformManager:
    def __init__(self, instances=None):
        self._instances = instances if instances is not None else [FakePlatform()]

    def get_insts(self):
        return list(self._instances)

    @property
    def platform_insts(self):
        return self.get_insts()


class FakeContext:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.config = {"wake_prefix": ["/"]}
        self.platform_manager = FakePlatformManager()
        self.registered: dict[str, object] = {}

    async def send_message(self, umo, message_chain) -> bool:
        text = "".join(part.get("text", "") for part in message_chain.chain)
        self.sent.append((umo, text))
        return True

    def get_config(self) -> dict:
        return self.config

    def get_registered_star(self, name: str):
        return self.registered.get(name)


class EchoCaveTestCase(unittest.IsolatedAsyncioTestCase):
    TMP_ROOT = Path(__file__).resolve().parent / ".tmp"

    def setUp(self) -> None:
        # 每个用例独立的数据目录，避免用例之间互相污染。
        # 注意：手动建目录而不使用 tempfile.mkdtemp，因为后者在部分 Windows
        # 受限环境下会生成仅属主可访问的 ACL，导致后续读写被拒绝。
        self.TMP_ROOT.mkdir(parents=True, exist_ok=True)
        self._tmpdir = self.TMP_ROOT / f"case-{uuid.uuid4().hex[:8]}"
        self._tmpdir.mkdir()
        self._data_dir = (
            self._tmpdir / "data" / "plugin_data" / "astrbot_plugin_echo_cave"
        )
        self._old_resolver = main._resolve_data_dir
        main._resolve_data_dir = lambda: self._data_dir
        self.context = FakeContext()
        self.plugin = self.new_plugin()

    def tearDown(self) -> None:
        main._resolve_data_dir = self._old_resolver
        shutil.rmtree(self._tmpdir, ignore_errors=True)
        # 全部用例跑完后顺手清掉空的临时根目录
        with contextlib.suppress(OSError):
            self.TMP_ROOT.rmdir()

    # ------------------------------------------------------------------
    # 测试辅助
    # ------------------------------------------------------------------
    def new_plugin(self, **overrides):
        config = dict(DEFAULT_CONFIG)
        config.update(overrides)
        return main.EchoCavePlugin(self.context, config)

    @property
    def data_file(self) -> Path:
        return self._data_dir / "echo_cave.json"

    def read_data(self) -> dict:
        return json.loads(self.data_file.read_text(encoding="utf-8"))

    async def run_command(self, handler, event) -> list[str]:
        results = []
        async for item in handler(event):
            results.append(item.text)
        return results

    def event(self, text: str, **kwargs) -> FakeEvent:
        kwargs.setdefault("message_str", text)
        return FakeEvent(**kwargs)

    def admin_event(self, text: str) -> FakeEvent:
        return self.event(
            text, sender_id="90000", sender_name="管理员", umo=ADMIN_UMO, admin=True
        )

    async def checkin(self, event=None):
        return await self.run_command(
            self.plugin.cmd_checkin, event or self.event("签到")
        )

    async def submit(self, content: str, event=None):
        return await self.run_command(
            self.plugin.cmd_submit, event or self.event(f"回声投稿 {content}")
        )

    async def submit_public(self, payload: str, event=None):
        return await self.run_command(
            self.plugin.cmd_submit_public,
            event or self.event(f"公开投稿 {payload}"),
        )

    # ------------------------------------------------------------------
    # 签到与积分
    # ------------------------------------------------------------------
    async def test_checkin_awards_points(self):
        texts = await self.checkin()
        self.assertIn("签到成功", texts[0])
        self.assertIn("当前积分：100", texts[0])
        self.assertIn("连续签到：1 天", texts[0])

    async def test_checkin_only_once_per_day(self):
        await self.checkin()
        texts = await self.checkin()
        self.assertIn("今天已经签到过啦", texts[0])
        self.assertIn("当前积分：100", texts[0])
        self.assertEqual(self.read_data()["users"]["aiocqhttp:10001"]["points"], 100)

    async def test_checkin_is_per_user(self):
        await self.checkin(self.event("签到", sender_id="10001"))
        await self.checkin(
            self.event("签到", sender_id="10002", umo="aiocqhttp:FriendMessage:10002")
        )
        data = self.read_data()
        self.assertEqual(data["users"]["aiocqhttp:10001"]["points"], 100)
        self.assertEqual(data["users"]["aiocqhttp:10002"]["points"], 100)

    async def test_points_shared_across_private_and_group(self):
        await self.checkin(self.event("签到", umo=PRIVATE_UMO))
        texts = await self.run_command(
            self.plugin.cmd_points, self.event("积分", umo=GROUP_UMO)
        )
        self.assertIn("我的积分：100", texts[0])
        # 同一天在另一个会话里也不能重复签到
        texts = await self.checkin(self.event("签到", umo=GROUP_UMO))
        self.assertIn("今天已经签到过啦", texts[0])

    # ------------------------------------------------------------------
    # 投稿校验
    # ------------------------------------------------------------------
    async def test_submit_requires_enough_points(self):
        texts = await self.submit("我还没有积分呢")
        self.assertIn("积分不足", texts[0])
        self.assertEqual(self.context.sent, [])
        data = self.read_data()
        self.assertEqual(data["echoes"], {})
        self.assertEqual(data["users"]["aiocqhttp:10001"]["points"], 0)

    async def test_submit_rejects_too_short_content(self):
        await self.checkin()
        texts = await self.submit("短")
        self.assertIn("内容太短啦", texts[0])
        self.assertEqual(self.context.sent, [])
        self.assertEqual(self.read_data()["users"]["aiocqhttp:10001"]["points"], 100)

    async def test_submit_rejects_too_long_content(self):
        await self.checkin()
        texts = await self.submit("长" * 31)
        self.assertIn("内容太长啦", texts[0])
        self.assertIn("1 字", texts[0])
        self.assertEqual(self.context.sent, [])
        self.assertEqual(self.read_data()["users"]["aiocqhttp:10001"]["points"], 100)

    async def test_submit_without_admin_targets(self):
        plugin = self.new_plugin(admin_qq="", admin_group="")
        texts = await self.run_command(
            plugin.cmd_submit, self.event("回声投稿 没有审核目标的投稿")
        )
        self.assertIn("还没有配置「审核 QQ」或「审核群」", texts[0])
        self.assertFalse(self.data_file.exists())

    async def test_submit_with_invalid_admin_target(self):
        plugin = self.new_plugin(admin_qq="不是数字", admin_group="")
        texts = await self.run_command(
            plugin.cmd_submit, self.event("回声投稿 审核配置有误的投稿")
        )
        self.assertIn("配置有误", texts[0])
        self.assertFalse(self.data_file.exists())

    async def test_submit_without_content_shows_usage(self):
        texts = await self.submit("")
        self.assertIn("用法", texts[0])

    async def test_zero_width_and_control_chars_removed(self):
        await self.checkin()
        await self.submit("\u200b你好\u200b，回声洞\x07")
        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["content"], "你好，回声洞")

    async def test_multiline_content_preserved(self):
        await self.checkin()
        await self.submit("第一行\n第二行")
        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["content"], "第一行\n第二行")

    async def test_admin_targets_qq_and_group(self):
        plugin = self.new_plugin(admin_qq="90000", admin_group="77777")
        await self.run_command(plugin.cmd_checkin, self.event("签到"))
        texts = await self.run_command(
            plugin.cmd_submit, self.event("回声投稿 同时发给私聊和群")
        )
        self.assertIn("投稿成功", texts[0])
        targets = [item[0] for item in self.context.sent]
        self.assertEqual(
            targets,
            [
                "aiocqhttp:FriendMessage:90000",
                "aiocqhttp:GroupMessage:77777",
            ],
        )

    # ------------------------------------------------------------------
    # 公开投稿
    # ------------------------------------------------------------------
    async def test_public_submit_uses_sender_nickname(self):
        await self.checkin()
        texts = await self.submit_public("公开投稿默认昵称")
        self.assertIn("投稿成功", texts[0])
        self.assertIn("公开（小明）", texts[0])

        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["mode"], "public")
        self.assertEqual(echo["nickname"], "小明")

        card = self.context.sent[0][1]
        self.assertIn("方式：公开（昵称：小明）", card)

    async def test_public_submit_custom_nickname_with_bar(self):
        await self.checkin()
        await self.submit_public("今天天气真好 | 小可爱")
        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["content"], "今天天气真好")
        self.assertEqual(echo["nickname"], "小可爱")

    async def test_public_submit_custom_nickname_with_nickname_line(self):
        await self.checkin()
        await self.submit_public("第一行内容\n第二行内容\n昵称：夜莺")
        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["content"], "第一行内容\n第二行内容")
        self.assertEqual(echo["nickname"], "夜莺")

    async def test_public_nickname_sanitized(self):
        await self.checkin()
        await self.submit_public("内容够长了吧 |  小\u200b可爱  ")
        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["nickname"], "小可爱")

    async def test_public_nickname_too_long_rejected(self):
        await self.checkin()
        texts = await self.submit_public("够长的内容 | " + "昵" * 13)
        self.assertIn("昵称太长啦", texts[0])
        self.assertEqual(self.context.sent, [])
        self.assertEqual(self.read_data()["users"]["aiocqhttp:10001"]["points"], 100)

    async def test_public_echo_drawn_with_nickname(self):
        await self.checkin()
        await self.submit_public("公开的回声内容 | 小可爱")
        await self.run_command(
            self.plugin.cmd_review, self.admin_event("回声审核 通过 1")
        )
        texts = await self.run_command(self.plugin.cmd_random, self.event("回声"))
        self.assertIn("公开的回声内容", texts[0])
        self.assertIn("—— 小可爱", texts[0])
        self.assertNotIn("匿名", texts[0])

    async def test_anonymous_echo_drawn_without_nickname(self):
        await self.checkin()
        await self.submit("匿名的回声内容")
        await self.run_command(
            self.plugin.cmd_review, self.admin_event("回声审核 通过 1")
        )
        texts = await self.run_command(self.plugin.cmd_random, self.event("回声"))
        self.assertIn("—— 匿名", texts[0])
        self.assertNotIn("小明", texts[0])

    async def test_my_list_shows_mode_labels(self):
        await self.checkin()
        await self.submit("匿名的一条投稿")
        await self.submit_public("公开的一条投稿 | 小可爱")
        texts = await self.run_command(self.plugin.cmd_mine, self.event("我的回声"))
        self.assertIn("[匿名]", texts[0])
        self.assertIn("[公开·小可爱]", texts[0])

    # ------------------------------------------------------------------
    # 投稿 -> 审核 -> 回声洞
    # ------------------------------------------------------------------
    async def test_submit_sends_review_message(self):
        await self.checkin()
        texts = await self.submit("今天也要开心呀")
        self.assertIn("投稿成功", texts[0])
        self.assertIn("#1", texts[0])
        self.assertIn("当前积分：90", texts[0])

        self.assertEqual(len(self.context.sent), 1)
        umo, text = self.context.sent[0]
        self.assertEqual(umo, ADMIN_UMO)
        self.assertIn("今天也要开心呀", text)
        self.assertIn("回声审核 通过 1", text)
        self.assertIn("回声审核 拒绝 1", text)
        self.assertIn("字数：7/30", text)

        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["status"], "pending")
        self.assertEqual(echo["author_key"], "aiocqhttp:10001")

    async def test_random_is_empty_before_approval(self):
        await self.checkin()
        await self.submit("等待审核的回声")
        texts = await self.run_command(self.plugin.cmd_random, self.event("回声"))
        self.assertIn("还空空的", texts[0])

    async def test_admin_approve_then_random_returns_echo(self):
        await self.checkin()
        await self.submit("今天也要开心呀")

        texts = await self.run_command(
            self.plugin.cmd_review, self.admin_event("回声审核 通过 1")
        )
        self.assertIn("已通过 #1", texts[0])

        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["status"], "approved")
        self.assertTrue(echo["reviewed_at"])
        self.assertIn("90000", echo["reviewed_by"])

        # 投稿人收到审核结果通知
        notify = [item for item in self.context.sent if item[0] == PRIVATE_UMO]
        self.assertEqual(len(notify), 1)
        self.assertIn("已通过审核", notify[0][1])

        texts = await self.run_command(self.plugin.cmd_random, self.event("回声"))
        self.assertIn("今天也要开心呀", texts[0])
        self.assertIn("回声洞 #1", texts[0])
        self.assertNotIn("小明", texts[0])  # 回声洞展示为匿名

    async def test_admin_reject_excludes_echo_and_notifies_reason(self):
        await self.checkin()
        await self.submit("不太合适的投稿")

        texts = await self.run_command(
            self.plugin.cmd_review,
            self.admin_event("回声审核 拒绝 1 内容不符合要求"),
        )
        self.assertIn("已拒绝 #1", texts[0])
        self.assertIn("内容不符合要求", texts[0])

        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["status"], "rejected")
        self.assertEqual(echo["reject_reason"], "内容不符合要求")

        texts = await self.run_command(self.plugin.cmd_random, self.event("回声"))
        self.assertIn("还空空的", texts[0])

        notify = [item for item in self.context.sent if item[0] == PRIVATE_UMO]
        self.assertIn("未通过审核", notify[-1][1])
        self.assertIn("内容不符合要求", notify[-1][1])

    async def test_review_supports_id_first_order(self):
        await self.checkin()
        await self.submit("换个顺序审核")
        texts = await self.run_command(
            self.plugin.cmd_review, self.admin_event("回声审核 1 通过")
        )
        self.assertIn("已通过 #1", texts[0])

    async def test_review_unknown_id(self):
        texts = await self.run_command(
            self.plugin.cmd_review, self.admin_event("回声审核 通过 99")
        )
        self.assertIn("没有找到编号为 #99", texts[0])

    async def test_review_invalid_usage(self):
        texts = await self.run_command(
            self.plugin.cmd_review, self.admin_event("回声审核")
        )
        self.assertIn("用法", texts[0])

    async def test_review_approve_twice_is_rejected(self):
        await self.checkin()
        await self.submit("重复审核测试")
        await self.run_command(
            self.plugin.cmd_review, self.admin_event("回声审核 通过 1")
        )
        texts = await self.run_command(
            self.plugin.cmd_review, self.admin_event("回声审核 通过 1")
        )
        self.assertIn("已经是「已通过」状态", texts[0])

    # ------------------------------------------------------------------
    # 查询与删除
    # ------------------------------------------------------------------
    async def test_my_list_shows_status(self):
        await self.checkin()
        await self.submit("我的第一条回声")
        texts = await self.run_command(self.plugin.cmd_mine, self.event("我的回声"))
        self.assertIn("我的回声洞投稿（共 1 条", texts[0])
        self.assertIn("#1 [待审核]", texts[0])
        self.assertIn("我的第一条回声", texts[0])

    async def test_my_list_empty(self):
        texts = await self.run_command(self.plugin.cmd_mine, self.event("我的回声"))
        self.assertIn("还没有投稿过回声洞", texts[0])

    async def test_delete_own_echo(self):
        await self.checkin()
        await self.submit("准备删除的回声")
        texts = await self.run_command(self.plugin.cmd_delete, self.event("删除回声 1"))
        self.assertIn("已删除回声洞 #1", texts[0])
        self.assertEqual(self.read_data()["echoes"], {})
        texts = await self.run_command(self.plugin.cmd_random, self.event("回声"))
        self.assertIn("还空空的", texts[0])

    async def test_delete_others_echo_denied(self):
        await self.checkin()
        await self.submit("别人的回声")
        intruder = self.event(
            "删除回声 1", sender_id="10002", umo="aiocqhttp:FriendMessage:10002"
        )
        texts = await self.run_command(self.plugin.cmd_delete, intruder)
        self.assertIn("不是你投稿的", texts[0])
        self.assertIn("1", self.read_data()["echoes"])

    async def test_admin_can_delete_others_echo(self):
        await self.checkin()
        await self.submit("管理员要删的回声")
        texts = await self.run_command(
            self.plugin.cmd_delete, self.admin_event("删除回声 1")
        )
        self.assertIn("管理员操作", texts[0])
        self.assertEqual(self.read_data()["echoes"], {})

    async def test_delete_unknown_id(self):
        texts = await self.run_command(
            self.plugin.cmd_delete, self.event("删除回声 42")
        )
        self.assertIn("没有找到编号为 #42", texts[0])

    async def test_admin_list_filters_and_paging(self):
        await self.checkin(self.event("签到", sender_id="10001"))
        await self.submit("第一条待审核", self.event("回声投稿 第一条待审核"))
        await self.checkin(
            self.event("签到", sender_id="10002", umo="aiocqhttp:FriendMessage:10002")
        )
        await self.submit(
            "第二条待审核",
            self.event(
                "回声投稿 第二条待审核",
                sender_id="10002",
                umo="aiocqhttp:FriendMessage:10002",
            ),
        )
        await self.run_command(
            self.plugin.cmd_review, self.admin_event("回声审核 通过 1")
        )

        texts = await self.run_command(
            self.plugin.cmd_admin_list, self.admin_event("回声管理 全部")
        )
        self.assertIn("共 2 条", texts[0])
        self.assertIn("#1 [已通过]", texts[0])
        self.assertIn("#2 [待审核]", texts[0])

        texts = await self.run_command(
            self.plugin.cmd_admin_list, self.admin_event("回声管理 待审核")
        )
        self.assertIn("共 1 条", texts[0])
        self.assertNotIn("#1 [已通过]", texts[0])

        texts = await self.run_command(
            self.plugin.cmd_admin_list, self.admin_event("回声管理 已拒绝")
        )
        self.assertIn("暂时没有投稿", texts[0])

    # ------------------------------------------------------------------
    # 管理：调整积分
    # ------------------------------------------------------------------
    async def test_admin_add_points_to_self(self):
        await self.checkin(self.admin_event("签到"))
        texts = await self.run_command(
            self.plugin.cmd_points_add, self.admin_event("积分增加 50")
        )
        self.assertIn("已为「你」增加 50 积分", texts[0])
        self.assertIn("100 → 150", texts[0])
        self.assertEqual(self.read_data()["users"]["aiocqhttp:90000"]["points"], 150)

    async def test_admin_add_points_to_other_qq(self):
        texts = await self.run_command(
            self.plugin.cmd_points_add, self.admin_event("积分增加 30 10002")
        )
        self.assertIn("已为「QQ 10002」增加 30 积分", texts[0])
        self.assertIn("0 → 30", texts[0])
        self.assertEqual(self.read_data()["users"]["aiocqhttp:10002"]["points"], 30)

        texts = await self.run_command(
            self.plugin.cmd_points,
            self.event("积分", sender_id="10002", umo="aiocqhttp:FriendMessage:10002"),
        )
        self.assertIn("我的积分：30", texts[0])

    async def test_admin_reduce_points_not_below_zero(self):
        await self.run_command(
            self.plugin.cmd_points_set, self.admin_event("积分设置 10 10002")
        )
        texts = await self.run_command(
            self.plugin.cmd_points_reduce, self.admin_event("积分减少 50 10002")
        )
        self.assertIn("10 → 0", texts[0])
        self.assertEqual(self.read_data()["users"]["aiocqhttp:10002"]["points"], 0)

    async def test_admin_set_points_overwrites(self):
        await self.run_command(
            self.plugin.cmd_points_set, self.admin_event("积分设置 88 10002")
        )
        self.assertEqual(self.read_data()["users"]["aiocqhttp:10002"]["points"], 88)

        texts = await self.run_command(
            self.plugin.cmd_points_set, self.admin_event("积分设置 0 10002")
        )
        self.assertIn("88 → 0", texts[0])
        self.assertEqual(self.read_data()["users"]["aiocqhttp:10002"]["points"], 0)

    async def test_admin_points_accept_full_key_form(self):
        texts = await self.run_command(
            self.plugin.cmd_points_add,
            self.admin_event("积分增加 20 aiocqhttp:10003"),
        )
        self.assertIn("已为「QQ 10003」增加 20 积分", texts[0])
        self.assertEqual(self.read_data()["users"]["aiocqhttp:10003"]["points"], 20)

    async def test_admin_points_accept_at_prefix(self):
        await self.run_command(
            self.plugin.cmd_points_add, self.admin_event("积分增加 5 @10004")
        )
        self.assertEqual(self.read_data()["users"]["aiocqhttp:10004"]["points"], 5)

    async def test_admin_points_capped_at_max(self):
        await self.run_command(
            self.plugin.cmd_points_set,
            self.admin_event(f"积分设置 {main.MAX_USER_POINTS} 10005"),
        )
        texts = await self.run_command(
            self.plugin.cmd_points_add, self.admin_event("积分增加 10 10005")
        )
        self.assertIn("积分上限", texts[0])
        self.assertEqual(
            self.read_data()["users"]["aiocqhttp:10005"]["points"],
            main.MAX_USER_POINTS,
        )

    async def test_admin_points_requires_admin(self):
        texts = await self.run_command(
            self.plugin.cmd_points_add, self.event("积分增加 50 10002")
        )
        self.assertIn("只有管理员", texts[0])
        self.assertFalse(self.data_file.exists())

    async def test_admin_points_invalid_amount(self):
        texts = await self.run_command(
            self.plugin.cmd_points_add, self.admin_event("积分增加 abc")
        )
        self.assertIn("用法", texts[0])

        texts = await self.run_command(
            self.plugin.cmd_points_add, self.admin_event("积分增加 99999999")
        )
        self.assertIn("数量不能超过", texts[0])

        texts = await self.run_command(
            self.plugin.cmd_points_add, self.admin_event("积分增加")
        )
        self.assertIn("用法", texts[0])

    async def test_admin_points_invalid_target(self):
        texts = await self.run_command(
            self.plugin.cmd_points_add, self.admin_event("积分增加 10 aiocqhttp:")
        )
        self.assertIn("QQ 号格式不正确", texts[0])

    # ------------------------------------------------------------------
    # 对外积分接口
    # ------------------------------------------------------------------
    async def test_points_api_is_exposed(self):
        api = self.plugin.points_api
        self.assertIsInstance(api, main.EchoCavePointsAPI)
        self.assertEqual(api.API_VERSION, main.EchoCavePointsAPI.API_VERSION)
        self.assertEqual(await api.get_points("10001"), 0)

    async def test_points_api_add_and_read(self):
        api = self.plugin.points_api
        change = await api.add_points("10001", 50)
        self.assertEqual((change.before, change.after, change.delta), (0, 50, 50))
        self.assertEqual(await api.get_points("10001"), 50)

        texts = await self.run_command(self.plugin.cmd_points, self.event("积分"))
        self.assertIn("我的积分：50", texts[0])

    async def test_points_api_reduce_and_floor(self):
        api = self.plugin.points_api
        await api.set_points("10001", 10)
        change = await api.reduce_points("10001", 50)
        self.assertEqual(change.after, 0)
        self.assertEqual(await api.get_points("10001"), 0)

    async def test_points_api_profile_after_checkin(self):
        await self.checkin()
        profile = await self.plugin.points_api.get_profile("10001")
        self.assertEqual(profile["points"], 100)
        self.assertEqual(profile["streak"], 1)
        self.assertTrue(profile["checked_in_today"])

    async def test_points_api_full_key_and_platform(self):
        api = self.plugin.points_api
        change = await api.add_points("aiocqhttp:10002", 5)
        self.assertEqual(change.key, "aiocqhttp:10002")
        self.assertEqual(await api.get_points("10002"), 5)
        profile = await api.get_profile("10002")
        self.assertEqual(profile["platform"], "aiocqhttp")
        self.assertEqual(profile["user_id"], "10002")

    async def test_points_api_leaderboard(self):
        api = self.plugin.points_api
        await api.set_points("10001", 30)
        await api.set_points("10002", 80)
        await api.set_points("10003", 0)

        rows = await api.get_leaderboard(limit=10)
        self.assertEqual([row["user_id"] for row in rows], ["10002", "10001"])
        self.assertEqual(rows[0]["points"], 80)

        filtered = await api.get_leaderboard(platform="aiocqhttp")
        self.assertEqual(len(filtered), 2)

    async def test_points_api_invalid_input(self):
        api = self.plugin.points_api
        with self.assertRaises(main.PointsAPIError):
            await api.add_points("", 1)
        with self.assertRaises(main.PointsAPIError):
            await api.add_points("10001", -1)
        with self.assertRaises(main.PointsAPIError):
            await api.add_points("10001", main.MAX_USER_POINTS + 1)
        with self.assertRaises(main.PointsAPIError):
            await api.add_points("10001", 1, platform="a:b")
        with self.assertRaises(main.PointsAPIError):
            await api.get_points("bad id")

    async def test_points_api_caps_add(self):
        api = self.plugin.points_api
        await api.set_points("10001", main.MAX_USER_POINTS - 1)
        change = await api.add_points("10001", 10)
        self.assertEqual(change.after, main.MAX_USER_POINTS)
        self.assertEqual(change.delta, 1)

    async def test_admin_command_uses_points_api(self):
        await self.run_command(
            self.plugin.cmd_points_add, self.admin_event("积分增加 7 10002")
        )
        self.assertEqual(await self.plugin.points_api.get_points("10002"), 7)

    async def test_get_points_api_helper(self):
        self.context.registered["astrbot_plugin_echo_cave"] = SimpleNamespace(
            activated=True, star_cls=self.plugin
        )
        self.assertIs(main.get_points_api(self.context), self.plugin.points_api)

    async def test_get_points_api_helper_returns_none(self):
        self.assertIsNone(main.get_points_api(self.context))

        self.context.registered["astrbot_plugin_echo_cave"] = SimpleNamespace(
            activated=False, star_cls=self.plugin
        )
        self.assertIsNone(main.get_points_api(self.context))

        self.context.registered["astrbot_plugin_echo_cave"] = SimpleNamespace(
            activated=True, star_cls=None
        )
        self.assertIsNone(main.get_points_api(self.context))

    # ------------------------------------------------------------------
    # 持久化与容错
    # ------------------------------------------------------------------
    async def test_data_persists_across_plugin_instances(self):
        await self.checkin()
        await self.submit("跨实例读取的回声")

        other = self.new_plugin()
        texts = await self.run_command(other.cmd_points, self.event("积分"))
        self.assertIn("我的积分：90", texts[0])

        await self.run_command(other.cmd_review, self.admin_event("回声审核 通过 1"))
        texts = await self.run_command(self.new_plugin().cmd_random, self.event("回声"))
        self.assertIn("跨实例读取的回声", texts[0])

    async def test_corrupt_data_file_is_quarantined(self):
        self.data_file.parent.mkdir(parents=True, exist_ok=True)
        self.data_file.write_text("{ 这不是合法 JSON", encoding="utf-8")

        texts = await self.run_command(self.plugin.cmd_random, self.event("回声"))
        self.assertIn("还空空的", texts[0])

        broken = list(self.data_file.parent.glob("echo_cave.json.broken-*"))
        self.assertEqual(len(broken), 1)

        await self.checkin()
        self.assertEqual(self.read_data()["users"]["aiocqhttp:10001"]["points"], 100)

    async def test_points_and_help_commands(self):
        texts = await self.run_command(self.plugin.cmd_help, self.event("回声帮助"))
        self.assertIn("回声投稿", texts[0])
        self.assertIn("回声审核", texts[0])
        self.assertIn("积分增加", texts[0])

        texts = await self.run_command(self.plugin.cmd_points, self.event("积分"))
        self.assertIn("未签到", texts[0])

    async def test_point_not_charged_when_review_message_fails(self):
        class FailingContext(FakeContext):
            async def send_message(self, umo, message_chain) -> bool:
                raise RuntimeError("平台不可用")

        failing = FailingContext()
        plugin = main.EchoCavePlugin(failing, dict(DEFAULT_CONFIG))
        await self.run_command(plugin.cmd_checkin, self.event("签到"))
        texts = await self.run_command(
            plugin.cmd_submit, self.event("回声投稿 通道异常时也要保存")
        )
        self.assertIn("投稿成功", texts[0])
        self.assertIn("暂时未能通知到审核目标", texts[0])
        # 数据仍然保存，管理员可以事后用「回声管理」查看
        self.assertEqual(self.read_data()["echoes"]["1"]["status"], "pending")


if __name__ == "__main__":
    unittest.main(verbosity=2)
