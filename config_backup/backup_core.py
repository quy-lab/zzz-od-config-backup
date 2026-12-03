"""配置备份的核心逻辑：挑文件、打包、删旧备份、列出备份、准备恢复。

这里不依赖 Qt，也不依赖一条龙的上下文，方便单元测试。

几个名词：
- 工作目录：一条龙的安装目录，例如 ``D:/ZZZ-OneDragon``。
- 程序自带的文件：被 git 管着的文件，例如 ``config/project.yml``、``*.sample.yml``。
  更新代码时会变，备份和恢复都不碰它们。
- 用户文件：git 不管的文件，例如 ``config/env.yml``、``config/01/game_account.yml``。
  这些才是要备份的。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path, PurePosixPath

BACKUP_PREFIX = 'config_backup_'
BACKUP_SUFFIX = '.zip'
MANIFEST_NAME = 'manifest.json'
MANIFEST_FORMAT = 1
TIME_FORMAT = '%Y%m%d_%H%M%S'

KIND_AUTO = 'auto'
KIND_MANUAL = 'manual'
KIND_PRE_RESTORE = 'pre_restore'
KIND_LABELS: dict[str, str] = {
    KIND_AUTO: '自动',
    KIND_MANUAL: '手动',
    KIND_PRE_RESTORE: '恢复前',
}

CONFIG_DIR = 'config'
PLUGIN_DATA_DIR = 'plugin_data'
DEV_PLUGINS_DIR = 'plugins/.dev'
ALLOWED_PREFIXES: tuple[str, ...] = (f'{CONFIG_DIR}/', f'{PLUGIN_DATA_DIR}/', f'{DEV_PLUGINS_DIR}/')

# config 里不备份的缓存
CONFIG_SKIP_DIRS: frozenset[str] = frozenset({'config/temp'})
CONFIG_SKIP_FILES: frozenset[str] = frozenset({'config/plugin_market_cache.json'})

# 读不到 git 信息时，按文件名认出程序自带的文件
FALLBACK_PROGRAM_FILES: frozenset[str] = frozenset({
    'config/project.yml',
    'config/repository.yml',
    'config/format.py',
    'config/.yamllint',
})
FALLBACK_PROGRAM_SUFFIXES: tuple[str, ...] = ('.sample.yml', '.merged.yml')

# 开发版插件里跳过的缓存
CACHE_DIR_NAMES: frozenset[str] = frozenset({
    '__pycache__', '.pytest_cache', '.ruff_cache', '.mypy_cache', '.venv', 'node_modules',
})
CACHE_FILE_SUFFIXES: tuple[str, ...] = ('.pyc', '.pyo')

_BACKUP_NAME_PATTERN = re.compile(
    rf'^{BACKUP_PREFIX}(\d{{8}}_\d{{6}})_({KIND_AUTO}|{KIND_MANUAL}|{KIND_PRE_RESTORE})(?:_(\d+))?{re.escape(BACKUP_SUFFIX)}$'
)


@dataclass
class BackupOptions:
    """备份哪些内容。"""

    include_plugin_data: bool = True
    """是否备份 plugin_data（其他插件的数据）"""

    include_dev_plugins: bool = True
    """是否备份 plugins/.dev（开发版插件的代码）"""

    own_app_id: str = 'config_backup'
    """本插件的 APP_ID。plugin_data 里本插件自己的目录不备份（里面可能放着备份本身）"""


@dataclass
class BackupInfo:
    """一份备份文件的基本信息（从文件名读出来）。"""

    path: Path
    created_at: datetime
    kind: str
    size: int

    @property
    def kind_label(self) -> str:
        return KIND_LABELS.get(self.kind, self.kind)

    @property
    def time_text(self) -> str:
        return self.created_at.strftime('%Y-%m-%d %H:%M:%S')


@dataclass
class BackupResult:
    """一次备份的结果。"""

    info: BackupInfo
    file_count: int
    skipped: list[str] = field(default_factory=list)
    """读不了而跳过的文件（例如正被别的程序独占）"""


@dataclass
class RestoreOptions:
    """恢复哪些内容。config 里的用户文件总是恢复。"""

    restore_plugin_data: bool = True
    """是否恢复 plugin_data（按插件整个目录替换）"""

    restore_dev_plugins: bool = False
    """是否恢复 plugins/.dev（按插件整个目录替换）"""

    own_app_id: str = 'config_backup'
    """本插件的 APP_ID。本插件自己的 plugin_data 目录不恢复"""


@dataclass
class RestorePlan:
    """恢复清单：由 Python 算好，交给恢复小脚本照着执行。"""

    work_dir: str
    backup_path: str
    job_dir: str
    staging_dir: str
    """从备份里解出来、准备放回去的文件所在目录（保持相对工作目录的路径）"""

    copy_files: list[str]
    """要放回去的文件（相对工作目录）"""

    delete_files: list[str]
    """要移走的文件：备份里没有、现在多出来的 config 用户文件"""

    replace_dirs: list[str]
    """要整个替换的目录：plugin_data/<插件>、plugins/.dev/<插件>"""


def load_tracked_files(work_dir: Path) -> set[str] | None:
    """读出被 git 管着的文件清单（相对工作目录，用 / 分隔）。

    Args:
        work_dir: 一条龙的工作目录

    Returns:
        文件清单；工作目录不是 git 仓库或读取失败时返回 None
    """
    try:
        import pygit2
    except ImportError:
        return None
    try:
        repo = pygit2.Repository(str(work_dir))
        if repo.workdir is None:
            return None
        # 只认工作目录本身的仓库，不认上层目录的仓库
        if Path(repo.workdir).resolve() != work_dir.resolve():
            return None
        return {entry.path for entry in repo.index}
    except Exception:
        return None


def get_code_version(work_dir: Path) -> str:
    """读出一条龙代码的版本（git 提交号前 7 位），读不到时返回空字符串。"""
    try:
        import pygit2
        repo = pygit2.Repository(str(work_dir))
        return str(repo.head.target)[:7]
    except Exception:
        return ''


def is_program_file(rel: str, tracked: set[str] | None) -> bool:
    """判断是不是程序自带的文件。

    Args:
        rel: 相对工作目录的路径，用 / 分隔
        tracked: git 管着的文件清单；为 None 时按文件名规则判断

    Returns:
        是程序自带的文件时返回 True
    """
    if tracked is not None:
        return rel in tracked
    if rel in FALLBACK_PROGRAM_FILES:
        return True
    return rel.endswith(FALLBACK_PROGRAM_SUFFIXES)


def _is_under(path: Path, parents: list[Path]) -> bool:
    for parent in parents:
        try:
            path.relative_to(parent)
            return True
        except ValueError:
            continue
    return False


def _walk_files(
        root: Path,
        work_dir: Path,
        skip_dir_names: frozenset[str] = frozenset(),
        skip_rel_dirs: frozenset[str] = frozenset(),
        exclude_dirs: list[Path] | None = None,
) -> Iterator[str]:
    """列出目录下所有文件，返回相对工作目录、用 / 分隔的路径。"""
    exclude_abs = [p.resolve() for p in (exclude_dirs or [])]
    for dir_path, dir_names, file_names in os.walk(root):
        current = Path(dir_path)
        rel_dir = current.relative_to(work_dir).as_posix()
        kept: list[str] = []
        for name in dir_names:
            rel = f'{rel_dir}/{name}'
            if name in skip_dir_names or rel in skip_rel_dirs:
                continue
            if exclude_abs and _is_under((current / name).resolve(), exclude_abs):
                continue
            kept.append(name)
        dir_names[:] = kept
        for name in file_names:
            yield f'{rel_dir}/{name}'


def collect_config_files(work_dir: Path, tracked: set[str] | None, exclude_dirs: list[Path] | None = None) -> list[str]:
    """列出 config 里所有的用户文件。"""
    root = work_dir / CONFIG_DIR
    if not root.is_dir():
        return []
    result: list[str] = []
    for rel in _walk_files(root, work_dir, skip_rel_dirs=CONFIG_SKIP_DIRS, exclude_dirs=exclude_dirs):
        if rel in CONFIG_SKIP_FILES or is_program_file(rel, tracked):
            continue
        result.append(rel)
    return result


def collect_backup_files(
        work_dir: Path,
        options: BackupOptions,
        tracked: set[str] | None,
        exclude_dirs: list[Path] | None = None,
) -> list[str]:
    """列出要备份的所有文件。

    Args:
        work_dir: 一条龙的工作目录
        options: 备份哪些内容
        tracked: git 管着的文件清单，None 表示读不到
        exclude_dirs: 额外跳过的目录（例如备份目录本身）

    Returns:
        相对工作目录、用 / 分隔的路径，已排序
    """
    result = collect_config_files(work_dir, tracked, exclude_dirs)

    plugin_data_root = work_dir / PLUGIN_DATA_DIR
    if options.include_plugin_data and plugin_data_root.is_dir():
        skip = frozenset({f'{PLUGIN_DATA_DIR}/{options.own_app_id}'})
        for rel in _walk_files(plugin_data_root, work_dir, skip_rel_dirs=skip, exclude_dirs=exclude_dirs):
            if not is_program_file(rel, tracked):
                result.append(rel)

    dev_root = work_dir / DEV_PLUGINS_DIR
    if options.include_dev_plugins and dev_root.is_dir():
        for rel in _walk_files(dev_root, work_dir, skip_dir_names=CACHE_DIR_NAMES, exclude_dirs=exclude_dirs):
            if rel.endswith(CACHE_FILE_SUFFIXES) or is_program_file(rel, tracked):
                continue
            result.append(rel)

    return sorted(result)


def make_backup_name(created_at: datetime, kind: str, seq: int = 1) -> str:
    """生成备份文件名，例如 ``config_backup_20261203_153012_auto.zip``。"""
    suffix = '' if seq <= 1 else f'_{seq}'
    return f'{BACKUP_PREFIX}{created_at.strftime(TIME_FORMAT)}_{kind}{suffix}{BACKUP_SUFFIX}'


def parse_backup_name(name: str) -> tuple[datetime, str, int] | None:
    """从文件名读出备份时间、种类和序号；不是本插件的备份文件时返回 None。"""
    match = _BACKUP_NAME_PATTERN.match(name)
    if match is None:
        return None
    try:
        created_at = datetime.strptime(match.group(1), TIME_FORMAT)
    except ValueError:
        return None
    seq = int(match.group(3)) if match.group(3) else 1
    return created_at, match.group(2), seq


def _parse_dir_names(backup_dir: Path) -> list[tuple[datetime, str, int]]:
    """读出备份目录里所有备份文件名里的时间、种类、序号。"""
    if not backup_dir.is_dir():
        return []
    parsed = (parse_backup_name(p.name) for p in backup_dir.iterdir())
    return [x for x in parsed if x is not None]


def list_backups(backup_dir: Path) -> list[BackupInfo]:
    """列出备份目录里的所有备份，最新的在前。"""
    if not backup_dir.is_dir():
        return []
    items: list[tuple[datetime, int, BackupInfo]] = []
    for path in backup_dir.iterdir():
        if not path.is_file():
            continue
        parsed = parse_backup_name(path.name)
        if parsed is None:
            continue
        created_at, kind, seq = parsed
        try:
            size = path.stat().st_size
        except OSError:
            continue
        items.append((created_at, seq, BackupInfo(path=path, created_at=created_at, kind=kind, size=size)))
    items.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [x[2] for x in items]


def has_backup_on(backup_dir: Path, day: date, kind: str) -> bool:
    """某一天是否已经有某种备份。"""
    return any(b.kind == kind and b.created_at.date() == day for b in list_backups(backup_dir))


def read_manifest(backup_path: Path) -> dict | None:
    """读出备份里的说明文件，读不了时返回 None。"""
    try:
        with zipfile.ZipFile(backup_path) as zf, zf.open(MANIFEST_NAME) as f:
            data = json.loads(f.read().decode('utf-8'))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def create_backup(
        work_dir: Path,
        backup_dir: Path,
        kind: str,
        options: BackupOptions,
        tracked: set[str] | None,
        meta: dict | None = None,
        now: datetime | None = None,
) -> BackupResult:
    """打一份备份 zip。

    先写到 ``.tmp`` 文件，写完再改名，所以不会留下只写了一半的备份。

    Args:
        work_dir: 一条龙的工作目录
        backup_dir: 备份放在哪个目录
        kind: 备份种类，见 KIND_*
        options: 备份哪些内容
        tracked: git 管着的文件清单，None 表示读不到
        meta: 额外写进说明文件的信息（例如代码版本、插件版本）
        now: 备份时间，测试用；不传时用当前时间

    Returns:
        备份结果
    """
    backup_dir.mkdir(parents=True, exist_ok=True)
    created_at = (now or datetime.now()).replace(microsecond=0)

    # 同一秒里的备份按序号排先后，新的序号必须比已有的都大（旧的可能刚被删掉）
    seq = max((b_seq for b_time, _, b_seq in _parse_dir_names(backup_dir) if b_time == created_at), default=0) + 1
    target = backup_dir / make_backup_name(created_at, kind, seq)
    while target.exists():
        seq += 1
        target = backup_dir / make_backup_name(created_at, kind, seq)

    files = collect_backup_files(work_dir, options, tracked, exclude_dirs=[backup_dir])
    temp_path = target.with_name(target.name + '.tmp')
    written: list[str] = []
    skipped: list[str] = []
    try:
        with zipfile.ZipFile(temp_path, 'w', compression=zipfile.ZIP_DEFLATED, strict_timestamps=False) as zf:
            for rel in files:
                try:
                    zf.write(work_dir / rel, arcname=rel)
                    written.append(rel)
                except OSError:
                    skipped.append(rel)
            manifest = {
                'format': MANIFEST_FORMAT,
                'created_at': created_at.isoformat(),
                'kind': kind,
                'tracked_source': 'git' if tracked is not None else 'name_rules',
                'include_plugin_data': options.include_plugin_data,
                'include_dev_plugins': options.include_dev_plugins,
                **(meta or {}),
                'files': written,
                'skipped': skipped,
            }
            zf.writestr(MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2))
        os.replace(temp_path, target)
    finally:
        if temp_path.exists():
            temp_path.unlink()

    info = BackupInfo(path=target, created_at=created_at, kind=kind, size=target.stat().st_size)
    return BackupResult(info=info, file_count=len(written), skipped=skipped)


def rotate_backups(backup_dir: Path, keep: int, protect: list[Path] | None = None) -> list[Path]:
    """只保留最新的 keep 份备份，删掉更旧的。

    Args:
        backup_dir: 备份目录
        keep: 保留几份，小于 1 时按 1 算
        protect: 无论如何不删的备份（例如刚做好的那份、正要恢复的那份）

    Returns:
        删掉的备份
    """
    keep = max(1, keep)
    protected = {p.resolve() for p in (protect or [])}
    deleted: list[Path] = []
    for info in list_backups(backup_dir)[keep:]:
        if info.path.resolve() in protected:
            continue
        try:
            info.path.unlink()
            deleted.append(info.path)
        except OSError:
            continue
    return deleted


def _safe_entry_name(name: str) -> str | None:
    """检查 zip 里的路径，不安全（绝对路径、``..``、盘符）时返回 None。"""
    if not name or name.endswith('/') or '\\' in name or ':' in name:
        return None
    path = PurePosixPath(name)
    if path.is_absolute() or '..' in path.parts or '.' in path.parts:
        return None
    return path.as_posix()


def _make_writable_and_retry(func, path, _exc_info) -> None:
    """shutil.rmtree 遇到只读文件（例如 .git 里的对象）时，去掉只读再删。"""
    os.chmod(path, stat.S_IWRITE)
    func(path)


def remove_tree(path: Path) -> None:
    """删除整个目录，只读文件也能删。目录不存在时什么都不做。"""
    if path.exists():
        shutil.rmtree(path, onerror=_make_writable_and_retry)


def prepare_restore(
        work_dir: Path,
        backup_path: Path,
        job_dir: Path,
        options: RestoreOptions,
        tracked: set[str] | None,
) -> RestorePlan:
    """把要恢复的文件解到临时目录，并算出恢复清单。

    规则：
    - config：恢复后 config 里的用户文件和备份时一模一样。备份里有的放回去，备份里没有、现在多出来的移走。
      程序自带的文件不碰。
    - plugin_data / plugins/.dev：备份里有哪个插件的目录，就把这个目录整个换成备份里的；
      备份里没有的插件目录不动。

    Args:
        work_dir: 一条龙的工作目录
        backup_path: 要恢复的备份 zip
        job_dir: 这次恢复用的临时目录，里面原有内容会被清掉
        options: 恢复哪些内容
        tracked: git 管着的文件清单，None 表示读不到

    Returns:
        恢复清单
    """
    staging_dir = job_dir / 'staging'
    remove_tree(staging_dir)
    staging_dir.mkdir(parents=True)

    own_data_dir = f'{PLUGIN_DATA_DIR}/{options.own_app_id}'
    config_entries: set[str] = set()
    replace_dirs: set[str] = set()
    copy_files: list[str] = []

    with zipfile.ZipFile(backup_path) as zf:
        for info in zf.infolist():
            rel = _safe_entry_name(info.filename)
            if rel is None or rel == MANIFEST_NAME or not rel.startswith(ALLOWED_PREFIXES):
                continue
            if is_program_file(rel, tracked):
                continue
            parts = rel.split('/')

            if rel.startswith(f'{CONFIG_DIR}/'):
                if rel in CONFIG_SKIP_FILES or any(rel.startswith(f'{d}/') for d in CONFIG_SKIP_DIRS):
                    continue
                config_entries.add(rel)
            elif rel.startswith(f'{PLUGIN_DATA_DIR}/'):
                if not options.restore_plugin_data or len(parts) < 3:
                    continue
                top = '/'.join(parts[:2])
                if top == own_data_dir:
                    continue
                replace_dirs.add(top)
            else:  # plugins/.dev/
                if not options.restore_dev_plugins or len(parts) < 4:
                    continue
                replace_dirs.add('/'.join(parts[:3]))

            target = staging_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, 'wb') as dst:
                shutil.copyfileobj(src, dst)
            copy_files.append(rel)

    current_config = set(collect_config_files(work_dir, tracked))
    delete_files = sorted(current_config - config_entries)

    return RestorePlan(
        work_dir=str(work_dir),
        backup_path=str(backup_path),
        job_dir=str(job_dir),
        staging_dir=str(staging_dir),
        copy_files=sorted(copy_files),
        delete_files=delete_files,
        replace_dirs=sorted(replace_dirs),
    )


def write_plan_file(
        plan: RestorePlan,
        plan_path: Path,
        wait_pid: int,
        wait_timeout_seconds: int,
        launcher_path: str,
        result_file: Path,
        log_file: Path,
) -> None:
    """把恢复清单写成 JSON，交给恢复小脚本。

    Args:
        plan: 恢复清单
        plan_path: 写到哪个文件
        wait_pid: 要等它退出的一条龙进程号；0 表示不等
        wait_timeout_seconds: 最多等多久，超时就放弃恢复
        launcher_path: 恢复后要打开的启动器；空字符串表示不打开
        result_file: 小脚本把结果写到哪里
        log_file: 小脚本的日志写到哪里
    """
    data = {
        'work_dir': plan.work_dir,
        'backup_path': plan.backup_path,
        'job_dir': plan.job_dir,
        'staging_dir': plan.staging_dir,
        'copy_files': plan.copy_files,
        'delete_files': plan.delete_files,
        'replace_dirs': plan.replace_dirs,
        'wait_pid': wait_pid,
        'wait_timeout_seconds': wait_timeout_seconds,
        'launcher_path': launcher_path,
        'result_file': str(result_file),
        'log_file': str(log_file),
    }
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    plan_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def format_size(size: int) -> str:
    """把字节数写成 KB / MB。"""
    if size < 1024 * 1024:
        return f'{size / 1024:.0f} KB'
    return f'{size / 1024 / 1024:.1f} MB'
