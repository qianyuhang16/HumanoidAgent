from __future__ import annotations

import asyncio
from dataclasses import asdict
import json
import time
from typing import Any

from jsonschema import ValidationError

from primitive_vla.contracts import Domain, Failure, Record, ToolError
from primitive_vla.events import EventBus
from primitive_vla.memory import Memory
from primitive_vla.planning import Decision, Planner
from primitive_vla.planning.base import InvalidModelResponse
from primitive_vla.planning.actions import ACTION_VALIDATOR
from primitive_vla.planning.context import ContextBuilder
from primitive_vla.runtime.session import Limits, Session
from primitive_vla.skills import SkillStore
from primitive_vla.tools.execution import ResourceManager
from primitive_vla.tools.hooks import Hooks
from primitive_vla.tools.registry import ToolRegistry
from primitive_vla.tools.router import ToolRouter
from primitive_vla.tools.state import ObservationSink

FINAL_STATES = {"completed", "failed", "cancelled", "budget_exhausted"}
INTERRUPTED = object()


async def interruptible(operation, control: asyncio.Event, timeout: float):
    """Interrupt planning or a runtime wait without treating coroutine cancellation as robot stop."""
    task = asyncio.create_task(operation)
    signal = asyncio.create_task(control.wait())
    try:
        ready, _ = await asyncio.wait({task, signal}, timeout=max(0, timeout),
                                     return_when=asyncio.FIRST_COMPLETED)
        if signal in ready:
            return INTERRUPTED
        if task not in ready:
            raise TimeoutError("operation time budget exhausted")
        return task.result()
    finally:
        task.cancel()
        signal.cancel()
        await asyncio.gather(task, signal, return_exceptions=True)


def _error_type(error: BaseException) -> str:
    error_cls = type(error)
    module = error_cls.__module__
    if not module or module in {"builtins", "__main__"}:
        return error_cls.__name__
    return f"{module}.{error_cls.__name__}"


class Agent:
    """A decision loop over events and capabilities, with no task-specific transition graph."""

    def __init__(self, planner: Planner, registry: ToolRegistry, memory: Memory,
                 skills: SkillStore, resources: ResourceManager, limits: Limits = Limits()):
        self.planner, self.registry, self.memory, self.skills = planner, registry, memory, skills
        self.limits = limits
        self.events = EventBus()
        self.hooks = Hooks(memory, self.events)
        self.router = ToolRouter(registry, resources, self.hooks)
        self.router.restore()
        self.observations = ObservationSink(self.hooks)
        self.context = ContextBuilder(memory, registry, skills, limits.context_chars)
        self.sessions: dict[str, Session] = {}
        self._running: set[str] = set()
        self._controls: dict[str, asyncio.Event] = {}
        for domain in (Domain.STATE, Domain.EXECUTION, Domain.VERIFICATION):
            self.hooks.add(domain, self._on_tool_record)

    async def _on_tool_record(self, stage: str, record: Record) -> None:
        if record.session_id in self.sessions:
            self._attach_images(self.sessions[record.session_id], record)

    def _attach_images(self, session: Session, record: Record) -> None:
        images = [ref for ref in record.resource_refs
                  if ref.media_type in {"image/png", "image/jpeg", "image/webp", "image/gif"}
                  and ref.uri.startswith("blob:")]
        if not images:
            return
        for ref in images:
            session.images.pop(ref.id, None)
            session.images[ref.id] = {**asdict(ref), "record_id": record.id, "source": record.source,
                                      "call_id": record.call_id, "recorded_at": record.timestamp}
        while len(session.images) > self.limits.context_images:
            del session.images[next(iter(session.images))]
        self.memory.save_session(session.to_dict())

    def create_session(self, goal: str, robot_id: str, robot_type: str,
                       allowed_tools: tuple[str, ...] | None = None) -> Session:
        if not goal.strip() or not robot_id or not robot_type:
            raise ValueError("goal, robot_id, and robot_type are required")
        session = Session(goal, robot_id, robot_type, allowed_tools)
        self.sessions[session.id] = session
        self._controls[session.id] = asyncio.Event()
        self.memory.save_session(session.to_dict())
        self.memory.write(Record(session.id, session.task_id, "planning", Domain.PLANNING,
                                 "task_created", "ready", {"goal": goal}))
        return session

    def load_session(self, session_id: str) -> Session:
        if session_id in self.sessions:
            return self.sessions[session_id]
        session = Session.from_dict(self.memory.load_session(session_id))
        if session.status in {"running", "waiting", "ready"}:
            session.status = "paused"
        self.sessions[session.id] = session
        self._controls[session.id] = asyncio.Event()
        self.events.subscribe(session.id, session.subscriptions)
        self.memory.save_session(session.to_dict())
        return session

    def pause(self, session_id: str) -> None:
        session = self.sessions[session_id]
        if session.status in {"ready", "running", "waiting"}:
            session.status = "paused"
            self._controls[session_id].set()
            self.events.wake(session_id)
            self.memory.save_session(session.to_dict())

    def respond(self, session_id: str, answer: str, payload: dict[str, Any] | None = None) -> None:
        session = self.sessions[session_id]
        if session.status not in {"waiting_user", "paused", "completed", "failed"} or not answer.strip():
            raise ValueError("respond requires a waiting, paused, completed or failed session and nonempty answer")
        record = self.memory.write(Record(session.id, session.task_id, "user", Domain.PLANNING,
                                         "user_input", "received", {**(payload or {}), "answer": answer},
                                         lifetime="long"))
        session.last_result = record.to_dict()
        session.last_result_record_id = record.id
        session.user_input_record_id = record.id
        session.question = None
        session.response = None
        session.status = "ready"
        self.memory.save_session(session.to_dict())
        self.events.wake(session_id)

    async def cancel(self, session_id: str) -> Session:
        session = self.sessions[session_id]
        if session.status in FINAL_STATES:
            return session
        self._controls[session_id].set()
        self.events.wake(session_id)
        await self._stop(session, "cancelled")
        return session

    async def _stop(self, session: Session, final_status: str) -> None:
        session.pending_status = final_status
        session.status = "stopping"
        self.memory.save_session(session.to_dict())
        await self.router.cancel_session(session.id)
        if not self.router.active(session.id):
            session.status = final_status
            session.pending_status = None
        self.memory.save_session(session.to_dict())

    async def reconcile(self, session_id: str) -> Session:
        """Ask Providers again to confirm stop, including restored calls; never replay them."""
        session = self.sessions[session_id]
        await self.router.cancel_session(session.id)
        if session.pending_status and not self.router.active(session.id):
            session.status = session.pending_status
            session.pending_status = None
        self.memory.save_session(session.to_dict())
        return session

    async def run(self, session_id: str) -> Session:
        session = self.sessions[session_id]
        if session_id in self._running or session.status not in {"ready", "paused"}:
            raise ValueError(f"session cannot run: {session.status}")
        self._running.add(session_id)
        control = self._controls[session_id]
        control.clear()
        session.status = "running"
        started = time.monotonic()
        previous_seconds = session.active_seconds
        try:
            while session.status == "running":
                session.active_seconds = previous_seconds + time.monotonic() - started
                remaining = self.limits.max_active_seconds - session.active_seconds
                if (session.decisions >= self.limits.max_decisions or
                    session.consecutive_errors >= self.limits.max_consecutive_errors or remaining <= 0):
                    session.last_result = {"error": "reasoning, retry, or time budget exhausted"}
                    await self._stop(session, "budget_exhausted")
                    break
                cursor = self.events.version(session_id)
                active = [call.snapshot() for call in self.router.active(session_id)]
                context = self.context.build(session, active)
                session.decisions += 1
                self.memory.save_session(session.to_dict())
                stage = "planner_decide"
                try:
                    decision = await interruptible(self.planner.decide(context), control,
                                                   min(remaining, self.limits.decision_timeout))
                    if decision is INTERRUPTED:
                        break
                    stage = "decision_validation"
                    ACTION_VALIDATOR.validate(asdict(decision))
                    stage = "decision_record"
                    self.memory.write(Record(session.id, session.task_id, "planning", Domain.PLANNING,
                                             "decision", "selected", asdict(decision)))
                except ValidationError as error:
                    self._feedback(session, {"error": error.message, "kind": "interface_error",
                                             "error_type": _error_type(error), "stage": stage,
                                             "path": list(error.absolute_path),
                                             "attempted_action": asdict(decision)}, failed=True)
                    continue
                except InvalidModelResponse as error:
                    self._feedback(session, {"error": str(error), "kind": "planner_error",
                                             "error_type": _error_type(error), "stage": stage,
                                             "received_calls": error.received_calls}, failed=True)
                    continue
                except (TypeError, TimeoutError) as error:
                    self._feedback(session, {"error": str(error), "kind": "interface_error",
                                             "error_type": _error_type(error), "stage": stage}, failed=True)
                    continue
                except Exception as error:
                    # Model adapter boundary; errors become evidence for the next decision.
                    self._feedback(session, {"error": str(error), "kind": "planner_error",
                                             "error_type": _error_type(error), "stage": stage}, failed=True)
                    continue
                if session.status != "running":
                    break
                remaining = self.limits.max_active_seconds - (previous_seconds + time.monotonic() - started)
                try:
                    result = await interruptible(self._dispatch(session, decision, cursor, remaining),
                                                 control, remaining)
                    if result is INTERRUPTED:
                        break
                    self._feedback(session, result, failed="error" in result and result["error"] is not None)
                except TimeoutError:
                    self._feedback(session, {"error": "active time budget exhausted"}, failed=True)
                    await self._stop(session, "budget_exhausted")
                except (ToolError, KeyError, ValueError) as error:
                    self._feedback(session, error.to_dict() if isinstance(error, ToolError) else
                                   {"error": str(error), "kind": "interface_error"}, failed=True)
                self.memory.save_session(session.to_dict())
        except asyncio.CancelledError:
            # Cancelling the host coroutine pauses planning; physical stop has an explicit API.
            if session.status == "running":
                session.status = "paused"
            raise
        except Exception:
            # An internal/storage failure is not recoverable by inventing model feedback.
            # Pause the runner and propagate it to the host; control leases remain tracked.
            if session.status in {"running", "waiting"}:
                session.status = "paused"
            raise
        finally:
            session.active_seconds = previous_seconds + time.monotonic() - started
            self.memory.save_session(session.to_dict())
            self._running.remove(session_id)
        return session

    def _feedback(self, session: Session, result: dict, *, failed: bool = False) -> None:
        session.last_result = result
        session.consecutive_errors = session.consecutive_errors + 1 if failed else 0
        record = self.memory.write(Record(session.id, session.task_id, "planning", Domain.PLANNING,
                                         "action_result", "failed" if failed else "completed", result))
        session.last_result_record_id = record.id
        if not failed:
            session.first_error_record_id = None
        elif session.first_error_record_id is None:
            session.first_error_record_id = record.id

    async def _dispatch(self, session: Session, decision: Decision, cursor: int, remaining: float) -> dict:
        action, args = decision.action, decision.arguments
        if action == "discover_tools":
            return {"tools": self.registry.discover(session.robot_type, session.allowed_tools, **args)}
        if action in {"inspect_tool", "read_skill"}:
            if action == "inspect_tool":
                key = f"tool:{args['name']}"
                result = self.registry.get(args["name"]).spec.to_dict()
                if args["name"] in {skill["id"] for skill in self.skills.catalog()}:
                    result["skill"] = self.skills.read(args["name"])
            else:
                offset = args.get("offset", 0)
                key = f"skill:{args['id']}:{offset}"
                result = self.skills.read(args["id"], offset, args.get("limit", 8000))
            # Retain capability pages across intervening image reads, without caching Memory echoes.
            session.capability_reads.pop(key, None)
            session.capability_reads[key] = result
            if len(session.capability_reads) > 8:
                del session.capability_reads[next(iter(session.capability_reads))]
            return result
        if action == "list_skills":
            offset = args.get("offset", 0)
            return {"skills": self.skills.catalog()[offset:offset + args.get("limit", 20)]}
        if action == "call_tool":
            if session.tool_calls >= self.limits.max_tool_calls:
                await self._stop(session, "budget_exhausted")
                return {"error": "tool call budget exhausted"}
            session.tool_calls += 1
            self.memory.save_session(session.to_dict())
            arguments = dict(args["arguments"])
            entry = self.registry.get(args["name"])
            for key in entry.image_parameters:
                value = arguments.get(key)
                if isinstance(value, str):
                    if value not in session.image_references:
                        raise ToolError(Failure.INTERFACE, f"unknown image reference: {value}; use the ref beside an attached image")
                    arguments[key] = session.resolve_image(value)
            call = await self.router.invoke(name=args["name"], arguments=arguments,
                                            session_id=session.id, task_id=session.task_id,
                                            robot_id=session.robot_id, robot_type=session.robot_type,
                                            allowed_tools=session.allowed_tools)
            return call.snapshot()
        if action in {"tool_status", "cancel_tool"}:
            call = self.router.calls[args["call_id"]]
            if call.context.session_id != session.id:
                raise ToolError(Failure.PERMISSION, "call belongs to another session")
            if action == "cancel_tool":
                await self.router.cancel(call.id)
            return call.snapshot()
        if action == "memory_search":
            records = [record.to_dict() for record in self.memory.search(**args)]
            result = {"records": records, "query_semantics":
                      "Case-insensitive literal substring matching; whitespace-separated terms use AND."}
            if not records:
                result["hint"] = "Try one keyword, fewer terms, or an empty query with filters."
            return result
        if action == "memory_get":
            return self.memory.read(args["id"], args.get("offset", 0), args.get("limit", 8000))
        if action == "memory_index":
            return self.memory.read_index(args.get("offset", 0), args.get("limit", 8000))
        if action == "evidence_get":
            record = self.memory.evidence(session.resolve_image(args["id"], evidence=True), args.get("version"))
            self._attach_images(session, record)
            body = json.dumps(record.to_dict(), ensure_ascii=False)
            offset, limit = args.get("offset", 0), args.get("limit", 8000)
            return {"id": record.id, "content": body[offset:offset + limit],
                    "offset": offset, "total_chars": len(body)}
        if action == "memory_write":
            args = {**args, "source_ids": [session.resolve_image(value, evidence=True)
                                           for value in args.get("source_ids", [])]}
            for source_id in args.get("source_ids", []):
                self.memory.evidence(source_id)
            record = self.memory.write(Record(session.id, session.task_id, "planning", Domain.PLANNING,
                                              "note", "recorded",
                                              {key: value for key, value in args.items() if key != "lifetime"},
                                              lifetime=args.get("lifetime", "short")))
            return {"id": record.id}
        if action == "memory_update":
            return self.memory.update(args["id"], args["changes"], session_id=session.id).to_dict()
        if action == "memory_delete":
            return self.memory.delete(args["id"], session_id=session.id)
        if action == "subscribe":
            session.subscriptions = args["sources"]
            self.events.subscribe(session.id, session.subscriptions)
            return {"sources": session.subscriptions}
        if action == "wait":
            session.status = "waiting"
            self.memory.save_session(session.to_dict())
            try:
                await self.events.wait(session.id, cursor, max(0.001, min(args.get("seconds", remaining), remaining)))
            except asyncio.TimeoutError:
                pass  # Timer wake is an intentional event, not an execution failure.
            if session.status == "waiting":
                session.status = "running"
            return {"event_version": self.events.version(session.id)}
        if action == "ask_user":
            refs = tuple(self.memory.get_resource(session.resolve_image(ref_id)) for ref_id in args.get("resource_ids", []))
            session.question = args["question"]
            session.status = "waiting_user"
            self.memory.write(Record(session.id, session.task_id, "planning", Domain.PLANNING,
                                     "user_question", "waiting_user", {"question": session.question},
                                     resource_refs=refs,
                                     lifetime="long"))
            return {"question": session.question, "resources": [asdict(ref) for ref in refs]}
        if action == "finish":
            if self.router.active(session.id):
                raise ToolError(Failure.RESOURCE, "cannot finish with active or unconfirmed control tasks")
            args = {**args, "evidence_ids": [session.resolve_image(value, evidence=True)
                                             for value in args.get("evidence_ids", [])]}
            evidence = [self.memory.evidence(record_id) for record_id in args["evidence_ids"]]
            session.response = args["message"]
            session.status = "completed" if args["outcome"] == "success" else "failed"
            self.memory.write(Record(session.id, session.task_id, "planning", Domain.PLANNING,
                                     "task_finished", session.status,
                                     {"message": session.response, "evidence_ids": [r.id for r in evidence]},
                                     lifetime="long"))
            return {"status": session.status, "message": session.response}
        raise ValueError(f"unsupported action: {action}")

    async def close(self) -> None:
        if self._running:
            raise RuntimeError("pause and await running sessions before closing")
        await self.router.close()
        self.memory.close()
