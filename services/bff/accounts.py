"""客户账号生命周期服务：自助注册、资料匹配、核验激活与密码变更。"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from services.bff.errors import AppError
from services.bff.infrastructure.idempotency import PostgresIdempotencyExecutor
from services.bff.infrastructure.models import (
    AccountVerificationModel,
    SubjectCustomerBindingModel,
    SubjectModel,
    SubjectRoleModel,
)
from services.bff.security import AuthPrincipal, ScryptPasswordService, validate_password_strength
from services.customer_data.infrastructure.models import CustomerModel
from shared.contracts.account import (
    AccountProfileResponse,
    AccountStatus,
    AccountVerificationRequest,
    AccountVerificationResponse,
    ChangePasswordRequest,
    ChangePasswordResponse,
    CustomerRegistrationRequest,
    CustomerRegistrationResponse,
    VerificationPurpose,
)

_VERIFICATION_TTL = timedelta(minutes=15)
_MAX_VERIFICATION_ATTEMPTS = 5
_ANONYMOUS_REGISTER_SUBJECT = "anonymous:customer_register"
_ANONYMOUS_VERIFY_SUBJECT = "anonymous:customer_verify"


class _VerificationCodeMismatchError(Exception):
    """先回滚幂等事务并释放行锁，再用独立事务累计验证码失败次数。"""


def _hash_verification_code(code: str, salt: str) -> str:
    return hashlib.sha256(f"{salt}:{code}".encode()).hexdigest()


def _generate_mock_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


class CustomerAccountService:
    """管理注册与激活；客户资料编号始终由服务端匹配，不信任浏览器自报值。"""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        passwords: ScryptPasswordService,
        idempotency: PostgresIdempotencyExecutor,
        *,
        app_env: str = "development",
    ) -> None:
        self._session_factory = session_factory
        self._passwords = passwords
        self._idempotency = idempotency
        self._app_env = app_env

    async def register_customer(
        self,
        payload: CustomerRegistrationRequest,
        *,
        idempotency_key: str,
    ) -> tuple[CustomerRegistrationResponse, bool]:
        """幂等创建待核验账号，并按显示名称与联系方式后四位匹配唯一客户。"""

        username = payload.username.strip()
        display_name = payload.display_name.strip()
        contact_last4 = payload.contact_last4.strip()
        raw_password = payload.password.get_secret_value()
        validate_password_strength(raw_password)

        async def mutation(session: AsyncSession) -> dict[str, object]:
            now = datetime.now(UTC)
            existing_subject = await session.scalar(
                select(SubjectModel).where(func.lower(SubjectModel.username) == username.lower())
            )
            if existing_subject is not None:
                raise AppError(
                    code="ACCOUNT_USERNAME_TAKEN",
                    message="该用户名已被注册",
                    status_code=409,
                )

            matched_customers = tuple(
                (
                    await session.scalars(
                        select(CustomerModel)
                        .where(
                            CustomerModel.display_name == display_name,
                            CustomerModel.contact_last4 == contact_last4,
                            CustomerModel.active.is_(True),
                        )
                        .with_for_update()
                    )
                ).all()
            )
            if not matched_customers:
                raise AppError(
                    code="CUSTOMER_PROFILE_NOT_MATCHED",
                    message="未匹配到有效客户资料，请核对名称与联系方式后四位",
                    status_code=404,
                )
            if len(matched_customers) > 1:
                raise AppError(
                    code="CUSTOMER_PROFILE_AMBIGUOUS",
                    message="匹配到多条客户资料，请联系人工客服核验",
                    status_code=409,
                )
            customer = matched_customers[0]

            existing_binding = await session.scalar(
                select(SubjectCustomerBindingModel)
                .join(
                    SubjectModel,
                    SubjectModel.subject_id == SubjectCustomerBindingModel.subject_id,
                )
                .where(
                    SubjectCustomerBindingModel.customer_id == customer.customer_id,
                    SubjectCustomerBindingModel.relationship == "SELF",
                    SubjectModel.status != AccountStatus.DISABLED.value,
                )
            )
            if existing_binding is not None:
                raise AppError(
                    code="CUSTOMER_ALREADY_BOUND",
                    message="该客户资料已绑定其他登录账号",
                    status_code=409,
                )

            subject_id = f"subject_cust_{uuid4().hex[:16]}"
            verification_id = f"verify_{uuid4().hex[:16]}"
            code = _generate_mock_code()
            code_salt = secrets.token_hex(16)
            expires_at = now + _VERIFICATION_TTL

            session.add(
                SubjectModel(
                    subject_id=subject_id,
                    subject_type="CUSTOMER",
                    username=username,
                    password_hash=self._passwords.hash_password(raw_password),
                    status=AccountStatus.PENDING_VERIFICATION.value,
                    failed_login_count=0,
                )
            )
            await session.flush()
            session.add(SubjectRoleModel(subject_id=subject_id, role_code="CUSTOMER"))
            session.add(
                SubjectCustomerBindingModel(
                    binding_id=f"binding_self_{uuid4().hex[:16]}",
                    subject_id=subject_id,
                    customer_id=customer.customer_id,
                    relationship="SELF",
                    active=False,
                )
            )
            session.add(
                AccountVerificationModel(
                    verification_id=verification_id,
                    subject_id=subject_id,
                    purpose=VerificationPurpose.REGISTER_ACTIVATE.value,
                    code_salt=code_salt,
                    code_hash=_hash_verification_code(code, code_salt),
                    attempt_count=0,
                    max_attempts=_MAX_VERIFICATION_ATTEMPTS,
                    expires_at=expires_at,
                )
            )

            expose_mock_code = self._app_env.lower() not in {"prod", "production"}
            response = CustomerRegistrationResponse(
                subject_id=subject_id,
                username=username,
                status=AccountStatus.PENDING_VERIFICATION,
                verification_id=verification_id,
                verification_expires_at=expires_at,
                mock_verification_code=code if expose_mock_code else None,
            )
            return response.model_dump(mode="json")

        result = await self._idempotency.execute(
            subject_id=_ANONYMOUS_REGISTER_SUBJECT,
            operation="AUTH_REGISTER_CUSTOMER",
            idempotency_key=idempotency_key,
            request_payload={
                "username": username.lower(),
                "display_name": display_name,
                "contact_last4": contact_last4,
            },
            response_status=201,
            mutation=mutation,
        )
        return CustomerRegistrationResponse.model_validate(result.response_body), result.replayed

    async def verify_registration(
        self,
        payload: AccountVerificationRequest,
        *,
        idempotency_key: str,
    ) -> tuple[AccountVerificationResponse, bool]:
        """校验验证码，并在同一事务内激活账号及客户绑定。"""

        username = payload.username.strip()
        verification_id = payload.verification_id.strip()
        submitted_code = payload.verification_code.get_secret_value().strip()

        async def mutation(session: AsyncSession) -> dict[str, object]:
            now = datetime.now(UTC)
            subject = await session.scalar(
                select(SubjectModel)
                .where(func.lower(SubjectModel.username) == username.lower())
                .with_for_update()
            )
            if subject is None:
                raise AppError(
                    code="ACCOUNT_VERIFICATION_INVALID",
                    message="核验信息无效或已过期",
                    status_code=400,
                )
            record = await session.scalar(
                select(AccountVerificationModel)
                .where(
                    AccountVerificationModel.verification_id == verification_id,
                    AccountVerificationModel.subject_id == subject.subject_id,
                    AccountVerificationModel.purpose == VerificationPurpose.REGISTER_ACTIVATE.value,
                )
                .with_for_update()
            )
            if record is None:
                raise AppError(
                    code="ACCOUNT_VERIFICATION_INVALID",
                    message="核验信息无效或已过期",
                    status_code=400,
                )
            if record.verified_at is not None or subject.status == AccountStatus.ACTIVE.value:
                raise AppError(
                    code="ACCOUNT_ALREADY_VERIFIED",
                    message="该账号已完成核验，请直接登录",
                    status_code=409,
                )
            if subject.status != AccountStatus.PENDING_VERIFICATION.value:
                raise AppError(
                    code="ACCOUNT_STATUS_INVALID",
                    message="当前账号状态不允许执行注册激活",
                    status_code=409,
                )
            if record.expires_at <= now:
                raise AppError(
                    code="ACCOUNT_VERIFICATION_EXPIRED",
                    message="验证码已过期，请重新注册",
                    status_code=410,
                )
            if record.attempt_count >= record.max_attempts:
                raise AppError(
                    code="ACCOUNT_VERIFICATION_ATTEMPTS_EXCEEDED",
                    message="验证码错误次数过多，本次核验已失效",
                    status_code=429,
                )
            if not hmac.compare_digest(
                _hash_verification_code(submitted_code, record.code_salt), record.code_hash
            ):
                raise _VerificationCodeMismatchError()

            binding = await session.scalar(
                select(SubjectCustomerBindingModel)
                .where(
                    SubjectCustomerBindingModel.subject_id == subject.subject_id,
                    SubjectCustomerBindingModel.relationship == "SELF",
                )
                .with_for_update()
            )
            if binding is None:
                raise AppError(
                    code="CUSTOMER_BINDING_MISSING",
                    message="账号缺少关联客户绑定记录",
                    status_code=409,
                )

            record.verified_at = now
            subject.status = AccountStatus.ACTIVE.value
            subject.verified_at = now
            subject.failed_login_count = 0
            subject.locked_until = None
            binding.active = True
            response = AccountVerificationResponse(
                subject_id=subject.subject_id,
                username=subject.username,
                status=AccountStatus.ACTIVE,
                verified_at=now,
                bound_customer_id=binding.customer_id,
            )
            return response.model_dump(mode="json")

        try:
            result = await self._idempotency.execute(
                subject_id=_ANONYMOUS_VERIFY_SUBJECT,
                operation="AUTH_VERIFY_CUSTOMER",
                idempotency_key=idempotency_key,
                request_payload={
                    "username": username.lower(),
                    "verification_id": verification_id,
                },
                response_status=200,
                mutation=mutation,
            )
        except _VerificationCodeMismatchError as error:
            await self._increment_verification_attempts(verification_id)
            raise AppError(
                code="ACCOUNT_VERIFICATION_CODE_MISMATCH",
                message="验证码不正确，请检查后重试",
                status_code=400,
            ) from error
        return AccountVerificationResponse.model_validate(result.response_body), result.replayed

    async def _increment_verification_attempts(self, verification_id: str) -> None:
        async with self._session_factory() as session, session.begin():
            await session.execute(
                update(AccountVerificationModel)
                .where(AccountVerificationModel.verification_id == verification_id)
                .values(attempt_count=AccountVerificationModel.attempt_count + 1)
            )

    async def get_profile(self, principal: AuthPrincipal) -> AccountProfileResponse:
        """读取当前账号信息，绝不泄露密码摘要。"""

        async with self._session_factory() as session:
            subject = await session.get(SubjectModel, principal.subject_id)
            if subject is None:
                raise AppError(code="SUBJECT_NOT_FOUND", message="账号不存在", status_code=404)
            roles = tuple(
                (
                    await session.scalars(
                        select(SubjectRoleModel.role_code)
                        .where(SubjectRoleModel.subject_id == subject.subject_id)
                        .order_by(SubjectRoleModel.role_code)
                    )
                ).all()
            )
            now = datetime.now(UTC)
            customer_ids = tuple(
                (
                    await session.scalars(
                        select(SubjectCustomerBindingModel.customer_id)
                        .where(
                            SubjectCustomerBindingModel.subject_id == subject.subject_id,
                            SubjectCustomerBindingModel.active.is_(True),
                            (
                                SubjectCustomerBindingModel.expires_at.is_(None)
                                | (SubjectCustomerBindingModel.expires_at > now)
                            ),
                        )
                        .distinct()
                        .order_by(SubjectCustomerBindingModel.customer_id)
                    )
                ).all()
            )
            return AccountProfileResponse(
                subject_id=subject.subject_id,
                subject_type=subject.subject_type,
                username=subject.username,
                status=AccountStatus(subject.status),
                roles=roles,
                verified_at=subject.verified_at,
                locked_until=subject.locked_until,
                failed_login_count=subject.failed_login_count,
                bound_customer_ids=customer_ids,
            )

    async def change_password(
        self,
        principal: AuthPrincipal,
        payload: ChangePasswordRequest,
    ) -> ChangePasswordResponse:
        """核验当前密码和新密码强度后更新密码摘要。"""

        current_password = payload.current_password.get_secret_value()
        new_password = payload.new_password.get_secret_value()
        validate_password_strength(new_password)
        if current_password == new_password:
            raise AppError(
                code="PASSWORD_UNCHANGED",
                message="新密码不能与当前密码相同",
                status_code=400,
            )
        now = datetime.now(UTC)
        async with self._session_factory() as session, session.begin():
            subject = await session.scalar(
                select(SubjectModel)
                .where(SubjectModel.subject_id == principal.subject_id)
                .with_for_update()
            )
            if subject is None or subject.password_hash is None:
                raise AppError(code="SUBJECT_NOT_FOUND", message="账号不存在", status_code=404)
            if not self._passwords.verify_password(current_password, subject.password_hash):
                raise AppError(
                    code="AUTH_CURRENT_PASSWORD_INVALID",
                    message="当前密码不正确",
                    status_code=400,
                )
            subject.password_hash = self._passwords.hash_password(new_password)
            subject.updated_at = now
            return ChangePasswordResponse(subject_id=subject.subject_id, updated_at=now)
