#!/usr/bin/env bash
# 在当前用户的 systemd 管理器下安装或更新每日采集任务。
set -euo pipefail
cd "$(dirname "$0")/.."
python="$PWD/.venv-power/bin/python"
"$python" -c 'import powerkit.datasource.daily_news'
units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
mkdir -p "$units"
home=$("$python" -c 'from powerkit.settings import Settings; print(Settings.from_env().home.resolve())')
# systemd 会展开百分号说明符。拒绝无法直接嵌入单元文件的路径。
for path in "$PWD" "$home"; do
    case "$path" in
        *[%$\"\\]*|*$'\n'*) echo "不支持的路径 $path" >&2; exit 1 ;;
    esac
done
cat > "$units/powerkit-news.service" <<EOF
[Unit]
Description=PowerKit daily public market news

[Service]
Type=oneshot
WorkingDirectory=$PWD
Environment="POWER_HOME=$home"
ExecStart="$python" -m powerkit.datasource.daily_news
TimeoutStartSec=20min
UMask=0077
EOF
cat > "$units/powerkit-news.timer" <<'EOF'
[Unit]
Description=Collect PowerKit market news daily at 08:00 Shanghai time

[Timer]
OnCalendar=*-*-* 08:00:00 Asia/Shanghai
Persistent=true
AccuracySec=1min

[Install]
WantedBy=timers.target
EOF
systemctl --user daemon-reload
systemctl --user enable --now powerkit-news.timer
systemctl --user list-timers --all powerkit-news.timer
