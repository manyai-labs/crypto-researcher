"""Modular FastAPI routers for the Crux Intelligence Console (CRUX-32, CRUX-35)."""

from .arena import build_arena_router
from .auth import build_auth_router
from .backtest import build_backtest_router
from .journal import build_journal_router
from .opportunities import build_opportunities_router
from .portfolio import build_portfolio_router
from .system import build_system_router
from .vault import build_vault_router
from .ws import build_ws_router

__all__ = [
    "build_arena_router",
    "build_auth_router",
    "build_backtest_router",
    "build_journal_router",
    "build_opportunities_router",
    "build_portfolio_router",
    "build_system_router",
    "build_vault_router",
    "build_ws_router",
]
