@echo off
chcp 936 >nul
setlocal enabledelayedexpansion

REM ============================================================
REM  MF-Timing 一键启动脚本（Windows）
REM
REM  用途：双击即可启动 Web 应用，自动处理三个最常见的启动问题：
REM        1. 虚拟环境缺失    -> 打印安装命令后退出，避免报 ModuleNotFoundError
REM        2. 行情缓存缺失    -> 提示先跑数据下载脚本，避免回测直接报错
REM        3. 8501 端口被占用 -> 自动改用 8502，避免 "Port is not available"
REM
REM  停止服务：在本窗口按 Ctrl+C
REM ============================================================

REM 切换到脚本所在目录（双击运行时当前目录可能不是项目根目录）
cd /d "%~dp0"

echo ============================================
echo   MF-Timing 多因子回测系统 - 启动中
echo ============================================
echo.

REM ---------- 检查 1：虚拟环境 ----------
if not exist ".venv\Scripts\python.exe" (
    echo [错误] 未找到虚拟环境 .venv
    echo        请先在本目录依次执行：
    echo            python -m venv .venv
    echo            .venv\Scripts\python.exe -m pip install -r requirements.txt
    echo.
    pause
    exit /b 1
)

REM ---------- 检查 2：行情数据缓存 ----------
if not exist "data_cache\daily" (
    echo [错误] 未找到行情缓存目录 data_cache\daily
    echo        首次运行需要先下载数据（约 10-20 分钟，需联网）：
    echo            .venv\Scripts\python.exe scripts\download_data.py
    echo.
    pause
    exit /b 1
)

REM ---------- 检查 3：端口占用 ----------
REM 用 netstat 查看 8501 是否处于 LISTENING 状态（有匹配行说明已被占用）
REM 注意：这里用纯 cmd 命令，避免在 bat 中嵌套 Python 单行代码引发解析问题
netstat -ano | findstr ":8501 " >nul 2>&1
if not errorlevel 1 (
    set "PORT=8502"
    echo [提示] 8501 已被占用（可能已有一个服务在运行），自动改用 8502。
    echo        如果 8502 也无法打开，请先关闭多余的 python 进程再试。
) else (
    set "PORT=8501"
)

echo.
echo 即将启动，浏览器地址：http://localhost:!PORT!
echo 若浏览器未自动弹出，手动复制上面的地址到地址栏即可。
echo 停止服务：在本窗口按 Ctrl+C
echo.

REM ---------- 启动 Web 应用 ----------
REM 不加 --server.headless 参数，Streamlit 会自动打开系统默认浏览器
".venv\Scripts\python.exe" -m streamlit run app\streamlit_app.py --server.port !PORT!

REM 服务退出后保留窗口，方便查看报错信息
echo.
echo 服务已停止。若上方有红色报错，请截图反馈。
pause
