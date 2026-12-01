# MF-Timing：A股多因子选股量化系统

以沪深300成分股为股票池，用 7 个候选因子（价值/质量/动量/反转/低波/规模）做截面选股，经样本内 IC 检验筛选后等权合成，月频调仓 Top 20%；自研事件驱动回测引擎，与沪深300基准做样本内外对比。

> 择时模块（双均线 + 波动率目标）已实现但**默认关闭**：消融实验显示它在样本内外都降低夏普与收益，仅小幅收窄回撤，因此最终版本不启用。详见 `configs/default.yaml` 中 timing 段注释。

## 快速开始（从零复现）

**前置要求**：Python 3.12（依赖版本按 3.12 锁定，见 `requirements.txt`）；首次运行需联网下载数据；Windows / macOS / Linux 均可，以下命令以 Windows 为例。

```bash
git clone https://github.com/ljhhh0902/mf-timing.git
cd mf-timing

# 1) 创建虚拟环境并安装锁定版本的依赖
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
# macOS / Linux 改用：
# python3 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt

# 2) 一次性预拉全量数据（约 300 只 × 行情/估值/ROE；10-20 分钟；断点续传，可重复执行）
#    产出 data_cache/ 约 81MB，已被 .gitignore 排除，不随仓库分发
.venv\Scripts\python.exe scripts/download_data.py

# 3) 冒烟测试：5 只股票买入持有，验证引擎闭环（约 1 分钟）
.venv\Scripts\python.exe run_backtest.py --smoke

# 4) 完整回测（完全离线，只读 data_cache；结束后写出 reports/ 全套指标与图表）
.venv\Scripts\python.exe run_backtest.py

# 5) 消融实验示例：强制开启择时，结果单独输出
.venv\Scripts\python.exe run_backtest.py --timing --out reports/ablation_timing

# 6) Web 应用（Windows 也可直接双击 start_app.bat）
.venv\Scripts\python.exe -m streamlit run app/streamlit_app.py
```

> **为什么统一写 `.venv\Scripts\python.exe`**：避免忘记激活虚拟环境而误用系统 Python，触发 `ModuleNotFoundError`。

**复现校验**：第 4 步结束后，`reports/metrics.json` 应与技术报告中的结果表一致（累计 323.8%、年化 16.2%、夏普 0.92、最大回撤 -29.5%）。若偏差超过 1 个百分点，通常是 akshare 上游修订了历史行情或前复权因子，属数据源变动而非代码问题；可比对 `reports/nav.csv` 定位差异起始日期。

数据源为 akshare（免费）：行情主源为新浪前复权（东财备用），估值来自百度股市通，ROE 来自新浪财务指标，行业用申万一级，成分股用中证指数官网。所有数据落盘 `data_cache/` 的 parquet，只拉一次；**入缓存前有数据质量校验**（负价格、异常涨跌幅会被拒收）。

数据可信度可复核：

```bash
python scripts/verify_sources.py     # 10 只抽样：新浪 vs 东财原始价比对 + 复权健康检查
```

实测结论：原始价两源逐日一致（仅 2–3 天有 ≤0.4 元的历史修订）；**东财前复权在本环境返回负价格（10 只中 5 只）**，这正是行情主源选择新浪的原因。脚本运行后会输出 `reports/source_verification.csv`，数据源筛选过程记录在技术报告中。

## 仓库结构

克隆后看到的全部内容（43 个受版本控制的文件）：

```text
mf-timing/
├── README.md                     本文件：复现步骤、架构说明、A股规则
├── requirements.txt              依赖清单（8 个包，版本锁定，Python 3.12）
├── run_backtest.py               命令行入口：回测 + 指标 + 图表 + IC 检验报告
├── start_app.bat                 Windows 一键启动 Web 应用（自检环境与端口）
├── .python-version               Python 版本声明（3.12）
├── .gitignore / .gitattributes   版本控制配置（排除缓存日志、统一换行符）
├── .streamlit/config.toml        Streamlit 项目配置（关闭统计上报）
├── configs/
│   └── default.yaml              全部策略参数（含消融取舍的注释记录）
├── src/                          四层内核（34 个模块，依赖单向 ①→②→③→④）
│   ├── data/                     ① 数据层
│   │   ├── loader.py             akshare 接入、前复权、质量校验、停牌/上市天数
│   │   ├── cache.py              parquet 原子缓存（先写 .tmp 再改名，防半写）
│   │   ├── calendar.py           交易日历与调仓日计算
│   │   └── realtime.py           实时行情快照（演示用，只读、不写缓存、不进回测）
│   ├── factors/                  ② 计算层（因子）
│   │   ├── registry.py           因子注册表（元数据、依赖字段、预热周期）
│   │   ├── zoo/                  7 个因子实现（价值/质量/反转/动量/低波/规模）
│   │   ├── preprocess.py         MAD 去极值、市值+行业中性化、截面标准化
│   │   └── ic.py                 RankIC/ICIR 检验、分层回测
│   ├── strategy/                 ② 计算层（策略）
│   │   ├── base.py               策略基类（统一 target_weights 接口）
│   │   ├── combine.py            因子合成与 ICIR 筛选
│   │   ├── timing.py             双均线 + 波动率目标（默认关闭，可复现消融）
│   │   ├── mf_strategy.py        多因子策略主流程（prepare + 出权重）
│   │   └── prepared.py           预处理产物封装（供 Web 缓存复用）
│   ├── engine/                   ③ 回测层
│   │   ├── engine.py             事件驱动主循环（t 日信号、t+1 开盘成交）
│   │   ├── broker.py             撮合与费用（佣金/印花税/过户费/滑点）
│   │   ├── portfolio.py          持仓记账与 T+1 可卖数量（FIFO 批次）
│   │   └── orders.py             订单与成交数据结构
│   └── analytics/                ④ 展示层（分析）
│       ├── metrics.py            绩效指标（quantstats 口径）
│       ├── plots.py              净值/回撤/热力图/IC/分层图
│       └── attribution.py        超额收益三层分解 + CAPM/FF3 回归
├── app/                          ④ 展示层（Web）
│   ├── backend.py                服务层：缓存编排、回测调用、归因计算
│   └── streamlit_app.py          5 个标签页的可视化前端
└── scripts/
    ├── download_data.py          全量数据预拉取（断点续传、指数退避重试）
    ├── verify_sources.py         数据源交叉验证（新浪 vs 东财原始价）
    └── analyze_attribution.py    归因分析脚本（输出 CSV 供报告引用）
```

运行后会在本地生成以下目录（均不纳入版本控制）：

```text
data_cache/      行情/估值/ROE 的 parquet 缓存（约 81MB，由 download_data.py 重建）
reports/         正式回测输出（nav/fills/metrics/图表，由 run_backtest.py 生成）
reports_smoke/   冒烟测试输出（5 只股票工程自检，非正式结果）
```

## 数据清洗与复权处理

数据从接口到进入回测，依次经过六步处理（实现见 [src/data/loader.py](src/data/loader.py)）：

**第 1 步｜股票池对齐**
取中证指数官网的沪深300成分股（300 只），按代码去重；以沪深300指数的交易日作为全市场日历基准（指数有行情的日期即开市日）。

**第 2 步｜字段与单位统一**
统一为 `date/open/high/low/close/volume/amount`；成交量统一换算为「手」（新浪返回股，÷100；东财本就是手）；所有价格列强制转 float，避免 object 类型参与计算。

**第 3 步｜复权处理（前复权 qfq）**
行情统一使用**前复权**价格，用于因子计算、收益计算与撮合成交：

| 项目 | 处理 | 原因 |
|---|---|---|
| 复权方式 | 前复权（qfq） | 历史价格与当前价格可比，收益率序列在除权除息日不跳空；后复权也可，但前复权数值更接近当前真实价位，便于核对 |
| 适用环节 | 因子、净值、订单撮合、持仓估值 | 全流程同一套价格体系，避免"因子用复权价、成交用原始价"导致收益口径错配 |
| 除权除息日 | 复权序列价格连续，不产生假跌 | 分红被视为再投资（见下方"已知简化"） |
| 原始价用途 | 仅用于跨源校验 | `scripts/verify_sources.py` 比对原始价，避免复权算法差异干扰判断 |

> **已知简化（报告中披露）**：回测在复权价格体系内记账，等价于"分红自动再投资、不派现金"；因此 100 股整手与"最低 5 元佣金"按复权价计算，与真实名义价格存在差异。若改用原始价记账，需要单独处理分红现金流，本项目未做该细化。

**第 4 步｜数据质量校验（入缓存前强制门禁）**

| 规则 | 阈值 | 处理 |
|---|---|---|
| 价格必须为正 | ≤ 0 即判脏 | 拒绝入库，触发重试/换源 |
| 正常交易日涨跌幅 | 绝对值 > 45% 判脏 | 拒绝入库（主板 ±10%、双创 ±20%，45% 已极宽松） |
| 停牌复牌日 | 与前一行间隔 > 20 个自然日 | **豁免**涨跌幅校验（如盐湖股份 2021-08-10 复牌当日 +306% 是真实行情） |
| 行数下限 | < 5 行 | 拒绝（代码或数据源错配）；< 60 行仅告警（次新股） |

**第 5 步｜停牌与上市天数**
个股按市场日历 reindex，缺失日即停牌：`suspended=True` 禁止交易，估值用前收盘价前向填充（不制造假跌）；首个有行情日之后满 250 个交易日（`min_listed_days`）才允许入选，缓解次新股与部分幸存者偏差。

**第 6 步｜估值与财务数据的时点处理（PIT）**
估值（市值/PE/PB）为百度股市通的稀疏序列（约 15 天一个点），按调仓日历前向填充；年度 ROE 取每年年报值，按"报告期 + 4 个月"（次年 4 月 28 日）作为可用日再前向填充，**避免用到尚未披露的财务数据**。行业缺失记为"未知"，不参与行业哑变量。

缓存写入采用**原子写**（先写 `.tmp` 再改名），拉取中断不会留下损坏文件。


## 架构（四层分离）

```
④ 展示层  app/streamlit_app.py(页面) app/backend.py(服务层，缓存编排)
          src/analytics/   metrics.py(指标) plots.py(出图) attribution.py(归因)
③ 回测层  src/engine/      engine.py(主循环) broker.py(撮合/费用) portfolio.py(记账)
② 计算层  src/factors/     registry.py(因子注册表) zoo/(7因子) preprocess.py ic.py
          src/strategy/    combine.py(合成) timing.py(择时) prepared.py(缓存产物) mf_strategy.py
① 数据层  src/data/        loader.py(akshare) cache.py(parquet) calendar.py(交易日历)
```

层间契约：数据层只暴露 `get_panel()`；策略只输出 `target_weights(date)`；引擎负责拆单、整手、T+1 校验与撮合；展示层不 import 任何回测代码。Web 应用与命令行入口共用同一套内核，不存在"网页一套、脚本另一套"。

### 四层代码地图（每个包的 `__init__.py` 顶部有完整分层说明）

| 层 | 目录 | 文件与职责 | 允许依赖 |
|---|---|---|---|
| **① 数据层** | `src/data/` | `loader.py` 数据接入/复权/停牌/质量校验；`cache.py` parquet 原子缓存；`calendar.py` 交易日历与调仓日 | 仅 pandas/akshare，不依赖上层 |
| **② 计算层** | `src/factors/`<br>`src/strategy/` | `registry.py`+`zoo/` 因子库；`preprocess.py` 去极值/中性化/标准化；`ic.py` IC 检验；`combine.py` 合成；`timing.py` 择时；`mf_strategy.py`/`prepared.py` 出目标权重 | ① 数据层 |
| **③ 回测层** | `src/engine/` | `engine.py` 主循环；`broker.py` 撮合与费用；`portfolio.py` 持仓记账；`orders.py` 订单结构 | ① panel + 策略接口，不依赖展示层 |
| **④ 展示层** | `src/analytics/`<br>`app/` | `metrics.py` 指标；`plots.py` 图表；`attribution.py` 归因；`app/backend.py` 服务层；`app/streamlit_app.py` 页面 | 只消费净值与成交数据 |

依赖方向是单向的 **① → ② → ③ → ④**：下层不认识上层。比如 `metrics.py` 可以直接对一份手工构造的净值序列做测试，不需要启动引擎。

## Web 应用（带后端）

**Windows 一键启动（推荐）**：双击项目根目录的 `start_app.bat`。脚本会自动完成三件事：
检查虚拟环境与行情缓存是否齐备、检测 8501 端口是否被占用（被占用则自动改用 8502）、
启动后自动打开浏览器。关闭服务在本窗口按 Ctrl+C。

命令行方式：

```bash
streamlit run app/streamlit_app.py     # 默认 http://localhost:8501
```

- **真实后端**：点击侧边栏「运行回测」后调用同一套引擎现场计算（首次约 1 分钟，有磁盘缓存后为秒级），不是预先渲染的静态页面。
- **参数策略**：策略参数（因子集合、入选门槛、合成方式、选股比例、单票上限、调仓频率、择时）为样本内消融实验确定的最终配置，**只读展示**；执行环境（初始资金、佣金、印花税、滑点）作为券商条件可现场调整，用于演示交易成本对净值的影响，调整后页面会提示结果不可与技术报告直接比较。需要做策略参数对比实验时用命令行入口（如 `python run_backtest.py --top-pct 0.30`）或修改 `configs/default.yaml` 后重启。
- **五个页面**：回测概览（净值对比+回撤+月度热力图+分段绩效表）、因子检验（IC 表+IC 曲线+分层）、持仓与交易、收益归因（超额指标卡片+三层分解+FF3）、数据与说明（数据覆盖+实时行情演示+策略口径）。
- **实时行情（演示）**：「数据与说明」页可拉取 akshare 最新快照（东方财富源），只读展示、不写缓存、不参与回测，因此不影响任何报告数字。
- **两级缓存**：行情面板与因子预处理结果同时做内存缓存和磁盘缓存（`data_cache/prepared/`），改执行环境为秒级响应，答辩前可先预热。

### 浏览器与端口说明

- **浏览器**：不限定 Chrome。Streamlit 是"Python 后端 + 浏览器客户端"，Edge / Chrome / Firefox 均可，
  Edge 与 Chrome 同为 Chromium 内核，兼容性一致。窗口未自动弹出时，把终端里的
  `Local URL: http://localhost:8501` 复制到浏览器地址栏即可。
- **端口被占用**：如果启动命令里显式写了 `--server.port 8501`，端口被占用时会直接报
  `Port 8501 is not available` 并退出，**不会**自动换端口。推荐用 `start_app.bat`
  （它会先检测 8501，被占用则自动改用 8502，见脚本第 45–55 行）；
  也可手动指定其他端口：`streamlit run app/streamlit_app.py --server.port 8600`。
- **换一台电脑演示**：需要项目代码 + `requirements.txt` 装依赖 + `data_cache/` 目录；
  若没有缓存数据，先执行一次 `python scripts/download_data.py`（需联网）。

### 常见问题排查

| 现象 | 原因 | 处理 |
|---|---|---|
| 浏览器显示"无法访问此页面" | 后端进程已退出（窗口被关、电脑休眠、进程被系统清理） | 重新双击 `start_app.bat`，服务会立即恢复 |
| 页面提示 "Source file changed" | 代码在服务运行期间被修改 | 点页面右上角的 Rerun 重新加载 |
| 控制台报 "Port 8501 is not available" | 已有一个实例占着端口 | 用 `start_app.bat`（自动改用 8502）；或按下方「端口抢占」一键清理 |
| 连续点几次启动按钮后越点越失败 | 每次启动都新起进程、旧进程不退出，失败后子进程残留 | 先按下方「端口抢占」清理，再启动一次 |
| 报 ModuleNotFoundError | 用了系统 Python 而不是项目虚拟环境 | 用 `start_app.bat`；或显式调用 `.venv\Scripts\python.exe -m streamlit run app\streamlit_app.py` |
| 回测报数据缺失 / FileNotFound | `data_cache` 不完整 | 先执行 `python scripts/download_data.py` 补齐缓存 |
| 页面一直显示"正在运行回测…" | 首次运行需要计算因子（约 1 分钟） | 耐心等待；二次打开有磁盘缓存，为秒级 |

### 端口抢占：一键排查与清理

**根因**：VS Code 的绿三角、双击 `start_app.bat`、终端命令，每执行一次都会新起一个后端进程，
**旧进程不会自动退出**。第二次起就抢不到 8501 而失败；失败进程的子进程还可能残留，
于是越点越多，最后系统里堆着七八个进程互相抢端口。

**一条规则**：只要网页还能打开，就**不要重新启动服务**。只有改了 Python 代码需要让新代码生效时才重启。

**第一步｜查端口**（有输出 = 已有实例在跑，直接打开浏览器即可；无输出 = 空闲，可以启动）：

```powershell
Get-NetTCPConnection -LocalPort 8501 -State Listen -ErrorAction SilentlyContinue
```

**第二步｜一键清理全部残留进程**：

```powershell
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -like '*streamlit*' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
```

**第三步｜等 3 秒再启动**。刚被结束的监听端口可能处于 TIME_WAIT，立即重启仍会报端口不可用；
等待几秒或直接改用 8502 即可。

**查看还有几个 Streamlit 进程在跑**：

```powershell
(Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -like '*streamlit*' }).Count
```

正常状态是 `1`（你正在用的那一个）。如果是 `0`，说明服务没启动；大于 `1`，说明有残留需要清理。


## 防未来函数（四道防线）

1. 引擎时序：t 日收盘出信号 → t+1 开盘价撮合（借鉴 backtrader 主循环时序，代码自研）
2. IC 标签：t+1 起算的未来 21 日收益，与执行假设对齐
3. 财务数据：年度 ROE 按"报告期+4个月"披露滞后使用（PIT）
4. 预处理：归一化统计量只用样本内数据拟合

## A股规则

T+1（持仓按批次管理可卖数量）、100 股整手、一字涨跌停不可成交（主板±10%，创业/科创±20%）、停牌禁交易、佣金万2.5(最低5元)/印花税卖出万5/过户费万0.1/滑点双边万10（全部可在 `configs/default.yaml` 调整）。

## 开源借鉴声明

仅借鉴设计思想：backtrader（主循环时序、订单现金预演、Analyzer 外置思想；GPL-3.0 未复制代码）、qlib（MAD 去极值/截面标准化/训练期 fit 防泄漏思路、RankIC 口径）、quantstats（指标口径与报告结构）、Vibe-Trading（因子元数据注册格式）。详见各模块 docstring。

## 当前状态

- [x] 数据层 + 缓存 + 交易日历 + 数据质量校验
- [x] 回测引擎（含费用/T+1/整手/涨跌停/停牌）
- [x] 指标层（quantstats 口径）+ 冒烟测试
- [x] 因子库 7 因子 + 中性化预处理 + RankIC 检验 + 等权合成
- [x] 全量回测（样本内外）+ 择时消融实验
- [x] 图表输出（净值对比/回撤/月度热力图/IC/分层）
- [x] 超额收益归因（三层分解 + CAPM/FF3）+ 参数消融
- [x] Web 应用（Streamlit：只读参数展示、5 个页面、两级缓存）

## 归因脚本

```bash
python scripts/analyze_attribution.py   # 输出 reports/attribution.csv 与 ff3_regression.csv
```
