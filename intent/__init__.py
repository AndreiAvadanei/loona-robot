"""Autonomous Voice, Command & Proactive Intent Loop for Loona (loona-intentd).

Connects directly to ``loona-hald`` over ``/tmp/loona_hald.sock`` and uses the
``loona_core`` providers (IntentEngine, ElevenLabs Scribe v2 STT,
Gemini 3.6 Flash Chat + Search Grounding, ElevenLabs Flash v2.5 Romanian TTS,
Open-Meteo Weather, ConversationMemory).
"""

from .hald_client import HaldClient, RobotRuntimeState
from .intent_mapper import IntentAction, IntentMapper
from .proactive_loop import DriveState, ProactiveArbitrator, ProactiveConfig

__all__ = [
    "DriveState",
    "HaldClient",
    "IntentAction",
    "IntentMapper",
    "ProactiveArbitrator",
    "ProactiveConfig",
    "RobotRuntimeState",
]
