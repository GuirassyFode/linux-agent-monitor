#!/usr/bin/env python3
"""
╔══════════════════════════════════════════════════════╗
║   HVSM / Linux System - Agentic Log Monitor          ║
║   Local Ollama · Tool-Use Loop · Human Gate          ║
║   Version 3.0                                        ║
╚══════════════════════════════════════════════════════╝

How it works:
  1. Agent reads new log lines
  2. Decides which tools to call (get_journal, check_cpu, etc.)
  3. Calls tools, collects results
  4. Produces a structured diagnosis + action plan
  5. Human validates before any action executes
"""

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import requests  # pip install requests

# ── Configuration ────────────────────────────────────────────────────────────

def _env_bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None:
        return default
    v = v.strip().lower()
    if v in {"1", "true", "yes", "y", "on"}:
        return True
    if v in {"0", "false", "no", "n", "off"}:
        return False
    raise ValueError(f"Invalid boolean for {name}: {v!r}")


def _env_int(name: str, default: int, *, min_value: int | None = None, max_value: int | None = None) -> int:
    v = os.getenv(name)
    if v is None or not v.strip():
        n = default
    else:
        n = int(v)
    if min_value is not None and n < min_value:
        raise ValueError(f"{name} must be >= {min_value}")
    if max_value is not None and n > max_value:
        raise ValueError(f"{name} must be <= {max_value}")
    return n


def _env_float(name: str, default: float, *, min_value: float | None = None, max_value: float | None = None) -> float:
    v = os.getenv(name)
    if v is None or not v.strip():
        n = default
    else:
        n = float(v)
    if min_value is not None and n < min_value:
        raise ValueError(f"{name} must be >= {min_value}")
    if max_value is not None and n > max_value:
        raise ValueError(f"{name} must be <= {max_value}")
    return n


def _env_path(name: str, default: Path) -> Path:
    v = os.getenv(name)
    return Path(v).expanduser() if v else default


def load_config() -> dict[str, Any]:
    """
    Production defaults are environment-driven.
    This keeps the repo self-contained and systemd-friendly.
    """
    data_dir = _env_path("AGENT_DATA_DIR", Path.home() / "agent_logs")
    logfile = _env_path("AGENT_LOGFILE", Path.home() / "app.log")

    cfg: dict[str, Any] = {
        "ollama_host": os.getenv("OLLAMA_HOST", "http://localhost:11434").rstrip("/"),
        "model": os.getenv("AGENT_MODEL", "qwen2.5-coder:14b"),
        "logfile": str(logfile),
        "watch_journals": [x.strip() for x in os.getenv("AGENT_WATCH_JOURNALS", "syslog,kernel").split(",") if x.strip()],
        "check_interval": _env_int("AGENT_INTERVAL", 30, min_value=1, max_value=3600),
        "max_iterations": _env_int("AGENT_MAX_ITER", 5, min_value=1, max_value=20),
        "data_dir": data_dir,
        "report_dir": data_dir / "reports",
        "stats_file": data_dir / "stats.json",
        "dashboard_file": data_dir / "dashboard.html",
        "auto_actions": _env_bool("AGENT_AUTO_ACTIONS", False),  # True skips human gate (dangerous)
        "ollama_timeout_s": _env_int("AGENT_OLLAMA_TIMEOUT", 120, min_value=5, max_value=600),
        "ollama_retries": _env_int("AGENT_OLLAMA_RETRIES", 3, min_value=0, max_value=10),
        "thresholds": {
            "cpu_critical": _env_int("AGENT_CPU_CRITICAL", 90, min_value=1, max_value=100),
            "mem_critical": _env_int("AGENT_MEM_CRITICAL", 90, min_value=1, max_value=100),
            "disk_critical": _env_int("AGENT_DISK_CRITICAL", 85, min_value=1, max_value=100),
            "load_critical": _env_float("AGENT_LOAD_CRITICAL", 8.0, min_value=0.1),
        },
    }

    cfg["data_dir"].mkdir(parents=True, exist_ok=True)
    cfg["report_dir"].mkdir(parents=True, exist_ok=True)
    return cfg


CONFIG = load_config()


_logger = logging.getLogger("linux_agent_monitor")
if not _logger.handlers:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

# ── Colors ────────────────────────────────────────────────────────────────────

R  = "\033[0;31m";  Y = "\033[1;33m";  G = "\033[0;32m"
B  = "\033[0;34m";  C = "\033[0;36m";  M = "\033[0;35m"
BL = "\033[1m";     NC = "\033[0m"

def pr(color, label, msg):
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"{color}{BL}[{ts}] [{label}]{NC} {msg}")
    try:
        level = {"INFO ": logging.INFO, "WARN ": logging.WARNING, "ERROR": logging.ERROR}.get(label, logging.INFO)
        _logger.log(level, f"[{label.strip()}] {msg}")
    except Exception:
        pass

def info(m):  pr(G,  "INFO ", m)
def warn(m):  pr(Y,  "WARN ", m)
def error(m): pr(R,  "ERROR", m)
def ai(m):    pr(C,  "AI   ", m)
def act(m):   pr(M,  "ACT  ", m)

# ── Tool Registry ─────────────────────────────────────────────────────────────
# Each tool: name, description (shown to AI), function

TOOLS = {}

def tool(name, description):
    """Decorator to register a tool."""
    def decorator(fn):
        TOOLS[name] = {"fn": fn, "description": description}
        return fn
    return decorator


@tool("read_log_tail",
      "Read last N lines of the application log file. Args: {lines: int}")
def read_log_tail(lines: int = 50) -> str:
    try:
        result = subprocess.run(
            ["tail", "-n", str(lines), CONFIG["logfile"]],
            capture_output=True, text=True, timeout=5
        )
        return result.stdout or "(log file empty)"
    except Exception as e:
        return f"ERROR: {e}"


@tool("search_log",
      "Search the log file for a pattern. Args: {pattern: str, lines: int}")
def search_log(pattern: str, lines: int = 30) -> str:
    try:
        result = subprocess.run(
            ["grep", "-i", "-n", "--color=never", pattern, CONFIG["logfile"]],
            capture_output=True, text=True, timeout=5
        )
        output = result.stdout.strip()
        if not output:
            return f"No matches for '{pattern}'"
        # Return last N matching lines
        return "\n".join(output.splitlines()[-lines:])
    except Exception as e:
        return f"ERROR: {e}"


@tool("get_system_metrics",
      "Get current CPU, memory, disk, and load average. No args needed.")
def get_system_metrics() -> str:
    try:
        # CPU
        cpu = subprocess.run(
            ["top", "-bn1"], capture_output=True, text=True, timeout=5
        ).stdout
        cpu_line = [l for l in cpu.splitlines() if "Cpu(s)" in l or "%Cpu" in l]
        cpu_pct = cpu_line[0] if cpu_line else "N/A"

        # Memory
        mem = subprocess.run(
            ["free", "-h"], capture_output=True, text=True, timeout=5
        ).stdout

        # Disk
        disk = subprocess.run(
            ["df", "-h", "/"], capture_output=True, text=True, timeout=5
        ).stdout

        # Load
        load = subprocess.run(
            ["cat", "/proc/loadavg"], capture_output=True, text=True, timeout=5
        ).stdout.strip()

        # Uptime
        uptime = subprocess.run(
            ["uptime", "-p"], capture_output=True, text=True, timeout=5
        ).stdout.strip()

        return (
            f"=== SYSTEM METRICS ===\n"
            f"CPU: {cpu_pct}\n"
            f"Load: {load}\n"
            f"Uptime: {uptime}\n\n"
            f"MEMORY:\n{mem}\n"
            f"DISK (/):\n{disk}"
        )
    except Exception as e:
        return f"ERROR collecting metrics: {e}"


@tool("list_processes",
      "List top processes by CPU or memory. Args: {sort_by: 'cpu'|'mem', count: int}")
def list_processes(sort_by: str = "cpu", count: int = 10) -> str:
    try:
        flag = "--sort=-%cpu" if sort_by == "cpu" else "--sort=-%mem"
        result = subprocess.run(
            ["ps", "aux", flag, "--no-headers"],
            capture_output=True, text=True, timeout=5
        )
        lines = result.stdout.splitlines()[:count]
        return "USER       PID  %CPU %MEM  COMMAND\n" + "\n".join(lines)
    except Exception as e:
        return f"ERROR: {e}"


@tool("get_journal_logs",
      "Read systemd journal for a service. Args: {unit: str, lines: int}")
def get_journal_logs(unit: str = "", lines: int = 30) -> str:
    if not shutil.which("journalctl"):
        return "journalctl not available on this system"
    try:
        cmd = ["journalctl", "-n", str(lines), "--no-pager", "--output=short"]
        if unit:
            cmd += ["-u", unit]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        return result.stdout or "(no journal entries)"
    except Exception as e:
        return f"ERROR: {e}"


@tool("check_service_status",
      "Check if a systemd service is running. Args: {service: str}")
def check_service_status(service: str) -> str:
    if not shutil.which("systemctl"):
        return "systemctl not available"
    try:
        result = subprocess.run(
            ["systemctl", "status", service, "--no-pager"],
            capture_output=True, text=True, timeout=5
        )
        return result.stdout or result.stderr
    except Exception as e:
        return f"ERROR: {e}"


@tool("check_open_files",
      "Check open file handles for a process name. Args: {process_name: str}")
def check_open_files(process_name: str) -> str:
    try:
        result = subprocess.run(
            ["lsof", "-c", process_name],
            capture_output=True, text=True, timeout=5
        )
        lines = result.stdout.splitlines()
        return f"{len(lines)} open files\n" + "\n".join(lines[:20])
    except Exception as e:
        return f"ERROR (lsof may need sudo): {e}"


@tool("check_network",
      "Check network connections and listening ports. No args needed.")
def check_network() -> str:
    try:
        result = subprocess.run(
            ["ss", "-tlnp"],
            capture_output=True, text=True, timeout=5
        )
        return result.stdout
    except Exception as e:
        return f"ERROR: {e}"


# ── Safe Actions (require human confirmation) ─────────────────────────────────

SAFE_ACTIONS = {}

def safe_action(name, description, risk):
    def decorator(fn):
        SAFE_ACTIONS[name] = {"fn": fn, "description": description, "risk": risk}
        return fn
    return decorator


_SERVICE_RE = re.compile(r"^[a-zA-Z0-9_.@:-]+$")


@safe_action("restart_service",
             "Restart a systemd service",
             risk="MEDIUM")
def restart_service(service: str) -> str:
    if not _SERVICE_RE.match(service or ""):
        raise ValueError("Invalid service name")
    result = subprocess.run(
        ["systemctl", "restart", service],
        capture_output=True, text=True, timeout=30
    )
    out = (result.stdout or "") + (result.stderr or "")
    if result.returncode != 0:
        raise RuntimeError(out.strip() or f"systemctl restart failed (code {result.returncode})")
    return out.strip() or f"Service {service} restarted"


@safe_action("kill_process",
             "Kill a process by PID",
             risk="HIGH")
def kill_process(pid: int) -> str:
    pid_i = int(pid)
    if pid_i <= 1:
        raise ValueError("Refusing to signal PID <= 1")
    result = subprocess.run(
        ["kill", "-15", str(pid_i)],
        capture_output=True, text=True, timeout=5
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or "").strip() or f"kill failed (code {result.returncode})")
    return f"SIGTERM sent to PID {pid_i}"


@safe_action("clear_log",
             "Archive and clear the log file",
             risk="LOW")
def clear_log(**kwargs) -> str:
    log = Path(CONFIG["logfile"])
    log.parent.mkdir(parents=True, exist_ok=True)
    if log.exists():
        archive = log.parent / f"logfile_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"
        shutil.copy(str(log), str(archive))
    else:
        archive = None
    log.write_text("")
    return f"Log archived to {archive} and cleared"


@safe_action("free_cache",
             "Drop Linux page/slab cache (safe, non-destructive)",
             risk="LOW")
def free_cache(**kwargs) -> str:
    path = Path("/proc/sys/vm/drop_caches")
    try:
        path.write_text("3\n")
        return "Page cache cleared"
    except Exception as e:
        raise RuntimeError(f"Failed to drop caches (need root?): {e}")


# ── Ollama Agent ──────────────────────────────────────────────────────────────

SYSTEM_PROMPT = """You are an expert Linux system administrator and log analysis agent.
You have access to diagnostic tools. Your job is:
1. Analyze log errors and system state
2. Use tools to gather more context
3. Diagnose the root cause
4. Recommend specific actions

TOOLS AVAILABLE:
{tools}

RESPONSE FORMAT — always respond with valid JSON:
{{
  "thought": "your reasoning about what to investigate next",
  "tool_call": {{
    "name": "tool_name",
    "args": {{}}
  }},
  "diagnosis": null
}}

OR when you have enough information:
{{
  "thought": "final reasoning",
  "tool_call": null,
  "diagnosis": {{
    "root_cause": "one sentence",
    "severity": "LOW|MEDIUM|HIGH|CRITICAL",
    "error_type": "DATA|SYSTEM|CONFIG|TRANSIENT|RESOURCE",
    "affected_component": "component name",
    "confidence": "HIGH|MEDIUM|LOW",
    "actions": [
      {{
        "name": "action_name",
        "args": {{}},
        "reason": "why this action",
        "risk": "LOW|MEDIUM|HIGH"
      }}
    ],
    "summary": "2-3 sentence explanation for the operator"
  }}
}}"""


def build_tool_list() -> str:
    lines = []
    for name, t in TOOLS.items():
        lines.append(f"  - {name}: {t['description']}")
    return "\n".join(lines)


def call_ollama(messages: list) -> dict:
    """Call Ollama and parse JSON response."""
    last_err: Exception | None = None
    url = f"{CONFIG['ollama_host']}/api/chat"
    payload = {
        "model": CONFIG["model"],
        "messages": messages,
        "stream": False,
        "format": "json",
        "options": {"temperature": 0.1},
    }

    for attempt in range(CONFIG["ollama_retries"] + 1):
        try:
            resp = requests.post(url, json=payload, timeout=CONFIG["ollama_timeout_s"])
            resp.raise_for_status()
            content = resp.json()["message"]["content"]
            content = re.sub(r"```json\\s*|\\s*```", "", content).strip()
            return json.loads(content)
        except json.JSONDecodeError as e:
            warn(f"JSON parse error from Ollama: {e}")
            return {"thought": "parse error", "tool_call": None, "diagnosis": None}
        except requests.RequestException as e:
            last_err = e
            wait_s = min(8, 0.5 * (2 ** attempt))
            warn(f"Ollama call failed (attempt {attempt+1}/{CONFIG['ollama_retries']+1}): {e} — retrying in {wait_s:.1f}s")
            time.sleep(wait_s)

    error(f"Ollama unreachable after retries: {last_err}")
    return {"thought": "ollama error", "tool_call": None, "diagnosis": None}


def run_tool(name: str, args: dict) -> str:
    """Execute a diagnostic tool."""
    if name not in TOOLS:
        return f"Unknown tool: {name}"
    try:
        ai(f"→ Calling tool: {BL}{name}{NC}{C} {json.dumps(args)}")
        result = TOOLS[name]["fn"](**args)
        info(f"  Tool result ({len(result)} chars)")
        return result
    except Exception as e:
        return f"Tool error: {e}"


def agent_loop(trigger_lines: str) -> dict | None:
    """
    Run the agentic reasoning loop.
    Returns the final diagnosis dict, or None if inconclusive.
    """
    system = SYSTEM_PROMPT.format(tools=build_tool_list())
    messages = [
        {"role": "system", "content": system},
        {
            "role": "user",
            "content": (
                f"New log anomalies detected at {datetime.now().isoformat()}:\n\n"
                f"```\n{trigger_lines}\n```\n\n"
                "Analyze these. Use tools to investigate further. "
                "Return your next tool call or final diagnosis as JSON."
            )
        }
    ]

    ai(f"Starting agent loop (max {CONFIG['max_iterations']} iterations)")

    for iteration in range(1, CONFIG["max_iterations"] + 1):
        ai(f"Iteration {iteration}/{CONFIG['max_iterations']}")

        response = call_ollama(messages)

        thought = response.get("thought", "")
        if thought:
            ai(f"💭 {thought}")

        # Check if agent has a final diagnosis
        if response.get("diagnosis"):
            ai("✓ Agent reached diagnosis")
            return response["diagnosis"]

        # Execute tool call
        tool_call = response.get("tool_call")
        if not tool_call or not tool_call.get("name"):
            warn("Agent returned no tool call and no diagnosis")
            break

        tool_result = run_tool(tool_call["name"], tool_call.get("args", {}))

        # Add to conversation history
        messages.append({"role": "assistant", "content": json.dumps(response)})
        messages.append({
            "role": "user",
            "content": (
                f"Tool '{tool_call['name']}' result:\n```\n{tool_result}\n```\n\n"
                "Continue investigation or provide final diagnosis as JSON."
            )
        })

    warn("Agent loop ended without conclusive diagnosis")
    return None


# ── Human Validation Gate ─────────────────────────────────────────────────────

def display_diagnosis(diagnosis: dict):
    sev = diagnosis.get("severity", "?")
    colors = {"CRITICAL": R, "HIGH": Y, "MEDIUM": Y, "LOW": G}
    c = colors.get(sev, NC)

    print(f"\n{BL}{'━'*55}{NC}")
    print(f"{BL}  🔍 AGENT DIAGNOSIS{NC}")
    print(f"{BL}{'━'*55}{NC}")
    print(f"  {c}{BL}Severity   :{NC} {c}{sev}{NC}")
    print(f"  {BL}Root Cause :{NC} {diagnosis.get('root_cause', 'N/A')}")
    print(f"  {BL}Type       :{NC} {diagnosis.get('error_type', 'N/A')}")
    print(f"  {BL}Component  :{NC} {diagnosis.get('affected_component', 'N/A')}")
    print(f"  {BL}Confidence :{NC} {diagnosis.get('confidence', 'N/A')}")
    print(f"\n  {BL}Summary:{NC}")
    print(f"  {diagnosis.get('summary', 'N/A')}\n")

    actions = diagnosis.get("actions", [])
    if actions:
        print(f"  {BL}Recommended Actions:{NC}")
        for i, a in enumerate(actions, 1):
            risk_c = R if a.get("risk") == "HIGH" else Y if a.get("risk") == "MEDIUM" else G
            print(f"  {i}. {BL}{a['name']}{NC} — {a.get('reason','')}")
            print(f"     Args: {a.get('args',{})}")
            print(f"     Risk: {risk_c}{a.get('risk','?')}{NC}")
    print(f"{BL}{'━'*55}{NC}\n")


def human_gate(diagnosis: dict) -> bool:
    """Show actions and ask for human approval. Returns True if acted."""
    if CONFIG["auto_actions"]:
        warn("AUTO_ACTIONS enabled — skipping human gate")
        return execute_actions(diagnosis["actions"])

    actions = diagnosis.get("actions", [])
    if not actions:
        info("No actions recommended.")
        return False

    print(f"\n{M}{BL}  ⚡ HUMAN VALIDATION REQUIRED{NC}")
    print(f"  {BL}Options:{NC}")
    print(f"  A — Execute ALL recommended actions")
    print(f"  S — Select specific actions")
    print(f"  N — No action, keep monitoring")
    print(f"  Q — Quit monitor\n")

    choice = input("  Your choice (A/S/N/Q): ").strip().upper()

    if choice == "A":
        return execute_actions(actions)
    elif choice == "S":
        return select_actions(actions)
    elif choice == "Q":
        info("Monitor stopped by operator.")
        sys.exit(0)
    else:
        info("No action taken.")
        return False


def select_actions(actions: list) -> bool:
    print("\n  Select actions (comma-separated numbers, e.g. 1,3):")
    for i, a in enumerate(actions, 1):
        print(f"    {i}. {a['name']} — {a.get('reason','')}")

    raw = input("  Actions to run: ").strip()
    indices = [int(x.strip()) - 1 for x in raw.split(",") if x.strip().isdigit()]
    selected = [actions[i] for i in indices if 0 <= i < len(actions)]
    return execute_actions(selected)


def execute_actions(actions: list) -> bool:
    if not actions:
        return False

    for action in actions:
        name = action.get("name")
        args = action.get("args", {})

        if name not in SAFE_ACTIONS:
            warn(f"Unknown action: {name} — skipping")
            continue

        risk = SAFE_ACTIONS[name]["risk"]
        if risk == "HIGH":
            confirm = input(f"  {R}⚠ HIGH RISK: {name} {args} — confirm (yes/no):{NC} ").strip()
            if confirm.lower() != "yes":
                info(f"Skipped high-risk action: {name}")
                continue

        act(f"Executing: {name} {args}")
        try:
            result = SAFE_ACTIONS[name]["fn"](**args)
            act(f"✓ Result: {result}")
            update_stats("actions_taken")
        except Exception as e:
            error(f"Action failed: {e}")

    return True


# ── Stats & Dashboard ─────────────────────────────────────────────────────────

def load_stats() -> dict:
    f = CONFIG["stats_file"]
    if Path(f).exists():
        return json.loads(Path(f).read_text())
    return {
        "total_cycles": 0, "anomalies_detected": 0,
        "actions_taken": 0, "critical_events": 0,
        "events": [], "started": datetime.now().isoformat()
    }


def save_stats(stats: dict):
    Path(CONFIG["stats_file"]).parent.mkdir(parents=True, exist_ok=True)
    Path(CONFIG["stats_file"]).write_text(json.dumps(stats, indent=2))


def update_stats(field: str, increment: int = 1):
    stats = load_stats()
    stats[field] = stats.get(field, 0) + increment
    save_stats(stats)


def append_event(severity: str, summary: str):
    stats = load_stats()
    stats["events"] = ([{
        "time": datetime.now().isoformat()[:19],
        "severity": severity,
        "summary": summary[:120]
    }] + stats.get("events", []))[:100]
    save_stats(stats)


def generate_dashboard(diagnosis: dict = None):
    stats = load_stats()
    events = stats.get("events", [])

    rows = ""
    for e in events[:25]:
        sev = e.get("severity", "LOW")
        colors = {"CRITICAL": "#ff4444", "HIGH": "#ff8c00", "MEDIUM": "#ffd700", "LOW": "#00ff88"}
        c = colors.get(sev, "#888")
        rows += (
            f"<tr>"
            f"<td>{e.get('time','')}</td>"
            f"<td style='color:{c};font-weight:700'>{sev}</td>"
            f"<td>{e.get('summary','')}</td>"
            f"</tr>"
        )

    last_diag = ""
    if diagnosis:
        last_diag = f"""
        <div class='diag'>
          <h2>LATEST DIAGNOSIS</h2>
          <p><b>Root Cause:</b> {diagnosis.get('root_cause','')}</p>
          <p><b>Component:</b> {diagnosis.get('affected_component','')}</p>
          <p><b>Summary:</b> {diagnosis.get('summary','')}</p>
        </div>"""

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta http-equiv="refresh" content="30">
<title>Linux Agent Monitor</title>
<style>
  @import url('https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;700&family=Inter:wght@300;400;600&display=swap');
  :root{{--bg:#080c12;--s:#0f1923;--b:#1a2840;--r:#ff4444;--o:#ff8c00;--y:#ffd700;--g:#00ff88;--c:#4fa3ff;--t:#b0bec5;--d:#37474f}}
  *{{margin:0;padding:0;box-sizing:border-box}}
  body{{background:var(--bg);color:var(--t);font-family:'Inter',sans-serif;min-height:100vh}}
  header{{padding:1.5rem 2rem;border-bottom:1px solid var(--b);display:flex;justify-content:space-between;align-items:center}}
  h1{{font-family:'JetBrains Mono',monospace;font-size:1rem;color:var(--c);letter-spacing:3px}}
  .live{{font-size:.75rem;color:var(--g);display:flex;align-items:center;gap:.4rem}}
  .dot{{width:7px;height:7px;background:var(--g);border-radius:50%;animation:p 2s infinite}}
  @keyframes p{{0%,100%{{opacity:1}}50%{{opacity:.2}}}}
  .grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:1rem;padding:2rem}}
  .card{{background:var(--s);border:1px solid var(--b);border-radius:6px;padding:1.2rem}}
  .card .n{{font-size:.7rem;letter-spacing:1px;color:var(--d);text-transform:uppercase;margin-bottom:.4rem}}
  .card .v{{font-family:'JetBrains Mono',monospace;font-size:2.2rem;font-weight:700}}
  .r .v{{color:var(--r)}}.o .v{{color:var(--o)}}.y .v{{color:var(--y)}}.g .v{{color:var(--g)}}.c .v{{color:var(--c)}}
  .section{{padding:0 2rem 2rem}}
  h2{{font-family:'JetBrains Mono',monospace;font-size:.75rem;letter-spacing:2px;color:var(--d);text-transform:uppercase;margin-bottom:1rem;padding-bottom:.5rem;border-bottom:1px solid var(--b)}}
  table{{width:100%;border-collapse:collapse;font-size:.82rem}}
  th{{padding:.6rem 1rem;background:var(--s);color:var(--d);font-weight:400;font-size:.7rem;letter-spacing:1px;text-transform:uppercase;text-align:left}}
  td{{padding:.6rem 1rem;border-top:1px solid var(--b);font-family:'JetBrains Mono',monospace;font-size:.8rem}}
  .diag{{background:var(--s);border:1px solid var(--b);border-left:3px solid var(--c);border-radius:6px;padding:1.5rem;margin:0 2rem 2rem}}
  .diag h2{{border:none;color:var(--c);margin-bottom:1rem}}
  .diag p{{margin-bottom:.5rem;font-size:.9rem;line-height:1.6}}
  footer{{text-align:center;padding:1rem;font-size:.7rem;color:var(--d);font-family:'JetBrains Mono',monospace}}
</style>
</head>
<body>
<header>
  <h1>▸ LINUX AGENT MONITOR</h1>
  <div class="live"><div class="dot"></div>LIVE · 30s refresh</div>
</header>
<div class="grid">
  <div class="card c"><div class="n">Cycles Run</div><div class="v">{stats.get('total_cycles',0)}</div></div>
  <div class="card r"><div class="n">Anomalies</div><div class="v">{stats.get('anomalies_detected',0)}</div></div>
  <div class="card o"><div class="n">Critical Events</div><div class="v">{stats.get('critical_events',0)}</div></div>
  <div class="card g"><div class="n">Actions Taken</div><div class="v">{stats.get('actions_taken',0)}</div></div>
  <div class="card y"><div class="n">Model</div><div class="v" style="font-size:.9rem;padding-top:.6rem">{CONFIG['model']}</div></div>
</div>
{last_diag}
<div class="section">
  <h2>Event History</h2>
  <table>
    <thead><tr><th>Time</th><th>Severity</th><th>Summary</th></tr></thead>
    <tbody>{rows or '<tr><td colspan="3" style="color:var(--d);text-align:center;padding:2rem">No events yet</td></tr>'}</tbody>
  </table>
</div>
<footer>Monitor started: {stats.get('started','?')} · Updated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}</footer>
</body></html>"""

    Path(CONFIG["dashboard_file"]).parent.mkdir(parents=True, exist_ok=True)
    Path(CONFIG["dashboard_file"]).write_text(html)


# ── Preflight ─────────────────────────────────────────────────────────────────

def preflight():
    print(f"\n{B}{BL}  Preflight Checks{NC}")
    ok = True

    # Ollama
    try:
        r = requests.get(f"{CONFIG['ollama_host']}/api/tags", timeout=3)
        models = [m["name"] for m in r.json().get("models", [])]
        if any(CONFIG["model"] in m for m in models):
            print(f"  {G}✓{NC} Ollama running · model: {CONFIG['model']}")
        else:
            warn(f"  Model {CONFIG['model']} not found. Run: ollama pull {CONFIG['model']}")
            warn(f"  Available: {', '.join(models)}")
    except Exception as e:
        error(f"  Ollama unreachable: {e}")
        ok = False

    # Log file
    if Path(CONFIG["logfile"]).exists():
        print(f"  {G}✓{NC} Log file: {CONFIG['logfile']}")
    else:
        warn(f"  Log file not found: {CONFIG['logfile']} (will create on first write)")

    # Directories
    Path(CONFIG["report_dir"]).mkdir(parents=True, exist_ok=True)
    print(f"  {G}✓{NC} Dirs ready")

    if not ok:
        error("Preflight failed. Fix issues above and retry.")
        sys.exit(1)

    print()


# ── Main Monitor Loop ─────────────────────────────────────────────────────────

def monitor():
    print(f"""
{C}{BL}
  ╔══════════════════════════════════════════╗
  ║   LINUX AGENT MONITOR  v3.0              ║
  ║   Local Ollama · Agentic Loop · Human ✓  ║
  ╚══════════════════════════════════════════╝{NC}
""")

    preflight()
    generate_dashboard()

    logfile = Path(CONFIG["logfile"])
    last_pos = 0
    last_inode = None
    last_diagnosis = None

    info(f"Watching {CONFIG['logfile']} · interval {CONFIG['check_interval']}s")
    info(f"Dashboard: file://{CONFIG['dashboard_file']}")
    info(f"Press Ctrl+C to stop\n")

    update_stats("total_cycles", 0)  # init if not exists

    try:
        while True:
            update_stats("total_cycles")

            if logfile.exists():
                st = logfile.stat()
                inode = getattr(st, "st_ino", None)
                current_size = st.st_size

                if last_inode is None:
                    last_inode = inode

                # Rotation/truncation detection
                if (inode is not None and last_inode is not None and inode != last_inode) or current_size < last_pos:
                    info("Log file rotated/replaced/cleared — resetting position")
                    last_pos = 0
                    last_inode = inode

                if current_size > last_pos:
                    with open(logfile, "r", errors="replace") as f:
                        f.seek(last_pos)
                        new_content = f.read()
                    last_pos = current_size

                    # Filter for anomalies
                    anomaly_lines = [
                        l for l in new_content.splitlines()
                        if re.search(r"error|exception|fatal|warn|failure|critical",
                                     l, re.I)
                    ]

                    if anomaly_lines:
                        warn(f"Detected {len(anomaly_lines)} anomaly lines — starting agent")
                        update_stats("anomalies_detected")

                        trigger = "\n".join(anomaly_lines[:50])

                        # Run agentic loop
                        diagnosis = agent_loop(trigger)

                        if diagnosis:
                            sev = diagnosis.get("severity", "LOW")
                            if sev == "CRITICAL":
                                update_stats("critical_events")

                            display_diagnosis(diagnosis)
                            append_event(sev, diagnosis.get("root_cause", "")[:100])
                            generate_dashboard(diagnosis)
                            last_diagnosis = diagnosis

                            # Save report
                            report_path = CONFIG["report_dir"] / f"report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
                            report_path.write_text(json.dumps({
                                "timestamp": datetime.now().isoformat(),
                                "trigger": trigger,
                                "diagnosis": diagnosis
                            }, indent=2))

                            human_gate(diagnosis)
                        else:
                            warn("Agent could not determine diagnosis")

            print(f"{G}✅ {datetime.now().strftime('%H:%M:%S')}{NC} — "
                  f"Monitoring... next check in {CONFIG['check_interval']}s", end="\r")
            time.sleep(CONFIG["check_interval"])

    except KeyboardInterrupt:
        print(f"\n{Y}Monitor stopped.{NC}")
        generate_dashboard(last_diagnosis)


# ── Entry Points ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "monitor"

    if cmd == "monitor":
        monitor()

    elif cmd == "test":
        # Inject a fake error sequence to test the full pipeline
        logfile = Path(CONFIG["logfile"])
        logfile.parent.mkdir(parents=True, exist_ok=True)
        test_lines = [
            f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')},000 | ERROR | DecodeSSDImpl.replaceDoubleDecodeStamp => stamp not found",
            f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')},001 | WARN  | FileHandler.decodeFilter => Decode replace failed",
            f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')},002 | ERROR | HvsmHandler.processFileArray => PartiallyProcessedException",
        ]
        with open(logfile, "a") as f:
            f.write("\n".join(test_lines) + "\n")
        info(f"Injected {len(test_lines)} test error lines into {logfile}")

    elif cmd == "dashboard":
        generate_dashboard()
        print(f"Dashboard: file://{CONFIG['dashboard_file']}")

    elif cmd == "metrics":
        print(get_system_metrics())

    elif cmd == "stats":
        print(json.dumps(load_stats(), indent=2))

    elif cmd == "help":
        print("""
Commands:
  monitor    Start the agent monitor (default)
  test       Inject test errors to verify pipeline
  dashboard  Regenerate HTML dashboard
  metrics    Show current system metrics
  stats      Show cumulative statistics
  help       This message
        """)
    else:
        print(f"Unknown command: {cmd}. Run: python3 agent.py help")
