"""Public five-command inputs and the text model interface."""
from hashlib import sha256
import json
from pathlib import Path
import re

from ..supervisor import DecisionError, unique_fields

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
MODEL = "qwen3.8-flash"
COMMANDS_HASH = "5d0402d903ab1c419a429a010175dd73f5e0e9b3b03b13ca3860b2b22962873a"
PROPOSALS_HASH = "fcaf9c7fb5a13e167d12a44a5751677fe82f979a3098a96306083a439e5a05e4"


PROMPT = """根据中文口令分解服务机器人的子目标。只输出一个 JSON 对象，格式如下。
{"search_target":"","steps":[{"id":1,"action":"简短动作及对象、目的地和必要条件","depends_on":null,"reason":"一句简短任务依据"}]}
search_target 仅填明确要求寻找或找回的对象，其他情况填空字符串。steps 非空。id 从 1 连续递增。depends_on 只填必须先完成的较早步骤的整数编号数组，无依赖时可省略或填 null。
每步 action 用一句话保留原条件、指代和保护要求。reason 必填，只说明该步服务的目标，限一句短语，尽量不超过 30 字，供日志核对。不要输出长段说明、内部推理、自评或额外字段。
没有场景观测或技能清单。不要假定现场状态、编造编号、新增操作、执行指令或授权执行。"""


def decode(raw):
    def reject(value):
        raise DecisionError("Invalid numeric constant")
    return json.loads(raw, object_pairs_hook=unique_fields, parse_constant=reject)


def commands():
    raw = (FIXTURES / "commands.json").read_bytes().replace(b"\r\n", b"\n")
    if sha256(raw).hexdigest() != COMMANDS_HASH:
        raise DecisionError("五条原口令已变动，未调用模型")
    return decode(raw)


def request_for(text):
    return dict(model=MODEL, temperature=0, enable_thinking=False, stream=False,
                max_tokens=4096, response_format={"type": "json_object"},
                messages=[dict(role="system", content=PROMPT),
                          dict(role="user", content=text)])


def _read(directory, instruction, request, receipt):
    if decode((directory / "request.json").read_bytes()) != request:
        raise DecisionError("请求记录不匹配")
    packed = json.dumps(request, sort_keys=True, ensure_ascii=False, allow_nan=False,
                        separators=(",", ":")).encode()
    if sha256(packed).hexdigest() != receipt["request_sha256"]:
        raise DecisionError("请求内容校验失败")
    raw = (directory / "response.raw").read_bytes()
    if sha256(raw).hexdigest() != receipt["response_sha256"]:
        raise DecisionError("模型原始回复校验失败")
    envelope = decode(raw)
    choice = envelope["choices"][0]
    if (receipt["http"] != 200 or choice["finish_reason"] != "stop"
            or envelope["model"] != MODEL or request["model"] != MODEL
            or request["messages"][1] != {"role": "user", "content": instruction}
            or len(request["messages"]) != 2 or "tools" in request):
        raise DecisionError("模型、原句或结束状态有误")
    text = choice["message"]["content"].strip()
    fence = chr(96) * 3
    if text.startswith(fence) and text.endswith(fence):
        text = re.sub("^json\\s*", "", text[3:-3].strip(), flags=re.I)
    return dict(instruction=instruction, draft=decode(text), model=MODEL,
                response_sha256=receipt["response_sha256"], request_sha256=receipt["request_sha256"],
                tokens=envelope["usage"]["total_tokens"], seconds=receipt["seconds"])


def fixture_cases():
    raw = (FIXTURES / "proposals.json").read_bytes().replace(b"\r\n", b"\n")
    if sha256(raw).hexdigest() != PROPOSALS_HASH:
        raise DecisionError("The public regression fixture has changed.")
    rows = decode(raw)
    if len(rows) != len(commands()):
        raise DecisionError("Mismatched fixture and instruction counts.")
    return rows
