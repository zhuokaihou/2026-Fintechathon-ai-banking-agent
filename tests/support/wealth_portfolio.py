"""理财组合测试用的快照替身；只在测试中显式注入。"""
from copy import deepcopy

from backend.app.services.orchestration.wealth_portfolio import SnapshotError


class FixtureSnapshotSource:
    """明确注入的独立替身；不会自动进入正式应用。"""
    def __init__(self, bundle: dict, user_id: str = 'fixture-user') -> None:
        self.bundle, self.user_id = deepcopy(bundle), user_id

    async def read(self, user_id: str) -> dict:
        if user_id != self.user_id:
            raise SnapshotError('asset scope not authorized', 'ASSET_SCOPE_FORBIDDEN', 403)
        value = deepcopy(self.bundle)
        value['basis_status'] = 'fixture_only'
        value['summary']['data_source'] = 'fixture_only'
        return value
