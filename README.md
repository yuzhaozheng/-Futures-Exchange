# 虚拟币智能监控 · 策略台（Gate 永续）

面向新手也能上手的加密监控台：对接 Gate.io 的 USDT 永续合约（默认 ETH/USDT，可切换 1000+ 个币种），用 5 个子策略投票给出**一句人话建议**，再用**虚拟资金**和**历史回测**验证，不碰真钱也能把流程跑通。

![新手模式界面](docs/dashboard.png)

> 仅用于学习与研究，不构成投资建议。合约交易有杠杆，亏损可能超出本金。

---

## 1. 它解决什么问题

| 你可能遇到的问题 | 这个页面怎么处理 |
| --- | --- |
| 指标太多，不知道看哪个 | 5 个策略加权成一个「综合评分」，只给三个结果：偏多 / 偏空 / 观望 |
| 不知道仓位下多少 | 选一个「每笔最多亏百分之几」，系统按止损距离自动算数量 |
| 不敢直接上真钱 | 模拟账户 + 完整手续费/滑点，先练兵 |
| 不知道策略靠不靠谱 | 一键回测，给出收益、最大回撤、胜率、盈亏比，还能跑参数寻优 |
| 术语看不懂 | 右上角 `?` 有全部名词解释；新手模式隐藏复杂参数 |

## 2. 快速开始（Windows）

**要求**：Python 3.10+（开发验证用 3.11），能访问 `api.gateio.ws`。

### 方式 A：双击启动（推荐）

双击 `start.bat`。首次运行会：

1. 在项目下创建 `.venv` 虚拟环境；
2. 安装 `requirements.txt`；
3. 启动服务并自动打开 <http://127.0.0.1:8787>。

以后再次双击即可，通常 2～3 秒就能看到页面。

### 方式 B：手动启动

```powershell
cd D:\jiaoyi
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m uvicorn server.main:app --host 127.0.0.1 --port 8787
```

然后浏览器打开 <http://127.0.0.1:8787>。

### 方式 C：CLI（适合模型和自动化）

```powershell
.\.venv\Scripts\fxe.exe serve
.\.venv\Scripts\fxe.exe doctor --json
.\.venv\Scripts\fxe.exe signal current --json
```

也可以使用模块入口：

```powershell
python -m server.cli commands --json
python -m server.cli backtest run --interval 4h --limit 1500 --json
```

安装为命令行工具：

```powershell
pip install -e . --no-deps
fxe commands --json
```

完整命令、JSON 输出约定和安全确认规则见 [docs/CLI.md](docs/CLI.md)。

macOS / Linux：

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m uvicorn server.main:app --host 127.0.0.1 --port 8787
```

国内网络装依赖慢，可加镜像：

```powershell
pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

首次打开需要拉取 600 根 K 线，通常 5～10 秒出信号；期间页面显示「等待数据」是正常的。

## 3. 新手 3 步

1. **看「现在该做什么」**
   绿字 = 偏看涨，红字 = 偏看跌，灰字 = 观望。下面一行会告诉你：几个策略看涨/看跌、评分多少、有没有越过门槛。
   评分范围 -100～+100，绝对值越大方向越一致；门槛默认 ±38。
2. **用虚拟资金试一笔**
   在「用虚拟资金试一笔」里选「看涨 / 看跌」，再选每笔最多亏 0.5% / 1% / 2%，点「模拟下单」。
   止损、止盈、数量都会自动算好，不需要你填。下单后在「模拟账户」看持仓和盈亏。
3. **回测验证**
   在「这套策略历史上赚钱吗？」点「开始测试」。看四个数：
   - 赚了多少（总收益率）
   - 最差亏损（最大回撤，越小心态越稳）
   - 赚钱概率（胜率）
   - 赚亏比例（盈亏比，>1 才有可能长期赚）

   再对比「同期买入不动」，就知道策略有没有跑赢躺平。

> 「自动模拟交易」默认关闭。开启后系统只会在**模拟账户**上按信号自动开平仓，不会动真钱；当日亏损达到 6% 会自动暂停到第二天。

## 4. 界面说明

- **顶栏**：左侧币种按钮（点击搜索、切换合约）；最新价、24h 涨跌、标记价、24h 高低。专业模式额外显示资金费率、持仓量、多空比、盘口失衡。
- **K 线区**：7 个周期（1m～1d），EMA / BOLL / EMA200 叠加，副图可切 MACD / RSI；成交量和买卖点标记都在图上。
- **右栏（新手模式）**：现在该做什么 → 试一笔 → 模拟账户 → 策略投票 → 告警。
- **右栏（专业模式）**：综合信号仪表盘、5 策略明细、账户、快捷下单（可手填止损止盈）、告警。
- **底部回测区**：历史表现、权益曲线、逐笔成交、参数寻优。
- **右上角**：新手/专业模式切换、浅色/深色切换、名词解释、设置、设计语言入口。

新手/专业模式会记住你的选择；所有周期、图表开关、外观也保存在浏览器本地。

### 4.1 设计语言演示页

- 访问 <http://127.0.0.1:8787/showcase>，或点页面底部「设计语言 · Design Language」。
- 包含顶部导航、Hero 实时信号面板、字阶层级、语义色板（实时计算对比度）、按钮、可切换卡片、表单 / 开关 / 滑块 / 步进器、菜单、设置弹窗与删除确认、图标库、间距 / 圆角 / 阴影 / 动效规范。
- 支持浅色 / 深色切换、优化前 / 优化后一键对比、全键盘操作（方向键、Esc、焦点回归），并响应 `prefers-reduced-motion`、`prefers-contrast`、`prefers-reduced-transparency`。
- 全部由原生 HTML / CSS / JS 绘制，没有用图片伪造组件；行情数字来自本机 API，断线时显示占位符而不是假数据。
- 文件：`web/showcase.html`、`web/showcase.css`、`web/showcase.js`；轻量走势接口为 `/api/showcase/series`。

### 4.2 界面重构（2026）

- 主策略台改为 Apple 设计语言：系统字体、石墨 / 白色双外观、蓝色操作色、绿红行情色、14–22px 圆角、半透明顶栏、iOS 风格开关与分段控件。
- 顶栏新增外观切换按钮，首屏跟随系统，切换后记住选择。
- **K 线、EMA / BOLL 折线、成交量、MACD / RSI 副图，以及回测的权益 / 回撤折线全部保留**；图表配色随外观即时重绘。
- 响应式保持桌面双栏、平板/手机单栏；移动端顶栏按行展开且不吸顶，避免遮挡行情。
- 主题层在 `web/apple.css`，图表调色与外观切换在 `web/app.js`。

## 5. 信号是怎么算出来的

| 策略 | 看什么 | 看涨示例 | 默认权重 |
| --- | --- | --- | --- |
| EMA 趋势跟随 | EMA20 / EMA50 / EMA200、ADX | 快线在慢线上方且站上 EMA200 | 30% |
| MACD 动能 | 12/26/9 的柱体与金叉死叉 | 柱体为正且扩大 | 20% |
| RSI 均值回归 | RSI14 + 布林带 | 超卖且回到布林下轨上方 | 20% |
| 区间突破 | 过去 20 根高低点 + 量能 | 放量突破上沿 | 20% |
| 量价动能 | OBV 斜率、ROC、量能均线 | OBV 上行、动量为正 | 10% |

- 每个子策略输出 `-100 ~ +100`，再按市场状态动态调整有效权重并归一化得到综合评分。
- ADX 高时进入趋势模式，压低/关闭逆势 RSI；ADX 低时进入震荡模式，提高 RSI、压低趋势类策略；中间过渡期不产生新方向。
- `|评分| ≥ 阈值` 才进入方向；已有方向使用独立 `exit_threshold` 退出，避免刚掉下阈值就反复切换。
- RSI 必须在超卖/超买后出现回归确认；区间突破必须同时满足放量和 ADX 确认。
- 止损 = 实际成交价 ∓ `ATR14 × 2.0`；止盈 = 实际成交价 ± `止损距离 × 2.5`，回测与模拟盘共用同一口径。
- **只在 K 线收盘后计算信号**，不拿未走完的 K 线做判断，避免信号闪烁和未来函数。

> v2 的设计来源、验证结果和剩余风险见 [docs/strategy-upgrade.md](docs/strategy-upgrade.md)。

> 5m/15m/1h 在升级后的同口径验证中均为负收益，当前仅 4h 通过长样本和成本压力检查。运行配置已切换为 4h；短周期需要单独研究，不能直接复用 4h 参数。

### 5.1 门控策略（实验）

回测/验证面板可切换 **「门控策略（实验）」**，它是按 Freqtrade / Jesse 的思路做的对照实现，不是默认信号：

- **高周期门**：当前周期 4 根聚合，用高周期 EMA20/EMA50 定多空方向（只使用已收盘的高周期 K 线）；
- **状态机**：ADX ≥ 25 走趋势触发（EMA 同向 + MACD 柱扩张），ADX ≤ 20 走 RSI 均值回归，中间不新开仓；
- 触发器是布尔条件，不再把相关指标加权求和。

A/B 结果见 [docs/gated-ab.md](docs/gated-ab.md)：1h 中位 -1.90%、4h 中位 -1.35%，**没有跑赢综合策略**，因此仅保留为实验选项。结论是 4h 比 1h 明显更好，但两者都还没通过样本外检验。

### 5.2 多周期机会状态机（通知层）

实时引擎新增了一个独立的“影子层”，不改变现有 4h 自动交易方向：

- **4h**：EMA20/50、EMA200、ADX/DI 定义结构 Bias；
- **1h**：只做顺向确认，不单独产生交易方向；
- **15m**：只做风险预警，不参与方向判断；
- **1h 重放临时 4h**：只用于提前进入 `WATCH`，不能直接升级为 `ACTIONABLE`。

状态机为 `IDLE → WATCH → ACTIONABLE → HOLD → COOLDOWN`。同一 Zone 内 `HOLD` 不重复通知，`ACTIONABLE` 只发一次；失效后默认冷却 4 小时，连续两次失效冷却 8 小时。

这部分默认只影响页面状态和通知，`require_confirmation_for_trade=false` 时不会改变自动交易。详细配置与时间规则见 [docs/mtf-notifications.md](docs/mtf-notifications.md)。

## 6. 回测口径（请务必了解）

- **与模拟盘共用同一套交易规则**（`server/rules.py`）：冷却、反向分差、日亏暂停、滑点、移动止损、止损优先，两边完全一致，回测结果可以代表模拟自动交易的行为。
- 单仓位：同一时间只持有一个方向；反向信号强度足够时平仓并立即反手，强度不足时只平不反手。
- 收盘出信号，**下一根开盘价成交**，并计入滑点，避免「用收盘价成交」的偷价。
- **预热 250 根 K 线**：等 EMA200 等长周期指标稳定后才开始交易，避免前半段信号失真（可用 `warmup_bars` 调整）。
- 同一根 K 线同时触及止损和止盈时，**按先止损**处理（保守估计）。
- 手续费默认单边 0.05%，滑点 2bp；可选 ATR 移动止损。
- 输出：总收益、最大回撤、Calmar、胜率、盈亏比、夏普/索提诺、暴露时间、逐笔明细，以及 `warmup_bars / rules_applied` 可核对哪些规则生效。
- **不模拟**：资金费率、强平、部分成交、盘口深度、断线。

参数寻优是**样本内网格搜索**（阈值、止损倍数、盈亏比、移动止损，最多 200 组）。最优参数只代表这段历史，换一段时间很可能完全不同。正确用法是：寻优 → 换周期/换时间段再回测 → 仍稳定才考虑小仓实盘。

规则一致性单测：`python tests/test_rules.py`（13 项）、`python tests/test_strategy_v2.py` 与 `python tests/test_consistency.py`（引擎/回测共同调用校验）。多周期状态机测试：`python tests/test_mtf.py`。邮件配置与正文测试：`python tests/test_email_notify.py`。CLI 测试：`python tests/test_cli.py`。

### 6.1 验证工具（回答「收益是策略还是运气」）

页面底部「验证」面板，四步：

1. **同步历史**：Gate 每个周期最多约 10000 根；1h ≈ 14 个月、4h ≈ 55 个月、5m 仅 ≈ 35 天。所以长周期验证请用 1h/4h，5m 只适合短期检查。
2. **滚动样本外（Walk-Forward）**：默认「固定参数 + 多窗口聚合」——不逐段重新寻优，用同一组参数在 3 组切分（3000/600/600、4000/800/800、5000/1000/1000）上评估，要求盈利段 ≥60%、中位 >0、最差 >-12% 才判 `stable`。逐段寻优模式保留作对照，但经验上会因参数漂移而高估风险。
3. **蒙特卡洛**：`bootstrap` 有放回抽样交易（看是否依赖少数大赚交易）、`candles` 扰动价格路径（看是否依赖特定行情）。输出收益分布、5%/95% 分位、盈利概率。
4. **参数敏感性**：单参数扫描，最优点周围分数接近 = 稳定平台；尖峰 = 过拟合风险。

数据缓存到 `data/history.db`，回测/寻优优先读本地，断网也能跑。

> 验证结论可能是「不建议实盘」——那也是有价值的结果。别把样本内最优参数当未来。

## 7. 模拟账户规则

- 初始 10,000 USDT，杠杆上限 3x（名义价值 / 权益）。
- 数量 = `权益 × 单笔风险% ÷ 止损距离`，并受名义价值上限约束。
- 交易按市价 + 滑点成交，收单边手续费；权益、持仓、成交、信号、告警写入 `data/paper.db`（SQLite WAL）。
- 只允许一个方向、一个仓位；手动平仓 / 一键平仓即时生效。
- 模拟盘**不计资金费率**，也不模拟爆仓，极端行情下结果会偏乐观。
- 「重置账本」会清空持仓、成交与权益曲线，不可恢复。

## 8. 实盘接入（默认关闭，风险自负）

实盘代码路径已实现，但**没有用真实 API Key 做过端到端验证**。如果你要试：

1. 在 Gate 创建 API Key，只勾选「合约交易」权限，**不要给提现权限**，建议绑定 IP。
2. 打开「设置 → 实盘」，填入 Key / Secret，设置杠杆与单笔最大张数，保存。
3. 打开「实盘启用」开关。首次建议只下 1 张（ETH_USDT 1 张 = 0.01 ETH）。
4. 下单接口是市价单 + `price_orders` 止损/止盈触发单；前端必须人工点击并带 `confirm=true`，策略引擎**不会**自动调用实盘。

注意事项：

- 实盘杠杆、保证金、强平价与模拟盘不同，务必先小额；
- 网络断开时触发单可能未生效，需到 Gate 官网核对持仓；
- API Key 泄露等同于资金风险，不要提交到 Git，不要发给他人。

## 8.1 邮件操作提醒

页面「设置 → 邮件通知」可配置 SMTP 邮箱。综合推荐方向发生变动时（做多 / 做空 / 观望切换）会发送邮件，同一方向不会重复发送。

开启「操作提醒」后，还会额外发送：

- 同一方向下评分从入场阈值外跌回阈值内的「动能减弱」提醒（`notify.email.legacy_weakening=false` 时默认关闭，避免和多周期状态机重复）；
- 止损、止盈、手动/自动成交；
- 价格、RSI、当日亏损上限等 warn/risk 级告警。

v2 策略在方向上有迟滞：例如推荐仍为做空，但评分从 `-58` 回到 `-24` 时，策略不会立刻把方向改成观望。此时会先收到「空头动能减弱」操作提醒，建议收紧止损或分批止盈；只有评分继续跨过退出条件，方向才会正式改变。

SMTP 发送失败会自动重试 3 次，仍失败则记录在通知状态页。

v2 的方向迟滞状态会写入本地 SQLite，服务重启后会恢复上一根已确认信号，避免重启把“持空/持多”误重置为观望，也避免重启后漏掉下一次方向或动能变化。

邮件里的「K 线区间」按开盘时间 → 收盘时间展示。例如 5m 的 `16:30 → 16:35` K 线，会在 16:35 收盘并刷新到最终数据后才计算和发送，因此收到邮件时看到 16:30 是正常的，并不是用了旧信号。策略只使用已收盘 K 线；从收盘、最终行情刷新到 SMTP 送达通常还有数秒延迟。

「观望」表示综合评分回到 `±阈值` 以内，不表示市场没有方向。5m 周期在阈值附近可能反复出现「做多 ↔ 观望」，邮件会同时显示前后评分，便于判断是真正反转还是阈值边缘抖动。

QQ 邮箱示例：

| 配置 | 值 |
| --- | --- |
| SMTP 服务器 | `smtp.qq.com` |
| SMTP 端口 | `465` |
| SMTP 加密 | `SSL` |
| 邮箱账号 | 你的 QQ 邮箱 |
| 邮箱授权码 | QQ 邮箱设置中生成的 SMTP 授权码，不是登录密码 |
| 收件人 | 可填一个或多个邮箱，用逗号分隔 |

邮件授权码只保存在本机 `data/config.json`，接口返回和设置页都会脱敏。建议先点「发送测试邮件」，确认收件箱能收到后再保持启用。

## 8.2 资讯雷达

右侧「资讯雷达」面板聚合公开新闻源：

- Cointelegraph
- Decrypt
- Blockworks
- The Block
- SEC
- Federal Reserve
- Ethereum Foundation

每条资讯包含来源、时间、分类、影响等级、情绪和标签（ETH / BTC / 监管 / 宏观 / 安全 / 风险）。资讯每 5 分钟刷新，也可以点面板里的「刷新」。

资讯默认自动翻译成中文，可点「看原文 / 看中文」切换。翻译优先调用已部署的 LibreTranslate 服务：

```text
http://47.92.217.120:5000/translate
```

如果公网 5000 端口关闭，可建立 SSH 隧道后把配置改为 `http://127.0.0.1:5000/translate`。LibreTranslate 不可用时自动回退本地 Argos 模型，首次使用会下载约 70MB 的英译中模型。

相关接口：

```text
GET  /api/news
GET  /api/news/status
POST /api/news/refresh
POST /api/news/translate
```

命令行：

```powershell
fxe news list --limit 20 --json
fxe news status --json
fxe news refresh --json
fxe news translate --ids id1,id2 --json
```

## 9. 主要配置

配置文件：`data/config.json`（首次启动自动生成，改坏了删掉即可恢复默认）。

| 配置 | 默认 | 说明 |
| --- | --- | --- |
| `symbol` | `ETH_USDT` | 当前合约，也可用顶栏的币种按钮切换 |
| `engine.interval` | `4h` | 引擎评估周期（已有配置不会被覆盖） |
| `engine.threshold` | `38` | 进入方向的门槛，越大越保守 |
| `engine.exit_threshold` | `0` | 已有方向退出的迟滞阈值；0 表示分数跨过 0 才退出 |
| `engine.regime_filter` | `true` | 按 ADX 自动调整趋势/震荡策略权重 |
| `engine.trend_adx` | `23` | ADX 达到该值进入趋势模式 |
| `engine.range_adx` | `18` | ADX 低于该值进入震荡模式 |
| `engine.auto_trade` | `false` | 自动模拟交易（仅模拟盘） |
| `engine.close_on_flat` | `false` | 信号转中性是否平仓；开启会增加交易次数 |
| `engine.cooldown_bars` | `2` | 同方向再入场冷却 |
| `engine.min_score_flip` | `12` | 反向信号强度不足时只平仓、不反手 |
| `engine.mtf.enabled` | `true` | 是否启用多周期机会状态机（通知层） |
| `engine.mtf.bias_interval` | `4h` | 4h 结构 Bias 周期 |
| `engine.mtf.confirm_interval` | `1h` | 操作确认周期 |
| `engine.mtf.risk_interval` | `15m` | 风险预警周期 |
| `engine.mtf.require_confirmation_for_trade` | `false` | 是否用 1h 确认约束自动交易；默认只影响通知 |
| `risk.risk_per_trade_pct` | `1.0` | 单笔风险占权益百分比 |
| `risk.max_leverage` | `3.0` | 名义价值 / 权益 上限 |
| `risk.stop_atr_mult` | `2.0` | 止损 = ATR × 倍数 |
| `risk.tp_rr` | `2.5` | 止盈盈亏比 |
| `risk.trailing_atr_mult` | `0` | >0 启用移动止损 |
| `risk.max_daily_loss_pct` | `6.0` | 当日亏损上限；达到后有仓风险平仓、无仓暂停自动交易 |
| `paper.initial_balance` | `10000` | 模拟初始资金（重置后生效） |
| `alerts.price_upper/lower` | `0` | 价格告警，0 = 关闭 |
| `alerts.rsi_upper/lower` | `75/25` | RSI 告警 |
| `live.enabled` | `false` | 实盘总开关 |
| `live.max_contracts` | `10` | 单笔最大张数 |
| `news.enabled` | `true` | 是否启用资讯雷达 |
| `news.refresh_sec` | `300` | 资讯刷新间隔（秒） |
| `news.max_items` | `120` | 内存中保留的最大资讯数 |
| `news.translate_enabled` | `true` | 是否自动翻译资讯 |
| `news.translate_provider` | `libretranslate` | 主翻译通道 |
| `news.translate_url` | 已部署地址 | LibreTranslate `/translate` 接口 |
| `news.translate_api_key` | 空 | LibreTranslate API Key，可选 |
| `news.translate_target` | `zh-CN` | 翻译目标语言 |
| `news.translate_max_items` | `12` | 单次最多翻译条数 |
| `notify.email.enabled` | `false` | 是否发送推荐变动邮件 |
| `notify.email.legacy_weakening` | `false` | 旧的评分跌破阈值提醒；与多周期状态机同时启用时建议关闭 |
| `notify.events.actionable` | `true` | 是否通知多周期可操作事件 |
| `notify.events.invalidated` | `true` | 是否通知操作区域失效 |
| `notify.events.risk` | `true` | 是否通知 15m 风险 |
| `notify.email.action_reminders` | `true` | 是否同时发送动能减弱、成交与风控告警 |
| `notify.email.smtp_host` | `smtp.qq.com` | SMTP 服务器 |
| `notify.email.smtp_port` | `465` | SMTP 端口 |
| `notify.email.security` | `ssl` | `ssl` / `starttls` / `none` |
| `notify.email.username` | 空 | SMTP 登录账号 |
| `notify.email.password` | 空 | SMTP 授权码，仅保存在本机 |
| `notify.email.from` | 空 | 发件人，留空时使用账号 |
| `notify.email.to` | 空 | 收件人，多个用逗号分隔 |

## 10. HTTP 接口

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/api/health` | 健康检查、WS 状态、最新价 |
| GET/PUT | `/api/config` | 读取/更新配置（密钥会脱敏） |
| GET | `/api/analysis?interval=5m` | K 线 + 指标 + 信号 + 买卖点 |
| POST | `/api/backtest` | 回测 |
| POST | `/api/optimize` | 网格寻优 |
| GET | `/api/account` | 模拟账户快照 |
| GET | `/api/signals` | 当前信号、告警、历史信号 |
| POST | `/api/paper/order` | 模拟开仓（`side/risk_pct/stop/tp`） |
| POST | `/api/paper/close` | 模拟平仓（可选 `id`） |
| POST | `/api/paper/reset` | 重置账本 |
| GET | `/api/alerts` / POST `/api/alerts/ack` | 告警列表 / 已读 |
| GET | `/api/notify/status` | Server酱 / 邮件通知状态 |
| POST | `/api/notify/test` | 发送 Server酱测试 |
| POST | `/api/notify/email/test` | 发送邮件通知测试 |
| GET | `/api/news` | 资讯雷达列表 |
| GET | `/api/news/status` | 资讯源健康状态 |
| POST | `/api/news/refresh` | 立即刷新资讯源 |
| POST | `/api/news/translate` | 批量翻译资讯标题和摘要 |
| GET | `/api/history/status` | 本地历史缓存状态（根数、时间跨度） |
| POST | `/api/history/sync` | 后台同步历史 K 线 |
| POST | `/api/walkforward` | 滚动样本外验证（后台任务） |
| POST | `/api/montecarlo` | 蒙特卡洛模拟（后台任务） |
| POST | `/api/sensitivity` | 参数敏感性扫描 |
| GET | `/api/job/{id}` | 后台任务进度与结果 |
| POST | `/api/live/preview` | 实盘下单预检（不发送） |
| POST | `/api/live/open` | 实盘市价开仓（需 `confirm=true`） |
| POST | `/api/live/close` | 实盘平仓（需 `confirm=true`） |
| GET | `/showcase` | Apple 设计语言演示页（静态） |
| GET | `/api/showcase/series` | 演示页走势（只读内存 K 线，不切换活动周期） |
| WS | `/ws` | 每秒推送价格、信号、账户、告警、盘口 |

## 11. 目录结构

```
jiaoyi/
├─ server/
│  ├─ main.py          FastAPI 入口、路由、生命周期
│  ├─ config.py        默认配置 / 校验 / 原子写入
│  ├─ gate.py          Gate REST v4 客户端（含签名）
│  ├─ market.py        REST 轮询 + WebSocket 行情与盘口
│  ├─ indicators.py    纯 Python 指标（EMA/RSI/ATR/ADX…）
│  ├─ strategies.py    5 子策略、综合评分、解释文案
│  ├─ backtest.py      回测引擎 + 网格寻优
│  ├─ paper.py         SQLite 模拟账本、风控、告警
│  ├─ live.py          Gate 实盘下单（默认关闭）
│  ├─ notify.py        Server酱 / SMTP 邮件通知
│  ├─ news.py          RSS/官方新闻聚合与资讯评分
│  ├─ cli.py           模型友好的命令行入口
│  ├─ __main__.py      python -m server 入口
│  └─ engine.py        1 秒循环、收盘评估、自动模拟交易
├─ web/
│  ├─ index.html       单页界面
│  ├─ app.js           图表、WS、下单、回测、新手引导、主题
│  ├─ styles.css       原布局与交互基础样式
│  ├─ apple.css        Apple 设计语言主题层（双外观）
│  ├─ showcase.html    Apple 设计语言演示页
│  ├─ showcase.css     设计令牌、组件样式与双外观
│  ├─ showcase.js      演示交互、实时行情、对比切换
│  └─ vendor/          ECharts 本地文件（无需 CDN）
├─ data/               config.json / paper.db / app.log（自动生成）
├─ docs/dashboard.png  界面截图
├─ docs/CLI.md         CLI 命令与模型调用约定
├─ pyproject.toml      可安装包与 fxe console script
├─ requirements.txt
├─ start.bat / start.ps1
└─ README.md
```

## 12. 常见问题

**打开页面一直「等待数据」？**
需要先拉够 200+ 根 K 线；看 `data/app.log` 是否有网络错误。Gate 在部分网络下需要代理。

**右上角显示「重连中」？**
WebSocket 断了会自动重连，K 线仍由 REST 兜底刷新，不影响信号；持续失败请检查网络/系统时间。

**为什么一直是观望？**
综合评分没越过 ±38 门槛。多空分歧大时这是正常且安全的。可在专业模式把门槛调低到 30～35，但信号会变多、噪声也变多。

**怎么切换币种？**
点顶栏的 `ETH/USDT ▾`，搜索币种（如 BTC、SOL、PEPE），选中即可切换；列表默认按 24h 成交额排序，与 Gate 官网热门一致，也可切「涨幅 / 跌幅 / 名称」，并按「热门 / 数字货币 / 股票 / 金属 / 指数」筛选；行情、信号、图表、下单会一起切到新合约。**切换前必须先平仓**（单仓位风控），账户统计为跨币种累计。切换会写入 `data/config.json`，重启后保持。

**端口 8787 被占用？**
换端口启动：`python -m uvicorn server.main:app --port 8790`，然后访问对应端口。`start.ps1` 会检测占用并提示。

**怎么完全重置？**
页面「重置账本」只清模拟数据；想连配置一起恢复，停止服务后删除 `data/config.json` 与 `data/paper.db*` 再启动。

**能在手机上看吗？**
可以。页面做了响应式，同一局域网用 `http://电脑IP:8787` 访问（启动时把 host 改成 `0.0.0.0`）。

## 13. 风险声明

本项目是监控与策略研究工具，不是收益承诺。历史回测、参数寻优、模拟盘表现都不代表未来收益。合约交易存在杠杆、强平、流动性与网络风险，实盘请自行评估并严格控制仓位。因使用本项目产生的任何盈亏与作者无关。
