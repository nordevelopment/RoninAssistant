import subprocess
from pathlib import Path

from tools.registry import registry


@registry.tool
def run_command(command: str, workspace: Path, confirmed: bool = False) -> str:
    """Execute a shell command inside workspace with explicit user confirmation."""
    if not confirmed:
        print(f"\n[SECURITY] Agent requested to execute command:")
        print(f"  Command:   {command}")
        print(f"  Workspace: {workspace}")
        try:
            confirmation = input("Allow execution? (y/N): ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return "Execution rejected by user."

        if confirmation not in ("y", "yes"):
            return "Execution rejected by user."

    try:
        proc = subprocess.run(
            command,
            shell=True,
            cwd=workspace,
            capture_output=True,
            text=True,
            timeout=30,
        )
        output = proc.stdout
        if proc.stderr:
            output += f"\nSTDERR:\n{proc.stderr}"
        if not output.strip():
            output = f"[Command exited with code {proc.returncode}]"
        return output.strip()
    except subprocess.TimeoutExpired:
        return "Tool error: Command timed out after 30 seconds"

