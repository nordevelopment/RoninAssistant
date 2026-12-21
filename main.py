import sys
from pathlib import Path
from time import perf_counter
from typing import Any, Callable

from compat import init_windows_console

init_windows_console()

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.history import FileHistory
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel

import config
from config import LOGO
from core.agent import AgentCancelledError, MainAgent
from core.memory import MemoryStore
from helpers import format_stats, log_event


console = Console()


class SlashCommandCompleter(Completer):
    def __init__(self):
        self.commands = {
            "/clear": [],
            "/exit": [],
            "/quit": [],
            "/help": [],
            "/reasoning": ["low", "medium", "high", "off", "auto"],
            "/memory": ["list", "search", "add", "pin", "forget"],
        }

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor.lstrip()
        if not text.startswith("/"):
            return

        parts = text.split(None, 1)
        if " " not in text:
            for cmd in self.commands:
                if cmd.lower().startswith(text.lower()):
                    yield Completion(cmd, start_position=-len(text))
        else:
            cmd = parts[0].lower()
            arg = parts[1] if len(parts) > 1 else ""
            if cmd in self.commands and self.commands[cmd]:
                for opt in self.commands[cmd]:
                    if opt.lower().startswith(arg.lower()):
                        yield Completion(opt, start_position=-len(arg))


COMMAND_COMPLETER = SlashCommandCompleter()


def create_cli_event_handler(detailed: bool = False) -> Callable[[dict[str, Any]], None]:
    """Build an on_event callback that prints debug logs in the CLI format."""
    round_started: dict[int, float] = {}

    def on_event(event: dict[str, Any]) -> None:
        etype = event.get("type")
        round_num = event.get("round")

        if etype == "system_prompt" and detailed:
            print("System Prompt:", event.get("content", ""))
        elif etype == "status" and event.get("state") == "thinking":
            if isinstance(round_num, int):
                round_started[round_num] = perf_counter()
                log_event("MODEL", f"request #{round_num} sent")
        elif etype == "tool_call":
            if isinstance(round_num, int) and round_num in round_started:
                elapsed = perf_counter() - round_started.pop(round_num)
                log_event("MODEL", f"response #{round_num} received in {elapsed:.2f}s")
            log_event("TOOL", f"call {event.get('name')}({event.get('details')})")
        elif etype == "tool_result":
            elapsed = event.get("elapsed", 0.0)
            log_event("TOOL", f"{event.get('name')} -> {event.get('summary')} ({elapsed:.3f}s)")
        elif etype == "answer":
            for r_num, started in list(round_started.items()):
                log_event("MODEL", f"response #{r_num} received in {perf_counter() - started:.2f}s")
                round_started.pop(r_num, None)
            log_event("MODEL", "final response")
        elif etype == "error" and event.get("stage") == "model":
            elapsed = 0.0
            if isinstance(round_num, int) and round_num in round_started:
                elapsed = perf_counter() - round_started.pop(round_num)
            log_event("MODEL", f"request #{round_num} failed after {elapsed:.2f}s")

    return on_event


def _handle_memory_command(memory_store: MemoryStore, raw_command: str) -> None:
    parts = raw_command.strip().split(None, 2)
    action = parts[1].lower() if len(parts) > 1 else "list"
    arg = parts[2].strip() if len(parts) > 2 else ""

    if action == "list":
        items = memory_store.list(status="active", limit=30)
        if not items:
            console.print("[dim]No active memories stored.[/dim]\n")
            return
        for item in items:
            pin_mark = "[yellow]*[/yellow] " if item["pinned"] else "  "
            key_str = f" [cyan]{item['key']}[/cyan]" if item["key"] else ""
            console.print(
                f"{pin_mark}[dim]{item['id']}[/dim] [{item['scope']} | {item['category']}]{key_str} {item['content']}"
            )
        console.print()
        return

    if action == "search":
        if not arg:
            console.print("[red]Usage:[/red] /memory search <query>\n")
            return
        hits = memory_store.search(arg, limit=10, touch=False)
        if not hits:
            console.print("[dim]No matching memories found.[/dim]\n")
            return
        for hit in hits:
            pin_mark = "[yellow]*[/yellow] " if hit["pinned"] else "  "
            console.print(
                f"{pin_mark}[dim]{hit['id']}[/dim] ({hit['score']:.2f}) [{hit['scope']} | {hit['category']}] {hit['content']}"
            )
        console.print()
        return

    if action == "add":
        if not arg:
            console.print("[red]Usage:[/red] /memory add <text>\n")
            return
        saved = memory_store.save(arg, category="fact", scope="global")
        console.print(f"[green]Memory saved:[/green] [dim]{saved['id']}[/dim] {saved['content']}\n")
        return

    if action == "pin":
        if not arg:
            console.print("[red]Usage:[/red] /memory pin <id>\n")
            return
        existing = memory_store.get(arg)
        if existing is None:
            console.print(f"[red]Memory not found:[/red] {arg}\n")
            return
        updated = memory_store.update(arg, pinned=not existing["pinned"])
        state = "pinned" if (updated and updated["pinned"]) else "unpinned"
        console.print(f"[green]Memory {state}:[/green] [dim]{arg}[/dim]\n")
        return

    if action == "forget":
        if not arg:
            console.print("[red]Usage:[/red] /memory forget <id>\n")
            return
        if memory_store.archive(arg):
            console.print(f"[yellow]Memory archived:[/yellow] [dim]{arg}[/dim]\n")
        else:
            console.print(f"[red]Memory not found or already archived:[/red] {arg}\n")
        return

    console.print("[red]Unknown /memory subcommand.[/red] [dim]Use: list, search, add, pin, forget[/dim]\n")


def main():
    missing = config.get_missing_config()
    if missing:
        console.print(Panel.fit(
            "[bold red]Missing required .env variables:[/bold red]\n"
            + "\n".join(f"  • [yellow]{var}[/yellow]" for var in missing),
            title="[bold red]CONFIG ERROR[/bold red]",
            border_style="red",
        ))
        sys.exit(1)

    detailed = getattr(config, "DEBUG", False)
    memory_store = MemoryStore()
    agent = MainAgent(
        on_event=create_cli_event_handler(detailed=detailed),
        memory_store=memory_store,
    )

    history_file = config.CLI_HISTORY_PATH
    history_file.parent.mkdir(parents=True, exist_ok=True)
    session: PromptSession | None = None
    if sys.stdin.isatty():
        try:
            session = PromptSession(
                history=FileHistory(str(history_file)),
                completer=COMMAND_COMPLETER,
            )
        except Exception:
            session = None

    console.print(LOGO.strip())
    console.print(Panel.fit(
        f"[dim]Workspace:[/dim] [cyan]{agent.workspace}[/cyan]\n"
        f"[dim]Model:[/dim]     [magenta]{agent.model}[/magenta]\n"
        f"[dim]Reasoning:[/dim] [yellow]{agent.reasoning_level}[/yellow]\n"
        f"[dim]Commands:[/dim]  [green]/memory[/green], [green]/clear[/green], [green]/reasoning[/green], [green]/help[/green], [green]/exit[/green]",
        title="[bold red]RONIN SYSTEM[/bold red]",
        border_style="red",
    ))
    console.print()

    try:
        while True:
            try:
                if session is not None and sys.stdin.isatty():
                    user_text = session.prompt("You > ").strip()
                else:
                    user_text = input("You: ").strip()
            except (EOFError, KeyboardInterrupt):
                console.print("\n[dim]Chat ended.[/dim]")
                break

            if not user_text:
                continue
            if user_text.lower() in {"/exit", "/quit"}:
                console.print("[dim]Chat ended.[/dim]")
                break
            if user_text.lower() == "/clear":
                agent.clear_history()
                console.print("[yellow]Chat history cleared.[/yellow]\n")
                continue
            if user_text.lower() == "/memory" or user_text.lower().startswith("/memory "):
                _handle_memory_command(memory_store, user_text)
                continue
            if user_text.lower().startswith("/reasoning"):
                parts = user_text.strip().split()
                if len(parts) == 1:
                    console.print(
                        f"[dim]Current reasoning level:[/dim] [yellow]{agent.reasoning_level}[/yellow] "
                        f"[dim](options: low, medium, high, off, auto)[/dim]\n"
                    )
                else:
                    level = parts[1].lower()
                    if level in {"low", "medium", "high", "off", "none", "auto"}:
                        agent.reasoning_level = level
                        console.print(f"[green]Reasoning level updated to:[/green] [yellow]{level}[/yellow]\n")
                    else:
                        console.print(
                            f"[red]Unknown reasoning level '{parts[1]}'.[/red] "
                            f"[dim]Supported: low, medium, high, off, auto[/dim]\n"
                        )
                continue
            if user_text.lower() == "/help":
                console.print(
                    "[dim]Commands:[/dim]\n"
                    "  [green]/memory[/green] [yellow]<cmd>[/yellow]      - Manage long-term memory (list, search, add, pin, forget)\n"
                    "  [green]/clear[/green]                   - Clear conversation history\n"
                    "  [green]/reasoning[/green] [yellow]<level>[/yellow]   - Get or set reasoning effort (low, medium, high, off)\n"
                    "  [green]/help[/green]                    - Show available commands\n"
                    "  [green]/exit[/green], [green]/quit[/green]           - Exit chat\n"
                )
                continue

            try:
                answer = agent.chat(user_text, detailed=getattr(config, "DEBUG", False))
            except AgentCancelledError:
                console.print("[yellow]Request cancelled.[/yellow]\n")
                continue
            except Exception as error:
                console.print(f"[bold red]Request failed:[/bold red] {error}\n")
                continue

            stats_line = format_stats(agent.last_stats)
            if stats_line:
                console.print(stats_line)
            console.print(Panel(Markdown(answer), title="[bold red]Ronin[/bold red]", border_style="red"))
            console.print()
    finally:
        memory_store.close()


if __name__ == "__main__":
    main()
