# 飞比（flight-watch）

盯「杭州出发」的机票价格：主航线**杭州→玉林**直飞，备选**杭州→南宁**、**杭州→湛江**。
GitHub Actions 定时抓同程 + 携程的最低价，GitHub Pages 提供手机看板，价格触发规则时推微信。

- 手机看板：<https://icecode03.github.io/flight-watch/>（可"添加到主屏幕"当 App 用）
- 仓库：<https://github.com/icecode03/flight-watch>

## 监控什么

| 航线 | 说明 | 接驳 |
|---|---|---|
| 杭州→玉林（主） | 奥凯 BK3077 直飞，每周二/四/六 | 有人接 |
| 杭州→南宁（备选） | 每日有班 | 南宁东→玉林动车约 1.5–2 小时，+¥100 |
| 杭州→湛江（备选） | 每日有班 | 有人接 |

- 监控窗口：`2027-01-23 ~ 2027-01-31`（`config.json` 的 `monitor_window`）
- 每个平台每天只取**当日最低裸票价**；页面同时给出含税总价（裸票 + 机建燃油 ¥190 + 接驳费）
- 数据源：同程机票价格日历 + 携程 H5 最低价日历；纯 Python 标准库，零第三方依赖

## 看板功能

- **对比视图**（默认）：顶部「窗口内最省」摘要 + 每日最省价一览 + 按日期分组的对比列表，三条线同屏比较，当天最省的那行高亮
- 筛选（全部日期 / 仅直飞日 / 低于阈值 / 已收藏）、排序（按日期 / 按价格），选择会记住
- 收藏某一天（存在浏览器本地），之后用「已收藏」筛选只看这几天
- 点任意一行打开详情：总价、费用拆解、各平台对比与「去同程 / 去携程」入口、近 60 天价格区间（当前价在区间里的位置）、近 20 次抓取的价格走势（含阈值参考线）
- 单航线视图（玉林 / 南宁 / 湛江）看每平台的航班、时刻、折扣
- 桌面端自动切换成比价矩阵（行=日期，列=航线，价格梯度着色，点表头排序）
- 深色模式（跟随系统，也可手动切换）、可安装到手机主屏幕（PWA）、离线时显示最近一次缓存的数据
- 数据过期、抓取失败、离线三种状态都有明确提示
- 距监控窗口开始还有几天的倒计时；每天一个「复制」按钮，一键把当天三条线的价格复制成文本
- 同一天两个平台价差超过 35% 时标记「两平台价差大」，提醒可能是不同航班或中转组合
- 最近提醒列表

## 提醒规则

| 类型 | 触发条件 |
|---|---|
| 低于目标价 | 裸票价 ≤ `rules.below_price`（默认 1000，可在航线里单独覆盖） |
| 较上次降价 | 比上一次抓取低 `rules.drop_pct`（默认 10%）以上 |
| 较上次涨价 | 比上一次抓取高 `rules.rise_pct`（默认 15%）以上 |
| 近段新低 | 低于近 `lookback_days` 天（默认 60）的历史最低，且已有 3 次以上快照 |
| 航班消失 | 窗口内某天从日历里查不到了（可能售罄或调班） |
| 抓取失败 | 某个数据源本次失败（推送里会带一句说明） |

同一条提醒（航线+平台+日期+类型+价格）只发一次。`push_daily` 设为 `true` 时，每天还会推一条各航线最低价的摘要（同一天只推一次）。

推送渠道：PushPlus（`PUSHPLUS_TOKEN`）或企业微信群机器人（`WECOM_WEBHOOK`），都是环境变量，脚本每次运行读取。**线上要在仓库 Settings → Secrets and variables → Actions 里加上对应 Secret 才会真的推送**——目前仓库里没有配置任何 Secret，所以提醒只出现在页面上。

数据质量保护：

- 0 价 / 负价当作接口空值丢弃，不会当成"低价"
- 玉林是单航班航线：携程在非直飞日只返回中转组合价，必须按同程的直飞日过滤；同程失败时改用历史直飞日，都确认不了就跳过携程
- 某个来源本次完全没数据时，不报"航班消失"；整条航线都没数据时沿用上次结果并标记"数据未更新"
- 加载时自动清掉历史和提醒里的 0 价记录、直飞航线上的携程中转日记录

## 运行

**线上（GitHub Actions）**

- workflow `update-prices`：定时（每 20 分钟）+ 手动 `workflow_dispatch`
- 先跑 `python -m unittest discover -s tests`，测试不过就不抓数据
- 抓完把 `docs/data.json`、`docs/history.jsonl`、`docs/alerts.json` 提交回 `main`，Pages 自动发布

GitHub 的定时任务经常被延迟或丢弃（实测一天只跑几次），需要立刻更新时手动触发：

```bash
gh workflow run update.yml -R icecode03/flight-watch --ref main   # 需要 gh 已登录
```

**本地**

```bash
python web_fetch.py                      # 抓一次，写 docs/ 下的数据（等同于线上那一步）
python -m unittest discover -s tests     # 跑测试
python watch.py                          # 本地版：抓取 -> SQLite -> 生成 report.html 看板
python watch.py --report                 # 不联网，只看本地最新快照
python watch.py --history HGH-YLX 2027-01-28
```

## 配置（config.json）

- `routes[]`：`label` / `from` / `to` / `sources`（`tongcheng`、`ctrip`）/ `surcharge` / `connect_cost` / `connect_note` / `single_flight` / `below_price`（可选，覆盖全局阈值）/ `enabled`
- `monitor_window`：只对这个区间内的票价发提醒、页面只展示这个区间
- `rules`：`below_price` / `drop_pct` / `rise_pct` / `lookback_days`
- `push_daily`：`false` 表示没触发规则就不推送；`true` 时每天推一条摘要
- `query.end_date`：抓取日历的截止日期

## 目录

```
watch.py              抓取器 + 本地版（SQLite、看板、推送）
web_fetch.py          线上版：生成 docs/data.json、history.jsonl、alerts.json
docs/                 手机看板（index.html）与数据
tests/                自动化测试（不联网、临时目录）
.github/workflows/    update-prices
config.json           航线、窗口、规则
```

## 已知限制

- 价格是定时快照，下单以平台实时价为准
- 携程接口不返回航班号和时刻，备选线的携程行显示"时刻以平台为准"
- 携程走 H5 最低价日历接口，会话参数失效时会明确报"携程抓取失败"，需要重新抓一次参数
- 去哪儿、飞猪、奥凯官网受风控或登录态限制，未接入
- 仅自用，不公开转发数据、不做分销，请求频率保持低频
