# Phase 2 设计：回测可信度验证

> 状态：**设计稿，未实现**。本文只定义接口、数据流与验收标准，不含代码改动。
> 前置：Phase 1 已统一回测与模拟盘规则（`server/rules.py`）。

---

## 0. 为什么做这件事

Phase 1 解决了"回测和实盘规则不一致"，但没解决"回测数字可不可信"：

- 默认回测 800 根 5m ≈ 2.8 天；
- 寻优从 200 组里挑 Calmar 最高；
- 用 2.8 天数据挑 200 组最优，几乎必然过拟合。

Phase 2 的目标不是让策略更赚钱，而是**测谎**：给出"当前策略收益有多少可信度"的结论。

---

## 1. 已验证的 API 约束（实测 2026-12-04）

对 Gate `GET /futures/usdt/candlesticks` 做了实测：

| 事实 | 结论 |
| --- | --- |
| `from=T` 返回 **T 之后**的 K 线，不是之前 | 只能用于增量向前拉新数据 |
| `to=T` 返回 **T 之前**最多 N 根 | 用于向后翻页：`to = 最早一根的 t - 1` |
| `limit=2000` 实际返回 **2001 根** | 边界包含端点，去重按 `t` |
| 限制："Maximum 10000 points recently are allowed" | **每个周期最多约 10000 根**，更早的直接 400 |
| 1h 用 `to=2026-10-01, limit=2000` | 返回 2001 根，跨度 2026-07-09 ~ 10-01 |

**各周期可获得的历史深度（按 10000 根上限）：**

| 周期 | 10000 根约等于 | 适合滚动验证？ |
| --- | --- | --- |
| 5m | 35 天 | ❌ 太短 |
| 15m | 104 天 | ⚠️ 勉强 |
| 30m | 208 天 | ⚠️ 可用但偏短 |
| 1h | **417 天（约 14 个月）** | ✅ 推荐 |
| 4h | 55 个月 | ✅ 很好 |
| 1d | 27 年 | ✅ 但交易数太少 |

**因此：Phase 2 的验证主战场是 1h / 4h；5m 只能做短期稳健性检查，不能做长周期样本外。**
这条约束必须写进 UI 提示，避免用户拿 5m 跑出"漂亮"结果自我欺骗。

---

## 2. 模块设计

### 2.1 `server/history.py` — 历史数据缓存

**存储**：新建 `data/history.db`（独立于 `paper.db`），单表：

```sql
CREATE TABLE candles (
    symbol  TEXT NOT NULL,
    interval TEXT NOT NULL,
    t       INTEGER NOT NULL,
    o REAL, h REAL, l REAL, c REAL, v REAL,
    PRIMARY KEY (symbol, interval, t)
);
CREATE INDEX idx_hist ON candles(symbol, interval, t);
```

**同步算法**（向后翻页 + 增量更新）：

```
sync(symbol, interval, target_bars):
    1. 查库中最新 t（若无则从当前时间开始）
    2. 先用 from=latest_t 向前拉增量（覆盖缺口到当前）
    3. 若 bar 数 < target_bars：
         loop:
           rows = GET ?to=oldest_t-1&limit=2000
           if rows 为空或已达 10000 根上限: break
           INSERT OR IGNORE
           oldest_t = min(row.t)
    4. 返回 {bars, from_ts, to_ts, pages, truncated}
```

**限流**：每页之间 sleep 0.3s；单周期单次同步最多 6 页（12000 根，实际受 10000 上限截断）；失败重试 3 次（复用 `GateClient._request` 已有的 429/5xx 重试）。

**读取**：`load(symbol, interval, start_ts, end_ts) -> list[dict]`，按 `t` 排序。回测/寻优/验证全部从本地库读，不再每次联网。

### 2.2 `server/validation.py` — 滚动样本外（Walk-Forward）

**核心原则**：每一段只在训练窗口内寻优，参数冻结后拿到**从未见过**的测试窗口上跑。

```
输入：candles, train_bars=4000, test_bars=800, step_bars=800, grid=...
输出：segments[], summary

for seg in 0..:
    train = candles[seg*step : seg*step + train_bars]
    test  = candles[seg*step + train_bars : seg*step + train_bars + test_bars]
    if len(test) < test_bars: break

    # 1) 训练段寻优（复用 optimize()，但用 train 切片）
    best = optimize(train, grid)

    # 2) 参数冻结，测试段回测（用同一份 cfg，warmup 仍 250）
    r = run_backtest(test, best_cfg, warmup_bars=250)

    segments.append({
        index, train_from/to, test_from/to,
        best_params, test_metrics,
        equity_curve, trades
    })
```

**汇总指标 `summary`：**

| 字段 | 含义 | 判定 |
| --- | --- | --- |
| `profitable_segments` | 样本外盈利段数 / 总段数 | ≥60% 才算稳定 |
| `median_return` | 各段收益中位数 | 不应靠单段暴赚拉高 |
| `worst_return` | 最差一段 | 衡量尾部风险 |
| `param_stability` | 相邻段最优参数一致率 | <40% 说明参数在漂移 |
| `verdict` | `stable` / `unstable` / `insufficient` | 综合上面三项 |

**关键**：测试段回测时 `warmup_bars=250` 仍生效——即测试段前 250 根只跑指标不出信号。若 `test_bars=800`，实际交易只有 550 根，这是诚实的代价。

### 2.3 `server/validation.py` — 蒙特卡洛

两种模拟，回答两个不同问题：

**A. 交易顺序打乱（trade-order shuffle）**

```
把回测的 N 笔交易 pnl 随机重排 1000 次 → 得到 1000 个总收益分布
输出：实际收益在分布中的百分位
如果实际收益 > 95% 的随机排列 → 说明交易顺序/时序起了作用（可能是真 edge，也可能是运气集中）
如果实际收益 ≈ 50% → 顺序无关，收益来自单笔平均期望
```

注意：由于复利，重排会改变最终权益；这是方法本身的特性，需在报告中说明。

**B. K 线路径扰动（candles-based）**

```
对历史 close 加 ±0.3% 随机噪声（保持 OHLC 关系），重跑回测 200 次
输出：收益分布、5% 分位、盈利概率
若原始收益落在分布左尾 → 原始结果依赖特定价格路径，脆弱
```

**性能**：200 次 × 800 根 × 指标计算约需数秒至数十秒，必须走后台任务 + 进度轮询，不能同步阻塞 HTTP 请求。

### 2.4 参数敏感性（附加）

固定其他参数，单维扫描：

```
threshold: 25..55 step 2
stop_atr_mult: 1.2..3.2 step 0.2
tp_rr: 1.2..3.2 step 0.2
```

输出热力图数据：`{x, y, score}`。判定：最优点周围一圈分数接近 → 稳定平台；尖峰 → 过拟合。

---

## 3. API 设计

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/history/status` | 各 symbol/interval 的 bars 数、时间跨度、最新同步时间 |
| POST | `/api/history/sync` | `{symbol, interval, target_bars}` → 后台同步任务 id |
| GET | `/api/history/sync/{job_id}` | 同步进度 |
| POST | `/api/walkforward` | `{symbol, interval, train_bars, test_bars, step_bars, overrides}` → 后台任务 id |
| GET | `/api/walkforward/{job_id}` | 进度 + 结果 |
| POST | `/api/montecarlo` | `{symbol, interval, limit, runs, mode}` → 后台任务 id |
| GET | `/api/montecarlo/{job_id}` | 进度 + 结果 |
| POST | `/api/sensitivity` | `{symbol, interval, limit, param}` → 热力图数据（同步，秒级） |

**兼容性**：现有 `/api/backtest`、`/api/optimize` 保持不变，但内部改为优先读本地缓存，缓存未命中时回退到实时 API（并提示用户先同步）。

**长任务统一模式**：`POST` 返回 `{job_id}`，用 `asyncio.Task` + 内存字典存状态；`GET` 轮询 `{status, progress, result, error}`。进程重启后任务丢失（可接受，Phase 2 不做持久化队列）。

---

## 4. 前端设计

新增**「验证」标签页**（与"回测"并列），三块内容：

```
┌─ 数据准备 ────────────────────────────────┐
│  ETH/USDT  1h  ▼   已缓存 8760 根           │
│  [同步 12 个月历史]  进度条                 │
│  ⚠ 5m 最多约 35 天，长周期验证请用 1h/4h    │
└──────────────────────────────────────────┘
┌─ 滚动样本外 ──────────────────────────────┐
│  训练 4000 / 测试 800 / 步进 800  [开始]    │
│  段 | 训练区间 | 测试区间 | 收益 | 回撤 | 参数│
│  结论：unstable — 6 段中仅 2 段盈利          │
└──────────────────────────────────────────┘
┌─ 蒙特卡洛 ────────────────────────────────┐
│  收益分布直方图 + 实际收益百分位线           │
│  盈利概率 62% · 5% 分位 -8.3%               │
└──────────────────────────────────────────┘
```

保持暖色主题、11px 最小字号、4.5:1 对比度、键盘焦点等已建立的规范。

---

## 5. 风险与取舍

| 风险 | 处理 |
| --- | --- |
| Gate 只给 10000 根 | 明确告知用户周期上限，推荐 1h/4h；不伪造更早数据 |
| 长任务占内存 | 单实例同时只跑 1 个验证任务（锁），结果只保留最新一份 |
| 蒙特卡洛耗时 | 后台任务 + 进度；runs 默认 200，上限 1000 |
| 复利下重排失真 | 报告里注明"顺序打乱会改变复利路径，仅作稳健性参考" |
| 用户误读结论 | `verdict` 用红/绿大字 + 人话解释，不用技术黑话 |

---

## 6. 明确不做

- 不做机器学习预测（那是 Phase 3 之后）；
- 不做多币种组合验证（先单币种单周期）；
- 不做持久化任务队列 / 分布式（进程内 Task 足够）；
- 不改策略打分、权重、阈值；
- 不改实盘代码（仍是 WIP 状态）。

---

## 7. 实施顺序与验收

| 步骤 | 内容 | 验收 |
| --- | --- | --- |
| 1 | `history.py` + 两个接口 | 能同步 1h 8760 根，二次同步无重复、增量正确 |
| 2 | 回测/寻优改读缓存 | 断网仍能跑回测（用已缓存数据） |
| 3 | Walk-Forward + 接口 | 1h 数据产出 ≥6 段样本外，每段参数独立 |
| 4 | 蒙特卡洛 + 接口 | 200 次扰动在合理时间完成，输出分布 |
| 5 | 参数敏感性 | 热力图数据正确 |
| 6 | 前端验证页 | 三块内容可操作，结论可读 |
| 7 | 文档 + 单测 | `docs/validation-report.md` 写明当前策略可信度结论 |

**总验收**：对一个已知过拟合的参数组合，Phase 2 应能明确给出 `unstable` 判定——如果它把明显过拟合的组合也判成 `stable`，设计失败。

---

## 8. 需要你拍板的三点

1. **验证主周期**：默认 1h（14 个月）可以吗？还是优先 4h（55 个月、样本更长但交易少）？
2. **训练/测试比例**：默认 4000/800（5:1）、步进 800，约 6 段。可接受吗？
3. **是否接受"结论可能是不建议实盘"**：Phase 2 很可能得出策略不稳定的结论，这个结果要不要如实展示在页面上？
