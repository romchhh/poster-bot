class ThreadsError(Exception):
    """Базова помилка модуля."""


class SessionExpired(ThreadsError):
    """Сесії немає або вона протухла — треба залогінитися знову."""


class ChallengeRequired(ThreadsError):
    """Meta вимагає перевірку (checkpoint). Пройти вручну в браузері."""


class RateLimited(ThreadsError):
    """Threads або локальний лімітер просить зупинитися."""
