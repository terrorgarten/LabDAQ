from __future__ import annotations

import logging
import multiprocessing
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

import yaml
from PyQt5 import QtCore, QtWidgets, QtGui

from src.core.acquisition.orchestrator import AcquisitionOrchestrator
from src.core.acquisition.scanner import DeviceScanner
from src.core.bus.local_bus import LocalBus
from src.core.config.loader import load_system_config
from src.core.config.models import SystemConfig

from src.ui.config_editor import ConfigEditorWidget
from src.ui.theme import apply_modern_theme, configure_table_modern

logger = logging.getLogger(__name__)

VERSION = "v0.4"
RELEASE_DATE = "23 January 2026"
AUTHOR = "Matej Konopik"
EMAILS = "matej.konopik@cern.ch, matejkonopik@gmail.com"
DESCRIPTION = "Data acquisition system for EP Magnet R&D team at CERN"


class LogHandler(logging.Handler):
    """Custom logging handler sending logs to a signal."""
    def __init__(self, signal):
        super().__init__()
        self.signal = signal

    def emit(self, record):
        msg = self.format(record)
        self.signal.emit(msg)


class AcquisitionThread(QtCore.QThread):
    """Thread for running the acquisition orchestrator."""
    finished_signal = QtCore.pyqtSignal(str)
    error_signal = QtCore.pyqtSignal(str)

    def __init__(self, config_path: Path):
        super().__init__()
        self.config_path = config_path
        self.orchestrator: Optional[AcquisitionOrchestrator] = None
        self.bus: Optional[LocalBus] = None
        self._stop_event = threading.Event()

    def run(self):
        try:
            cfg = load_system_config(self.config_path)
            self.bus = LocalBus()
            self.orchestrator = AcquisitionOrchestrator(cfg, self.bus)
            
            self.orchestrator.start()
            
            # Keep thread alive until stopped
            while not self._stop_event.is_set():
                time.sleep(0.1)
                
        except Exception as e:
            logger.exception("Acquisition error")
            self.error_signal.emit(str(e))
        finally:
            self.stop_acquisition()
            self.finished_signal.emit("Acquisition stopped")

    def stop(self):
        self._stop_event.set()

    def stop_acquisition(self):
        if self.orchestrator:
            try:
                self.orchestrator.stop()
            except Exception as e:
                logger.error(f"Error stopping orchestrator: {e}")
        if self.bus:
            try:
                self.bus.close()
            except Exception as e:
                logger.error(f"Error closing bus: {e}")


class DeviceScanThread(QtCore.QThread):
    finished_signal = QtCore.pyqtSignal(list)
    error_signal = QtCore.pyqtSignal(str)

    def __init__(self, scanner):
        super().__init__()
        self.scanner = scanner

    def run(self):
        try:
            # Use the scanner's scan method which performs detection
            scanned_devices = self.scanner.scan()
            
            devices = []
            if not scanned_devices:
                # Fallback to raw resource listing if scan returns nothing (e.g. no drivers matched)
                resources = self.scanner.list_resources()
                for i, res in enumerate(resources):
                    devices.append({
                        "id": f"dev_{i+1}",
                        "resource": res,
                        "driver": "unknown"
                    })
            else:
                from src.drivers.registry import list_registered_drivers, get_driver_class
                
                # Map class names to registry keys
                class_to_key = {}
                for key in list_registered_drivers():
                    cls = get_driver_class(key)
                    if cls:
                        class_to_key[cls.__name__] = key

                for i, dev in enumerate(scanned_devices):
                    driver_key = class_to_key.get(dev.driver_name, "unknown")
                    # If unknown, try to use the hint from scanner if it matches a registry key
                    if driver_key == "unknown" and dev.driver_hint in class_to_key.values():
                        driver_key = dev.driver_hint
                        
                    devices.append({
                        "id": f"dev_{i+1}",
                        "resource": dev.resource,
                        "driver": driver_key
                    })
            
            self.finished_signal.emit(devices)
        except Exception as e:
            self.error_signal.emit(str(e))


class MainWindow(QtWidgets.QMainWindow):
    log_signal = QtCore.pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"LabDAQ Control Center {VERSION}")
        self.resize(1200, 800)

        self.scanner = DeviceScanner()
        self.acquisition_thread: Optional[AcquisitionThread] = None
        self.scan_thread: Optional[DeviceScanThread] = None
        self.current_config: dict = {"devices": [], "signals": []}
        
        self.config_dirty = False
        self.current_config_path: Optional[Path] = None
        
        self._setup_ui()
        self._setup_logging()

    def _setup_ui(self):
        central_widget = QtWidgets.QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QtWidgets.QVBoxLayout(central_widget)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Tabs
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.setDocumentMode(True)  # Better integration with window
        self.tabs.setTabPosition(QtWidgets.QTabWidget.North)

        # About Button
        self.btn_about = QtWidgets.QToolButton()
        self.btn_about.setText("?")
        self.btn_about.setToolTip("About LabDAQ")
        self.btn_about.clicked.connect(self.show_about)
        self.tabs.setCornerWidget(self.btn_about, QtCore.Qt.TopRightCorner)
        
        main_layout.addWidget(self.tabs)

        # Home Tab
        self.home_tab = QtWidgets.QWidget()
        self._setup_home_tab()
        self.tabs.addTab(self.home_tab, "Home")

        # Configuration Tab
        self.config_tab = QtWidgets.QWidget()
        self._setup_config_tab()
        self.tabs.addTab(self.config_tab, "Configurator")

        # Status Bar
        self.status_bar = QtWidgets.QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage("Ready")

    def _setup_home_tab(self):
        layout = QtWidgets.QVBoxLayout(self.home_tab)
        layout.setSpacing(12)
        layout.setContentsMargins(16, 16, 16, 16)

        # Control Panel
        control_group = QtWidgets.QGroupBox("Acquisition Control")
        control_layout = QtWidgets.QHBoxLayout()
        control_layout.setSpacing(12)

        self.btn_start = QtWidgets.QPushButton("Start Acquisition")
        self.btn_start.clicked.connect(self.start_acquisition)
        self.btn_start.setProperty("class", "success")
        self.btn_start.setMinimumHeight(40)
        self.btn_start.setStyle(self.btn_start.style())  # Force style update

        self.btn_stop = QtWidgets.QPushButton("Stop Acquisition")
        self.btn_stop.clicked.connect(self.stop_acquisition)
        self.btn_stop.setEnabled(False)
        self.btn_stop.setProperty("class", "danger")
        self.btn_stop.setMinimumHeight(40)
        self.btn_stop.setCursor(QtCore.Qt.PointingHandCursor)  # Hand cursor on hover
        self.btn_stop.setStyle(self.btn_stop.style())  # Force style update

        self.btn_show_plots = QtWidgets.QPushButton("Show Plot Window")
        self.btn_show_plots.clicked.connect(self._show_plot_window)
        self.btn_show_plots.setProperty("class", "primary")
        self.btn_show_plots.setMinimumHeight(40)
        self.btn_show_plots.setEnabled(False)  # Disabled until acquisition starts
        self.btn_show_plots.setStyle(self.btn_show_plots.style())  # Force style update

        control_layout.addWidget(self.btn_start)
        control_layout.addWidget(self.btn_stop)
        control_layout.addWidget(self.btn_show_plots)
        control_group.setLayout(control_layout)
        layout.addWidget(control_group)

        # Tools Panel
        tools_group = QtWidgets.QGroupBox("Tools & Modules")
        tools_layout = QtWidgets.QGridLayout()
        tools_layout.setSpacing(8)

        btn_psu = QtWidgets.QPushButton("PSU Ramping")
        btn_psu.clicked.connect(lambda: self.spawn_tool("PSU Ramping"))
        btn_psu.setMinimumHeight(36)

        btn_data_folder = QtWidgets.QPushButton("Open Data Folder")
        btn_data_folder.clicked.connect(self.open_data_folder)
        btn_data_folder.setMinimumHeight(36)
        btn_data_folder.setToolTip("Open the data output directory in file explorer")

        tools_layout.addWidget(btn_psu, 0, 0)
        tools_layout.addWidget(btn_data_folder, 0, 1)
        tools_group.setLayout(tools_layout)
        layout.addWidget(tools_group)

        # Log View
        log_group = QtWidgets.QGroupBox("System Logs")
        log_layout = QtWidgets.QVBoxLayout()
        log_layout.setContentsMargins(8, 8, 8, 8)
        self.log_view = QtWidgets.QTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMinimumHeight(200)
        log_layout.addWidget(self.log_view)
        log_group.setLayout(log_layout)
        layout.addWidget(log_group)

    def _setup_config_tab(self):
        layout = QtWidgets.QVBoxLayout(self.config_tab)
        layout.setSpacing(12)
        layout.setContentsMargins(16, 16, 16, 16)

        # Toolbar with modern buttons
        toolbar = QtWidgets.QHBoxLayout()
        toolbar.setSpacing(8)

        self.btn_load = QtWidgets.QPushButton("Load Config")
        self.btn_load.clicked.connect(self.load_config)
        self.btn_load.setMinimumHeight(36)
        toolbar.addWidget(self.btn_load)
        
        self.btn_save = QtWidgets.QPushButton("Save Config")
        self.btn_save.clicked.connect(self.save_config)
        self.btn_save.setMinimumHeight(36)
        toolbar.addWidget(self.btn_save)
        
        toolbar.addStretch()
        layout.addLayout(toolbar)

        # Config Editor
        self.config_editor = ConfigEditorWidget()
        self.config_editor.scan_requested.connect(self.scan_devices)
        self.config_editor.config_changed.connect(self.on_config_changed)
        layout.addWidget(self.config_editor)

    def _setup_logging(self):
        handler = LogHandler(self.log_signal)
        handler.setLevel(logging.INFO)
        formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s',
                                     datefmt='%H:%M:%S')
        handler.setFormatter(formatter)

        root_logger = logging.getLogger()
        if root_logger.level == logging.NOTSET or root_logger.level > logging.INFO:
            root_logger.setLevel(logging.INFO)

        root_logger.addHandler(handler)
        self.log_signal.connect(self.append_log)

    def append_log(self, msg):
        self.log_view.append(msg)
        # Auto-scroll to bottom to show latest logs
        scrollbar = self.log_view.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def scan_devices(self):
        if self.acquisition_thread and self.acquisition_thread.isRunning():
            QtWidgets.QMessageBox.warning(self, "Busy", "Please stop acquisition before scanning for devices.")
            return

        self.status_bar.showMessage("Scanning devices...")
        self.config_editor.btn_scan.setEnabled(False)
        
        # Show a progress dialog
        self.progress = QtWidgets.QProgressDialog("Scanning for VISA resources...", "Cancel", 0, 0, self)
        self.progress.setWindowModality(QtCore.Qt.WindowModal)
        self.progress.setWindowFlags(self.progress.windowFlags() & ~QtCore.Qt.WindowContextHelpButtonHint)
        self.progress.canceled.connect(self.on_scan_canceled)
        self.progress.show()

        self.scan_thread = DeviceScanThread(self.scanner)
        self.scan_thread.finished_signal.connect(self.on_scan_finished)
        self.scan_thread.error_signal.connect(self.on_scan_error)
        self.scan_thread.start()

    def on_scan_canceled(self):
        if self.scan_thread and self.scan_thread.isRunning():
            self.scan_thread.terminate()
            self.scan_thread.wait()
        
        self.config_editor.btn_scan.setEnabled(True)
        self.status_bar.showMessage("Scan canceled")
        logger.info("Device scan canceled by user")

    def on_scan_finished(self, devices):
        self.progress.close()
        self.config_editor.btn_scan.setEnabled(True)
        self.config_editor.set_devices(devices)
        self.status_bar.showMessage(f"Found {len(devices)} devices")
        QtWidgets.QMessageBox.information(self, "Scan Complete", f"Found {len(devices)} devices.")

    def on_scan_error(self, error_msg):
        self.progress.close()
        self.config_editor.btn_scan.setEnabled(True)
        self.status_bar.showMessage(f"Scan failed: {error_msg}")
        logger.error(f"Scan failed: {error_msg}")
        QtWidgets.QMessageBox.critical(self, "Scan Failed", f"Error during scan: {error_msg}")

    def on_config_changed(self):
        self.config_dirty = True
        title = f"LabDAQ Control Center {VERSION}"
        if self.current_config_path:
            title += f" - {self.current_config_path.name}"
        title += " (unsaved configuration changes)"
        self.setWindowTitle(title)

        # Check runnable state and update Start button
        has_devices = bool(self.config_editor.devices)
        has_signals = bool(self.config_editor.signals)
        can_run = has_devices and has_signals

        self.btn_start.setEnabled(can_run)
        if not can_run:
            reasons = []
            if not has_devices: reasons.append("No devices")
            if not has_signals: reasons.append("No signals")
            self.btn_start.setToolTip(f"Cannot start: {', '.join(reasons)}")
        else:
            self.btn_start.setToolTip("Start data acquisition")

    def closeEvent(self, event):
        # Ensure acquisition is stopped to release resources
        if self.acquisition_thread and self.acquisition_thread.isRunning():
            logger.info("Stopping acquisition on exit...")
            self.stop_acquisition()
            if not self.acquisition_thread.wait(3000): # Wait up to 3s
                 logger.warning("Acquisition thread did not stop in time, forcing exit")

        if self.config_dirty:
            reply = QtWidgets.QMessageBox.question(
                self, 
                "Unsaved Changes",
                "You have unsaved configuration changes. Do you want to save them before exiting?",
                QtWidgets.QMessageBox.Save | QtWidgets.QMessageBox.Discard | QtWidgets.QMessageBox.Cancel,
                QtWidgets.QMessageBox.Save
            )

            if reply == QtWidgets.QMessageBox.Save:
                if self._save_on_exit():
                    event.accept()
                else:
                    event.ignore()
            elif reply == QtWidgets.QMessageBox.Discard:
                event.accept()
            else:
                event.ignore()
        else:
            event.accept()

    def _save_on_exit(self) -> bool:
        """
        Save logic for exit. 
        Returns True if saved successfully (or user cancelled save-as), False if error.
        """
        try:
            config = self.config_editor.get_full_config()
            
            if self.current_config_path:
                # Auto-generate name
                timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                stem = self.current_config_path.stem
                # Avoid stacking "-edited-..."
                if "-edited-" in stem:
                    stem = stem.split("-edited-")[0]
                    
                new_name = f"{stem}-edited-{timestamp}.yaml"
                save_path = self.current_config_path.parent / new_name
                
                with open(save_path, 'w') as f:
                    yaml.dump(config, f, sort_keys=False)
                
                logger.info(f"Auto-saved config to {save_path}")
                QtWidgets.QMessageBox.information(self, "Saved", f"Configuration saved to:\n{save_path.name}")
                return True
            else:
                # New config, ask for location
                return self.save_config()
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Save Error", str(e))
            return False

    def load_config(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Load Config", "", "YAML Files (*.yaml *.yml)")
        if path:
            try:
                with open(path, 'r') as f:
                    config = yaml.safe_load(f)
                self.config_editor.load_config(config)
                
                self.current_config_path = Path(path)
                self.config_dirty = False
                self.setWindowTitle(f"LabDAQ Control Center {VERSION} - {self.current_config_path.name}")
                self.status_bar.showMessage(f"Loaded {path}")
            except Exception as e:
                QtWidgets.QMessageBox.critical(self, "Error", str(e))

    def save_config(self) -> bool:
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save Config", "", "YAML Files (*.yaml *.yml)")
        if path:
            try:
                config = self.config_editor.get_full_config()
                with open(path, 'w') as f:
                    yaml.dump(config, f, sort_keys=False)
                
                self.current_config_path = Path(path)
                self.config_dirty = False
                self.setWindowTitle(f"LabDAQ Control Center {VERSION} - {self.current_config_path.name}")
                self.status_bar.showMessage(f"Saved {path}")
                return True
            except Exception as e:
                QtWidgets.QMessageBox.critical(self, "Error", str(e))
                return False
        return False

    def _show_plot_window(self):
        """Show/spawn all configured plot group windows."""
        # Check if acquisition is running
        if not self.acquisition_thread or not self.acquisition_thread.isRunning():
            QtWidgets.QMessageBox.information(
                self,
                "Info",
                "Acquisition is not running. Start acquisition first."
            )
            return

        orch = self.acquisition_thread.orchestrator
        if not orch:
            logger.error("Orchestrator not available")
            return

        # Find all PyQtGraphSink instances
        ui_sinks = []
        for sink in orch._sinks:
            if sink.__class__.__name__ == "PyQtGraphSink":
                ui_sinks.append(sink)

        if not ui_sinks:
            QtWidgets.QMessageBox.warning(
                self,
                "Warning",
                "UI Sink is not enabled in configuration.\n"
                "Please configure plot groups in the Configurator."
            )
            return

        # Check status of all UI windows
        running_windows = []
        dead_windows = []

        for sink in ui_sinks:
            window_title = getattr(sink, '_window_title', 'Unknown')
            group_id = getattr(sink, '_group_id', 'unknown')

            # Check if UI process is alive
            if (hasattr(sink, '_ui_service') and
                sink._ui_service and
                hasattr(sink._ui_service, 'process') and
                sink._ui_service.process and
                sink._ui_service.process.is_alive()):
                running_windows.append(window_title)
            else:
                dead_windows.append((sink, window_title, group_id))

        # If all windows are running, notify user
        if not dead_windows:
            QtWidgets.QMessageBox.information(
                self,
                "Info",
                f"All {len(ui_sinks)} plot window(s) are already running:\n" +
                "\n".join(f"  • {w}" for w in running_windows)
            )
            return

        # Respawn dead windows
        bus = self.acquisition_thread.bus
        if not bus:
            logger.error("Bus not available")
            return

        respawned = []
        failed = []

        for sink, window_title, group_id in dead_windows:
            try:
                logger.info(f"Respawning plot window: {window_title} (group: {group_id})")

                # Detach and reattach to respawn the process
                sink.detach()
                sink.attach(bus)

                # Verify it started
                if (hasattr(sink, '_ui_service') and
                    sink._ui_service and
                    hasattr(sink._ui_service, 'process') and
                    sink._ui_service.process and
                    sink._ui_service.process.is_alive()):
                    respawned.append(window_title)
                else:
                    failed.append(window_title)

            except Exception as e:
                logger.error(f"Failed to respawn {window_title}: {e}")
                failed.append(window_title)

        # Show result to user
        if respawned and not failed:
            QtWidgets.QMessageBox.information(
                self,
                "Success",
                f"Spawned {len(respawned)} plot window(s):\n" +
                "\n".join(f"  • {w}" for w in respawned)
            )
        elif respawned and failed:
            QtWidgets.QMessageBox.warning(
                self,
                "Partial Success",
                f"Spawned {len(respawned)} window(s):\n" +
                "\n".join(f"  • {w}" for w in respawned) +
                f"\n\nFailed to spawn {len(failed)} window(s):\n" +
                "\n".join(f"  • {w}" for w in failed)
            )
        else:
            QtWidgets.QMessageBox.critical(
                self,
                "Error",
                f"Failed to spawn {len(failed)} plot window(s):\n" +
                "\n".join(f"  • {w}" for w in failed)
            )

    def start_acquisition(self):
        # Save current config to temp file
        temp_config = Path("temp_run_config.yaml")
        
        # Update UI config based on checkbox
        try:
            # Always get fresh config from editor
            config_dict = self.config_editor.get_full_config()
            
            # Validation: Ensure devices and signals exist
            if not config_dict.get("devices"):
                QtWidgets.QMessageBox.warning(self, "Config Error", "No devices configured. Please add a device.")
                return
            if not config_dict.get("signals"):
                QtWidgets.QMessageBox.warning(self, "Config Error", "No signals configured. Please add a signal.")
                return

            if "ui" not in config_dict:
                config_dict["ui"] = {}
            config_dict["ui"]["enabled"] = True
            
            # Ensure we are not carrying over stale state
            # The config_editor.get_full_config() returns the current state of the lists
            # so if items were removed from self.signals, they should be gone.
            
            with open(temp_config, 'w') as f:
                yaml.dump(config_dict, f, sort_keys=False)
                
            logger.info(f"Saved temporary config to {temp_config.absolute()}")
            
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Config Error", f"Invalid configuration: {e}")
            return

        self.acquisition_thread = AcquisitionThread(temp_config)
        self.acquisition_thread.finished_signal.connect(self.on_acquisition_finished)
        self.acquisition_thread.error_signal.connect(self.on_acquisition_error)
        
        self.acquisition_thread.start()
        self.btn_start.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.btn_show_plots.setEnabled(True)  # Enable plot window button
        self.status_bar.showMessage("Acquisition running...")

    def stop_acquisition(self):
        if self.acquisition_thread:
            self.acquisition_thread.stop()
            self.btn_stop.setEnabled(False)
            self.btn_show_plots.setEnabled(False)  # Disable plot window button
            self.status_bar.showMessage("Stopping...")

    def on_acquisition_finished(self, msg):
        self.btn_start.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.btn_show_plots.setEnabled(False)  # Disable plot window button
        self.status_bar.showMessage(msg)
        logger.info(msg)

    def on_acquisition_error(self, msg):
        self.btn_start.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.btn_show_plots.setEnabled(False)  # Disable plot window button
        self.status_bar.showMessage(f"Error: {msg}")
        QtWidgets.QMessageBox.critical(self, "Acquisition Error", msg)

    def spawn_tool(self, tool_name):
        QtWidgets.QMessageBox.information(self, "Tool", f"Spawning {tool_name}...\n(Not implemented yet)")

    def open_data_folder(self):
        """Open the data folder in file explorer."""
        try:
            # Get the data directory from config, default to "data"
            config = self.config_editor.get_full_config()
            csv_config = config.get("csv_sink", {})
            data_dir = csv_config.get("directory", "data")

            # Make it absolute if relative
            data_path = Path(data_dir)
            if not data_path.is_absolute():
                data_path = Path.cwd() / data_path

            # Create directory if it doesn't exist
            data_path.mkdir(parents=True, exist_ok=True)

            # Open in file explorer (cross-platform)
            import subprocess
            import platform

            if platform.system() == "Windows":
                subprocess.run(["explorer", str(data_path.absolute())], check=False)
            elif platform.system() == "Darwin":  # macOS
                subprocess.run(["open", str(data_path.absolute())], check=False)
            else:  # Linux
                subprocess.run(["xdg-open", str(data_path.absolute())], check=False)

            logger.info(f"Opened data folder: {data_path.absolute()}")

        except Exception as e:
            QtWidgets.QMessageBox.warning(self, "Error", f"Failed to open data folder: {e}")
            logger.error(f"Failed to open data folder: {e}")

    def show_about(self):
        msg = QtWidgets.QMessageBox(self)
        msg.setWindowTitle("About LabDAQ")
        msg.setTextFormat(QtCore.Qt.RichText)
        msg.setText(
            f"<h3>LabDAQ {VERSION}</h3>"
            f"<p>{DESCRIPTION}</p>"
            f"<p><b>Author:</b> {AUTHOR}<br>"
            f"<b>Contact:</b> <a href='mailto:{EMAILS.split(', ')[0]}'>{EMAILS.split(', ')[0]}</a><br>"
            f"{EMAILS.split(', ')[1]}</p>"
            f"<p><i>{RELEASE_DATE}</i><br>Prerelease version</p>"
        )
        msg.exec_()


def main():

    logging.basicConfig(
        level=logging.DEBUG,
        format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
        datefmt='%H:%M:%S'
    )

    multiprocessing.freeze_support()
    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName("LabDAQ")
    
    # Apply theme
    apply_modern_theme(app)

    # Set application icon - PyInstaller image path)
    if hasattr(sys, '_MEIPASS'):
        icon_path = Path(sys._MEIPASS) / "labdaq.ico"
    else:
        icon_path = Path("labdaq.ico")

    if icon_path.exists():
        app.setWindowIcon(QtGui.QIcon(str(icon_path.absolute())))
    
    window = MainWindow()
    window.show()
    sys.exit(app.exec_())

if __name__ == "__main__":
    main()
