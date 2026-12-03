"""测试用的路径设置。

插件仓库要放在一条龙的 ``plugins/.dev/`` 下面测试：
- 仓库根目录加进 sys.path，才能 ``import config_backup``；
- 往上找一条龙的 ``src`` 目录加进 sys.path，才能 ``import one_dragon``。

运行（在一条龙根目录）::

    .venv\\Scripts\\python.exe -m pytest plugins/.dev/zzz-od-config-backup/tests
"""

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _find_one_dragon_src() -> Path | None:
    for parent in REPO_ROOT.parents:
        src = parent / 'src'
        if (src / 'one_dragon').is_dir():
            return src
    return None


for path in (REPO_ROOT, _find_one_dragon_src()):
    if path is not None and str(path) not in sys.path:
        sys.path.insert(0, str(path))
