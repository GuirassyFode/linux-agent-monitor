#!/bin/bash
# Linux Agent Monitor - Installer
set -e

INSTALL_DIR="$HOME/linux_agent"
VENV="$INSTALL_DIR/venv"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  Linux Agent Monitor Installer"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

# Copy agent
mkdir -p "$INSTALL_DIR"
cp "$SCRIPT_DIR/agent.py" "$INSTALL_DIR/"
chmod +x "$INSTALL_DIR/agent.py"

# Python venv + dependency
echo "Setting up Python environment..."
python3 -m venv "$VENV"
"$VENV/bin/pip" install --quiet requests
echo "✓ Installed: requests"

# Launcher wrapper
cat > "$INSTALL_DIR/run.sh" <<EOF
#!/bin/bash
source $VENV/bin/activate
python3 $INSTALL_DIR/agent.py "\$@"
EOF
chmod +x "$INSTALL_DIR/run.sh"

# Systemd service (optional)
read -p "Install as systemd service (auto-start on boot)? (y/n): " SVC
if [ "$SVC" = "y" ]; then
    cat | sudo tee /etc/systemd/system/linux-agent.service > /dev/null <<UNIT
[Unit]
Description=Linux Agentic Log Monitor
After=network.target ollama.service
Wants=ollama.service

[Service]
Type=simple
User=$USER
WorkingDirectory=$INSTALL_DIR
ExecStart=$INSTALL_DIR/run.sh monitor
Restart=on-failure
RestartSec=15
StandardOutput=journal
StandardError=journal
SyslogIdentifier=linux-agent
Environment=AGENT_LOGFILE=/var/log/app.log
Environment=AGENT_MODEL=qwen2.5-coder:14b

[Install]
WantedBy=multi-user.target
UNIT
    sudo systemctl daemon-reload
    sudo systemctl enable linux-agent
    echo "✓ Service installed"
    echo "  Edit env: sudo systemctl edit linux-agent"
    echo "  Start:    sudo systemctl start linux-agent"
    echo "  Logs:     journalctl -fu linux-agent"
fi

echo ""
echo "✅ Installation complete!"
echo ""
echo "Quick start:"
echo "  export AGENT_LOGFILE=/path/to/your/app.log"
echo "  $INSTALL_DIR/run.sh test      # verify pipeline"
echo "  $INSTALL_DIR/run.sh monitor   # start monitoring"
echo "  $INSTALL_DIR/run.sh help      # all commands"
echo ""
