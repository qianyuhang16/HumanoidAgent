"""Qwen-proposed hypotheses through the unchanged HUME generator, PDDL builder and solver.

Adaptation points (everything else is the author's code, called through its own API):
  * ``DashScopeClient`` stands in for the OpenAI SDK client HUME expects
    (``client.chat.completions.create``). It posts once to a fixed DashScope endpoint
    with the standard library and records each request/response without the key.
  * The observation handed to the author's prompt is a neutral list of known,
    inspectable anchors sorted by source ID, plus the verified feedback so far.
  * A returned hypothesis is accepted only if it is exactly one object-existence
    guess over the listed symbols. Nothing is filled in, repaired or substituted.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import time
from types import SimpleNamespace
import urllib.error
import urllib.request

from .upstream import DOMAIN, GOAL, InspectionPlanReader, load_author_modules

ENDPOINT = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
KEY_ENV = "DASHSCOPE_API_KEY"
MAX_ROUNDS = 3
OBJECT = "bowl1"
FORWARDED = ("temperature", "max_tokens", "presence_penalty")
CONSTRAINT = ("Return a list containing exactly one hypothesis of type object_existance. "
              "Use a lowercase id such as h1. "
              f"Its content key must be {OBJECT} with the facts (Obj {OBJECT}), (Is {OBJECT} bowl), "
              f"(White {OBJECT}) and one (At {OBJECT} <location>) where <location> is one of "
              "untried_locations. Use verification condition (At ?o ?l) and an empty condition. "
              "If no listed location is plausible, return an empty list.")
ATOM = re.compile(r"\([^()]*\)")
# The author's parser understands an opening ```json fence or an untagged one. Only the
# language tag of the first opening fence is normalised; the literal itself is untouched.
FENCE = re.compile(r"```[ \t]*(python|py|json)[ \t]*(?=\r?\n)", re.I)
PARSE_ERRORS = (SyntaxError, ValueError, TypeError, MemoryError, RecursionError)


def pddl_name(symbol):
    """PDDL names are case-insensitive (Fast Downward reports them in lowercase)."""
    return str(symbol).lower()


def normalise_fence(text):
    match = FENCE.search(text)
    if match is None or match.group(1) == "json":
        return text, None
    return text[:match.start()] + "```json" + text[match.end():], f"{match.group(1)}->json"


class ModelCallError(RuntimeError):
    """Transport, HTTP or envelope failure. Not the same as a search that found nothing."""


class ProposalRejected(ValueError):
    """The model answered, but not with one usable hypothesis."""


def urllib_send(body, headers, timeout):
    request = urllib.request.Request(ENDPOINT, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


class DashScopeClient:
    """The ``chat.completions.create`` surface HUME calls. One attempt, no retry."""

    def __init__(self, model, audit_dir, *, timeout=60.0, send=urllib_send, max_calls=MAX_ROUNDS):
        if not isinstance(model, str) or not model.strip():
            raise ValueError("a DashScope model ID is required")
        self.model, self.audit_dir, self.timeout = model.strip(), Path(audit_dir), timeout
        self.send, self.max_calls, self.calls = send, max_calls, []
        self.chat = SimpleNamespace(completions=self)

    def _save(self, name, document):
        self.audit_dir.mkdir(parents=True, exist_ok=True)
        with (self.audit_dir / name).open("x", encoding="utf-8") as stream:
            json.dump(document, stream, ensure_ascii=False, indent=2)

    def create(self, *, model, messages, **params):
        if len(self.calls) >= self.max_calls:
            raise ModelCallError(f"model call budget of {self.max_calls} reached")
        key = os.environ.get(KEY_ENV, "")
        if not key.strip():
            raise ModelCallError(f"{KEY_ENV} is not set")
        changes, flat = [], []
        for message in messages:
            content = message["content"]
            if isinstance(content, list):
                if not all(part.get("type") == "text" for part in content):
                    raise ModelCallError("only text message parts are supported")
                content = "".join(part["text"] for part in content)
                changes.append(f"{message['role']}: text parts joined into one string")
            flat.append({"role": message["role"], "content": content})
        body = {"model": self.model, "messages": flat, "stream": False, "enable_thinking": False}
        body.update({k: params[k] for k in FORWARDED if k in params})
        dropped = {k: v for k, v in params.items() if k not in FORWARDED}
        if dropped:
            changes.append({"dropped_author_parameters": dropped,
                            "why": "DashScope requires top_p in (0,1]; frequency_penalty unsupported"})
        if model != self.model:
            changes.append({"author_default_model_replaced": model})
        index = len(self.calls) + 1
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self._save(f"call-{index:02d}.request.json", {
            "endpoint": ENDPOINT, "method": "POST",
            "headers": {"Content-Type": "application/json", "Authorization": "Bearer <redacted>"},
            "body": body, "body_sha256": sha256(data).hexdigest(), "adapter_changes": changes})
        record = {"call": index, "endpoint": ENDPOINT, "request_body_sha256": sha256(data).hexdigest()}
        self.calls.append(record)
        started = time.monotonic()
        try:
            status, raw = self.send(data, {"Content-Type": "application/json",
                                           "Authorization": f"Bearer {key}"}, self.timeout)
        except (OSError, ValueError) as exc:
            record.update(outcome="transport_error", error=f"{type(exc).__name__}: {exc}")
            self._save(f"call-{index:02d}.response.json", record)
            raise ModelCallError(record["error"]) from exc
        record.update(http_status=status, elapsed_s=round(time.monotonic() - started, 3))
        try:
            document = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            document = None
            record["raw_text"] = raw.decode("utf-8", "replace")[:4000]
        if isinstance(document, dict):
            for choice in document.get("choices") or []:
                message = choice.get("message") if isinstance(choice, dict) else None
                if isinstance(message, dict) and message.pop("reasoning_content", None) is not None:
                    record["reasoning_content_omitted"] = True
            record.update(body=document, usage=document.get("usage"))
        error, text = None, None
        if status != 200:
            error = f"HTTP {status}"
        else:
            try:
                text = document["choices"][0]["message"]["content"]
            except (TypeError, KeyError, IndexError) as exc:
                error = f"unexpected response envelope: {exc!r}"
            if error is None and (not isinstance(text, str) or not text.strip()):
                error = "empty completion content"
        if error is None:
            # The audited body above keeps the model's original text.
            text, change = normalise_fence(text)
            if change:
                record["fence_language_normalized_for_author_parser"] = change
        record["outcome"] = "error" if error else "ok"
        if error:
            record["error"] = error
        self._save(f"call-{index:02d}.response.json", record)
        if error:
            raise ModelCallError(error)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
                               usage=document.get("usage"))


def single_hypothesis(hypotheses, untried):
    """Accept exactly one usable hypothesis, ``None`` for an explicit empty list."""
    if not isinstance(hypotheses, list):
        raise ProposalRejected("hypotheses are not a list")
    if not hypotheses:
        return None
    if len(hypotheses) != 1 or not isinstance(hypotheses[0], dict):
        raise ProposalRejected(f"expected one hypothesis, got {len(hypotheses)}")
    h = hypotheses[0]
    if h.get("type") != "object_existance" or not re.fullmatch(r"[A-Za-z][\w-]*", str(h.get("id"))):
        raise ProposalRejected("hypothesis must be object_existance with a plain id")
    if not isinstance(h.get("content"), dict) or list(map(pddl_name, h["content"])) != [OBJECT]:
        raise ProposalRejected(f"content must describe exactly {OBJECT}")
    facts, = h["content"].values()
    if not isinstance(facts, list) or not all(isinstance(f, str) for f in facts):
        raise ProposalRejected("content facts must be strings")
    atoms = {" ".join(pddl_name(a[1:-1]).split()) for a in ATOM.findall(" ".join(facts))}
    places = [a.split()[2] for a in atoms if a.startswith("at ") and len(a.split()) == 3]
    expected = {f"obj {OBJECT}", f"is {OBJECT} bowl", f"white {OBJECT}"}
    if len(places) != 1 or atoms != expected | {f"at {OBJECT} {places[0]}"}:
        raise ProposalRejected(f"unsupported facts {sorted(atoms)}")
    if places[0] not in map(pddl_name, untried):
        raise ProposalRejected(f"{places[0]} is not an untried listed location")
    condition = " ".join(pddl_name(h.get("verification condition", "")).split())
    if condition != "(at ?o ?l)" or h.get("condition"):
        raise ProposalRejected("verification condition must be (At ?o ?l) without a dependency")
    return h


class QwenPolicy:
    """One model proposal per round; the solver's verify action names the anchor."""

    def __init__(self, root, model, audit_dir, descriptions, *, fast_downward=None, solver=None,
                 send=urllib_send, timeout=60.0, max_rounds=MAX_ROUNDS):
        author = load_author_modules(root)
        self.sources, self.version = author.sources, author.version
        self.client = DashScopeClient(model, audit_dir, timeout=timeout, send=send,
                                      max_calls=max_rounds)
        self.generator = author.HypothesisGenerator(model_name=self.client.model, client=self.client)
        self.solver = (author.FastDownwardSolver(executable=fast_downward,
                                                 fallback_to_satisficing=False)
                       if fast_downward is not None else solver or InspectionPlanReader())
        self.planner = author.MobileManipulationPlanner(
            SimpleNamespace(known_objects=[]), client=self.client,
            hypothesis_generator=self.generator, solver=self.solver)
        self.descriptions = dict(descriptions)
        self.feedback_rows, self.current, self.last_model_id = [], [], None

    def feedback(self, entry):
        self.feedback_rows.append({k: entry.get(k) for k in (
            "hypothesis_id", "anchor_id", "region_id", "conclusion", "reason",
            "observation_record_id", "verification_record_id")})

    def display_order(self, listed, untried):
        """Order of anchors/locations shown to the model only; PDDL keeps ``listed``.

        Experiments may override this; the default is ascending source ID."""
        return listed, untried, "ascending source_id; carries no preference"

    def propose(self, target, room, anchors, history, hops):
        if target != "white bowl":
            return None
        tried = {i for i, _ in history}
        listed = sorted((a for a in anchors if a.id in hops), key=lambda a: a.id)
        untried = [f"anchor{a.id}" for a in listed if a.id not in tried]
        if not untried:
            return None
        shown, shown_untried, ordering = self.display_order(listed, untried)
        observation = {
            "robot_region": room,
            "known_inspectable_anchors": [
                {"location": f"anchor{a.id}", "source_id": a.id, "label": a.label,
                 "description": self.descriptions.get(a.id, ""), "region": a.region,
                 "symbolic_room_hops": hops[a.id]} for a in shown],
            "ordering": ordering,
            "verified_feedback": self.feedback_rows,
            "untried_locations": shown_untried,
            "output_constraint": CONSTRAINT}
        last = self.feedback_rows[-1] if self.feedback_rows else None
        before = len(self.client.calls)
        method = ("update_hypotheses" if last and last["conclusion"] == "failure"
                  and self.last_model_id else "generate")
        try:
            if method == "update_hypotheses":
                # The author's update prompt reads only the action history, so the
                # current observation travels there.
                hypotheses = self.generator.update_hypotheses(
                    self.current, self.last_model_id, last["reason"], observation, GOAL,
                    [last, {"observation_now": observation}])
            else:
                # Every goal predicate is declared in DOMAIN, so the author's classification
                # call would classify an empty set; the author's generate() is called directly.
                predicates, objects = self.generator.extract_predicates_and_objects(GOAL)
                _, declared = self.generator.get_existing_predicates(DOMAIN)
                if predicates - set(declared):
                    raise ProposalRejected("goal predicates missing from the domain")
                hypotheses = self.generator.generate(objects, set(), set(), observation, GOAL,
                                                     "Find a white bowl.")
                for h in hypotheses if isinstance(hypotheses, list) else []:
                    if isinstance(h, dict):
                        h["is_verified"] = False
        except ProposalRejected:
            raise
        except PARSE_ERRORS as exc:
            # ModelCallError is a RuntimeError and passes through unchanged.
            raise ProposalRejected(f"author parser rejected the completion: "
                                   f"{type(exc).__name__}: {exc}") from exc
        calls = self.client.calls[before:]
        chosen = single_hypothesis(hypotheses, untried)
        if chosen is None:
            return {"declined": True, "generator_method": method, "model_calls": calls,
                    "observation_sent": observation}
        self.current, self.last_model_id = [chosen], chosen["id"]
        objects = " ".join(["robot", "origin", OBJECT, "bowl", *(f"anchor{a.id}" for a in listed)])
        initial = " ".join(f"(Location {loc})" for loc in untried)
        problem = (f"(define (problem search) (:domain surface-search) (:objects {objects}) "
                   f"(:init (Robot robot) (Location origin) (At robot origin) {initial} "
                   f"(= (total-cost) 0)) (:goal {GOAL}) (:metric minimize (total-cost)))")
        domain_pddl, problem_pddl = self.planner.build_augmented_model(DOMAIN, problem, GOAL, [chosen])
        try:
            actions = self.solver.solve(domain_pddl, problem_pddl, optimal=True)
        except (RuntimeError, OSError, ValueError) as exc:
            raise ProposalRejected(f"HUME solver stopped: {exc}") from exc
        plan = [[pddl_name(term) for term in action] for action in actions or []]
        verify = plan[-1] if plan else []
        if (len(plan) != 2 or len(verify) != 4
                or verify[:3] != [pddl_name("verify_" + chosen["id"]), "robot", OBJECT]
                or verify[3] not in untried
                or plan[0] != ["approach", "robot", "origin", verify[3]]):
            raise ProposalRejected(f"solver plan is not approach+verify of an untried anchor: {actions}")
        return {"anchor_id": int(verify[3].removeprefix("anchor")), "backend": "qwen_dashscope",
                "model": self.client.model, "endpoint": ENDPOINT, "generator_method": method,
                "model_hypothesis": chosen, "model_calls": calls, "observation_sent": observation,
                "actions": actions, "solver": type(self.solver).__name__,
                "source_sha256": self.sources, "hume_version": self.version,
                "domain_pddl": domain_pddl, "problem_pddl": problem_pddl}
