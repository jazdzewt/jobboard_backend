"""Interfejsy walidatorów treści wprowadzanych przez użytkowników."""

from abc import ABC, abstractmethod


class InputValidator(ABC):
    """Synchroniczny walidator frazy."""

    @abstractmethod
    def validate(self, phrase: str) -> bool:
        """Zwraca ``True``, gdy fraza jest dozwolona."""
        pass
