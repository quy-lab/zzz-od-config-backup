from one_dragon.base.operation.operation_node import operation_node
from one_dragon.base.operation.operation_round_result import OperationRoundResult
from one_dragon.utils.log_utils import log
from zzz_od.application.zzz_application import ZApplication
from zzz_od.context.zzz_context import ZContext

from . import const
from .backup_service import get_backup_service


class ConfigBackupApp(ZApplication):
    """一条龙列表里的「配置备份」：今天还没自动备份过就备份一次。不需要游戏窗口。"""

    def __init__(self, ctx: ZContext) -> None:
        ZApplication.__init__(
            self,
            ctx=ctx,
            app_id=const.APP_ID,
            op_name=const.APP_NAME,
            need_check_game_win=False,
        )

    @operation_node(name='自动备份', is_start_node=True)
    def auto_backup(self) -> OperationRoundResult:
        service = get_backup_service(self.ctx)
        try:
            _, message = service.auto_backup()
        except Exception as e:
            log.error('[配置备份] 跑一条龙时自动备份失败', exc_info=True)
            return self.round_fail(f'备份失败：{e}')
        log.info(f'[配置备份] 跑一条龙时自动备份：{message}')
        return self.round_success(message)
