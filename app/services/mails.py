"""Treść maili (argumenty ``MailClient.send``). Wysyła je outbox.

Token jest w linku po ``#``, więc przeglądarka nie wysyła go do serwera frontendu i nie
trafia do logów. Strona frontendu przekazuje go w ``POST`` do API; samo otwarcie linku
nic nie zmienia, bo skanery poczty otwierają linki same.
"""

from html import escape

from app.config import settings
from app.models.domain import CompanyApprovalStatus, CompanyEntity, UserEntity
from app.resources.constants import EMAIL_VERIFICATION_TOKEN_HOURS, PASSWORD_RESET_TOKEN_MINUTES
from app.security.tokens import create_email_verification_token, create_password_reset_token


def _link_mail(
    user: UserEntity, *, subject: str, intro: str, action: str, page: str, token: str, notes: str
) -> dict[str, str]:
    link = f"{settings.frontend_url.rstrip('/')}/{page}#token={token}"
    return {
        "to": user.email,
        "subject": subject,
        "text": f"{intro}\n\n{action}: {link}\n\n{notes}\n",
        "html": (
            f"<p>{escape(intro)}</p>"
            f'<p><a href="{escape(link)}">{escape(action)}</a></p>'
            f"<p>{escape(notes)}</p>"
        ),
    }


def password_reset_mail(user: UserEntity) -> dict[str, str]:
    """Mail z jednorazowym linkiem do ustawienia nowego hasła."""
    return _link_mail(
        user,
        subject="Ustaw nowe hasło w JobBoard",
        intro="Otrzymaliśmy prośbę o ustawienie nowego hasła do Twojego konta w JobBoard.",
        action="Ustaw nowe hasło",
        page="reset-password",
        token=create_password_reset_token(user.id, user.token_version),
        notes=(
            f"Link jest ważny {PASSWORD_RESET_TOKEN_MINUTES} minut i działa tylko raz. "
            "Jeśli to nie Ty, zignoruj tę wiadomość. Hasło się nie zmieni."
        ),
    )


def email_verification_mail(user: UserEntity) -> dict[str, str]:
    """Mail z linkiem potwierdzającym adres podany przy rejestracji."""
    return _link_mail(
        user,
        subject="Potwierdź adres e-mail w JobBoard",
        intro="Na ten adres założono konto w JobBoard.",
        action="Potwierdź adres e-mail",
        page="verify-email",
        token=create_email_verification_token(user.id, user.email),
        notes=(
            f"Link jest ważny {EMAIL_VERIFICATION_TOKEN_HOURS} godziny. "
            "Jeśli to nie Ty, zignoruj tę wiadomość i nie klikaj w link."
        ),
    )


def _info_mail(user: UserEntity, *, subject: str, intro: str, notes: str) -> dict[str, str]:
    """Mail bez tokenu, z samym adresem serwisu."""
    link = settings.frontend_url.rstrip("/")
    return {
        "to": user.email,
        "subject": subject,
        "text": f"{intro}\n\n{notes}\n\nJobBoard: {link}\n",
        "html": (
            f"<p>{escape(intro)}</p><p>{escape(notes)}</p>"
            f'<p><a href="{escape(link)}">Przejdź do JobBoard</a></p>'
        ),
    }


def account_exists_mail(user: UserEntity) -> dict[str, str]:
    """Mail do właściciela konta, gdy ktoś próbuje zarejestrować jego adres jeszcze raz."""
    return _info_mail(
        user,
        subject="Masz już konto w JobBoard",
        intro="Ktoś próbował założyć konto w JobBoard na ten adres, ale masz już u nas konto.",
        notes=(
            "Jeśli to Ty, zaloguj się dotychczasowym hasłem albo ustaw nowe przez "
            "„Nie pamiętam hasła”. Jeśli to nie Ty, zignoruj tę wiadomość. Nic się nie zmieniło."
        ),
    )


def company_decision_mail(user: UserEntity, company: CompanyEntity) -> dict[str, str]:
    """Mail do pracodawcy o zatwierdzeniu albo odrzuceniu jego firmy."""
    if company.approval_status == CompanyApprovalStatus.APPROVED:
        return _info_mail(
            user,
            subject="Twoja firma w JobBoard jest zatwierdzona",
            intro=f"Firma {company.name} została zatwierdzona.",
            notes="Możesz już dodawać oferty pracy.",
        )
    return _info_mail(
        user,
        subject="Twoja firma w JobBoard nie została zatwierdzona",
        intro=f"Firma {company.name} nie została zatwierdzona. Powód: {company.rejection_reason}",
        notes=(
            "Jej oferty nie są widoczne dla kandydatów. Popraw dane w profilu firmy, "
            "a zgłoszenie wróci do ponownej oceny."
        ),
    )
