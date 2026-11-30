from ..config import ComfyUIProviderConfig, FalProviderConfig, ProviderConfig, ReplicateProviderConfig, RunwareProviderConfig
from ..models import AiModel
from .base import BaseProvider, ProviderError
from .comfyui import ComfyuiProvider
from .fal import FalProvider
from .replicate import ReplicateProvider
from .runware import RunwareProvider

__all__ = ["BaseProvider", "ProviderError", "create_provider"]


def create_provider(config: ProviderConfig, model: AiModel) -> BaseProvider:
    if isinstance(config, FalProviderConfig):
        return FalProvider(config, model)
    if isinstance(config, ReplicateProviderConfig):
        return ReplicateProvider(config, model)
    if isinstance(config, RunwareProviderConfig):
        return RunwareProvider(config, model)
    if isinstance(config, ComfyUIProviderConfig):
        return ComfyuiProvider(config, model)

    raise ProviderError(f"unknown provider {config}")
