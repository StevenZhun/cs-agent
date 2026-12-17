"""按依赖顺序完成数据库迁移和全部运行基线初始化。"""

from __future__ import annotations

import sys

import psycopg

from scripts.bootstrap.execution import run_commands
from scripts.bootstrap.plan import initialization_sections
from scripts.bootstrap.readiness import (
    is_initialized,
    require_empty_environment,
)
from shared.web.settings import ServiceSettings


def initialize(settings: ServiceSettings) -> None:
    """串行化迁移和初始化，自动部署只为确认空白的环境写入基线。"""

    url = settings.database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    # 会话锁覆盖所有子进程。连接关闭时自动释放，避免并发启动重复建库。
    with psycopg.connect(url, autocommit=True) as connection:
        if not connection.execute(
            "SELECT pg_try_advisory_lock(hashtext('cs-agent-community:bootstrap'))"
        ).fetchone()[0]:
            raise RuntimeError("同一数据库已有初始化任务运行，请等待其结束。")
        run_commands(
            "数据库结构",
            ((sys.executable, "-m", "alembic", "upgrade", "head"),),
        )
        if is_initialized(settings):
            print("\n数据库、活动内容和语义索引已经完成初始化。", flush=True)
            return
        require_empty_environment(connection, settings)

        for section in initialization_sections(
            python=sys.executable,
            semantic_index_version=settings.semantic_index_version,
        ):
            run_commands(section.label, section.commands)
        if not is_initialized(settings):
            raise RuntimeError("导入后发布版本、活动指针或索引未就绪，请检查初始化日志。")
        print("\n数据库、内容版本和查询索引初始化完成。", flush=True)


def main() -> None:
    """只初始化确认空白的环境，已有数据的修复由维护人员分项执行。"""

    initialize(ServiceSettings())


if __name__ == "__main__":
    main()
