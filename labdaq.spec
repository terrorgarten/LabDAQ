# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec file for LabDAQ
Builds a single-folder executable that supports multiprocessing and UI.
"""
from PyInstaller.utils.hooks import collect_data_files, collect_submodules
from pathlib import Path
import sys
import os

block_cipher = None

# Collect all submodules from key packages
hiddenimports = [
    # Core modules
    'src.cli',
    'src.core.contracts',
    'src.core.contracts.signals',
    'src.core.logging_config',
    'src.core.config.loader',
    'src.core.config.models',
    'src.core.models',
    'src.core.runtime_context',
    # Services
    'src.core.services.acquisition',
    'src.core.services.acquisition.bench',
    'src.core.services.acquisition.performance_monitor',
    'src.core.services.acquisition.runtime',
    'src.core.services.acquisition.runtime.bus',
    'src.core.services.acquisition.runtime.bus.base',
    'src.core.services.acquisition.runtime.bus.local_bus',
    'src.core.services.acquisition.runtime.discovery',
    'src.core.services.acquisition.runtime.health',
    'src.core.services.acquisition.runtime.health.device_health',
    'src.core.services.acquisition.runtime.orchestrator',
    'src.core.services.acquisition.runtime.scanner',
    'src.core.services.acquisition.runtime.startup_preflight',
    'src.core.services.acquisition.runtime.worker',
    'src.core.services.common.contracts',
    'src.core.services.common.process_launch',
    'src.core.services.common.protocol',
    'src.core.services.common.runtime',
    'src.core.services.common.status_snapshot',
    'src.core.services.common.status_publisher',
    'src.core.services.common.status_subscriber',
    'src.core.services.common.transport',
    'src.core.services.common.transport.messages',
    'src.core.services.common.transport.zmq_stream',
    'src.core.services.acquisition.service',
    'src.core.services.acquisition.stream_publisher',
    'src.core.services.recorder.service',
    'src.core.services.live_plot.aggregator',
    'src.core.services.live_plot.debug_window',
    'src.core.services.live_plot.plot_autocenter',
    'src.core.services.live_plot.plot_style',
    'src.core.services.live_plot.service',
    'src.core.services.live_plot.subscriber',
    'src.core.services.live_plot.view',
    'src.core.services.supervisor',
    'src.core.services.supervisor.notifications',
    'src.core.services.supervisor.service',
    'src.core.services.supervisor.watchdog_policy',
    # UI
    'src.ui',
    'src.ui.configuration',
    'src.ui.configuration.config_dialogs',
    'src.ui.configuration.config_editor',
    'src.ui.configuration.config_widgets',
    'src.ui.configuration.device_config_dialog',
    'src.ui.configuration.plot_config_dialog',
    'src.ui.configuration.plot_group_dialog',
    'src.ui.configuration.plugin_config_dialog',
    'src.ui.configuration.plugin_source_dialog',
    'src.ui.configuration.signal_config_dialog',
    # Drivers
    'src.drivers.daq6510',
    'src.drivers.dmm6500',
    'src.drivers.dmm7510',
    'src.drivers.keysight34970a',
    'src.drivers.mock_dmm6500',
    'src.drivers.registry',
    'src.drivers.session.visa_session',
    # Plugins
    'src.plugin_api',
    'src.plugins.api',
    'src.plugins.base',
    'src.plugins.registry',
    'src.plugins.worker',
    # PyQt5 and PyQtGraph
    'PyQt5.QtCore',
    'PyQt5.QtGui',
    'PyQt5.QtWidgets',
    'pyqtgraph',
    'pyqtgraph.graphicsItems',
    'pyqtgraph.widgets',
    # Scientific stack
    'numpy',
    'pydantic',
    'pydantic_core',
    'yaml',
    'pyvisa',
]

# Add all pyvisa backends
hiddenimports.extend(collect_submodules('pyvisa_py'))
hiddenimports.extend(collect_submodules('pyqtgraph'))

# Data files to include
datas = [('labdaq.ico', '.')]
datas += collect_data_files('pyvisa')
datas += [(str(path), 'plugins') for path in Path('plugins').glob('*.py')]
datas += [(str(path), 'plugins') for path in Path('plugins').glob('*.md')]
datas += [(str(path), 'plugin_sdk') for path in Path('plugin_sdk').glob('*')]

a = Analysis(
    ['src/cli.py'],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'matplotlib',  # Not needed for core functionality
        'IPython',
        'jupyter',
        'notebook',
        'sphinx',
        'pytest',
        'black',
        'ruff',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe_gui = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='labdaq',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,  # Disable console window for GUI app
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='labdaq.ico',
)

exe_cli = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='labdaq-cli',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,  # Console binary for operator/dev ctl commands
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='labdaq.ico',
)

coll = COLLECT(
    exe_gui,
    exe_cli,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='labdaq',
)

