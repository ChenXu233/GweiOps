# tests/test_integration/test_backup_tables.py
"""备份名单要盖得住「恢复出来的是同一份实例」。

门控用例(`GWEI_TEST_DATABASE_URL`)跑真库;不门控的这条只判名单 —— 名单里
少一张表,恢复出的实例就不是同一份,而这件事在真库用例不跑的时候没人看。
"""

from __future__ import annotations

from engine.backup.instance import BACKUP_TABLES


def test_the_backup_list_covers_the_tables_that_carry_configuration_and_access():
    """这几张表是「恢复后权限、版本和引用一致」所依赖的,缺一张就不一致。"""
    for name in (
        "project_settings",  # 项目可见性与默认发布参数
        "plugin_tenancy",  # 租户的插件启停
        "api_keys",  # 外界 agent 的凭据
        "invitations",  # 未接的邀请
        "external_identities",  # OIDC 绑定
    ):
        assert name in BACKUP_TABLES, f"备份名单缺 {name}:恢复出的实例不是同一份"


def test_the_backup_list_has_no_duplicates():
    assert len(BACKUP_TABLES) == len(set(BACKUP_TABLES))
