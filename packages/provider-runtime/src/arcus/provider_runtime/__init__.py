"""arcus provider-runtime public API."""

from .factory import Factory, register_defaults
from .provider_interface import ExtractionContext, Provider
from .registry import ProviderRegistry
from .fetch_policy import honest_user_agent, set_fetch_policy, using_fetch_policy
from .url_guard import UrlRefusedError, set_url_guard, using_url_guard
from .types import (
    EXIT_CODES,
    Asset,
    DetectionResult,
    ExtractionLimits,
    ExtractionResult,
    FigureOptions,
    PdfLimits,
    Segment,
    SourceMetadata,
)
from .version import __version__

__all__ = [
    "EXIT_CODES",
    "__version__",
    "Asset",
    "DetectionResult",
    "ExtractionContext",
    "ExtractionLimits",
    "ExtractionResult",
    "Factory",
    "FigureOptions",
    "PdfLimits",
    "Provider",
    "ProviderRegistry",
    "Segment",
    "SourceMetadata",
    "UrlRefusedError",
    "honest_user_agent",
    "register_defaults",
    "set_fetch_policy",
    "set_url_guard",
    "using_fetch_policy",
    "using_url_guard",
]
