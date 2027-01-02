"""What the user interfaces may know of extensions: what each is, and its settings."""

from strawberry.ext.registry import Report
from strawberry.ext.settings import SettingsForm, SettingsRefused

__all__ = ["Report", "SettingsForm", "SettingsRefused"]
