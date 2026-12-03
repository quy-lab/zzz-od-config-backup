from one_dragon.base.operation.application.application_config import ApplicationConfig
from one_dragon.base.operation.application.application_factory import ApplicationFactory
from one_dragon.base.operation.application_base import Application
from one_dragon.utils.log_utils import log
from zzz_od.context.zzz_context import ZContext

from . import const
from .app import ConfigBackupApp
from .backup_service import run_startup_once


class ConfigBackupFactory(ApplicationFactory):

    def __init__(self, ctx: ZContext) -> None:
        ApplicationFactory.__init__(self, const)
        self.ctx: ZContext = ctx

        # 程序启动、插件第一次加载时：记录上次恢复结果，按设置在后台自动备份
        try:
            run_startup_once(ctx)
        except Exception:
            log.error('[配置备份] 启动时初始化失败', exc_info=True)

    def create_application(self, instance_idx: int, group_id: str) -> Application:
        return ConfigBackupApp(self.ctx)

    def create_config(self, instance_idx: int, group_id: str) -> ApplicationConfig:
        # 插件自己的设置不按账号实例区分，存在 plugin_data 里（见 BackupSettings）；
        # 这里只给框架一个空配置
        return ApplicationConfig(app_id=const.APP_ID, instance_idx=instance_idx, group_id=group_id)
