"""Schematy Pydantic żądań i odpowiedzi API."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    StringConstraints,
    model_validator,
)

from app.models.domain import UserRole
from app.resources.constants import (
    COMPANY_CITY_MAX_LENGTH,
    COMPANY_DESCRIPTION_MAX_LENGTH,
    COMPANY_NAME_MAX_LENGTH,
    PASSWORD_MAX_LENGTH,
    PASSWORD_MIN_LENGTH,
)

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
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Nip = Annotated[str, AfterValidator(_validate_nip)]
CompanyName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=COMPANY_NAME_MAX_LENGTH)
]
City = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=COMPANY_CITY_MAX_LENGTH)
]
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


class DeleteAccountRequest(BaseModel):
    """Potwierdzenie usunięcia konta aktualnym hasłem."""

    password: Annotated[str, Field(max_length=PASSWORD_MAX_LENGTH)]


class CompanyResponse(BaseModel):
    """Profil firmy pracodawcy. Samo logo pobiera się osobno (``GET .../logo``)."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    contact_email: str
    city: str | None
    description: str | None
    nip: str | None
    has_logo: bool


class CompanyUpdateRequest(BaseModel):
    """Częściowa zmiana profilu firmy.

    Pominięte pola zostają bez zmian. ``null`` czyści ``city`` i ``description``;
    ``name`` i ``contact_email`` są wymagane, więc nie da się ich wyczyścić.
    NIP-u nie zmienia się tym endpointem.
    """

    name: CompanyName | None = None
    contact_email: EmailStr | None = None
    city: City | None = None
    description: CompanyDescription | None = None

    @model_validator(mode="after")
    def _required_fields_not_null(self) -> "CompanyUpdateRequest":
        for field in ("name", "contact_email"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self
