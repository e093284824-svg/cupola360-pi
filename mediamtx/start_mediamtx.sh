#!/bin/sh
# 重新啟動 MediaMTX（背景執行，紀錄在 ~/mediamtx/mediamtx.log）
cd "$HOME/mediamtx"
pkill -x mediamtx 2>/dev/null
sleep 1
nohup ./mediamtx cupola.yml > mediamtx.log 2>&1 < /dev/null &
echo "started pid $!"
