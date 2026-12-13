"""
Agents used by outreach, the mail pool, marketing and the panel. The lead
generation agents (company discovery, contact finder, enricher, scorer) were
removed on 2026-12-13: Campaign records come from uploads only.
"""

from .base_agent import BaseAgent, AgentResult
from .outreach_composer_agent import OutreachComposerAgent

__all__ = ["BaseAgent", "AgentResult", "OutreachComposerAgent"]
