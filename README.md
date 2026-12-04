# HMP查询

AstrBot 4.x 插件 · HaulMP（HMP）平台数据查询，全部以绿黑主题图片卡片回复，群里免 @。

- 版本：2.3.2　·　作者：桃雾　·　数据来源：HaulMP 官方接口

## 一、安装

1. 把 `astrbot_plugin_hmp` 整个目录放到 `AstrBot/data/plugins/`。
2. 后台「插件管理」重载或重启 AstrBot。
3. 群里直接发指令，不需要 @ 机器人，大小写都行。

依赖：`aiohttp`、`Pillow`（AstrBot 自带环境已包含）。

## 二、指令

| 指令 | 作用 |
|---|---|
| `h` / `hmp` / `查询h` / `菜单` | 总菜单（含 CNTIR / TMP / HMP / 群管四组入口） |
| `查询H 名字或编号` | 玩家档案：头像、封面、里程、车队、最近运输 |
| `我的H` | 直接查已绑定账号的档案 |
| `服务器H` / `查询h在线` | 服务器状态：在线人数、容量、协议、客户端、司机快照 |
| `注册人数` | 全站注册量 + 中国区注册量 |
| `版本H` | HaulMP 客户端版本 + 欧卡 / 美卡支持版本 |
| `里程排行榜H` | 全站里程前十（首次需建索引） |
| `路况H` | 全平台事故 / 施工 / 交警 / 地磅 |
| `绑定H 论坛ID或编号` | 绑定 HaulMP 账号，支持 `shangluo` 或 `1972` |
| `我的绑定H` / `解绑H` | 查看 / 删除绑定 |

编号写法：`查询H 16156`、`查询H #16156`、`查询H HMP16156` 都行。

## 三、配置

| 配置项 | 说明 |
|---|---|
| `cache_ttl` | 玩家数据缓存秒数，默认 30 |
| `max_match` | 同名匹配最多显示几个，默认 3 |
| `allow_all_groups` | 是否所有群都响应，默认开 |
| `group_whitelist` | 关闭全群响应后生效的群白名单 |

## 四、数据位置

运行数据全部写在 `AstrBot/data/plugin_data/astrbot_plugin_hmp/`：

```
avatars/           头像与封面缓存
qq_bindings.json   QQ 号 → HaulMP 账号绑定
rank_cache.json    里程排行榜索引
```

插件目录不写业务数据，升级覆盖不会丢绑定和缓存。旧版写在插件目录 `data/` 下的数据会在首次启动时自动补齐过去。

## 五、目录结构

```
astrbot_plugin_hmp/
├── main.py              入口：指令识别、分发、发送
├── haulmp/
│   ├── api.py           HaulMP 接口（档案 / 服务器 / 版本 / 路况 / 头像）
│   ├── render.py        卡片渲染（绿黑主题）
│   ├── rank.py          里程排行榜索引
│   ├── maps.py          地图与封面处理
│   ├── geo.py           坐标换算
│   ├── store.py         键值存储
│   └── tracker.py       当日里程统计
├── logo.png             插件图标
├── metadata.yaml        插件元信息
├── _conf_schema.json    配置项
└── VERSION              版本号
```

## 六、常见问题

| 现象 | 处理 |
|---|---|
| 群里发指令没反应 | 确认插件已启用；确认 `allow_all_groups` 为开，或把群号加进白名单 |
| 图片发不出 | AstrBot 的 aiocqhttp 连接断了，重连协议端后重发 |
| 排行榜一直「正在建索引」 | 全站数据量大，索引跑完才出榜，期间可用「查询H」 |
| 查不到玩家 | 论坛 ID 区分拼写，也可直接用玩家编号 |

## 七、更新记录

**2.3.2**

- 菜单卡与列表卡页脚的交流群号更正为 567883529
- 版本号三处同步 2.3.2

**2.3.1**

- 数据目录迁到 `data/plugin_data/astrbot_plugin_hmp`，插件包不再携带运行数据
- 去掉对 `official-cn` / `shim` 的外部依赖，图片改走 AstrBot 直连发送
- 补 `logo.png`、`VERSION`、README，版本号三处同步 2.3.1

**2.3.0**

- 首个 AstrBot 版本：档案、服务器、注册、版本、路况、排行榜、绑定
