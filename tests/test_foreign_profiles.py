"""Tests for ICC v4 / foreign profile support (Phase 1)."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from qtpy.QtCore import QEvent, QMimeData, QPointF, Qt, QUrl
from qtpy.QtGui import QDropEvent

from DisplayCAL import calibration_file, config, measurement_report, profile_install
from DisplayCAL.cgats import CGATS
from DisplayCAL.config import getcfg, setcfg
from DisplayCAL.icc_profile import ICCProfile
from DisplayCAL.worker import Worker

if TYPE_CHECKING:
    from collections.abc import Iterator

    from DisplayCAL.ui.main_window import MainWindow

DATA_ICC_DIR = Path(__file__).resolve().parent / "data" / "icc"
V4_NO_TARG_ICC = DATA_ICC_DIR / "BenQ PD2700U-AC19BB79-F553-4582-B898-4247D669C2F1.icc"
V4_WITH_VCGT_ICC = DATA_ICC_DIR / "SW271 PM PenalNative_KB1_160_2022-03-17.icc"
V2_DISPLAYCAL_ICC = (
    DATA_ICC_DIR / "BenQ SW271 #1 2021-11-17 14-21 2.2 F-S 1xCurve+MTX.icc"
)


def _sha256(path: Path | str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_parse_calibration_file_accepts_v4_without_targ() -> None:
    """ICC v4 mntr+RGB profile without targ/CIED parses to (profile, [])."""
    profile, ti3_lines = calibration_file.parse_calibration_file(str(V4_NO_TARG_ICC))
    assert profile is not None
    assert profile.profileClass == b"mntr"
    assert profile.colorSpace == b"RGB"
    assert profile.version >= 4
    assert ti3_lines == []


def test_parse_calibration_file_keeps_ti3_lines_when_targ_present() -> None:
    """ICC v4 profile with targ tag still returns its ti3_lines."""
    profile, ti3_lines = calibration_file.parse_calibration_file(str(V4_WITH_VCGT_ICC))
    assert profile is not None
    assert ti3_lines


def test_parse_calibration_file_rejects_non_display_profile(tmp_path: Path) -> None:
    """Non-mntr or non-RGB ICC profiles are still rejected."""
    p = ICCProfile(str(V4_NO_TARG_ICC))
    p.profileClass = b"prtr"
    bad_path = tmp_path / "printer.icc"
    p.write(str(bad_path))
    with pytest.raises(calibration_file.CalibrationFileError):
        calibration_file.parse_calibration_file(str(bad_path))


def test_install_preserves_exact_profile_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Preparing dispwin install copies exact original profile bytes."""
    src = tmp_path / V4_NO_TARG_ICC.name
    shutil.copyfile(V4_NO_TARG_ICC, src)
    orig_hash = _sha256(src)

    loaded = profile_install.load_installable_profile(str(src))
    assert loaded.version >= 4

    staged_dir = tmp_path / "staged"
    staged_dir.mkdir()
    worker = Worker()
    monkeypatch.setattr(worker, "create_tempdir", lambda: str(staged_dir))
    monkeypatch.setattr(
        "DisplayCAL.worker.get_argyll_util", lambda name: f"/fake/{name}"
    )

    cmd, args = worker.prepare_dispwin(None, str(src), install=True)
    assert cmd == "/fake/dispwin"
    staged_profile = Path(args[-1])
    assert staged_profile.exists()
    assert _sha256(staged_profile) == orig_hash


def test_measurement_report_allows_unconvertible_v4_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Measurement report setup does not reject ICC v4 profiles."""
    config.initcfg()
    chart_path = tmp_path / "chart.ti1"
    chart_path.write_text(
        "CTI1\nNUMBER_OF_FIELDS 4\nBEGIN_DATA_FORMAT\nSAMPLE_ID RGB_R RGB_G RGB_B\n"
        "END_DATA_FORMAT\nNUMBER_OF_SETS 1\nBEGIN_DATA\n1 100 100 100\nEND_DATA\n",
        encoding="ascii",
    )
    setcfg("measurement_report.chart", str(chart_path))
    setcfg("measurement_report.chart.fields", "RGB")
    setcfg("measurement_report.use_simulation_profile", 1)
    setcfg("measurement_report.simulation_profile", str(V4_NO_TARG_ICC))
    setcfg("measurement_report.use_simulation_profile_as_output", 0)
    setcfg("measurement_report.use_devlink_profile", 0)
    setcfg("calibration.file", str(V4_NO_TARG_ICC))

    # Force convert_iccv4_tags_to_iccv2 to return False to verify v4 is not blocked.
    monkeypatch.setattr(ICCProfile, "convert_iccv4_tags_to_iccv2", lambda self: False)

    worker = MagicMock(spec=Worker)
    worker.displays = ["Test Display"]
    chart_cgats = CGATS(bytes(chart_path.read_bytes()))
    worker.ensure_patch_sequence.return_value = chart_cgats
    ti3_stub = CGATS(
        b"CTI3\nNUMBER_OF_FIELDS 7\nBEGIN_DATA_FORMAT\n"
        b"SAMPLE_ID RGB_R RGB_G RGB_B XYZ_X XYZ_Y XYZ_Z\nEND_DATA_FORMAT\n"
        b"NUMBER_OF_SETS 1\nBEGIN_DATA\n1 100 100 100 95 100 108\nEND_DATA\n"
    )
    worker.chart_lookup.return_value = (chart_cgats, ti3_stub, None)

    ctx = measurement_report.resolve_report_context(
        worker,
        version_string="3.9.17",
        display_name="Test Display",
    )
    assert ctx.profile.version >= 4


@pytest.fixture
def qt_main_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[MainWindow]:
    """Create a headless MainWindow with OS/hardware calls stubbed."""
    from qtpy.QtWidgets import QApplication

    from DisplayCAL.ui import main_window as mw

    _app = QApplication.instance() or QApplication([])

    config.initcfg()
    setcfg("calibration.file", None)
    setcfg("recent_cals", "")
    setcfg("settings.changed", 0)
    setcfg("display.number", 1)
    setcfg("comport.number", 1)
    setcfg("trc", 2.2)
    setcfg("whitepoint.colortemp", 6500)

    def fake_enum(self: Worker, *args: object, **kwargs: object) -> None:
        self.displays = ["DELL U2413 @ 0, 0, 1920x1080 [PRIMARY]"]
        self.display_edid = [{"hash": "deadbeef1234", "monitor_name": "DELL U2413"}]
        self.display_names = ["DELL U2413"]
        self.display_manufacturers = ["Dell"]
        self.instruments = ["i1 DisplayPro, ColorMunki Display"]
        self.lut_access = [True]

    monkeypatch.setattr(Worker, "enumerate_displays_and_ports", fake_enum)
    monkeypatch.setattr(config, "get_display_profile", lambda *a, **k: None)
    monkeypatch.setattr(Worker, "set_argyll_version", lambda self, *a, **k: None)
    monkeypatch.setattr(
        Worker, "get_instrument_measurement_modes", lambda self, *a, **k: {}
    )
    monkeypatch.setattr(
        Worker,
        "_init_sounds",
        lambda self, dummy=False: (
            setattr(self, "measurement_sound", None)
            or setattr(self, "commit_sound", None)
        ),
    )
    monkeypatch.setattr(mw, "writecfg", lambda *a, **k: None)
    monkeypatch.setattr(mw, "check_set_argyll_bin", lambda *a, **k: False)
    monkeypatch.setattr(mw.message_box, "critical", MagicMock())
    monkeypatch.setattr(mw.message_box, "information", MagicMock())

    win = mw.MainWindow()
    yield win
    win.close()


def test_qt_main_window_loads_foreign_profile_without_vcgt(
    qt_main_window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Foreign profile without vcgt keeps settings, shows (ext), resets LUT."""
    reset_calls = []
    vcgt_calls = []
    monkeypatch.setattr(
        qt_main_window, "_reset_video_lut", lambda: reset_calls.append(True) or True
    )
    monkeypatch.setattr(
        qt_main_window, "_apply_vcgt", lambda path, silent=True: vcgt_calls.append(path)
    )
    monkeypatch.setattr("DisplayCAL.ui.main_window.message_box.warning", MagicMock())

    qt_main_window._load_calibration_file(str(V4_NO_TARG_ICC))

    assert getcfg("calibration.file", False) == str(V4_NO_TARG_ICC)
    assert getcfg("trc") == 2.2
    assert getcfg("whitepoint.colortemp") == 6500
    assert getcfg("display.number") == 1
    assert getcfg("comport.number") == 1
    assert qt_main_window.calibration_file_ctrl.currentText() == (
        f"{V4_NO_TARG_ICC.name} (ext)"
    )
    tooltip = qt_main_window.calibration_file_ctrl.toolTip()
    assert str(V4_NO_TARG_ICC) in tooltip
    assert "DisplayCAL" in tooltip
    assert qt_main_window.install_profile_btn.isEnabled()
    assert qt_main_window.profile_info_btn.isEnabled()
    assert not qt_main_window.calibration_update_cb.isEnabled()
    assert reset_calls == [True]
    assert vcgt_calls == []


def test_qt_main_window_loads_foreign_profile_with_vcgt(
    qt_main_window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Foreign profile with vcgt applies vcgt immediately."""
    reset_calls = []
    vcgt_calls = []
    monkeypatch.setattr(
        qt_main_window, "_reset_video_lut", lambda: reset_calls.append(True) or True
    )
    monkeypatch.setattr(
        qt_main_window, "_apply_vcgt", lambda path, silent=True: vcgt_calls.append(path)
    )

    qt_main_window._load_calibration_file(str(V4_WITH_VCGT_ICC))

    assert vcgt_calls == [str(V4_WITH_VCGT_ICC)]
    assert reset_calls == []


def test_qt_main_window_warns_only_on_edid_md5_mismatch(
    qt_main_window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Warn only when meta EDID_md5 is present and mismatches current display."""
    warn_mock = MagicMock()
    monkeypatch.setattr("DisplayCAL.ui.main_window.message_box.warning", warn_mock)
    monkeypatch.setattr(qt_main_window, "_reset_video_lut", lambda: True)
    monkeypatch.setattr(qt_main_window, "_apply_vcgt", lambda *a, **k: None)

    p = ICCProfile(str(V4_NO_TARG_ICC))
    from DisplayCAL.icc_profile import DictType

    meta = DictType(None, "meta")
    meta["EDID_md5"] = {"value": "0000000000000000"}
    p.tags["meta"] = meta
    mismatch_icc = tmp_path / "mismatch.icc"
    p.write(str(mismatch_icc))

    qt_main_window._load_calibration_file(str(mismatch_icc))
    assert warn_mock.call_count == 1
    assert getcfg("display.number") == 1  # Never guesses/switches display


def test_qt_main_window_settings_change_preserves_calibration_file(
    qt_main_window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Editing a setting marks combo with '* ' while keeping calibration.file."""
    monkeypatch.setattr(qt_main_window, "_reset_video_lut", lambda: True)
    qt_main_window._load_calibration_file(str(V4_NO_TARG_ICC))
    qt_main_window._mark_profile_settings_changed()

    assert getcfg("settings.changed") == 1
    assert getcfg("calibration.file", False) == str(V4_NO_TARG_ICC)
    assert qt_main_window.calibration_file_ctrl.currentText().startswith("* ")
    assert qt_main_window.install_profile_btn.isEnabled()


def test_qt_main_window_accepts_dropped_icc_file(
    qt_main_window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dropping an .icc file onto MainWindow routes to _load_calibration_file."""
    monkeypatch.setattr(qt_main_window, "_reset_video_lut", lambda: True)
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(V4_NO_TARG_ICC))])
    drop = QDropEvent(
        QPointF(10, 10),
        Qt.CopyAction,
        mime,
        Qt.LeftButton,
        Qt.NoModifier,
        QEvent.Drop,
    )
    qt_main_window._drop_target.eventFilter(qt_main_window, drop)
    assert getcfg("calibration.file", False) == str(V4_NO_TARG_ICC)
    assert qt_main_window.calibration_file_ctrl.currentText() == (
        f"{V4_NO_TARG_ICC.name} (ext)"
    )
