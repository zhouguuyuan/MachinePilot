"""English defaults with read-compatible legacy preferences and no implicit disk writes."""
import yaml

from machinepilot.core.application import Application
from machinepilot.layout import Layout


def test_default_preferences_use_english(tmp_path):
    app = Application(Layout.resolve(tmp_path / "control"))
    try:
        preferences = app.settings()["preferences"]
        assert preferences == {"theme": "system", "notifications": False, "locale": "en-US"}
    finally:
        app.close()


def test_legacy_locale_reads_as_english_without_rewriting_user_preferences(tmp_path):
    app = Application(Layout.resolve(tmp_path / "control"))
    try:
        path = app.layout.paths.config / "settings.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("theme: dark\nnotifications: true\nlocale: zh-CN\n")
        original = path.read_bytes()
        assert app.settings()["preferences"] == {
            "theme": "dark", "notifications": True, "locale": "en-US"}
        assert path.read_bytes() == original
    finally:
        app.close()


def test_explicit_save_normalizes_legacy_locale_and_preserves_other_preferences(tmp_path):
    app = Application(Layout.resolve(tmp_path / "control"))
    try:
        result = app.save_settings({"theme": "light", "notifications": True, "locale": "zh-CN"})
        expected = {"theme": "light", "notifications": True, "locale": "en-US"}
        assert result["preferences"] == expected
        assert yaml.safe_load((app.layout.paths.config / "settings.yaml").read_text()) == expected
        assert app.save_settings(expected)["preferences"] == expected
    finally:
        app.close()
