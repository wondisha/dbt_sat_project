"""Create Managed Agent sessions and drive them to the end of a turn.

The event loop follows the async-tools pattern: each custom tool call runs in
its own thread as soon as its event arrives (dbt builds take minutes); the
stream is re-opened when it drops and history is replayed, deduplicated by
event ID; and the loop stops at an idle whose stop reason is not
`requires_action`.

Approval model: the agent's custom tools are `always_allow`, because the
Snowflake role and GitHub branch protection are the real gates. Built-in tools
run under `auto`. If the server pauses one for a decision, nobody is watching
live, so it is denied and the agent is pointed at ask_human.
"""

from __future__ import annotations

import itertools
import logging
import threading
import time
from dataclasses import dataclass, field

import anthropic

from .config import Config
from .github_client import marker
from .tools import ToolContext, call_tool, cap

log = logging.getLogger("dbt_agent")

TOKEN_ROTATE_SECONDS = 40 * 60


@dataclass
class TurnResult:
    stop: str = "unknown"  # end_turn, budget_reached, timeout, terminated, error
    last_text: str = ""
    outcome: str = ""
    details: list[str] = field(default_factory=list)


class SessionRunner:
    def __init__(self, client: anthropic.Anthropic, cfg: Config, ctx: ToolContext, max_minutes: int = 120):
        self.client = client
        self.cfg = cfg
        self.ctx = ctx
        self.max_seconds = max_minutes * 60
        self._seen: set[str] = set()
        self._closed: set[str] = set()
        self._started: set[str] = set()
        self._threads: list[threading.Thread] = []
        self._state_lock = threading.Lock()
        self._last_rotation = time.time()
        self.result = TurnResult()

    # ------------------------------------------------------------------ create / resume
    def create(self, title: str, initial_events: list[dict]) -> str:
        session = self.client.beta.sessions.create(
            agent=self.cfg.agent_id,
            environment_id=self.cfg.environment_id,
            title=title[:200],
            async_tools={"type": "enabled"},
            budget={"type": "limit", "max_list_cost": {"amount": self.cfg.session_budget_cents, "currency": "USD"}},
            resources=[{
                "type": "github_repository",
                "url": self.cfg.repo_url,
                "authorization_token": self.ctx.gh.tokens.token(),
                "mount_path": "/workspace/repo",
                "checkout": {"type": "branch", "name": "main"},
            }],
            metadata={"thread": str(self.ctx.thread_issue), "source": "dbt-agent-orchestrator"},
            initial_events=initial_events,
        )
        self.ctx.session_id = session.id
        log.info("Created session %s (%s)", session.id, self.ctx.trace_url)
        self.ctx.gh.comment(
            self.ctx.thread_issue,
            f"dbt-agent started working on this. [Live session trace]({self.ctx.trace_url})\n"
            f"{marker(session.id, self.ctx.thread_issue)}",
        )
        return session.id

    def attach(self, session_id: str) -> None:
        """Re-attach to an existing session (resume): fresh repo token, and earlier idles don't end this turn."""
        self.ctx.session_id = session_id
        self.rotate_repo_token()
        for event in self.client.beta.sessions.events.list(session_id, types=["session.status_idle"]):
            self._seen.add(event.id)

    def send_message(self, text: str) -> None:
        self.client.beta.sessions.events.send(
            self.ctx.session_id,
            events=[{"type": "user.message", "content": [{"type": "text", "text": text}]}],
        )

    def rotate_repo_token(self) -> None:
        sessions = self.client.beta.sessions
        for res in sessions.resources.list(self.ctx.session_id):
            if getattr(res, "type", "") == "github_repository":
                sessions.resources.update(res.id, session_id=self.ctx.session_id,
                                          authorization_token=self.ctx.gh.tokens.token())
        self._last_rotation = time.time()

    # ------------------------------------------------------------------ event handling
    def _send(self, event: dict) -> None:
        self.client.with_options(max_retries=20).beta.sessions.events.send(self.ctx.session_id, events=[event])

    def _run_tool(self, call) -> None:
        text, is_error = call_tool(self.ctx, call.name, dict(call.input or {}))
        with self._state_lock:
            if call.id in self._closed:  # the server closed it (interrupt); don't answer
                return
        log.info("tool %s -> %s%s", call.name, "ERROR " if is_error else "", text[:200].replace("\n", " "))
        self._send({
            "type": "user.custom_tool_result",
            "custom_tool_use_id": call.id,
            "content": [{"type": "text", "text": text or "(no output)"}],
            "is_error": is_error,
        })

    def _note_result(self, event) -> None:
        etype = event.type
        target = None
        if etype == "user.custom_tool_result":
            target = event.custom_tool_use_id
        elif etype in ("agent.tool_result", "user.tool_result"):
            target = event.tool_use_id
        elif etype == "agent.mcp_tool_result":
            target = event.mcp_tool_use_id
        if target:
            with self._state_lock:
                self._closed.add(target)

    def _handle(self, event) -> bool:
        """Process one event; return True when the turn is over."""
        if event.id in self._seen:
            return False
        self._seen.add(event.id)
        self._note_result(event)
        etype = event.type

        if etype == "agent.custom_tool_use":
            perm = getattr(event, "evaluated_permission", None) or "allow"
            with self._state_lock:
                fresh = event.id not in self._closed and event.id not in self._started
                if fresh and perm == "allow":
                    self._started.add(event.id)
            if fresh and perm == "allow":
                t = threading.Thread(target=self._run_tool, args=(event,), name=f"tool-{event.name}")
                t.start()
                self._threads.append(t)
            elif fresh and perm == "ask":
                self._deny(event)
        elif etype in ("agent.tool_use", "agent.mcp_tool_use"):
            if getattr(event, "evaluated_permission", None) == "ask" and event.id not in self._closed:
                self._deny(event)
        elif etype == "agent.message":
            texts = [b.text for b in event.content if getattr(b, "type", "") == "text"]
            if texts:
                self.result.last_text = "\n".join(texts)
        elif etype == "span.outcome_evaluation_end":
            self.result.outcome = f"{event.result}: {getattr(event, 'explanation', '')}"
            log.info("outcome iteration %s -> %s", getattr(event, "iteration", "?"), event.result)
        elif etype == "session.error":
            msg = getattr(getattr(event, "error", None), "message", str(event))
            self.result.details.append(f"session error: {msg}")
            log.warning("session error: %s", msg)
        elif etype == "session.status_idle":
            reason = event.stop_reason.type
            if reason == "requires_action":
                return False
            self.result.stop = reason
            stop_details = getattr(event, "stop_details", None)
            if stop_details and getattr(stop_details, "type", None):
                self.result.details.append(f"stopped early: {stop_details.type}")
            return True
        elif etype == "session.status_terminated":
            self.result.stop = "terminated"
            return True
        return False

    def _deny(self, call) -> None:
        self._send({
            "type": "user.tool_confirmation",
            "tool_use_id": call.id,
            "result": "deny",
            "deny_message": "No human is watching this run live. If you need a human decision, use the "
                            "ask_human tool and end your turn; otherwise choose a safer approach.",
        })

    # ------------------------------------------------------------------ main loop
    def run_turn(self) -> TurnResult:
        sessions = self.client.beta.sessions
        deadline = time.time() + self.max_seconds
        while True:
            if time.time() > deadline:
                self._send({"type": "user.interrupt"})
                self.result.stop = "timeout"
                break
            if time.time() - self._last_rotation > TOKEN_ROTATE_SECONDS:
                self.rotate_repo_token()
            try:
                with sessions.events.stream(self.ctx.session_id) as stream:
                    history = [e for e in sessions.events.list(self.ctx.session_id) if getattr(e, "processed_at", None)]
                    for event in history:
                        self._note_result(event)
                    done = False
                    for event in itertools.chain(history, stream):
                        if self._handle(event):
                            done = True
                            break
                        if time.time() > deadline or time.time() - self._last_rotation > TOKEN_ROTATE_SECONDS:
                            break  # leave the stream to time out or rotate the token, then reconnect
                    if done:
                        break
            except anthropic.APIError as error:
                status = getattr(error, "status_code", None)
                if status in (400, 401, 403, 404):
                    raise
                log.warning("stream dropped (%s); reconnecting", error)
            time.sleep(1)
        for t in self._threads:
            t.join(timeout=60)
        return self.result

    def summary_comment(self) -> str:
        r = self.result
        status = {
            "end_turn": "finished its turn",
            "budget_reached": "**stopped: session budget reached** (raise `AGENT_SESSION_BUDGET_CENTS` or continue with `/agent`)",
            "timeout": "**stopped: time limit reached**",
            "terminated": "**session terminated**",
        }.get(r.stop, f"stopped ({r.stop})")
        try:
            usage = self.client.beta.sessions.retrieve(self.ctx.session_id).usage
            cost = getattr(usage, "list_cost", None)
        except Exception:
            cost = None
        lines = [f"### dbt-agent {status}"]
        if self.ctx.opened_prs:
            lines.append("PRs: " + ", ".join(self.ctx.opened_prs))
        if r.outcome:
            lines.append(f"Outcome check: {cap(r.outcome, 800)}")
        if r.details:
            lines.append("Notes: " + "; ".join(r.details))
        if cost is not None:
            lines.append(f"Session list cost so far: {cost}")
        if r.last_text:
            lines.append("<details><summary>Agent's final message</summary>\n\n" + cap(r.last_text, 6000) + "\n</details>")
        lines.append(f"[Session trace]({self.ctx.trace_url}). Reply with `/agent <message>` to continue.")
        lines.append(marker(self.ctx.session_id, self.ctx.thread_issue))
        return "\n\n".join(lines)
