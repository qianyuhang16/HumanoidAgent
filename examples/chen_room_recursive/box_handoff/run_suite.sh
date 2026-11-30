#!/usr/bin/env bash
set -euo pipefail
runner=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
brain="${BRAIN_ROOT:-$runner/brain_runtime}"
py="${PYTHON:-}"
if [[ -z "$py" ]]; then
    py="$HOME/.venvs/box-handoff/bin/python"
    [[ -x "$py" ]] || py=python3
fi
echo "使用 Python：$(command -v "$py")"
[[ -r "$runner/run_offline.py" && -r "$brain/scene_memory/host_bridge.py" ]] || { echo "找不到本次接线代码或交接包，请检查源码包是否完整及 BRAIN_ROOT 的取值。" >&2; exit 1; }
"$py" -B - <<'PY'
import sys
if sys.version_info < (3, 11):
    sys.exit("本次复跑需要 Python 3.11 或更高版本。")
try:
    import pydantic, jsonschema, yaml, PIL, numpy
except ModuleNotFoundError as exc:
    sys.exit(f"{sys.executable} 缺少 {exc.name}。请在该环境中安装后再启动。")
if pydantic.__version__.split('.')[0] != '2':
    sys.exit("本次复跑需要 Pydantic 2。")
PY
mkdir -p "$HOME/box-handoff-runs"
out=$(mktemp -d "$HOME/box-handoff-runs/run-XXXXXXXX")
echo "本轮日志：$out"
cd "$runner"
for name in complete missing-acceptance ambiguous reply missing-image navigation-failure box-check-failure; do
    args=(--scenario "$name")
    if [[ "$name" == reply ]]; then args=(--scenario ambiguous --select-box fixture/workroom/5); fi
    expected=0
    case "$name" in navigation-failure|box-check-failure) expected=3 ;; esac
    echo "=== $name ==="
    rc=0
    "$py" -B "$runner/run_offline.py" --brain-root "$brain" --out "$out/$name" "${args[@]}" || rc=$?
    if [[ "$rc" != "$expected" ]]; then echo "退出码 $rc，预期 $expected。日志：$out/$name" >&2; exit 1; fi
    "$py" -B "$runner/check_run.py" "$out/$name"
done
"$py" -B - "$out" <<'PY'
import json, pathlib, sys
root = pathlib.Path(sys.argv[1])
ok = json.loads((root / "complete/summary.json").read_bytes())
print("7/7 场景核对通过")
print("成功场景搬箱 call_id =", ok["box_call_id"])
print("本轮日志目录 =", root)
PY
