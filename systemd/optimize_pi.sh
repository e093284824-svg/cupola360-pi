#!/bin/sh
# 樹莓派優化（需要 sudo）：sudo ~/cupola360/systemd/optimize_pi.sh
# 1. 系統紀錄（journal）最多 50MB（原本約 700MB，SD 卡快滿）
# 2. 關閉 apt 自動更新（背景跑好幾分鐘，剛好斷電可能弄壞系統）；要更新時手動 sudo apt update && sudo apt upgrade
# 3. 移除 snap（lxd、core20、core22、snapd），停用 snapd（約 600MB、開機慢約 45 秒；lxd 裡沒有容器）
# 4. 關閉藍牙（沒有在用，開機快約 10 秒）
# 不會動：kachaka 的服務、Wi-Fi、Tailscale、avahi、Cupola 錄影
if [ "$(id -u)" -ne 0 ]; then echo "請用 sudo 執行：sudo $0"; exit 1; fi
echo "優化前：$(df -h / | awk 'NR==2{print "SD 卡已用 "$3"／"$2"，剩 "$4}')"

echo "== 1. 系統紀錄上限 50MB"
mkdir -p /etc/systemd/journald.conf.d
printf '[Journal]\n# Cupola360：SD 卡小，系統紀錄最多 50MB\nSystemMaxUse=50M\n' > /etc/systemd/journald.conf.d/cupola.conf
systemctl restart systemd-journald
journalctl --vacuum-size=50M 2>&1 | tail -1

echo "== 2. 關閉 apt 自動更新"
systemctl disable --now apt-daily.timer apt-daily-upgrade.timer unattended-upgrades.service 2>&1 | grep -v "^Removed" || true
systemctl stop apt-daily.service apt-daily-upgrade.service 2>/dev/null || true

echo "== 3. 移除 snap（lxd、core20、core22、snapd）"
if command -v snap >/dev/null 2>&1; then
  if [ -n "$(timeout 30 lxc list --format csv 2>/dev/null)" ]; then
    echo "  lxd 裡有容器，跳過移除 snap"
  else
    for s in lxd core20 core22 snapd; do
      snap list "$s" >/dev/null 2>&1 && { echo "  移除 $s…"; snap remove --purge "$s" 2>&1 | tail -1; }
    done
    systemctl disable --now snapd.service snapd.socket snapd.seeded.service 2>/dev/null || true
    apt-mark hold snapd >/dev/null 2>&1 || true
  fi
fi

echo "== 4. 關閉藍牙"
systemctl disable --now hciuart.service bluetooth.service 2>/dev/null || true

sync
echo
echo "優化後：$(df -h / | awk 'NR==2{print "SD 卡已用 "$3"／"$2"，剩 "$4}')"
echo "完成。重開機後開機時間會比較快（可用 systemd-analyze 查看）。"
