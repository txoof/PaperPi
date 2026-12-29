"""Config export and import from the command line and the web interface (#328)."""

from __future__ import annotations

import os
import stat
import tomllib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from paperpi import backup, config, limits, reload
from paperpi.cli import main
from paperpi.web import auth, config_file
from paperpi.web.app import create_app
from paperpi.web.plugins import PluginEditor

CONFIG = """\
config_version = 1
[display]
type = "virtual"
[web]
port = 8081
login = false

[[plugin]]
id = "Clock"
type = "basic_clock"
refresh = 60
"""

MISSING = """\
config_version = 1
[display]
type = "virtual"

[[plugin]]
id = "Clock"
type = "basic_clock"

[[plugin]]
id = "Lights"
name = "Garden lights"
type = "not_installed_plugin"
"""

NEW = """\
config_version = 1
[display]
type = "virtual"
[web]
port = 8082
login = false

[[plugin]]
id = "Clock"
type = "basic_clock"
refresh = 120
"""

PI = "http://192.168.1.20:8080"


@pytest.fixture
def cfg(tmp_path: Path) -> Path:
    path = tmp_path / "paperpi.toml"
    path.write_text(CONFIG)
    return path


def make_client(cfg: Path, reloads: list[int] | None = None) -> TestClient:
    if reloads is None:
        reloads = []
    editor = PluginEditor(cfg, lambda: reloads.append(1))
    editor.loaded(cfg.read_text())
    paperpi_auth = auth.Auth(cfg, config.WebSettings(login=False))
    app = create_app(paperpi_auth, editor, state_dir=cfg.parent)
    return TestClient(app, follow_redirects=False, base_url=PI)


def test_export_text_has_the_secrets_and_files_warning(cfg: Path):
    text = backup.export_text(cfg)
    assert text.startswith("# PaperPi config export\n")
    assert "WARNING" in text and "password" in text and "API keys" in text
    assert "plugin files" in text.lower() and "not included" in text
    assert text.replace("\r\n", "\n") == backup.EXPORT_HEADER + CONFIG
    assert tomllib.loads(text) == tomllib.loads(CONFIG)


def test_export_file_is_owner_only_and_warns_on_the_terminal(cfg: Path, tmp_path: Path, capsys):
    out = tmp_path / "my-backup.toml"
    assert main(["config", "export", "-o", str(out), "--config", str(cfg)]) == 0
    assert "WARNING" in capsys.readouterr().err
    assert backup.EXPORT_WARNING in out.read_text()
    assert tomllib.loads(out.read_text()) == tomllib.loads(CONFIG)
    if os.name != "nt":
        assert stat.S_IMODE(out.stat().st_mode) == 0o600


def test_export_without_output_prints_the_config_and_warning(cfg: Path, capsys):
    assert main(["config", "export", "--config", str(cfg)]) == 0
    captured = capsys.readouterr()
    assert "WARNING" in captured.err
    assert captured.out.startswith("# PaperPi config export\n")
    assert tomllib.loads(captured.out) == tomllib.loads(CONFIG)


def test_export_refuses_a_broken_config_and_does_not_write(tmp_path: Path, capsys):
    cfg = tmp_path / "paperpi.toml"
    cfg.write_text("[display\n")
    out = tmp_path / "out.toml"
    assert main(["config", "export", "-o", str(out), "--config", str(cfg)]) == 1
    assert "can't be exported" in capsys.readouterr().err
    assert not out.exists()


def test_export_refuses_to_overwrite_the_config_itself(cfg: Path, capsys):
    assert main(["config", "export", "-o", str(cfg), "--config", str(cfg)]) == 1
    assert "that is the config file itself" in capsys.readouterr().err
    assert cfg.read_text() == CONFIG


def test_import_saves_the_old_config_keeps_ids_and_applies(
    cfg: Path, tmp_path: Path, capsys, monkeypatch
):
    upload = tmp_path / "upload.toml"
    upload.write_text(NEW)
    seen = []

    def fake_reload(*args, **kwargs):
        seen.append((args, kwargs))
        return reload.OK, ["Applied."]

    monkeypatch.setattr(reload, "run", fake_reload)
    state = tmp_path / "state"
    health_file = tmp_path / "health"
    code = main(
        [
            "config",
            "import",
            str(upload),
            "--config",
            str(cfg),
            "--state-dir",
            str(state),
            "--health-file",
            str(health_file),
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "Config imported." in out and "Applied." in out
    assert "old config was saved" in out
    assert cfg.read_text() == NEW
    kept = backup.backup_path(cfg)
    assert kept.read_text() == CONFIG
    loaded = config.parse(cfg.read_text(), cfg.name)
    assert [p.entry.id for p in loaded.plugins] == ["Clock"]
    assert loaded.plugins[0].entry.refresh == 120
    assert seen and seen[0][0][2] == health_file


def test_import_refuses_a_bad_file_and_changes_nothing(cfg: Path, tmp_path: Path, capsys):
    upload = tmp_path / "bad.toml"
    upload.write_text("[display\n")
    assert main(["config", "import", str(upload), "--config", str(cfg)]) == 1
    assert "not valid TOML" in capsys.readouterr().err
    assert cfg.read_text() == CONFIG
    assert not backup.backup_path(cfg).exists()


def test_import_refuses_a_newer_config_version(cfg: Path, tmp_path: Path, capsys):
    upload = tmp_path / "future.toml"
    upload.write_text(NEW.replace("config_version = 1", "config_version = 2"))
    assert main(["config", "import", str(upload), "--config", str(cfg)]) == 1
    assert "newer PaperPi" in capsys.readouterr().err
    assert cfg.read_text() == CONFIG
    assert not backup.backup_path(cfg).exists()


def test_import_switches_off_a_missing_plugin_with_a_warning(cfg: Path):
    result = backup.apply_import(cfg, MISSING)
    assert result.missing == (("Garden lights", "not_installed_plugin"),)
    assert len(result.warnings) == 1
    assert "Garden lights" in result.warnings[0] and "not_installed_plugin" in result.warnings[0]
    assert "Install the plugin" in result.warnings[0]
    loaded = tomllib.loads(cfg.read_text())
    clock, lights = loaded["plugin"]
    assert clock["id"] == "Clock" and "enabled" not in clock
    assert lights["id"] == "Lights" and lights["enabled"] is False
    assert lights["type"] == "not_installed_plugin"
    checked = config.parse(cfg.read_text())
    assert not [p for p in checked.problems if p.level == "error"]
    assert [p.entry.id for p in checked.plugins] == ["Clock"]


def test_import_keeps_the_config_file_permissions(cfg: Path):
    if os.name == "nt":
        pytest.skip("POSIX file permissions")
    cfg.chmod(0o640)
    backup.apply_import(cfg, NEW)
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o640
    assert stat.S_IMODE(backup.backup_path(cfg).stat().st_mode) == 0o640


def test_cli_import_works_when_paperpi_is_not_running(
    cfg: Path, tmp_path: Path, capsys, monkeypatch
):
    upload = tmp_path / "upload.toml"
    upload.write_text(NEW)
    monkeypatch.setattr(
        reload,
        "run",
        lambda *a, **k: (reload.FAILED, ["PaperPi is not running: there is no health report"]),
    )
    assert main(["config", "import", str(upload), "--config", str(cfg)]) == 0
    assert "will use the new config when it starts" in capsys.readouterr().out
    assert cfg.read_text() == NEW


def test_the_system_page_shows_the_backup_section_and_warning(cfg: Path):
    page = make_client(cfg).get("/system").text
    assert 'id="config-backup"' in page
    assert "Config backup" in page
    assert "web password and plugin API keys" in page
    assert "Plugin files" in page and "not included" in page
    assert 'href="/system/config/export"' in page
    assert 'action="/system/config/export"' in page
    assert 'action="/system/config/import"' in page
    assert 'enctype="multipart/form-data"' in page
    assert "paperpi-backup.toml" in page


def test_web_download_exports_with_warning_and_attachment(cfg: Path):
    response = make_client(cfg).get("/system/config/export")
    assert response.status_code == 200
    assert response.headers["content-disposition"].startswith("attachment;")
    assert "paperpi-config.toml" in response.headers["content-disposition"]
    assert "WARNING" in response.text
    assert tomllib.loads(response.text) == tomllib.loads(CONFIG)


def test_web_save_export_on_disk_uses_state_dir_for_relative_paths(cfg: Path):
    client = make_client(cfg)
    response = client.post("/system/config/export", data={"path": "backups/config.toml"})
    # The folder does not exist yet: the error is clear and nothing is written.
    assert response.status_code == 409
    assert "save the export" in response.text
    assert not (cfg.parent / "backups" / "config.toml").exists()
    response = client.post("/system/config/export", data={"path": "config-backup.toml"})
    assert response.status_code == 200
    saved = cfg.parent / "config-backup.toml"
    assert saved.exists()
    assert "WARNING" in saved.read_text()
    assert tomllib.loads(saved.read_text()) == tomllib.loads(CONFIG)
    assert "Exported the config to" in response.text
    assert "web password and plugin API keys" in response.text
    if os.name != "nt":
        assert stat.S_IMODE(saved.stat().st_mode) == 0o600


def test_web_upload_import_changes_config_backs_up_and_reloads(cfg: Path):
    reloads: list[int] = []
    client = make_client(cfg, reloads)
    response = client.post(
        "/system/config/import",
        files={"file": ("backup.toml", NEW.encode(), "application/x-toml")},
    )
    assert response.status_code == 200
    assert "Config imported" in response.text
    assert "old config was saved" in response.text
    assert cfg.read_text() == NEW
    assert backup.backup_path(cfg).read_text() == CONFIG
    assert reloads == [1]


def test_web_import_of_a_bad_file_is_refused_and_reloads_nothing(cfg: Path):
    reloads: list[int] = []
    client = make_client(cfg, reloads)
    response = client.post(
        "/system/config/import",
        files={"file": ("bad.toml", b"[display\n", "application/x-toml")},
    )
    assert response.status_code == 400
    assert "not valid TOML" in response.text
    assert cfg.read_text() == CONFIG
    assert reloads == []
    assert not backup.backup_path(cfg).exists()


def test_web_import_from_disk_lists_missing_plugins_and_warns(cfg: Path):
    reloads: list[int] = []
    client = make_client(cfg, reloads)
    upload = cfg.parent / "from-phone.toml"
    upload.write_text(MISSING)
    response = client.post("/system/config/import", data={"path": "from-phone.toml"})
    assert response.status_code == 200
    assert "Garden lights" in response.text
    assert "not_installed_plugin" in response.text
    assert "Install the plugin" in response.text
    assert "was switched off" in response.text
    assert reloads == [1]
    assert tomllib.loads(cfg.read_text())["plugin"][1]["enabled"] is False


def test_web_import_needs_a_file_or_a_path(cfg: Path):
    response = make_client(cfg).post("/system/config/import", data={"path": "  "})
    assert response.status_code == 400
    assert "Choose a file to upload" in response.text


def test_web_import_refuses_an_oversized_upload(cfg: Path):
    data = b"x" * (limits.CONFIG_FILE_BYTES + 1)
    response = make_client(cfg).post(
        "/system/config/import", files={"file": ("big.toml", data, "application/x-toml")}
    )
    assert response.status_code == 400
    assert "larger than" in response.text
    assert cfg.read_text() == CONFIG


def test_import_lists_only_missing_plugin_once(cfg: Path):
    text = MISSING + '\n[[plugin]]\nid = "Other"\ntype = "not_installed_plugin"\n'
    result = backup.apply_import(cfg, text)
    assert [name for name, _ in result.missing] == ["Garden lights", "Other"]
    assert len(result.warnings) == 2
    blocks = tomllib.loads(cfg.read_text())["plugin"]
    assert [b.get("enabled", True) for b in blocks] == [True, False, False]


def test_config_file_keeps_working_after_missing_plugin_is_disabled(cfg: Path):
    backup.apply_import(cfg, MISSING)
    # PaperPi can read it, and a later normal web change still works.
    path, text = config_file.read(cfg)
    assert text == cfg.read_text()
    loaded = config.parse(text)
    assert [p.entry.id for p in loaded.plugins] == ["Clock"]
