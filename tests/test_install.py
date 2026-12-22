import importlib.util
import json
from pathlib import Path
import plistlib
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("manage", Path(__file__).resolve().parents[1] / "scripts/manage.py")
manage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(manage)


class InstallationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.paths = manage.locations(self.home)
        self.source = self.home / "package"
        app = self.source / "app" / manage.APP_NAME / "Contents"
        app.mkdir(parents=True)
        (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": manage.LABEL}))
        (self.source / "plugin.json").write_text(json.dumps({"name": manage.NAME}))
        (self.source / "settings.default.json").write_text('{"delaySeconds": 5}')

    def tearDown(self):
        self.tmp.cleanup()

    def seed_catalog(self):
        p = self.paths["catalog"]
        p.parent.mkdir(parents=True)
        c = {"name": "existing-market", "extra": {"preserve": True},
             "plugins": [{"name": "existing-plugin", "source": "./other"}]}
        p.write_text(json.dumps(c))
        return c

    def test_merge_is_idempotent_preserves_other_plugins_and_backup(self):
        original = self.seed_catalog()
        manage.catalog_update(self.paths["catalog"])
        manage.catalog_update(self.paths["catalog"])
        merged = json.loads(self.paths["catalog"].read_text())
        self.assertEqual(merged["name"], original["name"])
        self.assertEqual(merged["extra"], original["extra"])
        self.assertEqual(merged["plugins"][0], original["plugins"][0])
        self.assertEqual(len(merged["plugins"]), 2)
        self.assertTrue(self.paths["catalog"].with_suffix(".json.before-429-resume").exists())
        manage.catalog_update(self.paths["catalog"], remove=True)
        self.assertEqual(json.loads(self.paths["catalog"].read_text()), original)

    def test_conflicting_catalog_is_untouched(self):
        self.seed_catalog()
        c = json.loads(self.paths["catalog"].read_text())
        c["plugins"].append({"name": manage.NAME, "source": "./another-plugin"})
        original = json.dumps(c)
        self.paths["catalog"].write_text(original)
        with patch.object(manage, "stop") as stop, self.assertRaises(ValueError):
            manage.install(self.paths, self.source, register=True)
        stop.assert_not_called()
        self.assertEqual(self.paths["catalog"].read_text(), original)
        self.assertFalse(self.paths["app"].exists())

    def test_install_upgrade_and_uninstall_leave_user_settings_and_other_plugins(self):
        original = self.seed_catalog()
        with patch.object(manage, "stop"), patch.object(manage, "start") as start:
            manage.install(self.paths, self.source, register=True, run=True)
            start.assert_called_once()
            settings = self.paths["data"] / "settings.json"
            settings.write_text('{"delaySeconds": 10}')
            manage.install(self.paths, self.source, register=True)
            self.assertEqual(json.loads(settings.read_text())["delaySeconds"], 10)
            agent = plistlib.loads(self.paths["agent"].read_bytes())
            self.assertEqual(agent["Label"], manage.LABEL)
            self.assertEqual(agent["KeepAlive"], {"SuccessfulExit": False})
            self.assertTrue(agent["RunAtLoad"])
            self.assertTrue(manage.plugin_is_ours(self.paths["plugin"]))
            manage.uninstall(self.paths)
        self.assertFalse(self.paths["app"].exists())
        self.assertFalse(self.paths["agent"].exists())
        self.assertFalse(self.paths["plugin"].exists())
        self.assertTrue(settings.exists())
        self.assertEqual(json.loads(self.paths["catalog"].read_text()), original)

    def test_foreign_app_not_overwritten_or_stopped(self):
        target = self.paths["app"]
        target.mkdir(parents=True)
        (target / "unrelated").write_text("keep")
        with patch.object(manage, "stop") as stop, self.assertRaises(ValueError):
            manage.install(self.paths, self.source)
        stop.assert_not_called()
        self.assertEqual((target / "unrelated").read_text(), "keep")

    def test_malformed_catalog_rejected_before_installation(self):
        self.paths["catalog"].parent.mkdir(parents=True)
        for value in [[], {"plugins": ["bad-entry"]}, {"plugins": {}}]:
            raw = json.dumps(value)
            self.paths["catalog"].write_text(raw)
            with patch.object(manage, "stop") as stop, self.assertRaises(ValueError):
                manage.install(self.paths, self.source, register=True)
            stop.assert_not_called()
            self.assertEqual(self.paths["catalog"].read_text(), raw)

    def test_foreign_launchagent_not_overwritten(self):
        self.paths["agent"].parent.mkdir(parents=True)
        original = plistlib.dumps({"Label": manage.LABEL, "ProgramArguments": ["/unrelated"]})
        self.paths["agent"].write_bytes(original)
        with patch.object(manage, "stop") as stop, self.assertRaises(ValueError):
            manage.install(self.paths, self.source)
        stop.assert_not_called()
        self.assertEqual(self.paths["agent"].read_bytes(), original)

    def test_foreign_backup_not_deleted(self):
        dest = self.paths["app"]
        backup = dest.with_name(dest.name + ".previous")
        backup.mkdir(parents=True)
        marker = backup / "keep"
        marker.write_text("unrelated backup")
        with self.assertRaises(ValueError):
            manage.replace_directory(self.source / "app" / manage.APP_NAME, dest)
        self.assertEqual(marker.read_text(), "unrelated backup")

    def test_unwritable_applications_uses_stable_user_local_fallback(self):
        (self.home / "Applications").mkdir()
        with patch.object(manage.os, "access", return_value=False):
            paths = manage.locations(self.home)
        self.assertEqual(paths["app"], paths["data"] / manage.APP_NAME)
        with patch.object(manage, "stop"), patch.object(manage, "start"):
            manage.install(paths, self.source)
        # Keep using the installed fallback even if ~/Applications becomes writable.
        self.assertEqual(manage.locations(self.home)["app"], paths["app"])
        self.assertTrue(manage.agent_is_ours(paths))

    def test_register_from_checkout_excludes_git_metadata(self):
        metadata = self.source / ".git"
        metadata.mkdir()
        (metadata / "config").write_text("repository metadata")
        with patch.object(manage, "stop"):
            manage.install(self.paths, self.source, register=True)
        self.assertFalse((self.paths["plugin"] / ".git").exists())
        self.assertTrue((self.paths["plugin"] / "plugin.json").exists())


if __name__ == "__main__":
    unittest.main(verbosity=1)
