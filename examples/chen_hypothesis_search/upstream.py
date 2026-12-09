"""Use a local HUME checkout with fixture completions and a two-action plan reader."""
from hashlib import sha256
from pathlib import Path
import re
import sys
from types import SimpleNamespace

from .search import TableSearch


DOMAIN = """(define (domain surface-search)
 (:requirements :adl :typing :derived-predicates :action-costs)
 (:types hypothesis)
 (:predicates (Robot ?r) (Obj ?o) (Location ?l) (At ?o ?l) (Type ?t)
   (White ?o) (Is ?o ?t) (related ?h ?o) (true ?h) (all_hypothesis_true))
 (:functions (total-cost))
 (:derived (all_hypothesis_true) (forall (?h - hypothesis) (true ?h)))
 (:action approach :parameters (?r ?from ?to)
   :precondition (and (Robot ?r) (Location ?from) (Location ?to) (At ?r ?from))
   :effect (and (not (At ?r ?from)) (At ?r ?to) (increase (total-cost) 1))))"""

GOAL = "(exists (?o) (and (Obj ?o) (Is ?o bowl) (White ?o)))"


class FixtureCompletions:
    """Implements only the injected client boundary used by the upstream generator."""
    def __init__(self):
        self.chat = SimpleNamespace(completions=self)
        self.responses = []

    def create(self, **kwargs):
        if not self.responses:
            raise ValueError("unexpected HUME completion request")
        text = repr(self.responses.pop(0))
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])


class InspectionPlanReader:
    """Ground the positive approach/verify branch of this example's fixed domain only."""
    def solve(self, domain, problem, *, optimal=False):
        # PDDL names are case-insensitive; report them lowercased like Fast Downward.
        hid, = re.findall(r"\(:action verify_([\w-]+)\s", domain, re.I)
        related, = re.findall(r"\(related\s+" + re.escape(hid) + r"\s+([\w-]+)\)", problem, re.I)
        place, = re.findall(r"\(At\s+" + re.escape(related) + r"\s+(anchor\d+)\)", problem, re.I)
        hid, related, place = hid.lower(), related.lower(), place.lower()
        flat = " ".join(problem.lower().split())
        if f"(location {place})" not in flat or "(at robot origin)" not in flat:
            raise ValueError("HUME model refers to an unavailable search location")
        return [["approach", "robot", "origin", place], ["verify_" + hid, "robot", related, place]]


def load_author_modules(root):
    """Import the author's classes from ``root`` only and fingerprint every loaded module."""
    root = Path(root).resolve(strict=True)
    sys.path.insert(0, str(root))
    try:
        from hume.planning.mobile_manipulation.hypotheses import HypothesisGenerator
        from hume.planning.mobile_manipulation.symbolic import MobileManipulationPlanner
        from hume.planning.solver import FastDownwardSolver
        import hume
    finally:
        sys.path.remove(str(root))
    modules = [m for name, m in sys.modules.items() if name == "hume" or name.startswith("hume.")]
    if not all(Path(m.__file__).resolve().is_relative_to(root / "hume") for m in modules):
        raise ValueError("HUME import origin differs from --hume-root")
    sources = {str(Path(m.__file__).resolve().relative_to(root)).replace("\\", "/"):
               sha256(Path(m.__file__).read_bytes()).hexdigest() for m in modules}
    return SimpleNamespace(HypothesisGenerator=HypothesisGenerator, sources=sources,
                           MobileManipulationPlanner=MobileManipulationPlanner,
                           FastDownwardSolver=FastDownwardSolver, version=hume.__version__)


class UpstreamPolicy:
    def __init__(self, root, *, fast_downward=None, solver=None):
        author = load_author_modules(root)
        HypothesisGenerator = author.HypothesisGenerator
        MobileManipulationPlanner = author.MobileManipulationPlanner
        FastDownwardSolver = author.FastDownwardSolver
        self.sources = author.sources
        self.client = FixtureCompletions()
        self.generator = HypothesisGenerator(client=self.client)
        self.solver = (FastDownwardSolver(executable=fast_downward, fallback_to_satisficing=False)
                       if fast_downward is not None else solver or InspectionPlanReader())
        self.planner = MobileManipulationPlanner(SimpleNamespace(known_objects=[]),
                                                 client=self.client, hypothesis_generator=self.generator,
                                                 solver=self.solver)
        self.hypotheses = []
        self.last_feedback = None
        self.version = author.version

    def feedback(self, verified_round):
        self.last_feedback = dict(verified_round)

    def propose(self, target, room, anchors, history, hops):
        ranking = TableSearch().propose(target, room, anchors, history, hops)
        if not ranking:
            return None
        hid = f"hypothesis-{len(history) + 1:02d}"
        choices = ranking["choices"]
        location = f"anchor{ranking['anchor_id']}"
        # The provisional symbol belongs exclusively to the hypothetical PDDL model.
        candidate = {"id": hid, "type": "object_existance", "description": f"white bowl on {location}",
                     "content": {"bowl1": ["(Obj bowl1)", "(Is bowl1 bowl)", "(White bowl1)",
                                           f"(At bowl1 {location})"]},
                     "verification condition": "(At ?o ?l)", "condition": ""}
        locations = [f"anchor{c['anchor_id']}" for c in choices]
        observed = {"current_region": room, "available_known_anchors": choices,
                    "previous_result": self.last_feedback}
        if self.last_feedback and self.last_feedback["conclusion"] == "failure":
            method = "update_hypotheses"
            self.client.responses = [[candidate]]
            last = self.last_feedback
            self.hypotheses = self.generator.update_hypotheses(
                self.hypotheses, last["hypothesis_id"], last["reason"], observed,
                GOAL, [last])
        else:
            # Upstream's update prompt explicitly says "false". Inconclusive evidence
            # therefore starts a fresh generation with the actual feedback in context.
            method = "generate_hypotheses"
            self.client.responses = [{"attribute": set(), "effect": set()}, [candidate]]
            _, _, self.hypotheses = self.generator.generate_hypotheses(
                "Find a white bowl.", GOAL, DOMAIN, locations, observed)
        objects = " ".join(["robot", "origin", "bowl1", "bowl", *locations])
        initial = " ".join(f"(Location {loc})" for loc in locations)
        problem = (f"(define (problem search) (:domain surface-search) (:objects {objects}) "
                   f"(:init (Robot robot) (Location origin) (At robot origin) {initial} (= (total-cost) 0)) "
                   f"(:goal {GOAL}) (:metric minimize (total-cost)))")
        domain_pddl, problem_pddl = self.planner.build_augmented_model(
            DOMAIN, problem, GOAL, self.hypotheses)
        try:
            actions = self.solver.solve(domain_pddl, problem_pddl, optimal=True)
        except (RuntimeError, OSError, ValueError) as exc:
            raise ValueError(f"local HUME solver stopped: {exc}") from exc
        if len(actions) != 2:
            raise ValueError("HUME solver did not return one approach followed by one verification")
        approach, verify = actions
        if (len(verify) != 4 or verify[:3] != ["verify_" + hid, "robot", "bowl1"]
                or verify[-1] not in locations or approach != ["approach", "robot", "origin", verify[-1]]
                or f"(At bowl1 {verify[-1]})" not in problem_pddl):
            raise ValueError("unsupported HUME positive branch")
        selected = int(verify[-1].removeprefix("anchor"))
        return {**ranking, "anchor_id": selected, "backend": "upstream_with_fixture_completions",
                "source_sha256": self.sources, "hume_version": self.version, "generator_method": method,
                "last_feedback": self.last_feedback, "generated_hypotheses": self.hypotheses,
                "actions": actions, "model_client": "offline_fixture", "solver": type(self.solver).__name__,
                "domain_pddl": domain_pddl, "problem_pddl": problem_pddl}
