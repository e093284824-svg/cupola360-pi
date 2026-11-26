#!/bin/sh
# 安裝並啟用開機自動啟動（需要 sudo）：sudo ~/cupola360/systemd/install_services.sh
set -e
if [ "$(id -u)" -ne 0 ]; then
  echo "請用 sudo 執行：sudo $0"; exit 1
fi
DIR="$(cd "$(dirname "$0")" && pwd)"

# 停掉之前用 start_*.sh 手動啟動的程式，避免埠號衝突
pkill -x mediamtx 2>/dev/null || true
pkill -f "python3 /home/leo/cupola360/web_viewer.py|python3 web_viewer.py" 2>/dev/null || true
sleep 1

install -m 644 "$DIR/cupola-mediamtx.service" /etc/systemd/system/
install -m 644 "$DIR/cupola-viewer.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now cupola-mediamtx.service cupola-viewer.service
sleep 3
systemctl --no-pager --lines=0 status cupola-mediamtx.service cupola-viewer.service
echo
echo "完成。之後開機會自動啟動。"
