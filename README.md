# 回声洞（astrbot_plugin_echo_cave）

一个给 AstrBot 用的「回声洞」插件：每天签到攒积分，攒够了就投稿，管理员审核通过后进入回声洞，任何人都能随机抽一条。

> 仓库：<https://github.com/zcz712/astrbot_plugin_echo_cave> ｜ 当前版本：v1.4.2 ｜ 作者：涨伥子（[@zcz712](https://github.com/zcz712)） ｜ 许可：MIT

- 每日签到领积分（同一自然日只能签一次，按配置时区判定）
- 积分达到设定值后才能投稿，投稿成功后扣除积分
- 两种投稿方式：**匿名投稿**（`回声投稿`）与 **公开昵称投稿**（`公开投稿`）
- 公开投稿展示昵称，可在消息末尾自定义，不填则使用原昵称
- 投稿有字数下限/上限，昵称也有长度上限，超出直接拒绝且不扣积分
- 投稿自动发送到配置的 **审核 QQ 号** 和/或 **审核群号**，由管理员审核
- 审核通过后进入回声洞；审核结果会通知投稿人
- 任何人可用指令随机抽取一条已通过的回声
- 用户可以查询、删除自己的投稿；管理员可以查询、删除全部投稿
- 管理员可以加、减或设置指定 QQ 号的积分（不填 QQ 号默认操作自己）
- 对外提供积分接口 `EchoCavePointsAPI`，其他插件可查询、增减、设置积分

## 安装

任选一种方式：

**1. 插件市场（上架后）**

在 AstrBot WebUI 的「插件」页打开插件市场，搜索「回声洞」安装即可。

**2. 源码 / Git**

```bash
cd AstrBot/data/plugins
git clone https://github.com/zcz712/astrbot_plugin_echo_cave.git
```

**3. 压缩包或手动复制**

把整个 `astrbot_plugin_echo_cave` 目录放到 AstrBot 的 `data/plugins/` 下。

安装完成后重启 AstrBot，或在 WebUI 的「插件」页重载插件，
打开插件配置并至少填写 **审核 QQ 号** 或 **审核群号** 中的一个。

> 插件只依赖 Python 标准库；Windows 上额外安装 `tzdata`（`requirements.txt` 已声明），
> 这样 `timezone = Asia/Shanghai` 之类的 IANA 时区名才能生效。

## 配置

| 配置项 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `admin_qq` | string | 空 | 审核 QQ 号（私聊发送），纯数字；留空则不私聊发送 |
| `admin_group` | string | 空 | 审核群号，纯数字；留空则不群发发送 |
| `checkin_points` | int | `10` | 每日签到获得的积分 |
| `submit_cost` | int | `30` | 投稿消耗的积分（也是投稿门槛） |
| `min_length` | int | `1` | 投稿最少字数 |
| `max_length` | int | `200` | 投稿最多字数（按字符数，中文一个字算一个） |
| `max_nickname_length` | int | `12` | 公开投稿自定义昵称最多字数 |
| `page_size` | int | `5` | 查询列表每页条数（最大 20） |
| `notify_submitter` | bool | `true` | 审核结果是否主动通知投稿人 |
| `timezone` | string | 空 | 签到判定时区，IANA 名称；空则用服务器系统时区 |

审核目标说明：

- `admin_qq` 与 `admin_group` 是**两个独立参数**，只填一个也可以，两个都填就同时发送。
- 只接受纯数字；填成别的内容会被忽略，投稿时会提示「配置有误」。
- 目标会话由插件按 OneBot 平台自动拼成 `平台ID:FriendMessage:QQ号` /
  `平台ID:GroupMessage:群号` 再发送；同时运行多个 OneBot 账号时使用第一个实例。

## 投稿方式

### 匿名投稿

```text
/回声投稿 今天也要开心呀
```

进入回声洞后展示为：

```text
📜 回声洞 #1
今天也要开心呀
—— 匿名
```

### 公开投稿

```text
/公开投稿 今天也要开心呀
```

不写昵称时使用发送者的群昵称/昵称：

```text
📜 回声洞 #2
今天也要开心呀
—— 小明
```

想自定义昵称，有两种写法（任选其一）：

```text
/公开投稿 今天也要开心呀 | 小可爱

/公开投稿 今天也要开心呀
昵称：小可爱
```

展示效果：

```text
📜 回声洞 #2
今天也要开心呀
—— 小可爱
```

规则：

- 昵称最多 `max_nickname_length` 字（默认 12），超长会拒绝投稿且不扣积分。
- 昵称会自动清理零宽字符、换行与多余空白。
- 正文里如果本身含 `|`，建议改用「最后一行写 `昵称：`」的写法，避免被误判。
- 两种投稿走同一套积分与审核流程。

## 指令

| 指令 | 权限 | 说明 |
| --- | --- | --- |
| `/签到`（`/打卡`） | 所有人 | 每日签到领积分 |
| `/积分`（`/我的积分`） | 所有人 | 查看积分、投稿消耗、今日签到状态 |
| `/回声投稿 内容`（`/投稿回声`） | 所有人 | 匿名投稿，先进入审核 |
| `/公开投稿 内容 [\| 昵称]`（`/公开回声`） | 所有人 | 公开昵称投稿，先进入审核 |
| `/回声`（`/随机回声`） | 所有人 | 随机抽取一条已通过的回声 |
| `/我的回声 [页码]`（`/我的投稿`） | 所有人 | 查询自己的投稿与审核状态 |
| `/删除回声 编号` | 投稿人 / 管理员 | 删除自己的投稿；管理员可删任意投稿 |
| `/回声审核 通过\|拒绝 编号 [理由]` | 管理员 | 审核投稿，支持「编号 通过」的写法 |
| `/回声管理 [全部\|待审核\|已通过\|已拒绝] [页码]` | 管理员 | 查询全部投稿 |
| `/积分增加 数量 [QQ号]` | 管理员 | 给指定 QQ 号增加积分，不填 QQ 号则给自己 |
| `/积分减少 数量 [QQ号]` | 管理员 | 给指定 QQ 号减少积分（最低扣到 0） |
| `/积分设置 数量 [QQ号]` | 管理员 | 把指定 QQ 号的积分直接设置为该值 |
| `/回声帮助` | 所有人 | 查看指令说明 |

说明：

- 群里需要 @机器人 或使用唤醒前缀（默认 `/`）；私聊一般可以直接发指令，取决于 AstrBot 的 `friend_message_needs_wake_prefix` 配置。
- 指令前缀会跟随 AstrBot 的 `wake_prefix` 配置显示。
- 投稿支持多行内容（投递时会保留换行）。
- 审核不通过**不退还**积分；被拒绝的投稿不会进入回声洞。

## 审核流程

```text
用户 /回声投稿 内容            （匿名）
用户 /公开投稿 内容 | 昵称     （公开）
        │  扣积分、写入 pending，记录 mode 与 nickname
        ▼
审核 QQ 和/或审核群收到审核卡片
（卡片含：编号、方式、投稿人、来源、时间、字数、正文）
        │
        ├─ /回声审核 通过 12  →  status=approved，进入回声洞，通知投稿人
        └─ /回声审核 拒绝 12 理由 → status=rejected，通知投稿人（含理由）
```

如果审核目标暂时发送失败，投稿仍会保存为待审核状态，管理员可以用
`/回声管理 待审核` 事后查看并审核，不会丢稿。

## 管理员调整积分

管理员可以直接加、减或设置某个 QQ 号的积分（仅管理员可用，其他人发送只会得到权限不足的提示）：

```text
/积分增加 50            # 给自己加 50 分
/积分增加 50 123456789  # 给 QQ 123456789 加 50 分（没有记录会自动建档）
/积分减少 20 123456789  # 扣 20 分，最低扣到 0
/积分设置 0 123456789   # 直接清零
/积分设置 200 123456789 # 直接设为 200
```

说明：

- **不填 QQ 号时默认操作管理员自己**。
- QQ 号支持三种写法：纯号码 `123456789`、带 `@` 前缀 `@123456789`、
  完整用户键 `aiocqhttp:123456789`（多平台部署时用它区分平台）。
- 数量必须是 0-1000000 的整数；超出单用户积分上限（1000000）时会被截断并提示。
- 调整后回复会显示「原积分 → 新积分」，方便核对。
- 被调整的 QQ 号即使从未签到过也会自动创建积分记录，可以直接参与投稿。

## 对外积分接口（供其他插件调用）

插件把积分能力封装成 `EchoCavePointsAPI`（`echo_cave_points.py`），其他插件不用改源码、
也不用自己读写 JSON 文件。接口与插件指令共用同一个数据文件和同一把 `asyncio.Lock`，
调用方的增减会立即生效，不会和签到、投稿并发覆盖。

### 获取接口

通过 AstrBot 的插件注册表拿当前插件实例，再读取 `points_api`：

```python
meta = self.context.get_registered_star("astrbot_plugin_echo_cave")
api = meta.star_cls.points_api if meta and meta.star_cls else None
if api is None:
    # 插件未安装、未启用或加载失败
    return
```

也可以直接调用插件提供的辅助函数（需要能导入 `main` 模块）：

```python
from astrbot_plugin_echo_cave.main import get_points_api

api = get_points_api(self.context)
```

### 方法

| 方法 | 说明 |
| --- | --- |
| `await api.get_points(user_id, platform="aiocqhttp")` | 当前积分，没有记录时返回 `0` |
| `await api.get_profile(user_id, platform=...)` | 积分、最近签到日期、连续天数、总签到次数、今日是否已签到 |
| `await api.add_points(user_id, amount, platform=...)` | 增加积分，返回 `PointsChange`，超过上限会截断 |
| `await api.reduce_points(user_id, amount, platform=...)` | 减少积分，最低扣到 `0` |
| `await api.set_points(user_id, amount, platform=...)` | 直接把积分设置为指定值 |
| `await api.get_leaderboard(limit=10, platform=None)` | 排行榜（只含正积分），按积分从高到低排序 |

`PointsChange` 字段：`key`、`action`（`add`/`reduce`/`set`）、`requested`、`before`、
`after`、`delta`。

`user_id` 填 QQ 号即可，默认平台 `aiocqhttp`；也可以传完整键 `aiocqhttp:123456`，
或用 `platform` 参数指定其他平台。参数非法时抛 `PointsAPIError`（`ValueError` 子类），
不会写坏数据。

### 示例：别的插件签到后调用回声洞积分

```python
from astrbot.api.event import filter, AstrMessageEvent


@filter.command("打卡")
async def my_checkin(self, event: AstrMessageEvent):
    meta = self.context.get_registered_star("astrbot_plugin_echo_cave")
    api = meta.star_cls.points_api if meta and meta.star_cls else None
    if api is None:
        yield event.plain_result("回声洞插件未启用")
        return

    change = await api.add_points(event.get_sender_id(), 5)
    yield event.plain_result(f"积分 +5，当前 {change.after} 分")
```

### 注意事项

- **不要自己新建 `EchoCavePointsAPI`**：必须从插件实例上取，否则会拿到另一把锁，并发写入可能互相覆盖。
- 插件重载后旧接口对象会失效；建议每次用到时重新获取，或只在当前消息处理里缓存。
- 所有方法都是协程，需要在 `async def` 中 `await`。
- 接口版本为 `API_VERSION = 1`，后续只会做向后兼容的扩展。
- 若调用方需要“原子地扣积分并做别的事”，目前接口按单次操作加锁；跨插件事务请自行用业务标记规避重复执行。

## 数据存储

- 位置：`data/plugin_data/astrbot_plugin_echo_cave/echo_cave.json`
- 放在 `data` 目录而不是插件目录，插件更新/重装不会丢数据。
- 每条回声记录包含 `mode`（`anonymous`/`public`）与 `nickname`；
  旧版本数据缺少这两个字段时会自动按「匿名」补齐，不影响使用。
- 文件损坏时会被改名备份为 `echo_cave.json.broken-<时间戳>`，插件以空数据继续运行，
  不会因为一个坏文件导致所有指令崩溃。

## 为什么不会破坏缓存

这一点在本插件里体现在两个层面：

**1. 不会破坏模型服务端的提示词缓存**

插件只注册普通指令处理器（`@filter.command`）和权限过滤器，**没有**注册
`on_llm_request` 之类的钩子，也不会修改 `system_prompt`、
`extra_user_content_parts` 或对话上下文。指令回复通过 `yield event.plain_result(...)`
直接发出，不进入 LLM 请求链路。因此：

- 不会因为每轮追加动态内容而导致提示词前缀变化，进而击穿 prompt cache；
- 不会把回声洞数据塞进系统提示词，不会让历史对话的缓存前缀失效。

**2. 不会出现数据缓存不一致**

- 插件**不在内存中长期缓存**业务数据：每次查询/修改都从磁盘读取最新文件。
- 所有写操作经过 `asyncio.Lock` 串行化，避免并发写互相覆盖。
- 写入采用「临时文件 + `os.replace` 原子替换」：不会出现写到一半的 JSON，
  也不会出现「内存是新数据、磁盘是旧数据」的脏缓存。
- 没有使用 `functools.lru_cache`、模块级可变字典等需要手动失效的缓存。
- 唯一的实例级标记是「无效时区 / 无效审核号只提示一次」的日志去重，不参与业务数据。

## 测试

插件自带一套无需 AstrBot 本体的单元测试（用最小桩替换 `astrbot.api`）：

```bash
cd astrbot_plugin_echo_cave
python tests/test_plugin.py -v
```

覆盖：签到（重复签到、多用户、跨会话共享）、投稿门槛、字数上下限、控制字符清理、
多行内容、匿名/公开两种投稿（默认昵称、`|` 自定义昵称、`昵称：` 行、昵称清洗与超长）、
审核通过/拒绝、重复审核、随机抽取（匿名/公开展示）、我的投稿方式标签、本人删除/越权删除、
管理员查询与删除、管理员加/减/设置积分、对外积分接口（查询、加/减/设置、排行榜、档案、
参数校验、接口发现）、审核 QQ 与群号双目标、审核配置缺失/格式错误、跨实例持久化、
数据文件损坏恢复、审核目标发送失败等 61 个用例。

## 目录结构

```text
astrbot_plugin_echo_cave/
├── main.py              # 插件实现
├── echo_cave_points.py  # 对外积分接口（EchoCavePointsAPI）
├── metadata.yaml        # 插件元数据
├── _conf_schema.json    # WebUI 配置项定义
├── requirements.txt     # 依赖（仅 Windows 需要 tzdata）
├── README.md
├── LICENSE              # MIT
└── tests/
    ├── stub_astrbot.py  # astrbot 模块桩
    └── test_plugin.py   # 单元测试
```

## 作者

涨伥子（GitHub：[@zcz712](https://github.com/zcz712)）

## 许可

MIT
