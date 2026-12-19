"""Backwards-compatible re-exports for action plugins."""

from plugins.actions.comment import CommentAction
from plugins.actions.label import LabelAction
from plugins.actions.merge import MergeAction
from plugins.actions.notify import NotifyAction

__all__ = ["CommentAction", "LabelAction", "MergeAction", "NotifyAction"]
