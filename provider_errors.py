"""Errores compartidos por los proveedores de traducción."""


class ProviderUnavailableError(Exception):
    """La corrida requiere revisar la configuración o el servicio."""


class ProviderResponseError(Exception):
    """La petición puede reintentarse para esta fila."""


class ProviderRateLimitError(ProviderUnavailableError):
    """El servicio pide reducir el ritmo de las solicitudes."""

    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after
