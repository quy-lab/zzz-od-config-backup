"""测试用的小工具：搭一个假的一条龙工作目录。"""

from pathlib import Path

# 假工作目录里「被 git 管着」的文件
TRACKED: set[str] = {
    'config/project.yml',
    'config/auto_battle/全配队通用.sample.yml',
    'plugins/.dev/.gitkeep',
}


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # newline='' 保持原样写入，不把 \n 换成 \r\n
    path.write_text(text, encoding='utf-8', newline='')


def read(path: Path) -> str:
    return path.read_text(encoding='utf-8')


def make_work_dir(root: Path) -> Path:
    """搭一个假的一条龙工作目录，带程序自带的文件、用户文件、缓存、插件数据和开发版插件。"""
    work = root / 'ZZZ-OneDragon'
    # 程序自带的文件
    write(work / 'config/project.yml', 'project: 1\n')
    write(work / 'config/auto_battle/全配队通用.sample.yml', 'sample: 1\n')
    write(work / 'plugins/.dev/.gitkeep', '')
    # 用户文件
    write(work / 'config/env.yml', 'auto_update_code: false\n')
    write(work / 'config/one_dragon.yml', 'instance_list: [1]\n')
    write(work / 'config/01/game_account.yml', 'account: a\npassword: p\n')
    write(work / 'config/01/one_dragon/_group.yml', 'app_list: []\n')
    write(work / 'config/auto_battle/我的配队.yml', 'mine: 1\n')
    # 缓存，不备份
    write(work / 'config/temp/cache.bin', 'cache')
    write(work / 'config/plugin_market_cache.json', '{}')
    # 插件数据
    write(work / 'plugin_data/config_backup/settings.yml', 'keep_count: 15\n')
    write(work / 'plugin_data/other_plugin/data.json', '{"v": 1}')
    # 开发版插件
    write(work / 'plugins/.dev/my_repo/my_plugin/factory.py', '# v1\n')
    write(work / 'plugins/.dev/my_repo/my_plugin/__pycache__/factory.cpython-311.pyc', 'x')
    write(work / 'plugins/.dev/my_repo/.git/HEAD', 'ref: refs/heads/main\n')
    return work
