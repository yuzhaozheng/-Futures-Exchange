# 多周期机会状态机与通知

> 当前版本是“影子层”：负责状态、页面展示和通知，不改变现有 4h 综合策略的自动交易决策。
> `engine.mtf.require_confirmation_for_trade` 默认 `false`，要等回测和影子运行通过后再启用。

## 周期职责

| 周期 | 职责 | 是否产生交易方向 |
| --- | --- | --- |
| 4h | 结构 Bias：EMA20/50、EMA200、ADX/DI | 是，只定义大方向 |
| 1h | 顺向确认：评分、EMA20/50、MACD 柱 | 不单独产生方向 |
| 15m | 风险预警：反向动能、波动异常、接近止损 | 否 |
| 1h 聚合临时 4h | 提前观察当前 4h 桶 | 否，只能进入 WATCH |

## 状态机

```text
IDLE
  ↓ 4h Bias 成立且价格进入观察区
WATCH
  ↓ 1h 同向确认，且未被数据延迟/风险否决
ACTIONABLE
  ↓ 仍在区域内
HOLD
  ↓ 4h 反转、1h 反向确认或价格离开区域
COOLDOWN
  ↓ 冷却结束后重新满足条件
WATCH
```

规则：

- `HOLD` 不重复通知；
- 同一 `zone_id` 内 `ACTIONABLE` 只通知一次；
- 进入失效后默认冷却 4 小时；
- 8 小时内连续两次操作失效，冷却 8 小时；
- 4h 临时状态只能触发 `WATCH`，不能直接触发 `ACTIONABLE`；
- 所有判断都只使用已收盘 K 线。

## 通知类型

| 事件 | 默认通知 | 说明 |
| --- | --- | --- |
| `WATCH` | 否 | 页面显示观察区，不默认发邮件 |
| `ACTIONABLE` | 是 | 4h 与 1h 同向，进入可操作状态 |
| `INVALIDATED` | 是 | 操作区域失效 |
| `RISK` | 是 | 15m 风险；同一风险持续期间只提醒一次，风险消失后再次出现才重新提醒 |
| `DATA_STALE` | 是 | 行情延迟超过 30 秒后提醒一次；持续异常最多每小时补一次 |
| `DATA_RECOVERED` | 是 | 行情稳定 30 秒后发一次；短暂恢复不通知 |
| 止损/止盈/成交 | 是 | 由交易执行层直接通知，不受状态机冷却影响 |

旧的“评分跌破入场阈值”提醒默认关闭（`notify.email.legacy_weakening=false`），避免和多周期状态机重复；需要兼容旧行为时可以手动开启。

## 通知时间点

| 周期 | 收盘时间（Asia/Shanghai） | 用途 |
| --- | --- | --- |
| 15m | 每小时 `00/15/30/45` 分 | 风险检查 |
| 1h | 每小时整点 | 操作确认 |
| 4h | `00/04/08/12/16/20` | 正式 Bias 更新 |
| 1h 重放 | 每小时整点 | 临时 4h，只用于 WATCH |
| 止损/止盈 | 每秒检查 | 执行层独立通知 |

通知间隔：

- `HOLD` 期间不发操作通知，可以持续数小时甚至数天；
- 同一 Zone 的 `ACTIONABLE` 只发一次；
- 同一类 15m 风险在一个持续区间内只发一次，风险消失后再出现才重新提醒；
- 行情延迟超过 30 秒才发送；恢复稳定 30 秒后才发送恢复；持续异常最多每小时补一次；
- 操作失效后默认静默 4 小时，连续两次失效后静默 8 小时；
- 同一根 4h 收盘如果已经发送综合推荐变动，则跳过重复的 MTF 状态邮件。

## 配置

```json
{
  "engine": {
    "mtf": {
      "enabled": true,
      "bias_interval": "4h",
      "confirm_interval": "1h",
      "risk_interval": "15m",
      "require_confirmation_for_trade": false,
      "confirmation_bars": 1,
      "zone_atr": 0.75,
      "exit_atr": 1.25,
      "bias_adx_min": 23,
      "min_provisional_bars": 2,
      "watch_timeout_bars": 4,
      "cooldown_bars": 4,
      "failed_action_cooldown_bars": 8,
      "failed_action_window_hours": 8,
      "max_action_failures": 2,
      "risk_atr_lookback": 20,
      "risk_atr_spike": 1.8,
      "risk_veto": false,
      "risk_cooldown_sec": 1800,
      "stale_repeat_sec": 1800
    }
  },
  "notify": {
    "events": {
      "watch": false,
      "actionable": true,
      "invalidated": true,
      "risk": true,
      "data_stale": true,
      "cooldown": false
    }
  }
}
```

## 去重与恢复

- `engine_mtf_v1` 保存当前状态、Zone、冷却时间和上次事件；
- `alerts.dedupe_key` 保证同一状态事件只落库一次；
- `notify_cursor_v1` 持久化通知游标，服务重启后可以补发未处理事件；
- 1h/15m 行情在 MarketFeed 中按 10 秒刷新，正常通知延迟约为数秒到十几秒；SMTP 送达时间另计。
- 币种、状态版本或关键 MTF 配置改变时，状态机会安全回到 `IDLE`。

## 测试

```powershell
.\.venv\Scripts\python.exe tests\test_mtf.py
.\.venv\Scripts\python.exe tests\test_email_notify.py
.\.venv\Scripts\python.exe tests\test_strategy_v2.py
```
