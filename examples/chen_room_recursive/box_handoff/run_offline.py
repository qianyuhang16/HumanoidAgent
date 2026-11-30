"""Room-recursive V4 + brain-box structured grounding, handoff and four-part verification."""
import argparse
import asyncio
import json
from pathlib import Path
import sys


def save(path, data):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False, allow_nan=False)


async def run(out, scenario, task, selected_box=None):
    from primitive_vla.contracts import Domain, Record, ToolError
    from primitive_vla.planning import Decision
    from primitive_vla.tools.contracts import ToolSpec, ToolResult
    from scene_memory.box_handoff import BoxHandoffGate
    from scene_memory.box_outcome import BOX_CHECKS
    from scene_memory.brain_skills import (register_brain_skills, AttemptImageContract,
                                         SELECT_IMAGES_TOOL, SUMMARIZE_ATTEMPT_TOOL)
    from scene_memory.host_bridge import build_task_service
    from scene_memory.handoff_review import HandoffScope
    from scene_memory.nav_handoff_adapter import NavigationCorrelation, write_navigation_snapshot, write_handoff_confirmation
    from scene_memory.working_memory import ExecutionContract
    from sgtp import room_recursive as rr
    from embodied_pipeline.room_recursive.node_adapters_v4 import SimulatedObserver
    from navigation import Navigation, read_goal_acceptance
    from grounding import SceneBinding
    from offline_inputs import scenes, profile_and_checks, image, Provider, nav_response

    out.mkdir(parents=True, exist_ok=False)
    service = build_task_service(None, out / "host")
    agent = service.agent
    nav_name, box_name, camera = "execution.g1.navigate_to_station", "execution.fixture.whole_box", "state.fixture.camera"
    session = agent.create_session(task["instruction"], "fixture-619", "fixture")
    summary = dict(offline=True, scenario=scenario, session_id=session.id, task_id=session.task_id,
                   inputs="authored 619 fixture; simulated camera, navigation and checkpoint",
                   instruction=session.goal, box_provider_calls=0, navigation_provider_calls=0)
    async def call(name, arguments):
        return await agent._dispatch(session, Decision("call_tool", dict(name=name, arguments=arguments)), 0, 30)

    def register(name, domain, response):
        tool = Provider(response)
        schema = {"type":"object"}
        agent.registry.register(ToolSpec(name, domain, "Offline rehearsal", schema, schema, "fixture"), tool)
        return tool

    stage = "scene_setup"
    try:
        rooms, ids, scene = scenes(scenario == "ambiguous")
        start_room = task["start_room"]
        if start_room not in rooms:
            raise ValueError(f"Unknown start room {start_room!r}; expected one of {list(rooms)}")
        binding = SceneBinding(rooms, ids, {"visit_001":task["station"]})
        summary["queries"] = binding.queries
        profile = profile_and_checks(agent.memory, session)
        def aliases(current):
            rows = agent.memory.search(filters={"session_id":current.id,"event_type":"tool_finished"}, limit=100)
            return {f"frame-{ref.id}":{"resource_id":ref.id,"record_id":r.id}
                    for r in rows if r.source in (box_name,camera) for ref in r.resource_refs}
        register_brain_skills(agent, profiles={profile.profile_id:profile}, box_execution_tools=(box_name,),
            image_references_provider=aliases, image_contracts={box_name:AttemptImageContract(
                box_name,camera,post_observe_role="post_attempt_observe")})
        nav = register(nav_name, Domain.EXECUTION,
                       lambda request, ctx: nav_response(request, ctx, agent.memory,
                                                        failed=scenario == "navigation-failure"))
        box = register(box_name, Domain.EXECUTION, lambda _, ctx: ToolResult({},resource_refs=tuple(
            image(agent.memory, role) for role in ("before","after"))))
        register(camera, Domain.STATE, lambda _, ctx: ToolResult({}, resource_refs=() if scenario == "missing-image"
                 else (image(agent.memory,"post_attempt_observe"),)))
        # A typed visit selects its station, item and destination in the same source frame.
        stage = "grounding"
        station_status, stations = binding.resolve(task["station"], rooms, "host_station")
        if station_status != "bound":
            question = ("Which station do you mean: " + ", ".join(i for _, i in stations) + "?"
                        if station_status == "ambiguous" else "Which scene observation identifies the station?")
            await agent._dispatch(session, Decision("ask_user", {"question":question}), 0, 30)
            summary.update(status=session.status, binding_status=station_status, question=question)
            return summary
        region, station_id = stations[0]
        roles = {}
        item_query = dict(task["item"], attributes={**task["item"].get("attributes", {}),
                                                  task["item_support_attribute"]: station_id})
        for role, query in (("item_id",item_query), ("receptacle_id",task["destination"])):
            status, matches = binding.resolve(query, [region], role)
            if status != "bound":
                question = ("Which object do you mean: " + ", ".join(i for _,i in matches) + "?"
                            if status == "ambiguous" else "Which observation identifies the requested object?")
                await agent._dispatch(session, Decision("ask_user", {"question":question}), 0, 30)
                choices = [i for _, i in matches]
                if not (role == "item_id" and status == "ambiguous" and selected_box in choices):
                    summary.update(status=session.status, binding_status=status, question=question)
                    return summary
                agent.respond(session.id, selected_box, {"fixture_reply": True, "candidate_ids": choices})
                selection = dict(query, target_id=selected_box)
                del selection["target_label"]
                status, matches = binding.resolve(selection, [region], "clarified_item")
                if status != "bound" or matches != [(region, selected_box)]:
                    raise ValueError("reply did not resolve to the same source object")
                summary["clarification"] = dict(question=question, candidates=choices, reply=selected_box,
                                                user_record_id=session.last_result_record_id)
            roles[role] = matches[0][1]

        if len({station_id, *roles.values()}) != 3:
            raise ValueError("station, supported item and destination must be distinct")
        summary.update(bound_roles=roles, selected_station=station_id, station_region=region,
                       station_v4_id=ids[region, station_id])
        stage = "v4_navigation"
        async def dispatch_navigation(request):
            row = await call(nav_name, request)
            return row, read_goal_acceptance(agent.memory, session, request, row)

        executor = Navigation(start_room, dispatch_navigation, profile.frame_id,
                              region, station_id, ids[region, station_id])
        plan = await asyncio.to_thread(rr.loop.run_task, {"record_id":session.task_id,"visits":[task["station"]["target_label"]]},
            scene, binding, rr.read_json(rr.DEFAULT_LIBRARY), start_room, out/"v4", executor, SimulatedObserver(executor))
        if plan["stop"]:
            summary["navigation_stop"] = plan["stop"]
            raise ValueError("V4 navigation stopped: "+str(plan["stop"]))
        memory = json.loads((out/"v4/task_memory.json").read_text(encoding="utf-8"))
        terminal = plan["execution_report"]["verified_nodes"][-1]
        if memory["completed_visits"] != [dict(visit_event_id=terminal["visit_event_id"],
                                                object_id=ids[region, station_id], region_id=region)]:
            raise ValueError("terminal arrival differs from bound station")
        request, row, acceptance = executor.captures[terminal["command_id"]]
        goal_uuid = acceptance.payload["ros_goal_uuid"]
        stage = "handoff"
        scope = HandoffScope(session.task_id,row["call_id"],goal_uuid,profile.profile_id,"snapshot-1")
        correlation = NavigationCorrelation(row["call_id"],request["source_action_id"],request["request_id"],
                                            goal_uuid, acceptance.id)
        write_navigation_snapshot(agent.memory, session_id=session.id, scope=scope,map_version=profile.map_version,
            request=request,response=row["result"]["payload"],correlation=correlation)
        config_ref = "fixture:619/box/ckpt_40000"
        config = dict(task_kind="box_to_floor",object_id=roles["item_id"],floor_zone=roles["receptacle_id"],
            configuration_ref=config_ref, rule_ref="fixture:floor-rule",scene_version=profile.map_version,
            terminal_predicate="placed",receptacle_id=roles["receptacle_id"])
        cfg = agent.memory.write(Record(session.id,session.task_id,"fixture.setup",Domain.STATE,
            "attempt_config","recorded",{"attempt_config":config}))
        spec = profile.adapter_spec.configuration
        gate = BoxHandoffGate(scope,spec.checkpoint_id,spec.trained_end_effector,config_ref,cfg.id)
        agent.bind_task(session.id, rooms[region],item_ids=(roles["item_id"],),receptacle_id=roles["receptacle_id"],
            execution_contracts=(ExecutionContract(box_name,"place",box_handoff_gate=gate),),
            verification_tools=(SUMMARIZE_ATTEMPT_TOOL,))
        def confirm(key,value):
            write_handoff_confirmation(agent.memory,session_id=session.id,scope=scope,check=key,value=value,
                origin="human",source_ref="fixture:confirmation/"+key)
        for key,value in dict(standstill=True,control_released=True,manually_aligned=False,
                              end_effector=profile.end_effector,posture=profile.posture,load=profile.load).items():
            confirm(key,value)
        box_args = dict(roles,configuration_ref=config_ref)
        try:
            await call(box_name,box_args)
        except ToolError as exc:
            reviews = agent.memory.search(filters={"session_id":session.id,"event_type":"box_handoff_review"},limit=1)
            blocked = dict(reason=str(exc),review=reviews[0].payload if reviews else None,
                           provider_calls=len(box.calls),snapshot_id=scope.snapshot_id)
            save(out/"blocked.json",blocked)
            if (box.calls or not reviews or reviews[0].payload["current_release_eligible"]
                    or "handoff_accepted" not in reviews[0].payload["reason"]):
                raise AssertionError("missing acceptance did not produce a blocked handoff")
        else:
            raise AssertionError("unconfirmed handoff accepted")
        if scenario == "missing-acceptance":
            question = "Has the handoff operator accepted this navigation snapshot?"
            await agent._dispatch(session, Decision("ask_user", {"question": question}), 0, 30)
            summary.update(status=session.status, question=question, stop_stage="handoff",
                           source_action_id=request["source_action_id"], nav_call_id=row["call_id"])
            return summary
        confirm("handoff_accepted",True)
        stage = "box_execution"
        moved = await call(box_name,box_args)
        cid = moved["call_id"]
        summary.update(box_call_id=cid, configuration_record_id=cfg.id)
        if moved["status"] != "completed" or box.calls != [cid]:
            raise AssertionError("expected one whole-box provider call")
        start, = agent.memory.search(filters={"session_id":session.id,"call_id":cid,"event_type":"tool_started"})
        if start.payload["attempt_config_record_id"] != cfg.id:
            raise AssertionError("dispatch was not bound to the immutable configuration")
        stage = "box_verification"
        await call(camera,{})
        pair = (await call(SELECT_IMAGES_TOOL,{"call_id":cid}))["result"]["payload"]
        # Independent, authored fixture judgements; never infer effects from box completion.
        for check in BOX_CHECKS:
            if pair["status"] != "paired" and check == "inside_floor_zone":
                continue
            value = not (scenario == "box-check-failure" and check == "inside_floor_zone")
            ref = agent.memory.put_resource(("synthetic-review:"+check).encode(),"text/plain","fixture judgement")
            await agent.observations.publish(session_id=session.id, task_id=session.task_id,source="fixture.review",
                payload={"related_call_id":cid,"scene_version":profile.map_version,"attempt_observation":
                dict(config,execution_call_id=cid,check=check,value=value,source="human_review",verifier="fixture")},
                resource_refs=(ref,))
        verified = await call(SUMMARIZE_ATTEMPT_TOOL,{"task_kind":"box_to_floor","execution_call_id":cid})
        verdict = verified["result"]["payload"]
        complete = agent.ledgers[session.id].complete()
        if complete:
            if pair["status"] != "paired" or verdict["outcome"] != "success":
                raise AssertionError("unexpected completion without required evidence")
            await agent._dispatch(session,Decision("finish",{"outcome":"success","message":"Offline fixture"}),0,30)
        elif verdict["conclusion"] == "failure":
            await agent._dispatch(session, Decision("finish", dict(
                outcome="failed", message=verdict["reason"])), 0, 30)
        else:
            await agent._dispatch(session,Decision("ask_user",{"question":"Please supply a same-camera floor-zone observation."}),0,30)
        summary.update(status=session.status,box_call_id=cid,configuration_record_id=cfg.id,
                       verified_navigation_nodes=memory["completed_nodes"],
                       verification_call_id=verified["call_id"],
                       nav_call_id=row["call_id"],request_id=request["request_id"],ros_goal_uuid=goal_uuid,
                       source_action_id=request["source_action_id"],pair=pair,verification=verdict)
        return summary
    except Exception as exc:
        message = str(exc)
        feedback = agent.memory.write(Record(
            session.id, session.task_id, "fixture.host", Domain.PLANNING, "rehearsal_error",
            "failed", {"stage": stage, "type": type(exc).__name__, "message": message}))
        summary.update(status="failed", error=dict(feedback.payload, record_id=feedback.id))
        await agent._dispatch(session, Decision("finish", dict(
            outcome="failed", message=message, evidence_ids=[feedback.id])), 0, 30)
        return summary
    finally:
        if "box" in locals():
            summary.update(box_provider_calls=len(box.calls),navigation_provider_calls=len(nav.calls))
        if session.id in agent.ledgers:
            ledger = agent.ledgers[session.id]
            summary.update(ledger=ledger.view(), ledger_complete=ledger.complete())
        try:
            agent.memory.save_session(session.to_dict())
            save(out/"summary.json",summary)
        finally:
            await service.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--brain-root",required=True,type=Path)
    parser.add_argument("--out",required=True,type=Path)
    parser.add_argument("--scenario", choices=["complete", "ambiguous", "missing-image",
                                               "navigation-failure", "box-check-failure",
                                               "missing-acceptance"], default="complete")
    parser.add_argument("--task",type=Path,default=Path(__file__).with_name("task.json"),
                        help="Structured station, supported item and floor destination queries")
    parser.add_argument("--select-box",help="Explicit fixture reply to the ambiguous box question")
    args = parser.parse_args()
    here = Path(__file__).resolve().parent
    sys.path[:0] = [str(here), str(here.parents[2]/"src"), str(here.parent/"planner"),
                    str(args.brain_root.resolve())]
    result = asyncio.run(run(args.out,args.scenario,json.loads(args.task.read_bytes()),args.select_box))
    print(json.dumps({k:result.get(k) for k in ("scenario","status","box_provider_calls","box_call_id","ledger_complete")}))
    sys.exit(3 if result["status"] == "failed" else 0)
