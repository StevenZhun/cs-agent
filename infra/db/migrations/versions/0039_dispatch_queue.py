"""派单队列、坐席状态容量与分配历史表结构迁移。"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0039_dispatch_queue"
down_revision: str | None = "0038_candidate_governance"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. app.agent_profile：坐席对外工号、在线状态、最大接待容量与技能标签
    op.create_table(
        "agent_profile",
        sa.Column(
            "subject_id",
            sa.String(length=64),
            sa.ForeignKey("app.subject.subject_id", ondelete="CASCADE"),
            primary_key=True,
            comment="坐席登录主体编号，一对一关联 app.subject。",
        ),
        sa.Column(
            "agent_code",
            sa.String(length=32),
            nullable=False,
            unique=True,
            comment="坐席对外展示工号（如 AG-0001），与内部 subject_id 解耦。",
        ),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            server_default="OFFLINE",
            comment="坐席接待状态：OFFLINE / AVAILABLE / BUSY / PAUSED。",
        ),
        sa.Column(
            "max_active_conversations",
            sa.Integer(),
            nullable=False,
            server_default="3",
            comment="坐席同时允许接待的最大人工会话数上限。",
        ),
        sa.Column(
            "skill_tags",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
            comment="坐席可选业务技能标签数组，用于后续按技能路由匹配。",
        ),
        sa.Column(
            "last_assigned_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="最近一次获派会话时间，用于同占用数下公平轮转。",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
            comment="坐席档案创建时间。",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
            comment="坐席档案最后更新时间。",
        ),
        sa.CheckConstraint(
            "status IN ('OFFLINE', 'AVAILABLE', 'BUSY', 'PAUSED')",
            name=op.f("ck_agent_profile_status"),
        ),
        sa.CheckConstraint(
            "max_active_conversations >= 1 AND max_active_conversations <= 50",
            name=op.f("ck_agent_profile_max_capacity"),
        ),
        schema="app",
        comment="坐席在线状态、对外工号与接待容量档案。",
    )

    # 2. app.dispatch_queue_item：会话人工排队记录
    op.create_table(
        "dispatch_queue_item",
        sa.Column(
            "queue_item_id",
            sa.String(length=64),
            primary_key=True,
            comment="派单队列项唯一编号。",
        ),
        sa.Column(
            "conversation_id",
            sa.String(length=64),
            sa.ForeignKey("app.conversation.conversation_id", ondelete="RESTRICT"),
            nullable=False,
            comment="关联待人工接待的业务会话编号。",
        ),
        sa.Column(
            "customer_id",
            sa.String(length=64),
            sa.ForeignKey("business.customer.customer_id", ondelete="RESTRICT"),
            nullable=False,
            comment="关联客户业务编号。",
        ),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            comment="队列状态：WAITING / OFFERED / ACCEPTED / EXPIRED / CANCELLED。",
        ),
        sa.Column(
            "priority",
            sa.String(length=16),
            nullable=False,
            server_default="NORMAL",
            comment="排队优先级枚举：NORMAL / HIGH / URGENT。",
        ),
        sa.Column(
            "priority_rank",
            sa.Integer(),
            nullable=False,
            server_default="10",
            comment="排序权重值（URGENT=30 > HIGH=20 > NORMAL=10）。",
        ),
        sa.Column(
            "required_skill",
            sa.String(length=64),
            nullable=True,
            comment="可选的技能匹配条件。",
        ),
        sa.Column(
            "reason",
            sa.String(length=200),
            nullable=False,
            comment="进入人工队列的原因说明。",
        ),
        sa.Column(
            "requested_by_subject_id",
            sa.String(length=64),
            sa.ForeignKey("app.subject.subject_id", ondelete="RESTRICT"),
            nullable=False,
            comment="发起入队请求的主体编号。",
        ),
        sa.Column(
            "current_assignment_id",
            sa.String(length=64),
            nullable=True,
            comment="当前活动或待确认的分配记录编号。",
        ),
        sa.Column(
            "offer_expires_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="当前邀请等待坐席接受的截止时间。",
        ),
        sa.Column(
            "enqueued_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
            comment="进入等待队列时间，用于同优先级 FIFO 排序。",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
            comment="队列项最后更新时间。",
        ),
        sa.CheckConstraint(
            "status IN ('WAITING', 'OFFERED', 'ACCEPTED', 'EXPIRED', 'CANCELLED')",
            name=op.f("ck_dispatch_queue_item_status"),
        ),
        sa.CheckConstraint(
            "priority IN ('NORMAL', 'HIGH', 'URGENT')",
            name=op.f("ck_dispatch_queue_item_priority"),
        ),
        schema="app",
        comment="会话人工派单队列项；与业务会话状态正交。",
    )
    op.create_index(
        "ix_dispatch_queue_fifo",
        "dispatch_queue_item",
        ["status", "priority_rank", "enqueued_at"],
        schema="app",
    )
    # 同一会话同时只允许存在一条未终结的队列项（WAITING / OFFERED / ACCEPTED）
    op.create_index(
        "uq_dispatch_queue_open_conversation",
        "dispatch_queue_item",
        ["conversation_id"],
        unique=True,
        schema="app",
        postgresql_where=sa.text("status IN ('WAITING', 'OFFERED', 'ACCEPTED')"),
    )

    # 3. app.dispatch_assignment：坐席分配实例（区分 OFFERED 与 ACTIVE）
    op.create_table(
        "dispatch_assignment",
        sa.Column(
            "assignment_id",
            sa.String(length=64),
            primary_key=True,
            comment="单次坐席分配唯一编号。",
        ),
        sa.Column(
            "queue_item_id",
            sa.String(length=64),
            sa.ForeignKey("app.dispatch_queue_item.queue_item_id", ondelete="RESTRICT"),
            nullable=False,
            comment="所属派单队列项编号。",
        ),
        sa.Column(
            "conversation_id",
            sa.String(length=64),
            sa.ForeignKey("app.conversation.conversation_id", ondelete="RESTRICT"),
            nullable=False,
            comment="被分配的业务会话编号。",
        ),
        sa.Column(
            "agent_subject_id",
            sa.String(length=64),
            sa.ForeignKey("app.subject.subject_id", ondelete="RESTRICT"),
            nullable=False,
            comment="被派单或接待的坐席主体编号。",
        ),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            comment="分配状态：OFFERED / ACTIVE / RELEASED / TRANSFERRED。",
        ),
        sa.Column(
            "offer_expires_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="邀请接收截止时间，超时未接受将被自动回收。",
        ),
        sa.Column(
            "offered_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
            comment="发出派单邀请的时间。",
        ),
        sa.Column(
            "accepted_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="坐席明确点击接受的时间。",
        ),
        sa.Column(
            "ended_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="分配结束时间（拒绝、释放、转交或超时回收）。",
        ),
        sa.Column(
            "end_reason",
            sa.String(length=200),
            nullable=True,
            comment="分配结束或转交的原因说明。",
        ),
        sa.Column(
            "transferred_to_subject_id",
            sa.String(length=64),
            sa.ForeignKey("app.subject.subject_id", ondelete="RESTRICT"),
            nullable=True,
            comment="转交目标坐席主体编号（仅 TRANSFERRED 时有值）。",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
            comment="记录创建时间。",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
            comment="记录最后更新时间。",
        ),
        sa.CheckConstraint(
            "status IN ('OFFERED', 'ACTIVE', 'RELEASED', 'TRANSFERRED')",
            name=op.f("ck_dispatch_assignment_status"),
        ),
        schema="app",
        comment="会话分配记录；OFFERED 不等于已接管，接受后转为 ACTIVE。",
    )
    op.create_index(
        "ix_dispatch_assignment_agent_status",
        "dispatch_assignment",
        ["agent_subject_id", "status"],
        schema="app",
    )
    op.create_index(
        "ix_dispatch_assignment_offer_expiry",
        "dispatch_assignment",
        ["status", "offer_expires_at"],
        schema="app",
    )
    # 同一队列项同时只允许一条 ACTIVE 分配，从数据库层根除并发双接单
    op.create_index(
        "uq_dispatch_assignment_single_active",
        "dispatch_assignment",
        ["queue_item_id"],
        unique=True,
        schema="app",
        postgresql_where=sa.text("status = 'ACTIVE'"),
    )

    # 4. app.dispatch_history_event：追加写派单审计历史
    op.create_table(
        "dispatch_history_event",
        sa.Column(
            "event_id",
            sa.String(length=64),
            primary_key=True,
            comment="派单历史事件唯一编号。",
        ),
        sa.Column(
            "queue_item_id",
            sa.String(length=64),
            sa.ForeignKey("app.dispatch_queue_item.queue_item_id", ondelete="RESTRICT"),
            nullable=False,
            comment="关联队列项编号。",
        ),
        sa.Column(
            "assignment_id",
            sa.String(length=64),
            sa.ForeignKey("app.dispatch_assignment.assignment_id", ondelete="RESTRICT"),
            nullable=True,
            comment="关联分配记录编号（如有）。",
        ),
        sa.Column(
            "conversation_id",
            sa.String(length=64),
            sa.ForeignKey("app.conversation.conversation_id", ondelete="RESTRICT"),
            nullable=False,
            comment="关联业务会话编号。",
        ),
        sa.Column(
            "actor_subject_id",
            sa.String(length=64),
            sa.ForeignKey("app.subject.subject_id", ondelete="RESTRICT"),
            nullable=False,
            comment="触发本次状态变迁的操作者主体编号。",
        ),
        sa.Column(
            "event_type",
            sa.String(length=32),
            nullable=False,
            comment="历史事件类型：ENQUEUED/OFFERED/ACCEPTED/REJECTED/RELEASED/TRANSFERRED/RECLAIMED_TIMEOUT/CANCELLED。",
        ),
        sa.Column(
            "from_status",
            sa.String(length=32),
            nullable=True,
            comment="变迁前状态。",
        ),
        sa.Column(
            "to_status",
            sa.String(length=32),
            nullable=True,
            comment="变迁后状态。",
        ),
        sa.Column(
            "target_agent_subject_id",
            sa.String(length=64),
            sa.ForeignKey("app.subject.subject_id", ondelete="RESTRICT"),
            nullable=True,
            comment="涉及的目标坐席主体编号（派单或转交目标）。",
        ),
        sa.Column(
            "reason",
            sa.String(length=200),
            nullable=False,
            comment="本次操作或系统回收的原因说明。",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
            comment="历史事件追加时间。",
        ),
        sa.CheckConstraint(
            "event_type IN ('ENQUEUED', 'OFFERED', 'ACCEPTED', 'REJECTED', "
            "'RELEASED', 'TRANSFERRED', 'RECLAIMED_TIMEOUT', 'CANCELLED')",
            name=op.f("ck_dispatch_history_event_type"),
        ),
        schema="app",
        comment="不可变派单流转历史；追加写不覆盖。",
    )
    op.create_index(
        "ix_dispatch_history_conv_created",
        "dispatch_history_event",
        ["conversation_id", "created_at"],
        schema="app",
    )

def downgrade() -> None:
    op.drop_index(
        "ix_dispatch_history_conv_created",
        table_name="dispatch_history_event",
        schema="app",
    )
    op.drop_table("dispatch_history_event", schema="app")
    op.drop_index(
        "uq_dispatch_assignment_single_active",
        table_name="dispatch_assignment",
        schema="app",
    )
    op.drop_index(
        "ix_dispatch_assignment_offer_expiry",
        table_name="dispatch_assignment",
        schema="app",
    )
    op.drop_index(
        "ix_dispatch_assignment_agent_status",
        table_name="dispatch_assignment",
        schema="app",
    )
    op.drop_table("dispatch_assignment", schema="app")
    op.drop_index(
        "uq_dispatch_queue_open_conversation",
        table_name="dispatch_queue_item",
        schema="app",
    )
    op.drop_index("ix_dispatch_queue_fifo", table_name="dispatch_queue_item", schema="app")
    op.drop_table("dispatch_queue_item", schema="app")
    op.drop_table("agent_profile", schema="app")
