"""Schematy Pydantic żądań i odpowiedzi API."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    EmailStr,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    StringConstraints,
    model_validator,
)

from app.models.domain import (
    AdminActionKind,
    ApplicationQuestionType,
    ApplicationStatus,
    CompanyApprovalStatus,
    ContractType,
    JobOfferStatus,
    OutboxKind,
    SalaryPeriod,
    UserRole,
    WorkMode,
)
from app.resources.constants import (
    ADMIN_REASON_MAX_LENGTH,
    ADMIN_SEARCH_MAX_LENGTH,
    APPLICATION_LIST_DEFAULT_LIMIT,
    APPLICATION_LIST_MAX_LIMIT,
    APPLICATION_LIST_MAX_OFFSET,
    APPLICATION_MAX_OPTIONS,
    APPLICATION_MAX_QUESTIONS,
    APPLICATION_OPTION_MAX_LENGTH,
    APPLICATION_QUESTION_MAX_LENGTH,
    CANDIDATE_NAME_MAX_LENGTH,
    CITY_MAX_LENGTH,
    COMPANY_DESCRIPTION_MAX_LENGTH,
    COMPANY_NAME_MAX_LENGTH,
    CV_ATTRIBUTE_MAX_ITEMS,
    CV_ATTRIBUTE_MAX_LENGTH,
    OFFER_DESCRIPTION_MAX_LENGTH,
    OFFER_MATCHES_DEFAULT_LIMIT,
    OFFER_MATCHES_MAX_LIMIT,
    OFFER_MATCHES_MAX_OFFSET,
    OFFER_MAX_DURATION_DAYS,
    OFFER_MAX_START_DELAY_DAYS,
    OFFER_SALARY_MAX,
    OFFER_SEARCH_DEFAULT_LIMIT,
    OFFER_SEARCH_MAX_LIMIT,
    OFFER_SEARCH_MAX_OFFSET,
    OFFER_TITLE_MAX_LENGTH,
    PASSWORD_MAX_LENGTH,
    PASSWORD_MIN_LENGTH,
)
from app.services.cities import canonical_city_name

_NIP_WEIGHTS = (6, 5, 7, 2, 3, 4, 5, 6, 7)


def _validate_nip(value: str) -> str:
    """Usuwa myślniki i spacje z NIP-u i sprawdza jego cyfrę kontrolną.

    Raises:
        ValueError: gdy NIP nie ma 10 cyfr lub cyfra kontrolna się nie zgadza.
    """
    nip = value.replace("-", "").replace(" ", "")
    if len(nip) != 10 or not nip.isdigit():
        raise ValueError("NIP must consist of 10 digits")

    checksum = sum(int(digit) * weight for digit, weight in zip(nip, _NIP_WEIGHTS)) % 11
    if checksum != int(nip[9]):
        raise ValueError("Invalid NIP checksum")

    return nip


Password = Annotated[str, Field(min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH)]
Name = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=CANDIDATE_NAME_MAX_LENGTH),
]
Nip = Annotated[str, AfterValidator(_validate_nip)]
CompanyName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=COMPANY_NAME_MAX_LENGTH)
]
# Miasto z listy miast w Polsce (``app.services.cities``), zapisywane w oficjalnej pisowni.
PolishCity = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=CITY_MAX_LENGTH),
    AfterValidator(canonical_city_name),
]
# Atrybut CV albo oferty z modułu AI (kategoria, skill, doświadczenie).
AIAttribute = Annotated[str, StringConstraints(max_length=CV_ATTRIBUTE_MAX_LENGTH)]
OfferTitle = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=OFFER_TITLE_MAX_LENGTH)
]
OfferDescription = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=OFFER_DESCRIPTION_MAX_LENGTH),
]
Salary = Annotated[Decimal, Field(ge=0, le=OFFER_SALARY_MAX, decimal_places=2)]
CompanyDescription = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=COMPANY_DESCRIPTION_MAX_LENGTH
    ),
]


class CandidateRegisterRequest(BaseModel):
    """Dane do założenia konta kandydata.

    Telefon i preferowane miasto nie są podawane przy rejestracji, tylko później w profilu.
    """

    email: EmailStr
    password: Password
    first_name: Name
    last_name: Name


class EmployerRegisterRequest(BaseModel):
    """Dane do założenia konta pracodawcy wraz z jego firmą.

    Miasto i opis firmy nie są podawane przy rejestracji, tylko później w profilu firmy.
    """

    email: EmailStr
    password: Password
    company_name: CompanyName
    # Wymagane przez obowiązek informacyjny RODO (art. 13).
    contact_email: EmailStr
    nip: Nip | None = None


class UserResponse(BaseModel):
    """Podstawowe dane konta, bez hasha hasła."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    role: UserRole
    # ``None``: trzeba potwierdzić adres linkiem z maila, żeby dodawać CV i oferty.
    email_verified_at: datetime | None
    created_at: datetime


class LoginRequest(BaseModel):
    """Dane logowania."""

    email: EmailStr
    # Bez minimalnej długości: przy logowaniu wystarczy, że hasło się nie zgadza.
    password: Annotated[str, Field(max_length=PASSWORD_MAX_LENGTH)]


class TokenResponse(BaseModel):
    """Token dostępu zwracany po zalogowaniu; wysyłany potem jako ``Authorization: Bearer``."""

    access_token: str
    token_type: str = "bearer"


class PasswordChangeRequest(BaseModel):
    """Zmiana hasła potwierdzona obecnym."""

    current_password: Annotated[str, Field(max_length=PASSWORD_MAX_LENGTH)]
    new_password: Password


class ForgotPasswordRequest(BaseModel):
    """Prośba o link do resetu hasła."""

    email: EmailStr


class ResetPasswordRequest(BaseModel):
    """Nowe hasło z tokenem z linku w mailu."""

    token: Annotated[str, Field(max_length=1000)]
    new_password: Password


class VerifyEmailRequest(BaseModel):
    """Token z linku potwierdzającego e-mail."""

    token: Annotated[str, Field(max_length=2000)]


class DeleteAccountRequest(BaseModel):
    """Potwierdzenie usunięcia konta aktualnym hasłem."""

    password: Annotated[str, Field(max_length=PASSWORD_MAX_LENGTH)]


class CompanyResponse(BaseModel):
    """Profil firmy pracodawcy. Samo logo pobiera się osobno (``GET .../logo``)."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    contact_email: str
    description: str | None
    nip: str | None
    has_logo: bool
    # Oferty można dodawać dopiero po zatwierdzeniu (``approved``) przez admina.
    approval_status: CompanyApprovalStatus
    rejection_reason: str | None


class CompanyUpdateRequest(BaseModel):
    """Częściowa zmiana profilu firmy.

    Pominięte pola zostają bez zmian. ``null`` czyści ``description`` i ``nip``;
    ``name`` i ``contact_email`` są wymagane, więc nie da się ich wyczyścić.
    ``name`` i ``nip`` można zmienić tylko przed zatwierdzeniem firmy przez admina.
    """

    name: CompanyName | None = None
    contact_email: EmailStr | None = None
    description: CompanyDescription | None = None
    nip: Nip | None = None

    @model_validator(mode="after")
    def _required_fields_not_null(self) -> "CompanyUpdateRequest":
        for field in ("name", "contact_email"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class CandidateProfileResponse(BaseModel):
    """Profil kandydata."""

    model_config = ConfigDict(from_attributes=True)

    first_name: str
    last_name: str
    phone: str | None
    preferred_city: str | None


class CandidateProfileUpdateRequest(BaseModel):
    """Częściowa zmiana profilu kandydata.

    Pominięte pola zostają bez zmian. ``null`` czyści ``preferred_city``;
    imienia i nazwiska nie da się wyczyścić. Miasto musi być z listy miast w Polsce
    (``GET /api/constants/cities``), wielkość liter nie ma znaczenia.
    """

    first_name: Name | None = None
    last_name: Name | None = None
    preferred_city: PolishCity | None = None

    @model_validator(mode="after")
    def _required_fields_not_null(self) -> "CandidateProfileUpdateRequest":
        for field in ("first_name", "last_name"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class CityResponse(BaseModel):
    """Miasto z listy miast w Polsce."""

    model_config = ConfigDict(from_attributes=True)

    name: str
    voivodeship: str


class ConstantsResponse(BaseModel):
    """Limity i listy wartości sprawdzane przez backend (``GET /api/constants``)."""

    password_min_length: int
    password_max_length: int

    candidate_name_max_length: int
    company_name_max_length: int
    company_description_max_length: int
    max_logo_bytes: int
    allowed_logo_content_types: list[str]

    max_cv_bytes: int

    work_modes: list[WorkMode]
    contract_types: list[ContractType]
    salary_periods: list[SalaryPeriod]
    offer_title_max_length: int
    offer_description_max_length: int
    offer_salary_max: int
    offer_max_duration_days: int
    offer_max_start_delay_days: int
    offer_reopen_window_days: int

    offer_search_max_limit: int
    offer_search_max_offset: int
    city_search_max_length: int

    application_question_types: list[ApplicationQuestionType]
    application_max_questions: int
    application_question_max_length: int
    application_max_options: int
    application_option_max_length: int
    application_short_text_max_length: int
    application_long_text_max_length: int


class AttributeConstantsResponse(BaseModel):
    """Listy i limity atrybutów CV i ofert z modułu AI (``GET /api/constants/attributes``)."""

    job_categories: list[str]
    max_job_categories: int
    # Od najniższego poziomu.
    experience_levels: list[str]
    # W ofercie: skille wymagane i opcjonalne łącznie.
    max_skills: int
    max_skill_length: int


class CVDraftResponse(BaseModel):
    """Atrybuty wyciągnięte z CV przez moduł AI, do sprawdzenia i poprawy przez kandydata.

    ``file_uuid`` trzeba odesłać w ``POST /api/cvs/save``. ``experience`` jest ``None``,
    gdy moduł AI go nie rozpoznał; przy zapisie jest wymagane.
    """

    file_uuid: UUID
    filename: str
    job_categories: list[str]
    skills: list[str]
    experience: str | None


class CVSaveRequest(BaseModel):
    """Zatwierdzone (ewentualnie poprawione) atrybuty szkicu CV.

    Dozwolone kategorie i poziomy doświadczenia oraz limity skilli sprawdza moduł AI
    (zob. ``GET /constants`` w module AI).
    """

    file_uuid: UUID
    job_categories: list[AIAttribute] = Field(max_length=CV_ATTRIBUTE_MAX_ITEMS)
    skills: list[AIAttribute] = Field(max_length=CV_ATTRIBUTE_MAX_ITEMS)
    experience: AIAttribute


class CVFileResponse(BaseModel):
    """Zapisane CV kandydata (metadane pliku)."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    filename: str
    is_active: bool
    consent_at: datetime
    created_at: datetime


class CVFileListResponse(BaseModel):
    """Strona własnych CV kandydata."""

    total: int
    items: list[CVFileResponse]


def _reject_nulls(model: BaseModel, fields: tuple[str, ...]) -> None:
    """Zgłasza błąd, gdy któreś z wymaganych pól częściowej zmiany wysłano jako ``null``.

    Raises:
        ValueError: gdy pole z ``fields`` jest w żądaniu i ma wartość ``None``.
    """
    for field in fields:
        if field in model.model_fields_set and getattr(model, field) is None:
            raise ValueError(f"{field} cannot be null")


def check_active_from(active_from: datetime, now: datetime) -> None:
    """Sprawdza początek publikacji oferty: od dziś i najwyżej ``OFFER_MAX_START_DELAY_DAYS`` naprzód.

    "Dziś" jest liczone w strefie czasowej podanej w dacie, więc godzina nie ma znaczenia.

    Raises:
        ValueError: gdy data jest sprzed dzisiejszego dnia albo za daleko w przyszłości.
    """
    if active_from.date() < now.astimezone(active_from.tzinfo).date():
        raise ValueError("active_from cannot be earlier than today")
    if active_from > now + timedelta(days=OFFER_MAX_START_DELAY_DAYS):
        raise ValueError(f"active_from cannot be more than {OFFER_MAX_START_DELAY_DAYS} days ahead")


def check_publication_end(expires_at: datetime, start: datetime) -> None:
    """Sprawdza koniec publikacji: po ``start`` i najwyżej ``OFFER_MAX_DURATION_DAYS`` od niego.

    Args:
        start: Początek publikacji, ale nie wcześniejszy niż teraz.

    Raises:
        ValueError: gdy koniec nie jest po początku albo publikacja byłaby za długa.
    """
    if expires_at <= start:
        raise ValueError("expires_at must be in the future and after active_from")
    if expires_at > start + timedelta(days=OFFER_MAX_DURATION_DAYS):
        raise ValueError(
            f"expires_at cannot be more than {OFFER_MAX_DURATION_DAYS} days after active_from"
        )


class SaveStatusResponse(BaseModel):
    """Stan zapisu CV albo oferty w module AI, który zapisuje je w tle po ``/save``.

    Nie mylić ze statusem oferty (``JobOfferStatus``), który mówi, czy jest publikowana.
    """

    id: UUID
    save_status: Literal["queued", "processing", "saved", "failed"]


class CVAttributesResponse(BaseModel):
    """Atrybuty zapisanego CV z modułu AI."""

    id: UUID
    filename: str
    job_categories: list[str]
    skills: list[str]
    experience: str


class CVAttributesUpdateRequest(BaseModel):
    """Częściowa zmiana atrybutów CV; pominięte pola zostają bez zmian.

    Podanie ``skills`` zastępuje całą listę. Pól nie da się wyczyścić (``null``),
    bo CV musi mieć kategorie, skille i doświadczenie. Dozwolone wartości sprawdza
    moduł AI.
    """

    job_categories: list[AIAttribute] | None = Field(
        default=None, max_length=CV_ATTRIBUTE_MAX_ITEMS
    )
    skills: list[AIAttribute] | None = Field(default=None, max_length=CV_ATTRIBUTE_MAX_ITEMS)
    experience: AIAttribute | None = None

    @model_validator(mode="after")
    def _required_fields_not_null(self) -> "CVAttributesUpdateRequest":
        _reject_nulls(self, ("job_categories", "skills", "experience"))
        return self


_CHOICE_TYPES = (ApplicationQuestionType.SINGLE_CHOICE, ApplicationQuestionType.MULTI_CHOICE)

QuestionLabel = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=APPLICATION_QUESTION_MAX_LENGTH
    ),
]
QuestionOption = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=APPLICATION_OPTION_MAX_LENGTH
    ),
]


class ApplicationQuestion(BaseModel):
    """Pytanie w formularzu aplikacyjnym oferty.

    ``options`` podaje się tylko (i zawsze) dla pytań wyboru. ``id`` można pominąć,
    wtedy nadaje je backend; przy edycji formularza warto odesłać dotychczasowe.
    """

    id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,36}$")] = Field(
        default_factory=lambda: str(uuid4())
    )
    label: QuestionLabel
    type: ApplicationQuestionType
    required: bool = True
    options: list[QuestionOption] = Field(default=[], max_length=APPLICATION_MAX_OPTIONS)

    @model_validator(mode="after")
    def _check_options(self) -> "ApplicationQuestion":
        if self.type not in _CHOICE_TYPES:
            if self.options:
                raise ValueError("options are allowed only for choice questions")
        elif len(self.options) < 2:
            raise ValueError("choice question needs at least 2 options")
        elif len(set(self.options)) != len(self.options):
            raise ValueError("options must be unique")
        return self


def _unique_question_ids(questions: list[ApplicationQuestion]) -> list[ApplicationQuestion]:
    if len({question.id for question in questions}) != len(questions):
        raise ValueError("question ids must be unique")
    return questions


ApplicationForm = Annotated[
    list[ApplicationQuestion],
    Field(max_length=APPLICATION_MAX_QUESTIONS),
    AfterValidator(_unique_question_ids),
]
# W bazie formularz bez pytań może być ``NULL``.
StoredApplicationForm = Annotated[list[ApplicationQuestion], BeforeValidator(lambda v: v or [])]


class JobOfferCreateRequest(BaseModel):
    """Dane nowej oferty pracy (``POST /api/employer/offers/process``).

    Widełki wynagrodzenia są wymagane (art. 18³ca Kodeksu pracy). Miasto musi być
    z listy miast w Polsce (``GET /api/constants/cities``) i jest wymagane, chyba że
    praca jest zdalna.

    ``active_from`` to początek publikacji: nie wcześniej niż dziś (dzień liczony
    w strefie czasowej podanej w dacie) i najwyżej ``OFFER_MAX_START_DELAY_DAYS`` dni
    naprzód. Pominięte oznacza publikację od razu po zapisie. ``expires_at`` musi być
    w przyszłości, po ``active_from`` i najwyżej ``OFFER_MAX_DURATION_DAYS`` dni od
    początku publikacji. Daty są sprawdzane ponownie przy ``/save``.
    """

    title: OfferTitle
    description: OfferDescription
    work_mode: WorkMode
    city: PolishCity | None = None
    contract_type: ContractType
    salary_min: Salary
    salary_max: Salary
    salary_currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")] = "PLN"
    salary_period: SalaryPeriod
    active_from: AwareDatetime | None = None
    expires_at: AwareDatetime
    application_form: ApplicationForm = []

    @model_validator(mode="after")
    def _check_consistency(self) -> "JobOfferCreateRequest":
        if self.city is None and self.work_mode != WorkMode.REMOTE:
            raise ValueError("city is required unless work_mode is remote")
        if self.salary_min > self.salary_max:
            raise ValueError("salary_min cannot be greater than salary_max")

        now = datetime.now(UTC)
        start = now
        if self.active_from is not None:
            check_active_from(self.active_from, now)
            start = max(now, self.active_from)
        check_publication_end(self.expires_at, start)
        return self


class JobOfferUpdateRequest(BaseModel):
    """Częściowa zmiana oferty (``PATCH /api/employer/offers/attributes/{offer_id}``).

    Pominięte pola zostają bez zmian. ``null`` czyści tylko ``city`` (dozwolone dla
    pracy zdalnej) i ``experience`` (oferta bez wymaganego doświadczenia).
    ``skills_required`` i ``skills_optional`` zastępują całe listy danego rodzaju.
    Tytuł, opis, kategorie, skille i doświadczenie trafiają też do modułu AI.

    ``active_from`` można przesunąć tylko w ofercie, która jeszcze nie wystartowała
    (reguły jak przy dodawaniu, a obecne ``expires_at`` musi dalej pasować).
    ``expires_at`` zmienia się przez ``/extend``.

    ``application_form`` zastępuje cały formularz (``[]`` usuwa pytania). Złożone już
    aplikacje zachowują pytania, na które odpowiadał kandydat.
    """

    title: OfferTitle | None = None
    description: OfferDescription | None = None
    work_mode: WorkMode | None = None
    city: PolishCity | None = None
    contract_type: ContractType | None = None
    salary_min: Salary | None = None
    salary_max: Salary | None = None
    salary_currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")] | None = None
    salary_period: SalaryPeriod | None = None
    job_categories: list[AIAttribute] | None = Field(
        default=None, max_length=CV_ATTRIBUTE_MAX_ITEMS
    )
    skills_required: list[AIAttribute] | None = Field(
        default=None, max_length=CV_ATTRIBUTE_MAX_ITEMS
    )
    skills_optional: list[AIAttribute] | None = Field(
        default=None, max_length=CV_ATTRIBUTE_MAX_ITEMS
    )
    experience: AIAttribute | None = None
    active_from: AwareDatetime | None = None
    application_form: ApplicationForm | None = None

    @model_validator(mode="after")
    def _required_fields_not_null(self) -> "JobOfferUpdateRequest":
        _reject_nulls(
            self,
            (
                "title",
                "description",
                "work_mode",
                "contract_type",
                "salary_min",
                "salary_max",
                "salary_currency",
                "salary_period",
                "job_categories",
                "skills_required",
                "skills_optional",
                "active_from",
                "application_form",
            ),
        )
        return self


class OfferExtendRequest(BaseModel):
    """Nowa data końca publikacji oferty (``PUT /api/employer/offers/extend/{offer_id}``).

    Musi być późniejsza niż obecne ``expires_at`` i niż teraz, a najwyżej
    ``OFFER_MAX_DURATION_DAYS`` dni od początku publikacji (albo od teraz, gdy oferta
    już wystartowała).
    """

    expires_at: AwareDatetime


class JobOfferResponse(BaseModel):
    """Oferta pracy."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    company_id: UUID
    title: str
    description: str
    work_mode: WorkMode
    city: str | None
    contract_type: ContractType
    salary_min: Decimal
    salary_max: Decimal
    salary_currency: str
    salary_period: SalaryPeriod
    status: JobOfferStatus
    active_from: datetime
    expires_at: datetime
    created_at: datetime
    application_form: StoredApplicationForm


class OfferDraftResponse(BaseModel):
    """Atrybuty wyciągnięte z oferty przez moduł AI, do sprawdzenia i poprawy przez pracodawcę.

    ``offer_uuid`` trzeba odesłać w ``POST /api/employer/offers/save``. ``experience``
    jest ``None``, gdy moduł AI go nie rozpoznał albo oferta nie wymaga doświadczenia.
    """

    offer_uuid: UUID
    title: str
    job_categories: list[str]
    skills_required: list[str]
    skills_optional: list[str]
    experience: str | None


class OfferSaveRequest(BaseModel):
    """Zatwierdzone (ewentualnie poprawione) atrybuty szkicu oferty.

    Dozwolone kategorie i poziomy doświadczenia oraz limity skilli sprawdza moduł AI
    (zob. ``GET /constants`` w module AI). ``experience: null`` oznacza ofertę
    bez wymaganego doświadczenia.
    """

    offer_uuid: UUID
    job_categories: list[AIAttribute] = Field(max_length=CV_ATTRIBUTE_MAX_ITEMS)
    skills_required: list[AIAttribute] = Field(max_length=CV_ATTRIBUTE_MAX_ITEMS)
    skills_optional: list[AIAttribute] = Field(default=[], max_length=CV_ATTRIBUTE_MAX_ITEMS)
    experience: AIAttribute | None = None


class JobOfferDetailsResponse(JobOfferResponse):
    """Oferta pracy razem z atrybutami z modułu AI."""

    job_categories: list[str]
    skills_required: list[str]
    skills_optional: list[str]
    experience: str | None


class EmployerOfferItem(BaseModel):
    """Własna oferta pracodawcy na liście, z liczbą aplikacji; bez opisu i formularza."""

    id: UUID
    title: str
    work_mode: WorkMode
    city: str | None
    contract_type: ContractType
    salary_min: Decimal
    salary_max: Decimal
    salary_currency: str
    salary_period: SalaryPeriod
    status: JobOfferStatus
    active_from: datetime
    expires_at: datetime
    created_at: datetime
    # Czy kandydaci widzą teraz ofertę (``active`` i w okresie publikacji).
    is_visible: bool
    applications_count: int
    # Aplikacje jeszcze nieotwarte przez pracodawcę (status ``submitted``).
    new_applications_count: int


class EmployerOfferListResponse(BaseModel):
    """Strona własnych ofert pracodawcy."""

    total: int
    items: list[EmployerOfferItem]


class OfferSearchParams(BaseModel):
    """Filtry wyszukiwania ofert (``GET /api/offers/search``); wszystkie są opcjonalne.

    Wszystkie filtry stosuje wyszukiwarka modułu AI: skille rozmyto, dozwolone kategorie
    i poziomy zob. ``GET /constants`` w module AI, a tryb pracy, miasto, umowę
    i wynagrodzenie na kopii pól ofert z backendu. ``salary_min`` zwraca oferty, których górna
    granica widełek jest co najmniej taka, i wymaga ``salary_period`` (stawek godzinowych
    i miesięcznych nie da się porównać). ``city`` nie obejmuje ofert zdalnych bez miasta.
    """

    model_config = ConfigDict(extra="forbid")

    skills: list[AIAttribute] = Field(default=[], max_length=CV_ATTRIBUTE_MAX_ITEMS)
    categories: list[AIAttribute] = Field(default=[], max_length=CV_ATTRIBUTE_MAX_ITEMS)
    experience: AIAttribute | None = None
    work_mode: list[WorkMode] = []
    city: PolishCity | None = None
    contract_type: list[ContractType] = []
    salary_min: Salary | None = None
    salary_period: SalaryPeriod | None = None
    salary_currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")] | None = None
    limit: int = Field(default=OFFER_SEARCH_DEFAULT_LIMIT, ge=1, le=OFFER_SEARCH_MAX_LIMIT)
    offset: int = Field(default=0, ge=0, le=OFFER_SEARCH_MAX_OFFSET)

    @model_validator(mode="after")
    def _salary_needs_period(self) -> "OfferSearchParams":
        if self.salary_min is not None and self.salary_period is None:
            raise ValueError("salary_period is required with salary_min")
        return self


class OfferSummary(BaseModel):
    """Dane oferty na listach dla kandydata (bez opisu i atrybutów z modułu AI)."""

    id: UUID
    company_id: UUID
    company_name: str
    title: str
    work_mode: WorkMode
    city: str | None
    contract_type: ContractType
    salary_min: Decimal
    salary_max: Decimal
    salary_currency: str
    salary_period: SalaryPeriod
    active_from: datetime
    expires_at: datetime


class OfferSearchItem(OfferSummary):
    """Oferta na liście wyników wyszukiwania (bez opisu)."""

    job_categories: list[str]
    skills_required: list[str]
    experience: str | None


class OfferSearchResponse(BaseModel):
    """Strona wyników wyszukiwania i liczba wszystkich pasujących ofert."""

    total: int
    items: list[OfferSearchItem]


class OfferPublicResponse(OfferSearchItem):
    """Pełna oferta widoczna dla kandydata (``GET /api/offers/{offer_id}``)."""

    description: str
    skills_optional: list[str]
    # Pytania, na które kandydat odpowiada przy aplikowaniu (``POST /api/applications``).
    application_form: StoredApplicationForm


# Typy ścisłe, żeby np. ``true`` nie stało się liczbą 1; zgodność z pytaniem sprawdza serwis.
AnswerValue = StrictBool | StrictInt | StrictFloat | StrictStr | list[StrictStr]


class ApplicationCreateRequest(BaseModel):
    """Aplikacja na ofertę.

    ``answers`` to odpowiedzi na pytania z ``application_form`` oferty: ``id`` pytania
    i wartość zgodna z jego typem. Bez ``cv_id`` wysyłane jest aktywne CV kandydata.
    """

    offer_id: UUID
    cv_id: UUID | None = None
    answers: dict[str, AnswerValue | None] = Field(default={}, max_length=APPLICATION_MAX_QUESTIONS)


class ApplicationAnswer(BaseModel):
    """Pytanie w brzmieniu z chwili aplikowania i odpowiedź (``None``: pominięte)."""

    question_id: str
    label: str
    type: ApplicationQuestionType
    value: AnswerValue | None


class PageParams(BaseModel):
    """Stronicowanie list aplikacji, CV i ofert pracodawcy."""

    limit: int = Field(default=APPLICATION_LIST_DEFAULT_LIMIT, ge=1, le=APPLICATION_LIST_MAX_LIMIT)
    offset: int = Field(default=0, ge=0, le=APPLICATION_LIST_MAX_OFFSET)


class EmployerOfferListParams(PageParams):
    """Stronicowanie i filtr listy własnych ofert pracodawcy."""

    status: JobOfferStatus | None = None


class EmployerApplicationListParams(PageParams):
    """Stronicowanie i filtr listy aplikacji na ofertę."""

    status: ApplicationStatus | None = None


class CandidateApplicationItem(BaseModel):
    """Własna aplikacja kandydata na liście."""

    id: UUID
    offer_id: UUID
    offer_title: str
    company_name: str
    status: ApplicationStatus
    applied_at: datetime
    status_changed_at: datetime


class CandidateApplicationListResponse(BaseModel):
    """Strona własnych aplikacji kandydata."""

    total: int
    items: list[CandidateApplicationItem]


class CandidateApplicationResponse(CandidateApplicationItem):
    """Własna aplikacja kandydata z wysłanym CV i odpowiedziami."""

    cv_id: UUID
    cv_filename: str
    answers: list[ApplicationAnswer]


class SkillMatch(BaseModel):
    """Skill z oferty i najbardziej podobny do niego skill z CV."""

    skill: str
    best_cv_skill: str
    # Podobieństwo (zwykle 0-1); o tym, czy skill jest pokryty, decyduje próg w module AI.
    similarity: float


class MatchScores(BaseModel):
    """Wynik dopasowania CV do oferty z uzasadnieniem, policzony przez moduł AI."""

    final_score: float
    required_score: float
    required_coverage: float
    optional_score: float
    optional_coverage: float
    shared_categories: list[str]
    matched_required: list[SkillMatch]
    matched_optional: list[SkillMatch]


class ApplicationMatch(MatchScores):
    """Wynik dopasowania CV z aplikacji, także gdy nie spełnia ono wymagań oferty."""

    # Czy CV spełnia wymagane doświadczenie i ma wspólną kategorię z ofertą.
    passed: bool
    # ``experience`` i/lub ``category``; puste, gdy ``passed``.
    rejection_reasons: list[str]


class MatchPageParams(BaseModel):
    """Stronicowanie list dopasowań."""

    limit: int = Field(default=OFFER_MATCHES_DEFAULT_LIMIT, ge=1, le=OFFER_MATCHES_MAX_LIMIT)
    offset: int = Field(default=0, ge=0, le=OFFER_MATCHES_MAX_OFFSET)


class MatchingOffer(OfferSummary):
    """Oferta dopasowana do CV kandydata, z uzasadnieniem wyniku."""

    match: MatchScores


class MatchingOffersResponse(BaseModel):
    """Oferty dopasowane do aktywnego CV, od najlepszego wyniku."""

    # Dla części ofert wynik jest jeszcze liczony; warto zapytać ponownie.
    pending: bool
    total: int
    items: list[MatchingOffer]


class MatchingCandidate(MatchScores):
    """Anonimowy kandydat pasujący do oferty.

    Nie dodawać tu identyfikatorów ani danych osobowych: kandydat nie aplikował na tę
    ofertę, więc nie zgodził się na udostępnienie ich firmie.
    """

    cv_categories: list[str]
    cv_experience: str | None


class MatchingCandidatesResponse(BaseModel):
    """Kandydaci pasujący do oferty, od najlepszego wyniku."""

    # Dla części kandydatów wynik jest jeszcze liczony; warto zapytać ponownie.
    pending: bool
    total: int
    items: list[MatchingCandidate]


class EmployerApplicationItem(BaseModel):
    """Aplikacja na liście pracodawcy.

    ``match_score`` i ``meets_requirements`` są ``None``, dopóki wynik nie jest policzony.
    """

    id: UUID
    offer_id: UUID
    first_name: str
    last_name: str
    status: ApplicationStatus
    applied_at: datetime
    status_changed_at: datetime
    match_score: float | None
    meets_requirements: bool | None


class EmployerApplicationListResponse(BaseModel):
    """Strona aplikacji na ofertę."""

    total: int
    items: list[EmployerApplicationItem]


class EmployerApplicationResponse(EmployerApplicationItem):
    """Szczegóły aplikacji dla pracodawcy. Plik CV pobiera się osobno (``GET .../cv``)."""

    offer_title: str
    email: str
    phone: str | None
    cv_filename: str
    answers: list[ApplicationAnswer]
    match: ApplicationMatch | None


class ApplicationStatusUpdateRequest(BaseModel):
    """Nowy status aplikacji; do ``submitted`` nie da się wrócić."""

    status: Literal[
        ApplicationStatus.IN_REVIEW, ApplicationStatus.REJECTED, ApplicationStatus.ACCEPTED
    ]


# --- panel admina ---

# Bez znaku NUL, którego Postgres nie przyjmuje w tekście.
AdminReason = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=ADMIN_REASON_MAX_LENGTH,
        pattern=r"^[^\x00]*$",
    ),
]
AdminSearch = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=ADMIN_SEARCH_MAX_LENGTH,
        pattern=r"^[^\x00]*$",
    ),
]


class AdminDecisionRequest(BaseModel):
    """Decyzja admina, która wymaga uzasadnienia (blokada, odrzucenie firmy)."""

    reason: AdminReason


class AdminNoteRequest(BaseModel):
    """Decyzja admina z opcjonalnym uzasadnieniem (odblokowanie, zatwierdzenie firmy)."""

    reason: AdminReason | None = None


class AdminUserListParams(PageParams):
    """Filtry i stronicowanie listy kont."""

    role: UserRole | None = None
    is_blocked: bool | None = None
    # Fragment e-maila, imienia, nazwiska, nazwy firmy albo NIP-u.
    search: AdminSearch | None = None


class AdminUserCompany(BaseModel):
    """Firma pracodawcy na liście kont."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    nip: str | None
    approval_status: CompanyApprovalStatus


class AdminUserItem(UserResponse):
    """Konto na liście admina."""

    is_blocked: bool
    # Tylko kandydat.
    first_name: str | None
    last_name: str | None
    # Tylko pracodawca.
    company: AdminUserCompany | None


class AdminUserListResponse(BaseModel):
    """Strona listy kont."""

    total: int
    items: list[AdminUserItem]


class AdminUserResponse(AdminUserItem):
    """Szczegóły konta: dane z listy i liczby powiązanych rekordów, bez ich treści."""

    cv_count: int
    application_count: int
    offer_count: int


class AdminCompanyListParams(PageParams):
    """Filtr i stronicowanie listy firm."""

    status: CompanyApprovalStatus | None = None


class AdminCompanyItem(BaseModel):
    """Firma do oceny przez admina."""

    id: UUID
    name: str
    nip: str | None
    contact_email: str
    description: str | None
    approval_status: CompanyApprovalStatus
    approval_decided_at: datetime | None
    rejection_reason: str | None
    owner_id: UUID
    owner_email: str
    # ``None``: firmy nie można jeszcze zatwierdzić.
    owner_email_verified_at: datetime | None
    owner_is_blocked: bool
    registered_at: datetime


class AdminCompanyListResponse(BaseModel):
    """Strona listy firm."""

    total: int
    items: list[AdminCompanyItem]


class AdminActionListParams(PageParams):
    """Filtry i stronicowanie historii działań."""

    action: AdminActionKind | None = None
    admin_id: UUID | None = None
    user_id: UUID | None = None


class AdminActionItem(BaseModel):
    """Wpis historii: kto, wobec kogo, co i dlaczego zrobił."""

    id: int
    action: AdminActionKind
    created_at: datetime
    admin_id: UUID
    # Adresy są ``None``, gdy konto zostało usunięte.
    admin_email: str | None
    user_id: UUID
    user_email: str | None
    reason: str | None
    # Dane firmy z chwili decyzji; ``None`` przy działaniach na kontach.
    company_name: str | None
    company_nip: str | None


class AdminActionListResponse(BaseModel):
    """Strona historii działań adminów."""

    total: int
    items: list[AdminActionItem]


class ServiceHealth(BaseModel):
    """Stan jednego modułu."""

    status: Literal["ok", "error", "unavailable"]
    # Wynik każdego sprawdzenia: ``ok``, ``timeout`` albo ``error``.
    checks: dict[str, str]


class AdminHealthResponse(BaseModel):
    """Stan obu modułów razem."""

    status: Literal["ok", "error"]
    backend: ServiceHealth
    # ``unavailable`` bez wyników, gdy moduł AI w ogóle nie odpowiada.
    ai_module: ServiceHealth


class OutboxItem(BaseModel):
    """Zaległe zadanie w tle."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    kind: OutboxKind
    entity_id: UUID
    owner_id: UUID
    created_at: datetime
    # Kiedy będzie następna próba.
    available_at: datetime
    attempts: int
    last_error: str | None


class OutboxListResponse(BaseModel):
    """Zaległe zadania: liczby według rodzaju i strona listy, od najstarszych."""

    total: int
    mails: int
    sync: int
    items: list[OutboxItem]
