# engine/change_unit/__init__.py
"""变更单元 —— 平台唯一的状态对象。"""

from .errors import EffectNotApplied
from .evaluation import HistoryComparison, HistoryOutcome, HistoryRatio, compare_history
from .model import (
    ChangeUnit,
    Effect,
    Window,
    UNDO_RETAINED,
    UNDO_SYMMETRIC,
    VERDICT_BLOCKED,
    VERDICT_FAILED,
    VERDICT_IRREVERSIBLE,
    VERDICT_KEPT,
    VERDICT_PENDING,
    VERDICT_ROLLED_BACK,
    VERDICT_UNKNOWN,
    VERDICT_VETOED,
)
from .policy import (
    BLOCK,
    EXECUTE,
    Decision,
    Policy,
    window_label,
)
from .record import DEFAULT_LOOKBACK, TrackRecord, summarize, track_record
from .recommendation import (
    SWITCH_BINDING,
    SWITCH_FORM,
    HistoryRecommendation,
    recommend_from_history,
)
from .runner import apply, approve, block, rollback, veto
from .undo import UndoState, undo_state
from .ledger import JsonlLedger, Ledger, create_ledger

__all__ = [
    "ChangeUnit",
    "Effect",
    "Window",
    "JsonlLedger",
    "Ledger",
    "create_ledger",
    "Policy",
    "Decision",
    "window_label",
    "apply",
    "approve",
    "block",
    "UndoState",
    "undo_state",
    "veto",
    "rollback",
    "TrackRecord",
    "summarize",
    "track_record",
    "SWITCH_BINDING",
    "SWITCH_FORM",
    "HistoryRecommendation",
    "recommend_from_history",
    "HistoryComparison",
    "HistoryOutcome",
    "HistoryRatio",
    "compare_history",
    "DEFAULT_LOOKBACK",
    "EXECUTE",
    "BLOCK",
    "UNDO_RETAINED",
    "UNDO_SYMMETRIC",
    "VERDICT_BLOCKED",
    "VERDICT_FAILED",
    "VERDICT_IRREVERSIBLE",
    "VERDICT_KEPT",
    "VERDICT_PENDING",
    "VERDICT_ROLLED_BACK",
    "VERDICT_UNKNOWN",
    "VERDICT_VETOED",
    "EffectNotApplied",
]