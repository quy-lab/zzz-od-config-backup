"""backup_core 的单元测试：挑文件、打包、保留 N 份、准备恢复。"""

import json
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

from config_backup import backup_core
from config_backup.backup_core import (
    KIND_AUTO,
    KIND_MANUAL,
    KIND_PRE_RESTORE,
    BackupOptions,
    RestoreOptions,
)
from helpers import TRACKED, make_work_dir, write

T0 = datetime(2026, 12, 3, 10, 0, 0)


def test_collect_backup_files(tmp_path: Path) -> None:
    work = make_work_dir(tmp_path)
    files = backup_core.collect_backup_files(work, BackupOptions(), TRACKED)

    assert 'config/env.yml' in files
    assert 'config/01/game_account.yml' in files
    assert 'config/auto_battle/我的配队.yml' in files
    assert 'plugin_data/other_plugin/data.json' in files
    assert 'plugins/.dev/my_repo/my_plugin/factory.py' in files
    assert 'plugins/.dev/my_repo/.git/HEAD' in files

    # 程序自带的文件、缓存、本插件自己的数据都不备份
    assert 'config/project.yml' not in files
    assert 'config/auto_battle/全配队通用.sample.yml' not in files
    assert 'plugins/.dev/.gitkeep' not in files
    assert 'config/temp/cache.bin' not in files
    assert 'config/plugin_market_cache.json' not in files
    assert not any(f.startswith('plugin_data/config_backup/') for f in files)
    assert not any('__pycache__' in f for f in files)


def test_collect_options_and_fallback_rules(tmp_path: Path) -> None:
    work = make_work_dir(tmp_path)
    options = BackupOptions(include_plugin_data=False, include_dev_plugins=False)
    files = backup_core.collect_backup_files(work, options, tracked=None)

    assert not any(f.startswith('plugin_data/') for f in files)
    assert not any(f.startswith('plugins/') for f in files)
    # 读不到 git 信息时按文件名认出程序自带的文件
    assert 'config/project.yml' not in files
    assert 'config/auto_battle/全配队通用.sample.yml' not in files
    assert 'config/env.yml' in files


def test_create_backup(tmp_path: Path) -> None:
    work = make_work_dir(tmp_path)
    backup_dir = tmp_path / 'backups'
    result = backup_core.create_backup(work, backup_dir, KIND_MANUAL, BackupOptions(), TRACKED,
                                       meta={'code_version': 'abc1234'}, now=T0)

    assert result.info.path.name == 'config_backup_20261203_100000_manual.zip'
    assert result.info.kind == KIND_MANUAL
    assert not list(backup_dir.glob('*.tmp'))

    with zipfile.ZipFile(result.info.path) as zf:
        names = set(zf.namelist())
        manifest = json.loads(zf.read(backup_core.MANIFEST_NAME).decode('utf-8'))
        assert zf.read('config/01/game_account.yml').decode('utf-8') == 'account: a\npassword: p\n'
    assert 'config/auto_battle/我的配队.yml' in names
    assert 'config/project.yml' not in names
    assert manifest['kind'] == KIND_MANUAL
    assert manifest['code_version'] == 'abc1234'
    assert manifest['tracked_source'] == 'git'
    assert len(manifest['files']) == result.file_count == len(names) - 1


def test_same_second_backups_get_different_names(tmp_path: Path) -> None:
    work = make_work_dir(tmp_path)
    backup_dir = tmp_path / 'backups'
    first = backup_core.create_backup(work, backup_dir, KIND_AUTO, BackupOptions(), TRACKED, now=T0)
    second = backup_core.create_backup(work, backup_dir, KIND_AUTO, BackupOptions(), TRACKED, now=T0)

    assert first.info.path != second.info.path
    assert second.info.path.name == 'config_backup_20261203_100000_auto_2.zip'
    assert [b.path for b in backup_core.list_backups(backup_dir)] == [second.info.path, first.info.path]


def test_backup_dir_inside_work_dir_is_not_backed_up(tmp_path: Path) -> None:
    work = make_work_dir(tmp_path)
    backup_dir = work / 'config' / 'my_backups'
    backup_core.create_backup(work, backup_dir, KIND_MANUAL, BackupOptions(), TRACKED, now=T0)
    second = backup_core.create_backup(work, backup_dir, KIND_MANUAL, BackupOptions(), TRACKED,
                                       now=T0 + timedelta(seconds=1))

    with zipfile.ZipFile(second.info.path) as zf:
        assert not any(n.startswith('config/my_backups/') for n in zf.namelist())


def test_list_and_rotate(tmp_path: Path) -> None:
    work = make_work_dir(tmp_path)
    backup_dir = tmp_path / 'backups'
    paths = []
    for i in range(5):
        result = backup_core.create_backup(work, backup_dir, KIND_AUTO, BackupOptions(), TRACKED,
                                           now=T0 + timedelta(days=i))
        paths.append(result.info.path)
    # 不是本插件备份的文件不动
    write(backup_dir / 'readme.txt', 'x')

    listed = backup_core.list_backups(backup_dir)
    assert [b.path for b in listed] == list(reversed(paths))
    assert backup_core.has_backup_on(backup_dir, date(2026, 12, 7), KIND_AUTO)
    assert not backup_core.has_backup_on(backup_dir, date(2026, 12, 8), KIND_AUTO)
    assert not backup_core.has_backup_on(backup_dir, date(2026, 12, 7), KIND_MANUAL)

    # 只留 3 份，但最旧那份受保护
    deleted = backup_core.rotate_backups(backup_dir, keep=3, protect=[paths[0]])
    assert deleted == [paths[1]]
    remaining = {b.path for b in backup_core.list_backups(backup_dir)}
    assert remaining == {paths[0], paths[2], paths[3], paths[4]}
    assert (backup_dir / 'readme.txt').exists()

    deleted = backup_core.rotate_backups(backup_dir, keep=3)
    assert deleted == [paths[0]]


def test_parse_backup_name() -> None:
    assert backup_core.parse_backup_name('config_backup_20261203_100000_pre_restore.zip') == (T0, KIND_PRE_RESTORE, 1)
    assert backup_core.parse_backup_name('config_backup_20261203_100000_auto_3.zip') == (T0, KIND_AUTO, 3)
    assert backup_core.parse_backup_name('config_backup_20261203_100000_auto.zip.tmp') is None
    assert backup_core.parse_backup_name('config_backup_20261399_100000_auto.zip') is None
    assert backup_core.parse_backup_name('other.zip') is None


def _change_after_backup(work: Path) -> None:
    """备份之后用户又改了设置。"""
    write(work / 'config/env.yml', 'auto_update_code: true\n')          # 改了
    (work / 'config/auto_battle/我的配队.yml').unlink()                   # 删了
    write(work / 'config/02/game_account.yml', 'account: b\n')           # 新增
    write(work / 'config/project.yml', 'project: 2\n')                   # 程序更新了自带文件
    write(work / 'plugin_data/other_plugin/data.json', '{"v": 2}')
    write(work / 'plugin_data/other_plugin/new.json', '{}')
    write(work / 'plugins/.dev/my_repo/my_plugin/factory.py', '# v2\n')


def test_prepare_restore(tmp_path: Path) -> None:
    work = make_work_dir(tmp_path)
    backup = backup_core.create_backup(work, tmp_path / 'backups', KIND_AUTO, BackupOptions(), TRACKED, now=T0)
    _change_after_backup(work)

    job = tmp_path / 'job'
    plan = backup_core.prepare_restore(work, backup.info.path, job, RestoreOptions(), TRACKED)

    assert 'config/env.yml' in plan.copy_files
    assert 'config/auto_battle/我的配队.yml' in plan.copy_files
    assert plan.delete_files == ['config/02/game_account.yml']
    # 默认恢复插件数据，不恢复开发版插件
    assert plan.replace_dirs == ['plugin_data/other_plugin']
    assert not any(f.startswith('plugins/') for f in plan.copy_files)
    # 解出来的文件是备份时的内容
    staged = Path(plan.staging_dir)
    assert (staged / 'config/env.yml').read_text(encoding='utf-8') == 'auto_update_code: false\n'
    assert (staged / 'plugin_data/other_plugin/data.json').read_text(encoding='utf-8') == '{"v": 1}'


def test_prepare_restore_with_dev_plugins(tmp_path: Path) -> None:
    work = make_work_dir(tmp_path)
    backup = backup_core.create_backup(work, tmp_path / 'backups', KIND_AUTO, BackupOptions(), TRACKED, now=T0)

    options = RestoreOptions(restore_plugin_data=False, restore_dev_plugins=True)
    plan = backup_core.prepare_restore(work, backup.info.path, tmp_path / 'job', options, TRACKED)

    assert plan.replace_dirs == ['plugins/.dev/my_repo']
    assert 'plugins/.dev/my_repo/.git/HEAD' in plan.copy_files
    assert not any(f.startswith('plugin_data/') for f in plan.copy_files)


def test_prepare_restore_skips_program_files_and_unsafe_entries(tmp_path: Path) -> None:
    work = make_work_dir(tmp_path)
    evil_zip = tmp_path / 'config_backup_20261203_100000_manual.zip'
    with zipfile.ZipFile(evil_zip, 'w') as zf:
        zf.writestr('config/env.yml', 'restored: 1\n')
        zf.writestr('config/project.yml', 'old program file\n')       # 旧版本的程序自带文件
        zf.writestr('../evil.txt', 'x')
        zf.writestr('config/../../evil2.txt', 'x')
        zf.writestr('C:/evil3.txt', 'x')
        zf.writestr('src/one_dragon/evil4.py', 'x')                   # 不在允许的目录里
        zf.writestr('plugin_data/config_backup/settings.yml', 'x')    # 本插件自己的数据
        zf.writestr('config/temp/cache.bin', 'x')

    plan = backup_core.prepare_restore(work, evil_zip, tmp_path / 'job', RestoreOptions(), TRACKED)

    assert plan.copy_files == ['config/env.yml']
    assert plan.replace_dirs == []
    staged_files = [p for p in Path(plan.staging_dir).rglob('*') if p.is_file()]
    assert staged_files == [Path(plan.staging_dir) / 'config' / 'env.yml']
    assert not (tmp_path / 'evil.txt').exists()


def test_write_plan_file(tmp_path: Path) -> None:
    work = make_work_dir(tmp_path)
    backup = backup_core.create_backup(work, tmp_path / 'backups', KIND_AUTO, BackupOptions(), TRACKED, now=T0)
    plan = backup_core.prepare_restore(work, backup.info.path, tmp_path / 'job', RestoreOptions(), TRACKED)
    plan_path = tmp_path / 'job' / 'plan.json'
    backup_core.write_plan_file(plan, plan_path, wait_pid=123, wait_timeout_seconds=60, launcher_path='',
                                result_file=tmp_path / 'result.json', log_file=tmp_path / 'job' / 'restore.log')

    data = json.loads(plan_path.read_text(encoding='utf-8'))
    assert data['wait_pid'] == 123
    assert data['copy_files'] == plan.copy_files
    assert data['work_dir'] == str(work)
