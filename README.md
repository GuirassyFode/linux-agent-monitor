# 🤖 Linux Agentic Log Monitor

A **local AI agent** that watches your Linux log files, investigates anomalies using diagnostic tools, and recommends (or executes) actions — all running on your own machine via [Ollama](https://ollama.ai). No cloud. No API keys.

![Python](https://img.shields.io/badge/python-3.10+-blue)
![Ollama](https://img.shields.io/badge/ollama-local-green)
![License](https://img.shields.io/badge/license-MIT-orange)

---

## How It Works

```
New log anomaly detected
        ↓
  Agent reads error lines
        ↓
  🤔 "I need more context"  ←──────────────────┐
        ↓                                       │
  Calls a Tool (metrics, journal, ps...)        │
        ↓                                       │
  Gets result → thinks again ───────────────────┘
        ↓
  📋 Final Diagnosis (severity, root cause, actions)
        ↓
  ⚡ Human Validation Gate
        ↓
  Action executes (or skipped)
```

---

## Features

- 🔄 **Agentic loop** — AI calls tools iteratively to investigate before concluding
- 🛠️ **Built-in diagnostic tools** — system metrics, process list, journal logs, network, open files
- 🔒 **Human gate** — no action runs without your approval
- 📊 **Live HTML dashboard** — auto-refreshing, no server needed
- 📝 **JSON reports** — every incident saved with full diagnosis
- ⚙️ **Fully configurable** via environment variables
- 🚀 **Systemd service** — runs on boot, restarts on failure

---

## Requirements

- Linux (Ubuntu, Debian, RHEL, etc.)
- Python 3.10+
- [Ollama](https://ollama.ai) running locally
- A model pulled in Ollama (see below)

---

## Quick Start

```bash
# 1. Install Ollama
curl -fsSL https://ollama.ai/install.sh | sh

# 2. Pull a model
ollama pull qwen2.5-coder:14b   # recommended
# or lighter:
ollama pull qwen2.5-coder:7b
ollama pull llama3.2:3b

# 3. Clone this repo
git clone https://github.com/YOUR_USERNAME/linux-agent-monitor
cd linux-agent-monitor

# 4. Install Python dependency
pip install requests
# or use the installer:
bash install.sh

# 5. Set your log file and start
export AGENT_LOGFILE=/var/log/your-app.log
python3 agent.py monitor
```

---

## Configuration

All settings are via environment variables — no config file to edit:

| Variable | Default | Description |
|---|---|---|
| `OLLAMA_HOST` | `http://localhost:11434` | Ollama server URL |
| `AGENT_MODEL` | `qwen2.5-coder:14b` | Model to use |
| `AGENT_LOGFILE` | `~/app.log` | Log file to monitor |
| `AGENT_INTERVAL` | `30` | Check interval in seconds |
| `AGENT_MAX_ITER` | `5` | Max agent reasoning iterations |
| `AGENT_AUTO_ACTIONS` | `false` | Skip human gate ⚠️ use with caution |

---

## Available Commands

```bash
python3 agent.py monitor     # Start monitoring (default)
python3 agent.py test        # Inject test errors to verify pipeline
python3 agent.py dashboard   # Regenerate HTML dashboard
python3 agent.py metrics     # Print current system metrics
python3 agent.py stats       # Print cumulative statistics
python3 agent.py help        # Show help
```

---

## Diagnostic Tools (available to the AI agent)

| Tool | What It Does |
|---|---|
| `read_log_tail` | Read last N lines of the log |
| `search_log` | Grep for a pattern in the log |
| `get_system_metrics` | CPU, RAM, disk, load average |
| `list_processes` | Top processes by CPU or memory |
| `get_journal_logs` | Systemd journal for any service |
| `check_service_status` | Is a service running? |
| `check_open_files` | File handles per process |
| `check_network` | Open ports and connections |

---

## Safe Actions (human-approved)

| Action | Risk | What It Does |
|---|---|---|
| `restart_service` | MEDIUM | `systemctl restart <service>` |
| `kill_process` | HIGH | Send SIGTERM to a PID |
| `clear_log` | LOW | Archive + clear the log file |
| `free_cache` | LOW | Drop Linux page cache |

HIGH-risk actions require typing `yes` explicitly to confirm.

---

## Run as a Systemd Service

```bash
bash install.sh   # follow prompts to install systemd service

# Then:
sudo systemctl start linux-agent
sudo systemctl status linux-agent
journalctl -fu linux-agent
```

---

## Add Your Own Tools

```python
@tool("my_custom_tool",
      "Description the AI will read. Args: {param: type}")
def my_custom_tool(param: str) -> str:
    # do something
    return "result string"
```

That's it — the agent will automatically consider using it.

---

## Add Your Own Actions

```python
@safe_action("my_action", "What this action does", risk="LOW")
def my_action(service: str) -> str:
    # execute something
    return "done"
```

---

## Dashboard

A live HTML dashboard is generated at `~/agent_logs/dashboard.html`.  
Open it in any browser — it auto-refreshes every 30 seconds.

---

## License

MIT — free to use, modify, and distribute.
