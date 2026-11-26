#!/bin/sh
# 重新啟動網頁伺服器（背景執行，紀錄在 web_viewer.log）
cd "$(dirname "$0")"
pkill -f "python3 web_viewer.py" 2>/dev/null
sleep 1
nohup python3 web_viewer.py "$@" > web_viewer.log 2>&1 < /dev/null &
echo "started pid $!"
