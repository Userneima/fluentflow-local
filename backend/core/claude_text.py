"""A plain text request to Claude, through whichever channel the note uses.

For the text jobs that otherwise need a DeepSeek, OpenAI or Qwen key, such as
the Chinese side of an English recording's subtitles. Someone whose notes are
written by Claude often has no other key at all, and every English recording
they processed came back without Chinese subtitles. The channel is the one
``visual_note_channel`` picks, so the same credential pays and the same
opt-in rules apply.
"""

from __future__ import annotations

import json
import logging
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Callable

from backend.core import claude_code_note, claude_vision, fake_model, model_answers, model_usage, process_tree
from backend.core.visual_note_channel import CHANNEL_SUBSCRIPTION, preferred_channel, resolve_channel

logger = logging.getLogger(__name__)

TEXT_MAX_TOKENS = 16_000

Chat = Callable[[str, str], str]


def _api_key_chat(api_key: str | None, model: str, max_tokens: int = TEXT_MAX_TOKENS) -> Chat:
    def chat(system: str, user: str) -> str:
        return model_answers.remembered(
            model_answers.request_key("claude_text", model, max_tokens, system, user), lambda: ask(system, user),
        )

    def ask(system: str, user: str) -> str:
        client = claude_vision.anthropic.Anthropic(api_key=claude_vision.resolve_api_key(api_key))
        try:
            with model_usage.call(model_usage.ANTHROPIC, model) as call:
                if call.fake:
                    message = fake_model.anthropic_message(fake_model.reply(system, user))
                else:
                    with client.messages.stream(
                        model=model,
                        max_tokens=max_tokens,
                        system=system,
                        messages=[{"role": "user", "content": user}],
                    ) as stream:
                        message = stream.get_final_message()
                call.anthropic(message)
        except Exception as exc:  # noqa: BLE001 - mapped to something a user can act on
            raise claude_vision.ClaudeVisionError(
                claude_vision._friendly(exc), actionable=claude_vision._is_actionable(exc),
            ) from exc
        return claude_vision._response_text(message)

    return chat


def _subscription_command(model: str, system: str) -> list[str]:
    binary = claude_code_note.cli_path()
    if not binary:  # pragma: no cover - checked by the channel before this runs
        raise claude_vision.ClaudeVisionError(str(claude_code_note.unavailable_reason()), actionable=True)
    return [
        binary,
        "-p",
        "--output-format", "stream-json",
        "--verbose",
        "--system-prompt", system,
        # A text errand: no tools at all, and nothing from this machine's
        # Claude Code configuration.
        "--allowed-tools", "",
        "--disallowed-tools", claude_code_note._DISALLOWED_TOOLS + ",Read",
        "--safe-mode",
        "--strict-mcp-config",
        # No session record under ~/.claude/projects; see claude_code_note._command.
        "--no-session-persistence",
        "--model", model,
    ]


def _subscription_chat(model: str, runner: Callable | None) -> Chat:
    execute = runner if runner is not None else claude_code_note._run_tracked

    def chat(system: str, user: str) -> str:
        payload, _reads = claude_code_note._run_cli(_subscription_command(model, system), user, execute)
        return claude_code_note._payload_text(payload)

    return chat


def claude_chat(
    api_key: str | None = None, *, runner: Callable | None = None, max_tokens: int = TEXT_MAX_TOKENS,
) -> tuple[Chat, str] | None:
    """A ``(system, user) -> text`` function and the channel's name, or ``None``
    when this machine cannot reach Claude either way. ``max_tokens`` bounds a
    key's answer; the subscription's is the CLI's own."""
    channel = resolve_channel(api_key)
    if not channel.available:
        return None
    if channel.name == CHANNEL_SUBSCRIPTION:
        return _subscription_chat(channel.model, runner), channel.name
    return _api_key_chat(api_key, claude_vision.latest_model(api_key), max_tokens), channel.name


def subscription_chat(*, runner: Callable | None = None) -> tuple[Chat, str] | None:
    """Claude through the subscription, only when this machine opted into it
    and is logged in; ``None`` otherwise.

    For the errands that would otherwise go to a text-model key first
    (subtitle check, translation, coverage check, where a recording ends).
    A subscription that is already paid for costs nothing more per call, so
    when the user chose it, it comes before a key billed per token (owner,
    2026-10-25: his DeepSeek balance ran out on the subtitle check while his
    subscription sat idle). A user who never opted in is never sent to it.
    """
    if preferred_channel() != CHANNEL_SUBSCRIPTION:
        return None
    return claude_chat(None, runner=runner)


def subscription_first(fallback: Chat | None, *, runner: Callable | None = None) -> tuple[Chat, str] | None:
    """``subscription_chat`` that hands over to ``fallback`` (the user's own
    key) the first time a subscription call fails at run time: the usage limit
    reached, the login expired mid-task. Choosing the channel only knows the
    CLI is installed and logged in, which says nothing about the limit
    (review, 2026-10-25). Once failed, the rest of the job stays on the key.
    Without a fallback the failure is raised as before."""
    found = subscription_chat(runner=runner)
    if found is None or fallback is None:
        return found
    subscribed, name = found
    failed = threading.Event()

    def chat(system: str, user: str) -> str:
        if not failed.is_set():
            try:
                return subscribed(system, user)
            except Exception as exc:  # noqa: BLE001 - the key takes over; its own failure is raised
                logger.warning("Claude subscription call failed, using the configured key: %s", exc)
                failed.set()
        return fallback(system, user)

    # Who actually answered, for a caller that records it: the name returned
    # here is the subscription's even after the key took over.
    chat.fell_back = failed  # type: ignore[attr-defined]
    return chat, name


# ``(system, user, on_text, stopped, on_status) -> answer``: ``on_text`` gets
# each new piece of the answer as it is written; setting ``stopped`` ends the
# request and the answer so far is returned; ``on_status`` hears a tool start
# (searching the web) before any words.
Stream = Callable[[str, str, Callable[[str], None], threading.Event, Callable[[str], None] | None], str]


# Tools a question asked while watching may use: looking things up on the web
# for what the recording does not say (王愉超, 2026-12-17). Nothing on this
# machine. An hour-long answer that searched took about 20 seconds to its
# first word, against 3 without (4.7-hour recording, 2026-12-17).
WEB_TOOLS = "WebSearch,WebFetch"
# What each tool is doing, named for the page, which says it in its own words.
_TOOL_STATUS = {"WebSearch": "searching_web", "WebFetch": "reading_page"}


def subscription_stream(model: str, *, web: bool = False) -> Stream | None:
    """Claude through the subscription, written out as it answers, only when
    this machine opted into it (``subscription_chat``) and is logged in.
    ``web``: it may search the web and read pages (``WEB_TOOLS``)."""
    if preferred_channel() != CHANNEL_SUBSCRIPTION or not resolve_channel(None).available:
        return None

    def stream(
        system: str, user: str, on_text: Callable[[str], None], stopped: threading.Event,
        on_status: Callable[[str], None] | None = None,
    ) -> str:
        with model_usage.call(model_usage.ANTHROPIC, model, model_usage.SUBSCRIPTION) as call:
            def command(scratch: Path) -> list[str]:
                if call.fake:
                    return fake_model.command_line_stand_in(fake_model.reply(system, user))
                # The whole transcript and note are in ``system``: read from a
                # file, since a command line that long does not start on
                # Windows (about 32,000 characters at most).
                prompt_file = scratch / "system.md"
                prompt_file.write_text(system, encoding="utf-8")
                base = _subscription_command(model, "")
                flag = base.index("--system-prompt")
                base[flag:flag + 2] = ["--system-prompt-file", str(prompt_file)]
                if web:
                    allowed = base.index("--allowed-tools")
                    base[allowed + 1] = WEB_TOOLS
                    disallowed = base.index("--disallowed-tools")
                    base[disallowed + 1] = ",".join(
                        name for name in base[disallowed + 1].split(",") if name not in WEB_TOOLS.split(","))
                return base + ["--include-partial-messages"]

            return _read_cli_answer(command, user, on_text, stopped, call, on_status=on_status)

    return stream


def _read_cli_answer(
    command: Callable[[Path], list[str]], user: str, on_text: Callable[[str], None], stopped: threading.Event,
    call: model_usage.Call, *, on_status: Callable[[str], None] | None = None,
) -> str:
    model_usage.stop_if_asked()
    pieces: list[str] = []
    payload: dict | None = None
    # An empty working directory, as for a note (``claude_code_note._cli_pass``).
    with tempfile.TemporaryDirectory(prefix="fluentflow-claude-ask-") as scratch:
        try:
            process = subprocess.Popen(
                command(Path(scratch)), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", cwd=scratch, env=claude_code_note._subprocess_env(),
            )
        except OSError as exc:
            raise claude_vision.ClaudeVisionError(f"启动本机 Claude 失败：{exc}") from exc
        # Stopped with the service like a note's command line.
        with claude_code_note._RUNNING_LOCK:
            claude_code_note._RUNNING.add(process)
        finished = threading.Event()

        def stop_when_asked() -> None:
            while not finished.wait(0.2):
                if stopped.is_set():
                    # The whole tree: on Windows claude.cmd starts the Node
                    # process that does the asking.
                    process_tree.kill_tree(process)
                    return

        threading.Thread(target=stop_when_asked, daemon=True).start()
        try:
            assert process.stdin is not None and process.stdout is not None
            try:
                process.stdin.write(user)
                process.stdin.close()
            except BrokenPipeError:
                pass
            for line in process.stdout:
                event = _event(line)
                inner = event.get("event") if event.get("type") == "stream_event" else None
                if isinstance(inner, dict):
                    block = inner.get("content_block") if isinstance(inner.get("content_block"), dict) else {}
                    if on_status and inner.get("type") == "content_block_start" and block.get("name") in _TOOL_STATUS:
                        on_status(_TOOL_STATUS[block["name"]])
                    delta = inner.get("delta") if isinstance(inner.get("delta"), dict) else {}
                    if inner.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
                        piece = str(delta.get("text") or "")
                        if piece:
                            pieces.append(piece)
                            on_text(piece)
                if event.get("type") == "result":
                    payload = event
            process.wait(timeout=30)
            errors = process.stderr.read() if process.stderr is not None else ""
        finally:
            finished.set()
            if process.poll() is None:
                process.kill()
            with claude_code_note._RUNNING_LOCK:
                claude_code_note._RUNNING.discard(process)
    if stopped.is_set():
        return "".join(pieces)
    if payload is not None:
        call.command_line(payload)
    if payload is None or payload.get("is_error") or process.returncode != 0:
        detail = claude_code_note._payload_text(payload) if payload else ""
        raise claude_code_note._friendly_failure(detail or errors or "本机 Claude 没有回答")
    if not pieces:
        # A command line that answers only at the end (the test stand-in).
        whole = claude_code_note._payload_text(payload)
        if whole:
            on_text(whole)
        return whole
    return "".join(pieces)


def _event(line: str) -> dict:
    line = line.strip()
    if not line.startswith("{"):
        return {}
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        return {}
    return event if isinstance(event, dict) else {}


__all__ = ["Chat", "Stream", "claude_chat", "subscription_chat", "subscription_first", "subscription_stream"]
