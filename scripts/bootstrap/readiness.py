"""核对权威内容、活动指针和语义索引是否形成可用基线。"""

from __future__ import annotations

from contextlib import closing

import psycopg
from psycopg import sql
from pymilvus import MilvusClient
from redis import Redis

from scripts.bootstrap.plan import (
    FAQ_RELEASE_VERSION,
    INTENT_RELEASE_VERSION,
    POLICY_ANSWER_RELEASE_VERSION,
    SOP_RELEASE_VERSION,
)
from services.content.faq_cache import FAQ_ACTIVE_KEY
from services.content.intent_cache import INTENT_ACTIVE_KEY
from services.content.policy_answers import POLICY_ANSWER_ACTIVE_KEY
from services.content.semantic_index import collection_names
from shared.sop_config import SOP_ACTIVE_KEY
from shared.web.settings import ServiceSettings


def is_initialized(settings: ServiceSettings) -> bool:
    """确认四类发布内容和意图、FAQ 两个向量索引可以复用。"""

    database_url = settings.database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(database_url) as connection:
        row = connection.execute(
            """
            SELECT
                EXISTS (SELECT 1 FROM content.faq_release WHERE release_version = %s),
                EXISTS (SELECT 1 FROM content.intent_release WHERE release_version = %s),
                EXISTS (
                    SELECT 1 FROM content.policy_answer_release WHERE release_version = %s
                ),
                EXISTS (SELECT 1 FROM content.sop_release WHERE release_version = %s),
                (SELECT manifest->>'intent_count'
                   FROM content.semantic_index_build
                  WHERE index_version = %s),
                (SELECT manifest->>'faq_count'
                   FROM content.semantic_index_build
                  WHERE index_version = %s)
            """,
            (
                FAQ_RELEASE_VERSION,
                INTENT_RELEASE_VERSION,
                POLICY_ANSWER_RELEASE_VERSION,
                SOP_RELEASE_VERSION,
                settings.semantic_index_version,
                settings.semantic_index_version,
            ),
        ).fetchone()
    if row is None or not all(row[:4]) or any(value is None for value in row[4:]):
        return False

    expected_pointers = {
        FAQ_ACTIVE_KEY: FAQ_RELEASE_VERSION,
        INTENT_ACTIVE_KEY: INTENT_RELEASE_VERSION,
        POLICY_ANSWER_ACTIVE_KEY: POLICY_ANSWER_RELEASE_VERSION,
        SOP_ACTIVE_KEY: SOP_RELEASE_VERSION,
    }
    with closing(Redis.from_url(settings.redis_url, decode_responses=True)) as redis:
        if any(redis.get(key) != value for key, value in expected_pointers.items()):
            return False

    names = collection_names(settings.semantic_index_version)
    client = MilvusClient(uri=settings.milvus_uri)
    try:
        if not client.has_collection(names.intent) or not client.has_collection(names.faq):
            return False
        intent_count = int(client.get_collection_stats(names.intent)["row_count"])
        faq_count = int(client.get_collection_stats(names.faq)["row_count"])
    finally:
        client.close()
    return intent_count == int(row[4]) > 0 and faq_count == int(row[5]) > 0


def require_empty_environment(connection: psycopg.Connection, settings: ServiceSettings) -> None:
    """首次导入前核实三处存储，避免在缺失缓存、版本变化或部分失败时覆盖原数据。"""

    # 迁移会写入角色字典和版本号。业务表只查是否有一行，无须整表计数。
    tables = connection.execute(
        """
        SELECT schemaname, tablename FROM pg_tables
         WHERE schemaname IN ('app', 'business', 'content', 'quality', 'langgraph')
           AND NOT (schemaname = 'app' AND tablename IN ('alembic_version', 'role'))
         ORDER BY schemaname, tablename
        """
    ).fetchall()
    for schema, table in tables:
        query = sql.SQL("SELECT 1 FROM {} LIMIT 1").format(sql.Identifier(schema, table))
        if connection.execute(query).fetchone():
            raise RuntimeError(
                f"就绪校验未通过，{schema}.{table} 中已有数据，已阻止自动导入。"
                "请核对发布版本、Redis 活动指针和 Milvus 索引，或检查上次初始化失败的步骤。"
            )

    # 仅部分数据卷被清空时，其他存储中可能仍保留上一套发布。
    with closing(Redis.from_url(settings.redis_url)) as redis:
        if redis.dbsize():
            raise RuntimeError("Redis 仍有数据，请核对数据卷，已阻止自动导入。")
    with closing(MilvusClient(uri=settings.milvus_uri)) as client:
        if client.list_collections():
            raise RuntimeError("Milvus 仍有集合，请核对数据卷，已阻止自动导入。")
