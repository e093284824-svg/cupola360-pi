#!/bin/sh
# 讓樹莓派記住手機熱點（需要 sudo）：sudo ~/cupola360/systemd/setup_hotspot.sh
# - 執行時會問熱點名稱和密碼（密碼輸入時不會顯示），不用告訴別人
# - 原本的辦公室 Wi-Fi 設定（50-cloud-init.yaml）不會被修改，兩個都會自動連
# - 再執行一次可以改成另一個熱點；要刪除：sudo rm /etc/netplan/70-cupola-hotspot.yaml && sudo netplan apply
set -e
if [ "$(id -u)" -ne 0 ]; then echo "請用 sudo 執行：sudo $0"; exit 1; fi
FILE=/etc/netplan/70-cupola-hotspot.yaml

printf "手機熱點名稱（大小寫要一樣）："
read -r SSID
[ -n "$SSID" ] || { echo "沒有輸入熱點名稱，停止"; exit 1; }
printf "手機熱點密碼（輸入時不會顯示）："
stty -echo; read -r PASS; stty echo; echo
[ ${#PASS} -ge 8 ] || { echo "密碼至少要 8 個字元，停止"; exit 1; }

# 用 Python 產生 YAML，名稱或密碼裡有特殊符號也不會出錯
OLD=""
[ -f "$FILE" ] && OLD=$(cat "$FILE")
SSID="$SSID" PASS="$PASS" python3 - "$FILE" <<'EOF'
import json, os, sys
ssid, pw = os.environ["SSID"], os.environ["PASS"]
with open(sys.argv[1], "w") as f:
    f.write("# Cupola360：手機熱點（由 setup_hotspot.sh 產生）\n")
    f.write("network:\n  version: 2\n  wifis:\n    wlan0:\n      dhcp4: true\n")
    f.write("      access-points:\n        %s:\n          password: %s\n" % (json.dumps(ssid), json.dumps(pw)))
EOF
chmod 600 "$FILE"

# 先檢查設定，有錯就還原，不套用（避免 Wi-Fi 斷掉連不回來）
if ! netplan generate; then
  echo "設定有誤，已還原，Wi-Fi 沒有變動"
  if [ -n "$OLD" ]; then printf '%s\n' "$OLD" > "$FILE"; else rm -f "$FILE"; fi
  exit 1
fi
echo "會自動連的 Wi-Fi："
grep -o 'ssid="[^"]*"' /run/netplan/wpa-wlan0.conf | sed 's/ssid=/  /'
echo
echo "套用中，Wi-Fi 會重新連線，SSH 可能會停頓 10～20 秒…"
netplan apply
echo "完成：之後在有這個熱點的地方，樹莓派會自動連上。"
