"""Generic regressions distilled from real decision failures; no platform imports."""
import json
from tempfile import TemporaryDirectory
import unittest

from primitive_vla.contracts import Domain, Record
from primitive_vla.memory import Memory
from primitive_vla.planning import Decision, ModelPlanner
from primitive_vla.planning.base import InvalidModelResponse
from primitive_vla.runtime.agent import Agent
from primitive_vla.runtime.session import Limits, Session
from primitive_vla.skills import SkillStore
from primitive_vla.tools.contracts import ToolResult
from primitive_vla.tools.execution import ResourceManager
from primitive_vla.tools.registry import ToolRegistry
from primitive_vla.vlm import FunctionCall, VLMResponse
from tests.support import ScriptedPlanner, Provider, spec
from tests.test_tool_images import pixels


class PlanningRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = TemporaryDirectory()
        self.memory = Memory(self.directory.name)
        self.skills = SkillStore()
        self.skills.add('---\nid: state.inspect\nversion: "1"\ndescription: Inspect a resource\n---\n'
                        '# Usage\nRead the identifier from the observation result.')
        self.registry = ToolRegistry()
        self.agent = None

    async def asyncTearDown(self):
        if self.agent:
            await self.agent.close()
        else:
            self.memory.close()
        self.directory.cleanup()

    def make_agent(self, planner):
        self.agent = Agent(planner, self.registry, self.memory, self.skills, ResourceManager())
        return self.agent.create_session('Inspect the observations and report the evidence', 'r', 'test')

    async def test_progress_flood_preserves_action_arguments_and_image_reference(self):
        session = self.make_agent(ScriptedPlanner())
        image = self.memory.put_resource(b'before motion', 'image/png')
        await self.agent.observations.publish(session_id=session.id, task_id=session.task_id,
                                              source='state.camera', payload={}, resource_refs=(image,))
        started = self.memory.write(Record(session.id, session.task_id, 'execution.adjust', Domain.EXECUTION,
            'tool_started', 'running', {'arguments': {'turn': -0.5, 'steps': 20}}, call_id='motion'))
        for step in range(40):
            self.memory.write(Record(session.id, session.task_id, 'execution.adjust', Domain.EXECUTION,
                'tool_progress', 'running', {'step': step, 'telemetry': 'x' * 1100}, call_id='motion'))
        finished = self.memory.write(Record(session.id, session.task_id, 'execution.adjust', Domain.EXECUTION,
            'tool_finished', 'completed', {'result': {'payload': {'ended': True}}, 'error': None}, call_id='motion'))
        self.agent._feedback(session, {'event_version': 42})
        context = self.agent.context.build(session, [])
        self.assertEqual(self.memory.evidence(started.id).payload['arguments'], {'turn': -0.5, 'steps': 20})
        self.assertNotIn('telemetry', json.dumps(context.data))
        call = context.data['recent_calls'][0]
        self.assertEqual(call['arguments'], {'turn': -0.5, 'steps': 20})
        self.assertEqual(call['evidence_id'], finished.id)
        self.assertEqual(context.data['images'][0]['ref'], 'image_1')
        await self.agent.observations.publish(session_id=session.id, task_id=session.task_id,
                                              source='state.camera', payload={}, resource_refs=(image,))
        self.assertEqual(self.agent.context.build(session, []).data['images'][0]['ref'], 'image_1')

    async def test_context_compacts_progress_without_deleting_audit_evidence(self):
        session = self.make_agent(ScriptedPlanner())
        records = [self.memory.write(Record(session.id, session.task_id, 'execution.adjust', Domain.EXECUTION,
                    'tool_progress', 'running', {'step': index}, call_id='active')) for index in range(30)]
        selected = self.memory.search(filters={'session_id': session.id}, collapse_progress=True)
        self.assertEqual([r.id for r in selected if r.event_type == 'tool_progress'], [records[-1].id])
        self.assertEqual(len(self.memory.search(filters={'session_id': session.id, 'event_type': 'tool_progress'}, limit=100)), 30)
        self.assertEqual(self.memory.evidence(records[0].id).payload, {'step': 0})

    async def test_image_keeps_execution_order_when_capture_falls_out_of_history(self):
        session = self.make_agent(ScriptedPlanner())
        image = self.memory.put_resource(b'old view', 'image/png')
        await self.agent.observations.publish(session_id=session.id, task_id=session.task_id,
                                              source='state.camera', payload={}, resource_refs=(image,))
        self.memory.write(Record(session.id, session.task_id, 'execution.adjust', Domain.EXECUTION,
                                 'tool_started', 'running', {'arguments': {}}, call_id='motion'))
        self.memory.write(Record(session.id, session.task_id, 'execution.adjust', Domain.EXECUTION,
                                 'tool_finished', 'completed', call_id='motion'))
        fresh = self.memory.put_resource(b'new view', 'image/png')
        await self.agent.observations.publish(session_id=session.id, task_id=session.task_id,
                                              source='state.camera', payload={}, resource_refs=(fresh,))
        for index in range(33):
            self.memory.write(Record(session.id, session.task_id, 'state.inspect', Domain.STATE,
                                     'tool_finished', 'completed', call_id=f'observation-{index}'))
        # An interface rejection never started a physical action.
        self.memory.write(Record(session.id, session.task_id, 'execution.adjust', Domain.EXECUTION,
                                 'tool_finished', 'failed', call_id='rejected'))
        context = self.agent.context.build(session, [])
        self.assertEqual(context.data['images'], [
            {'ref': 'image_2', 'description': ''},
            {'ref': 'image_1', 'description': '', 'execution_since_image': True},
        ])

    async def test_inspection_includes_skill_usage_with_schema(self):
        self.registry.register(spec(), Provider())
        planner = ScriptedPlanner(Decision('inspect_tool', {'name': 'state.inspect'}),
                                  Decision('ask_user', {'question': 'Continue?'}))
        session = self.make_agent(planner)
        await self.agent.run(session.id)
        inspected = planner.contexts[1].data['last_result']
        self.assertIn('input_schema', inspected)
        self.assertIn('Read the identifier', inspected['skill']['content'])

    async def test_skill_body_horizontal_rule_is_not_treated_as_registration_metadata(self):
        body = '---\n# Usage\nKeep this horizontal rule.'
        self.skills.add('---\nid: reference\nversion: "1"\ndescription: Knowledge\n---\n' + body)
        planner = ScriptedPlanner(Decision('read_skill', {'id': 'reference'}),
                                  Decision('ask_user', {'question': 'Continue?'}))
        session = self.make_agent(planner)
        await self.agent.run(session.id)
        self.assertEqual(planner.contexts[1].data['last_result']['content'], body)
        self.assertEqual(self.skills.read('reference', offset=4, limit=7)['content'], body[4:11])

    async def test_boolean_property_schema_does_not_break_image_reference_discovery(self):
        provider = Provider()
        self.registry.register(spec(input_schema={'type': 'object', 'properties': {'value': True}}), provider)
        session = self.make_agent(ScriptedPlanner(
            Decision('call_tool', {'name': 'state.inspect', 'arguments': {'value': 1}}),
            Decision('ask_user', {'question': 'Continue?'})))
        await self.agent.run(session.id)
        self.assertEqual(session.status, 'waiting_user')
        self.assertEqual(provider.executions, 1)

    async def test_image_and_skill_survive_protocol_and_action_errors(self):
        first = self.memory.put_resource(b'first image', 'image/png')
        second = self.memory.put_resource(b'second image', 'image/png')
        self.registry.register(spec('state.front'), Provider(ToolResult({'value': 1}, (first,))))
        self.registry.register(spec('state.side'), Provider(ToolResult({'value': 1}, (second,))))
        calls = iter([
            FunctionCall('decide', {'action': 'call_tool', 'arguments': {'name': 'state.front', 'arguments': {'value': 1}}}),
            FunctionCall('decide', {'action': 'read_skill', 'arguments': {'id': 'state.inspect'}}),
            # Raw response shape observed in the real API case: inner action used as function name.
            FunctionCall('memory_search', {'query': 'previous observations'}),
            FunctionCall('decide', {'action': 'call_tool', 'arguments': {'name': 'state.side', 'arguments': {'value': 1}}}),
            FunctionCall('decide', {'action': 'decide_recover', 'arguments': {}}),
            FunctionCall('decide', {'action': 'ask_user', 'arguments': {'question': 'Continue?'}}),
        ])
        requests = []

        class Model:
            async def generate(self, request):
                requests.append(request)
                return VLMResponse((next(calls),))

        session = self.make_agent(ModelPlanner(Model(), read_resource=self.memory.read_resource))
        await self.agent.run(session.id)
        self.assertEqual(session.status, 'waiting_user')
        self.assertEqual(session.tool_calls, 2)
        for index in (1, 2, 3):
            self.assertEqual(pixels(requests[index]), [b'first image'])
        self.assertTrue(any('Read the identifier' in message.text for message in requests[3].messages))
        feedback = json.loads(requests[3].messages[-1].text.removeprefix('Runtime update\n'))
        self.assertEqual(feedback['received_calls'][0]['name'], 'memory_search')
        self.assertIn('decide', feedback['error'])
        self.assertIn('action', feedback['error'])
        after_action_error = json.loads(requests[5].messages[-1].text.removeprefix('Runtime update\n'))
        self.assertEqual(set(pixels(requests[5])), {b'first image', b'second image'})
        self.assertNotIn('Failed validating', after_action_error['error'])
        self.assertLess(len(json.dumps(after_action_error)), 1000)
        self.assertEqual(after_action_error['attempted_action']['action'], 'decide_recover')
        self.agent.sessions.clear()
        reloaded = self.agent.load_session(session.id)
        context = self.agent.context.build(reloaded, [])
        self.assertEqual({image['id'] for image in context.image_resources}, {first.id, second.id})

    async def test_returned_images_are_bounded_and_not_repeated(self):
        images = [self.memory.put_resource(str(i).encode(), 'image/png') for i in range(3)]
        for index, image in enumerate(images):
            self.registry.register(spec(f'state.camera{index}'), Provider(ToolResult({'value': 1}, (image,))))
        planner = ScriptedPlanner(
            *(Decision('call_tool', {'name': f'state.camera{i}', 'arguments': {'value': 1}}) for i in (0, 1, 0, 2)),
            Decision('ask_user', {'question': 'Continue?'}),
        )
        session = self.make_agent(planner)
        await self.agent.run(session.id)
        context = planner.contexts[-1]
        self.assertEqual([ref['id'] for ref in context.image_resources], [images[2].id, images[0].id])
        self.assertEqual(len(session.images), 2)
        size = len(json.dumps(context.data, ensure_ascii=False)) + len(json.dumps(context.action_schema, ensure_ascii=False))
        self.assertLessEqual(size, self.agent.limits.context_chars)

    async def test_followup_remains_in_model_request_after_tool_history_and_reload(self):
        image = self.memory.put_resource(b'prior observation', 'image/png')
        self.registry.register(spec(), Provider(ToolResult({'value': 1}, (image,))))
        tool_names = [f'state.capability_{index}' for index in range(12)]
        for name in tool_names:
            self.registry.register(spec(name, description='Available observation. ' * 14), Provider())
        session = self.make_agent(ScriptedPlanner(
            Decision('call_tool', {'name': 'state.inspect', 'arguments': {'value': 1}}),
            Decision('finish', {'outcome': 'failed', 'message': 'Target not visible'}),
        ))
        await self.agent.run(session.id)
        self.agent.respond(session.id, 'Change the viewpoint before continuing')
        for index in range(30):
            self.agent._feedback(session, {'observation': index, 'details': 'x' * 1000})
        self.memory.save_session(session.to_dict())
        self.agent.sessions.clear()
        session = self.agent.load_session(session.id)
        requests = []

        class Model:
            async def generate(self, request):
                requests.append(request)
                return VLMResponse((FunctionCall('decide', {'action': 'ask_user',
                                                           'arguments': {'question': 'Continue?'}}),))

        self.agent.planner = ModelPlanner(Model(), read_resource=self.memory.read_resource)
        await self.agent.run(session.id)
        request = requests[0]
        self.assertEqual(request.messages[0].text, session.goal)
        self.assertTrue(any(message.role == 'user' and message.text == 'Change the viewpoint before continuing'
                            for message in request.messages))
        self.assertEqual(pixels(request), [b'prior observation'])
        context_message = next((message.text for message in request.messages
                                if message.text.startswith('Available context\n')), '')
        self.assertTrue(all(name in context_message for name in tool_names), context_message[:160])
        self.assertEqual(session.decisions, 3)
        self.assertEqual(json.loads(request.messages[-1].text.removeprefix('Runtime update\n'))['observation'], 29)
        self.assertLess(len(request.messages), 35)
        for call, result in zip(request.messages, request.messages[1:]):
            if call.call:
                self.assertEqual(result.role, 'tool')
                self.assertEqual(result.call_id, call.call_id)

    async def test_invalid_model_calls_are_never_dispatched(self):
        provider = Provider()
        self.registry.register(spec('execution.act', Domain.EXECUTION), provider)
        action = {'action': 'call_tool', 'arguments': {'name': 'execution.act', 'arguments': {'value': 1}}}
        replies = iter([
            VLMResponse((FunctionCall('call_tool', action['arguments']),)),
            VLMResponse((FunctionCall('decide', action), FunctionCall('decide', action))),
            VLMResponse((FunctionCall('decide', {'action': 'ask_user', 'arguments': {'question': 'Continue?'}}),)),
        ])

        class Model:
            async def generate(self, request):
                return next(replies)

        session = self.make_agent(ModelPlanner(Model()))
        await self.agent.run(session.id)
        self.assertEqual(session.status, 'waiting_user')
        self.assertEqual(session.tool_calls, 0)
        self.assertEqual(provider.executions, 0)

    async def test_rejected_tool_arguments_remain_in_feedback(self):
        provider = Provider()
        self.registry.register(spec(), provider)
        planner = ScriptedPlanner(
            Decision('call_tool', {'name': 'state.inspect', 'arguments': {'x': 12}}),
            Decision('ask_user', {'question': 'Continue?'}),
        )
        session = self.make_agent(planner)
        await self.agent.run(session.id)
        error = planner.contexts[1].data['last_result']['error']
        self.assertEqual(error['kind'], 'interface_error')
        self.assertEqual(error['evidence']['arguments'], {'x': 12})
        self.assertEqual(provider.executions, 0)

    async def test_resource_id_error_explains_record_contract_and_can_be_corrected(self):
        resource = self.memory.put_resource(b'evidence', 'application/json')
        record = self.memory.write(Record('s', 't', 'verification.inspect', Domain.VERIFICATION,
                                         'verification', 'completed', {'conclusion': 'failure'},
                                         resource_refs=(resource,)))
        planner = ScriptedPlanner(
            Decision('finish', {'message': 'Observed failure', 'outcome': 'failed',
                                'evidence_ids': [resource.id]}),
            Decision('finish', {'message': 'Observed failure', 'outcome': 'failed',
                                'evidence_ids': [record.id]}),
        )
        session = self.make_agent(planner)
        await self.agent.run(session.id)
        error = planner.contexts[1].data['last_result']['error']
        self.assertIn('journal record ID', error)
        self.assertIn(resource.id, error)
        self.assertEqual(session.status, 'failed')
        finished = self.memory.search(filters={'session_id': session.id, 'event_type': 'task_finished'})
        self.assertEqual(finished[0].payload['evidence_ids'], [record.id])

    async def test_empty_search_explains_literal_matching_and_allows_narrower_query(self):
        self.memory.write(Record('s', 't', 'state.inspect', Domain.STATE, 'observation', 'observed',
                                 {'description': 'cable on a shelf'}))
        planner = ScriptedPlanner(
            Decision('memory_search', {'query': 'cable location previous attempts'}),
            Decision('memory_search', {'query': 'cable'}),
            Decision('ask_user', {'question': 'Continue?'}),
        )
        session = self.make_agent(planner)
        await self.agent.run(session.id)
        first = planner.contexts[1].data['last_result']
        self.assertEqual(first['records'], [])
        self.assertIn('AND', first['query_semantics'])
        self.assertIn('keyword', first['hint'])
        self.assertEqual(len(planner.contexts[2].data['last_result']['records']), 1)

    async def test_retry_after_failure_preserves_first_empty_planner_error_diagnostics(self):
        image = self.memory.put_resource(b'synthetic post-grasp frame', 'image/png', 'Post-grasp view')
        grasp = Provider(ToolResult({'value': 1}))
        observe = Provider(ToolResult({'value': 1}, (image,)))
        self.registry.register(spec('execution.grasp_bowl', Domain.EXECUTION), grasp)
        self.registry.register(spec('state.observe', Domain.STATE), observe)
        contexts = []

        class RetryFailingPlanner:
            def __init__(inner):
                inner.calls = 0
                inner.retry_calls = 0
                inner.retry_phase = False
                inner._api_key = 'sk-canary-secret'

            async def decide(inner, context):
                contexts.append(context)
                inner.calls += 1
                if inner.retry_phase:
                    inner.retry_calls += 1
                    local_path = '/Users/alice/private/config.json'
                    _ = (inner._api_key, local_path, context.data['instructions'])
                    raise RuntimeError()
                if inner.calls == 1:
                    return Decision('call_tool', {'name': 'execution.grasp_bowl', 'arguments': {'value': 1}})
                if inner.calls == 2:
                    return Decision('call_tool', {'name': 'state.observe', 'arguments': {'value': 1}})
                return Decision('finish', {
                    'outcome': 'failed',
                    'message': 'Grasp bowl failed according to camera image',
                    'evidence_ids': ['image_1'],
                })

        planner = RetryFailingPlanner()
        session = self.make_agent(planner)
        await self.agent.run(session.id)
        self.assertEqual(session.status, 'failed')
        self.assertEqual(planner.calls, 3)
        self.assertEqual(grasp.executions, 1)
        self.assertEqual(observe.executions, 1)
        self.assertEqual(session.consecutive_errors, 0)

        self.agent.respond(session.id, '再尝试一次')
        planner.retry_phase = True
        await self.agent.run(session.id)

        self.assertEqual(session.status, 'budget_exhausted')
        self.assertEqual(session.consecutive_errors, 5)
        self.assertEqual(planner.retry_calls, 5)
        self.assertEqual(session.decisions, 8)
        self.assertEqual(grasp.executions, 1)
        self.assertEqual(session.tool_calls, 2)
        self.assertEqual(session.last_result, {'error': 'reasoning, retry, or time budget exhausted'})

        history = list(reversed(self.memory.history(session.id, limit=None)))
        retry_index = next(index for index, record in enumerate(history) if record.event_type == 'user_input')
        user_input = history[retry_index]
        self.assertEqual(user_input.payload['answer'], '再尝试一次')
        self.assertEqual(session.user_input_record_id, user_input.id)

        after_retry = history[retry_index + 1:]
        self.assertEqual(len(after_retry), 5)
        for record in after_retry:
            self.assertEqual(record.session_id, session.id)
            self.assertEqual(record.task_id, session.task_id)
            self.assertEqual(record.event_type, 'action_result')
            self.assertEqual(record.status, 'failed')
            self.assertEqual(record.payload['kind'], 'planner_error')
            self.assertEqual(record.payload['error'], '')
            self.assertEqual(record.payload['error_type'], 'RuntimeError')
            self.assertEqual(record.payload['stage'], 'planner_decide')
            self.assertEqual(set(record.payload), {'error', 'kind', 'error_type', 'stage'})

        self.assertEqual(session.first_error_record_id, after_retry[0].id)
        self.assertEqual(session.last_result_record_id, after_retry[-1].id)
        self.assertNotEqual(session.first_error_record_id, session.last_result_record_id)

        self.agent.sessions.clear()
        reloaded = self.agent.load_session(session.id)
        self.assertEqual(reloaded.status, 'budget_exhausted')
        self.assertEqual(reloaded.first_error_record_id, after_retry[0].id)
        first_error = self.memory.evidence(reloaded.first_error_record_id)
        self.assertEqual(first_error.session_id, session.id)
        self.assertEqual(first_error.task_id, session.task_id)
        self.assertEqual(first_error.payload, {
            'error': '',
            'kind': 'planner_error',
            'error_type': 'RuntimeError',
            'stage': 'planner_decide',
        })
        serialized_first = json.dumps(first_error.to_dict(), ensure_ascii=False)
        for forbidden in ('sk-canary-secret', '/Users/alice', 'Traceback', context_instructions := contexts[0].data['instructions'][:24]):
            self.assertNotIn(forbidden, serialized_first)
        self.assertTrue(context_instructions)

        for context in contexts[3:]:
            visible = json.dumps(context.data, ensure_ascii=False) + '\n' + '\n'.join(
                message.text for message, _ in context.messages
            )
            self.assertNotIn(session.id, visible)
            self.assertNotIn(session.task_id, visible)
            self.assertNotIn(first_error.id, visible)
            self.assertNotIn('sk-canary-secret', visible)

    async def test_planning_error_diagnostics_preserve_classification_stages_and_recovery(self):
        class NonBuiltinError(Exception):
            pass

        step = 0

        class MixedPlanner:
            async def decide(inner, context):
                nonlocal step
                step += 1
                if step == 1:
                    raise TimeoutError()
                if step == 2:
                    return None
                if step == 3:
                    return Decision('not_an_action', {})
                if step == 4:
                    raise InvalidModelResponse('Use decide', [{'name': 'wrong', 'arguments': {}}])
                if step == 5:
                    return Decision('call_tool', {'name': 'state.inspect', 'arguments': {'value': float('nan')}})
                if step == 6:
                    return Decision('ask_user', {'question': 'Recovered?'})
                if step == 7:
                    raise NonBuiltinError()
                raise ValueError('later error')

        self.agent = Agent(MixedPlanner(), self.registry, self.memory, self.skills,
                           ResourceManager(), Limits(max_consecutive_errors=6))
        session = self.agent.create_session('Check error stages and recovery', 'r', 'test')
        await self.agent.run(session.id)
        self.assertEqual(session.status, 'waiting_user')
        self.assertEqual(session.consecutive_errors, 0)
        self.assertIsNone(session.first_error_record_id)

        first_run_errors = [
            record for record in reversed(self.memory.history(session.id, limit=None))
            if record.event_type == 'action_result' and record.status == 'failed'
        ]
        self.assertEqual([(r.payload['kind'], r.payload['error_type'], r.payload['stage']) for r in first_run_errors], [
            ('interface_error', 'TimeoutError', 'planner_decide'),
            ('interface_error', 'TypeError', 'decision_validation'),
            ('interface_error', 'jsonschema.exceptions.ValidationError', 'decision_validation'),
            ('planner_error', 'primitive_vla.planning.base.InvalidModelResponse', 'planner_decide'),
            ('planner_error', 'ValueError', 'decision_record'),
        ])
        self.assertEqual(first_run_errors[0].payload['error'], '')
        self.assertEqual(first_run_errors[2].payload['attempted_action']['action'], 'not_an_action')
        self.assertEqual(first_run_errors[3].payload['received_calls'], [{'name': 'wrong', 'arguments': {}}])

        self.agent.respond(session.id, 'Continue')
        self.agent.limits = Limits(max_consecutive_errors=2)
        await self.agent.run(session.id)
        self.assertEqual(session.status, 'budget_exhausted')
        first_streak_error = self.memory.evidence(session.first_error_record_id)
        last_streak_error = self.memory.evidence(session.last_result_record_id)
        self.assertEqual(first_streak_error.payload, {
            'error': '',
            'kind': 'planner_error',
            'error_type': f'{NonBuiltinError.__module__}.{NonBuiltinError.__name__}',
            'stage': 'planner_decide',
        })
        self.assertEqual(last_streak_error.payload, {
            'error': 'later error',
            'kind': 'planner_error',
            'error_type': 'ValueError',
            'stage': 'planner_decide',
        })

        legacy = session.to_dict()
        legacy.pop('first_error_record_id', None)
        self.assertIsNone(Session.from_dict(legacy).first_error_record_id)
