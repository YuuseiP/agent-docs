"""兼容入口：本体已移到 skills/agent-docs-init/scripts/agentdocs.py（技能包），这里转发过去。

保留它是为了让 `python <本仓库>/agentdocs.py ...` 这类老用法继续能用。
"""

import runpy
from pathlib import Path

runpy.run_path(str(Path(__file__).resolve().parent / "skills" / "agent-docs-init" / "scripts" / "agentdocs.py"),
               run_name="__main__")
