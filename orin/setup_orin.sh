#!/bin/sh
# Orin NX 一次設定（需要 sudo）：sudo ~/cupola360/orin/setup_orin.sh
#  1. eth0 設固定 IP 192.168.2.50/24（接攝影機，無閘道，不影響 Wi-Fi 上網）
#  2. 安裝並啟用 systemd 服務（開機自動啟動、當掉自動重開）
#  3. 允許免密碼 restart 這兩個服務
set -e
if [ "$(id -u)" -ne 0 ]; then
  echo "請用 sudo 執行：sudo $0"; exit 1
fi
DIR="$(cd "$(dirname "$0")" && pwd)"

# 1. eth0 固定 IP（NetworkManager）
if nmcli -t -f NAME con show | grep -qx cupola-eth0; then
  nmcli con delete cupola-eth0 >/dev/null
fi
nmcli con add type ethernet ifname eth0 con-name cupola-eth0 \
  ipv4.method manual ipv4.addresses 192.168.2.50/24 ipv4.never-default yes \
  ipv6.method disabled connection.autoconnect yes connection.autoconnect-priority 100 >/dev/null
nmcli con up cupola-eth0 >/dev/null 2>&1 || echo "（eth0 目前沒接線，接上攝影機後會自動套用）"
echo "eth0 設定完成：192.168.2.50/24"

# 2. 服務
pkill -x mediamtx 2>/dev/null || true
pkill -f "python3 /home/nvidia/cupola360/web_viewer.py|python3 web_viewer.py" 2>/dev/null || true
sleep 1
install -m 644 "$DIR/cupola-mediamtx.service" /etc/systemd/system/
install -m 644 "$DIR/cupola-viewer.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now cupola-mediamtx.service cupola-viewer.service

# 3. sudoers
install -m 440 "$DIR/cupola.sudoers" /etc/sudoers.d/cupola
visudo -cf /etc/sudoers.d/cupola

sleep 3
systemctl --no-pager --lines=0 status cupola-mediamtx.service cupola-viewer.service
echo
echo "完成。網頁：http://$(hostname -I | cut -d" " -f1):8000"
