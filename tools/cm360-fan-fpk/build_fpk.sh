#!/bin/bash
set -e
D=/tmp/cm360-fan/cm360-fan
cp /tmp/fan_server.py "$D/app/server/fan_server.py"
chmod +x "$D/app/server/fan_server.py"

cat > "$D/manifest" << 'EOF'
appname               = cm360-fan
version               = 1.0.0
display_name          = CM360 风扇调速
desc                  = RTD1296 CM360 硬件 PWM 风扇调速（支持手动与硬盘温度自动曲线）
platform              = arm
source                = thirdparty
maintainer            = xiaoabiao
distributor           = xiaoabiao
desktop_uidir         = ui
desktop_applaunchname = cm360-fan.Application
service_port          = 18360
EOF

cat > "$D/config/privilege" << 'EOF'
{
    "defaults": {
        "run-as": "root"
    }
}
EOF

cat > "$D/app/ui/config" << 'EOF'
{
    ".url": {
        "cm360-fan.Application": {
            "title": "CM360 风扇调速",
            "icon": "images/icon_{0}.png",
            "type": "iframe",
            "protocol": "http",
            "port": "18360",
            "url": "/",
            "allUsers": false,
            "control": {
                "accessPerm": "readonly"
            }
        }
    }
}
EOF

sed -i 's|^CMD=""|CMD="python3 ${TRIM_APPDEST}/server/fan_server.py"|' "$D/cmd/main"
chmod +x "$D/cmd/"*
rm -f "$D/app/.DS_Store" "$D/app/ui/.DS_Store" "$D/app/ui/images/.DS_Store"

cd /tmp/cm360-fan
fnpack build --directory cm360-fan
ls -la /tmp/cm360-fan/*.fpk
