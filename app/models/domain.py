"""Modele ORM (SQLAlchemy) tabel bazy danych."""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID as PyUUID
from uuid import uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from app.database import Base
from app.resources.constants import ALLOWED_LOGO_CONTENT_TYPES, MAX_LOGO_BYTES


class UserRole(StrEnum):
    """Rola użytkownika w serwisie."""

    CANDIDATE = "candidate"
    EMPLOYER = "employer"
    ADMIN = "admin"


class WorkMode(StrEnum):
    """Tryb pracy w ofercie."""

    REMOTE = "remote"
    HYBRID = "hybrid"
    OFFICE = "office"


class ContractType(StrEnum):
    """Rodzaj umowy w ofercie."""

    UOP = "uop"
    B2B = "b2b"
    ZLECENIE = "zlecenie"


class SalaryPeriod(StrEnum):
    """Okres, którego dotyczą widełki wynagrodzenia."""

    HOUR = "hour"
    MONTH = "month"
    YEAR = "year"


class JobOfferStatus(StrEnum):
    """Stan oferty pracy."""

    DRAFT = "draft"
    ACTIVE = "active"
    CLOSED = "closed"


class ApplicationStatus(StrEnum):
    """Stan aplikacji kandydata na ofertę."""

    SUBMITTED = "submitted"
    IN_REVIEW = "in_review"
    REJECTED = "rejected"
    ACCEPTED = "accepted"


class ApplicationQuestionType(StrEnum):
    """Rodzaj pytania w formularzu aplikacyjnym oferty."""

    SHORT_TEXT = "short_text"
    LONG_TEXT = "long_text"
    NUMBER = "number"
    BOOLEAN = "boolean"
    SINGLE_CHOICE = "single_choice"
    MULTI_CHOICE = "multi_choice"


class CompanyApprovalStatus(StrEnum):
    """Decyzja admina w sprawie firmy; tylko zatwierdzona może publikować oferty."""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class AdminActionKind(StrEnum):
    """Rodzaj działania admina zapisywanego w historii (``AdminActionEntity``)."""

    BLOCK_USER = "block_user"
    UNBLOCK_USER = "unblock_user"
    APPROVE_COMPANY = "approve_company"
    REJECT_COMPANY = "reject_company"


class OutboxKind(StrEnum):
    """Co trzeba zsynchronizować (zob. ``app.workers.outbox_worker``)."""

    OFFER = "offer"
    CV = "cv"
    CV_FILE = "cv_file"
    COMPANY = "company"
    CANDIDATE = "candidate"
    PASSWORD_RESET_EMAIL = "password_reset_email"
    EMAIL_VERIFICATION = "email_verification"
    ACCOUNT_EXISTS_EMAIL = "account_exists_email"
    COMPANY_DECISION_EMAIL = "company_decision_email"
    APPLICATION_MATCH = "application_match"


def _enum_column(enum_cls: type[StrEnum], name: str) -> Enum:
    """Typ kolumny dla ``StrEnum``: w bazie ``VARCHAR`` z ograniczeniem ``CHECK``.

    W bazie zapisywane są wartości (np. ``"in_review"``), a nie nazwy członków
    enuma. Brak natywnego typu ``ENUM`` w Postgresie ułatwia dodawanie wartości.
    """
    return Enum(
        enum_cls,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=32,
        values_callable=lambda cls: [member.value for member in cls],
    )


class UserEntity(Base):
    """Konto użytkownika; ``id`` odpowiada ``user_uuid`` w module AI."""

    __tablename__ = "users"

    id: Mapped[PyUUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    # Zapisywany małymi literami (zob. ``normalize_email``), więc unikalność
    # nie zależy od wielkości liter.
    email: Mapped[str] = mapped_column(String(320), nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(String, nullable=False)
    # Rośnie przy każdej zmianie hasła; tokeny z inną wersją są nieważne.
    token_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    role: Mapped[UserRole] = mapped_column(_enum_column(UserRole, "user_role"), nullable=False)
    # ``None``: adres niepotwierdzony linkiem z maila.
    email_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    is_blocked: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    candidate_profile: Mapped["CandidateProfileEntity | None"] = relationship(
        "CandidateProfileEntity",
        back_populates="user",
        uselist=False,
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    company: Mapped["CompanyEntity | None"] = relationship(
        "CompanyEntity",
        back_populates="owner",
        uselist=False,
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    cv_file_list: Mapped[list["CVFileEntity"]] = relationship(
        "CVFileEntity",
        back_populates="candidate",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    application_list: Mapped[list["ApplicationEntity"]] = relationship(
        "ApplicationEntity",
        back_populates="candidate",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    @validates("email")
    def normalize_email(self, key: str, value: str) -> str:
        """Zapisuje e-mail bez białych znaków na brzegach i małymi literami."""
        return value.strip().lower()

    def __repr__(self):
        return f"<UserEntity(id={self.id}, email='{self.email}', role='{self.role}')>"


class CandidateProfileEntity(Base):
    """Profil kandydata, w relacji 1:1 z ``users`` (klucz główny to ``user_id``)."""

    __tablename__ = "candidate_profiles"

    user_id: Mapped[PyUUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    first_name: Mapped[str] = mapped_column(String(100), nullable=False)
    last_name: Mapped[str] = mapped_column(String(100), nullable=False)
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    preferred_city: Mapped[str | None] = mapped_column(String(100), nullable=True)

    user: Mapped["UserEntity"] = relationship("UserEntity", back_populates="candidate_profile")

    def __repr__(self):
        return (
            f"<CandidateProfileEntity(user_id={self.user_id}, "
            f"name='{self.first_name} {self.last_name}')>"
        )


class CVFileEntity(Base):
    """Plik CV kandydata; ``id`` odpowiada ``file_uuid`` w module AI.

    Sam plik leży w SeaweedFS (``app.clients.storage``) pod kluczem ``storage_path``,
    w bazie są tylko metadane.
    Wiersz powstaje dopiero po udanym ``/save`` w module AI (szkic istnieje tylko tam).
    Indeks częściowy ``uq_cv_files_one_active_per_candidate`` gwarantuje, że
    kandydat ma najwyżej jedno aktywne CV.
    """

    __tablename__ = "cv_files"
    __table_args__ = (
        Index(
            "uq_cv_files_one_active_per_candidate",
            "candidate_id",
            unique=True,
            postgresql_where=text("is_active"),
        ),
    )

    id: Mapped[PyUUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    candidate_id: Mapped[PyUUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    storage_path: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # Moment wyrażenia zgody z art. 22¹a Kodeksu pracy na przetwarzanie danych z CV.
    consent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    candidate: Mapped["UserEntity"] = relationship("UserEntity", back_populates="cv_file_list")

    def __repr__(self):
        return f"<CVFileEntity(id={self.id}, filename='{self.filename}')>"


class CompanyEntity(Base):
    """Firma pracodawcy; ``id`` odpowiada ``company_uuid`` w module AI.

    Każdy pracodawca ma najwyżej jedną firmę (``owner_user_id`` jest unikalne).
    ``contact_email`` jest wymagany przez obowiązek informacyjny RODO (art. 13).

    Logo jest zapisane w bazie (``BYTEA``) razem z typem MIME. Kolumna ``logo`` jest
    ładowana leniwie (``deferred``), żeby zwykłe zapytania o firmy nie ciągnęły
    obrazków. W trybie asynchronicznym trzeba ją wczytać jawnie, np.
    ``select(CompanyEntity).options(undefer(CompanyEntity.logo))``; samo odwołanie
    do ``company.logo`` bez tego rzuci błąd ``MissingGreenlet``.
    """

    __tablename__ = "companies"
    __table_args__ = (
        CheckConstraint(
            "(logo IS NULL) = (logo_content_type IS NULL)", name="ck_companies_logo_with_type"
        ),
        CheckConstraint(f"octet_length(logo) <= {MAX_LOGO_BYTES}", name="ck_companies_logo_size"),
        CheckConstraint(
            "logo_content_type IN ("
            + ", ".join(f"'{content_type}'" for content_type in ALLOWED_LOGO_CONTENT_TYPES)
            + ")",
            name="ck_companies_logo_content_type",
        ),
    )

    id: Mapped[PyUUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    owner_user_id: Mapped[PyUUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    contact_email: Mapped[str] = mapped_column(String(320), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    logo: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True, deferred=True)
    logo_content_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    nip: Mapped[str | None] = mapped_column(String(10), nullable=True)

    approval_status: Mapped[CompanyApprovalStatus] = mapped_column(
        _enum_column(CompanyApprovalStatus, "company_approval_status"),
        nullable=False,
        default=CompanyApprovalStatus.PENDING,
        server_default=CompanyApprovalStatus.PENDING.value,
    )
    # Ostatnia decyzja; kto ją podjął, jest w ``admin_actions``.
    approval_decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Widoczny dla pracodawcy, tylko przy statusie ``rejected``.
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    owner: Mapped["UserEntity"] = relationship("UserEntity", back_populates="company")
    offer_list: Mapped[list["JobOfferEntity"]] = relationship(
        "JobOfferEntity",
        back_populates="company",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    @validates("contact_email")
    def normalize_contact_email(self, key: str, value: str) -> str:
        """Zapisuje e-mail kontaktowy bez białych znaków na brzegach i małymi literami."""
        return value.strip().lower()

    @property
    def has_logo(self) -> bool:
        """Czy firma ma logo; sprawdzane po typie MIME, bez wczytywania obrazka."""
        return self.logo_content_type is not None

    def __repr__(self):
        return f"<CompanyEntity(id={self.id}, name='{self.name}')>"


class JobOfferEntity(Base):
    """Oferta pracy firmy; ``id`` odpowiada ``offer_uuid`` w module AI.

    Widełki wynagrodzenia są wymagane (art. 18³ca Kodeksu pracy). ``city`` może
    być puste tylko dla ofert zdalnych. Oferta jest widoczna dla kandydatów, gdy ma
    status ``active`` i ``active_from <= teraz < expires_at``.
    """

    __tablename__ = "job_offers"
    __table_args__ = (
        CheckConstraint("salary_min >= 0", name="ck_job_offers_salary_min_non_negative"),
        CheckConstraint("salary_min <= salary_max", name="ck_job_offers_salary_range"),
        CheckConstraint(
            "city IS NOT NULL OR work_mode = 'remote'", name="ck_job_offers_city_required"
        ),
        CheckConstraint("active_from < expires_at", name="ck_job_offers_active_period"),
        Index("ix_job_offers_status_expires_at", "status", "expires_at"),
    )

    id: Mapped[PyUUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[PyUUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("companies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)

    work_mode: Mapped[WorkMode] = mapped_column(_enum_column(WorkMode, "work_mode"), nullable=False)
    city: Mapped[str | None] = mapped_column(String(100), nullable=True)
    contract_type: Mapped[ContractType] = mapped_column(
        _enum_column(ContractType, "contract_type"), nullable=False
    )

    salary_min: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    salary_max: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    salary_currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default="PLN", server_default="PLN"
    )
    salary_period: Mapped[SalaryPeriod] = mapped_column(
        _enum_column(SalaryPeriod, "salary_period"), nullable=False
    )

    status: Mapped[JobOfferStatus] = mapped_column(
        _enum_column(JobOfferStatus, "job_offer_status"),
        nullable=False,
        default=JobOfferStatus.DRAFT,
        server_default=JobOfferStatus.DRAFT.value,
    )
    # Początek publikacji; domyślnie moment zapisu oferty.
    active_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Dodatkowe pytania formularza aplikacyjnego definiowane przez pracodawcę
    # (lista ``ApplicationQuestion``).
    application_form: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    company: Mapped["CompanyEntity"] = relationship("CompanyEntity", back_populates="offer_list")
    application_list: Mapped[list["ApplicationEntity"]] = relationship(
        "ApplicationEntity",
        back_populates="offer",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    def __repr__(self):
        return f"<JobOfferEntity(id={self.id}, title='{self.title}')>"


class ApplicationEntity(Base):
    """Aplikacja kandydata na ofertę.

    Kandydat może zaaplikować na daną ofertę tylko raz (FR-15). ``cv_file_id``
    wskazuje CV wysłane z aplikacją, a ``match_score`` to wynik dopasowania
    z modułu AI, policzony w tle zaraz po aplikowaniu i potem już niezmieniany.
    """

    __tablename__ = "applications"
    __table_args__ = (
        UniqueConstraint("offer_id", "candidate_id", name="uq_applications_offer_candidate"),
    )

    id: Mapped[PyUUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    offer_id: Mapped[PyUUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("job_offers.id", ondelete="CASCADE"), nullable=False
    )
    candidate_id: Mapped[PyUUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Bez ``ondelete`` (NO ACTION): CV wysłanego z aplikacją nie można usunąć, dopóki
    # aplikacja istnieje, ale usunięcie użytkownika (kaskada na CV i aplikacje
    # naraz) przechodzi, bo NO ACTION jest sprawdzane dopiero na końcu instrukcji.
    cv_file_id: Mapped[PyUUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("cv_files.id"), nullable=False
    )

    status: Mapped[ApplicationStatus] = mapped_column(
        _enum_column(ApplicationStatus, "application_status"),
        nullable=False,
        default=ApplicationStatus.SUBMITTED,
        server_default=ApplicationStatus.SUBMITTED.value,
    )
    # Odpowiedzi razem z treścią pytań z chwili aplikowania (lista ``ApplicationAnswer``),
    # więc późniejsza zmiana ``JobOfferEntity.application_form`` ich nie zmienia.
    answers: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB, nullable=True)
    # ``None``, dopóki outbox nie pobierze wyniku (albo gdy CV nie da się ocenić).
    match_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Uzasadnienie wyniku (``ApplicationMatch``).
    match_details: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    applied_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    status_changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    offer: Mapped["JobOfferEntity"] = relationship(
        "JobOfferEntity", back_populates="application_list"
    )
    candidate: Mapped["UserEntity"] = relationship("UserEntity", back_populates="application_list")
    cv_file: Mapped["CVFileEntity"] = relationship("CVFileEntity")

    def __repr__(self):
        return (
            f"<ApplicationEntity(id={self.id}, offer_id={self.offer_id}, status='{self.status}')>"
        )


class OutboxEntity(Base):
    """Rekord czekający na synchronizację z modułem AI lub magazynem albo mail do wysłania.

    Wpis powstaje w tej samej transakcji co zmiana w bazie, a znika po udanej wysyłce
    (zob. ``app.services.outbox``). Bez kluczy obcych, bo musi przetrwać usunięcie
    rekordu, którego dotyczy.
    """

    __tablename__ = "outbox"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[OutboxKind] = mapped_column(
        _enum_column(OutboxKind, "outbox_kind"), nullable=False
    )
    entity_id: Mapped[PyUUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    # Firma albo kandydat; dla wpisów o samej firmie i kandydacie to samo co ``entity_id``.
    owner_id: Mapped[PyUUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # Najwcześniejszy moment (kolejnej) próby.
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    def __repr__(self):
        return f"<OutboxEntity(id={self.id}, kind='{self.kind}', entity_id={self.entity_id})>"


class AdminActionEntity(Base):
    """Wpis historii działań adminów: kto, wobec kogo, co i dlaczego zrobił.

    Powstaje w tej samej transakcji co zmiana. Bez kluczy obcych, żeby historia przetrwała
    usunięcie konta; zostaje wtedy samo ``id``, bez adresu e-mail.
    """

    __tablename__ = "admin_actions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    action: Mapped[AdminActionKind] = mapped_column(
        _enum_column(AdminActionKind, "admin_action_kind"), nullable=False
    )
    admin_id: Mapped[PyUUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    # Konto, którego dotyczy działanie; przy decyzji o firmie konto jej właściciela.
    user_id: Mapped[PyUUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Dane firmy z chwili decyzji, bo później mogą się zmienić.
    company_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    company_nip: Mapped[str | None] = mapped_column(String(10), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    def __repr__(self):
        return f"<AdminActionEntity(id={self.id}, action='{self.action}', user_id={self.user_id})>"
