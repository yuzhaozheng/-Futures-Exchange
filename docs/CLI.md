# fxe CLI

`fxe` 是网站的模型友好命令行入口。它不复制业务逻辑，而是调用本地 FastAPI：

```text
fxe -> http://127.0.0.1:8787 -> server.main:app
```

## 启动

```powershell
# 开发环境直接运行
python -m server.cli serve

# 或安装后使用
pip install -e . --no-deps
fxe serve
```

默认地址是 `http://127.0.0.1:8787`，可通过 `--base-url` 或环境变量 `FXE_BASE_URL` 修改。

## 模型推荐流程

```powershell
fxe doctor --json
fxe signal current --json
fxe analysis --interval 4h --limit 400 --json
fxe account summary --json
fxe notify status --json
fxe backtest run --interval 4h --limit 1500 --json
fxe validate walkforward --interval 4h --wait --json
```

## 输出约定

成功：

```json
{
  "ok": true,
  "command": "signal.current",
  "data": {"side": "LONG", "score": 42.1},
  "meta": {"ts": "...", "duration_ms": 12, "base_url": "..."}
}
```

失败：

```json
{
  "ok": false,
  "command": "backtest.run",
  "error": {"code": "HTTP_502", "message": "...", "hint": "..."},
  "meta": {"ts": "...", "duration_ms": 12}
}
```

非 TTY 默认输出 JSON。显式使用 `--json` 更稳定。`--compact` 输出单行 JSON，`--select` 裁剪字段：

```powershell
fxe signal current --json --select data.side,data.score,data.price
```

## 安全规则

- 写操作必须加 `--yes`。
- 实盘开平仓必须同时加 `--confirm-live --yes`。
- `--dry-run` 只展示请求，不发送写请求。
- 配置、API Key、SMTP 授权码由服务端脱敏，CLI 不自行保存密钥。
- 所有错误都使用稳定 JSON envelope，不输出 Python traceback。

退出码：

```text
0   成功
1   内部错误
2   参数/JSON 错误
3   服务不可用或超时
4   本地文件错误
5   API/任务错误
10  需要确认
```

## 命令目录

```powershell
fxe commands --json
fxe describe backtest.run --json
fxe schema --json
```

## 常用命令

### 服务与诊断

```powershell
fxe health --json
fxe doctor --json
fxe logs tail --lines 100 --json
```

### 配置与币种

```powershell
fxe config get --json
echo '{"engine":{"threshold":40}}' | fxe config set --stdin --yes --json

fxe symbols list --category hot --limit 10 --json
fxe symbols switch BTC_USDT --yes --json
```

### 行情与信号

```powershell
fxe analysis --interval 4h --limit 400 --json
fxe analysis --interval 4h --limit 400 --full --json
fxe signal current --json
fxe signal history --limit 20 --json
```

### 账户、告警与模拟盘

```powershell
fxe account summary --json
fxe account positions --json
fxe account fills --json

fxe alerts list --limit 20 --json
fxe alerts ack --yes --json

fxe paper open --side LONG --risk-pct 1 --stop 1500 --yes --json
fxe paper close --yes --json
fxe paper reset --yes --json
```

模拟盘写操作建议先看请求：

```powershell
fxe paper open --side LONG --risk-pct 1 --stop 1500 --dry-run --json
```

### 回测、寻优与验证

```powershell
fxe backtest run --interval 4h --limit 1500 --json
fxe backtest run --interval 4h --limit 1500 --overrides '{"threshold":40}' --json
fxe optimize run --interval 4h --limit 1500 --objective calmar --json

fxe history status --json
fxe history sync --interval 4h --bars 6000 --yes --wait --json

fxe validate walkforward --interval 4h --mode fixed --wait --json
fxe validate montecarlo --interval 4h --mode bootstrap --runs 200 --wait --json
fxe validate sensitivity --interval 4h --param threshold --json
```

后台任务也可以分开执行：

```powershell
fxe validate montecarlo --interval 4h --json
fxe job wait <job_id> --json
fxe job get <job_id> --json
```

### 资讯雷达

```powershell
fxe news list --limit 20 --json
fxe news list --category ETH --min-impact 3 --json
fxe news status --json
fxe news refresh --json
fxe news translate --ids id1,id2 --json
```

资讯源包括 Cointelegraph、Decrypt、Blockworks、The Block、SEC、Federal Reserve 和 Ethereum Foundation。每条资讯包含来源、发布时间、影响等级、情绪和标签。

### 邮件通知

```powershell
fxe notify status --json
fxe notify test-email --dry-run --json
fxe notify test-email --yes --json
```

### 实盘预检与确认下单

```powershell
fxe live preview --side LONG --qty 0.01 --stop 1500 --json
fxe live open --side LONG --qty 0.01 --stop 1500 --confirm-live --yes --json
fxe live close --confirm-live --yes --json
```

实盘命令是高风险操作。建议先 `live preview`，再人工核对交易所权限、止损和数量。
