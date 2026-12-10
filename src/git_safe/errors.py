"""Exceptions métier : leur message est montré tel quel à Claude (jamais de pile Python)."""


class GitSafeError(Exception):
    """Erreur attendue (validation, refus de sécurité, échec git)."""


class SecurityRefusal(GitSafeError):
    """Opération refusée par une règle de sécurité."""
