# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec file for LabDAQ
Builds a single-folder executable that supports multiprocessing and UI.
"""
from PyInstaller.utils.hooks import collect_data_files, collect_submodules
import sys
import os

block_cipher = None

# Collect all submodules from key packages
hiddenimports = [
    # Core modules
    'src.cli',
    'src.core.logging_config',
    'src.core.acquisition.orchestrator',
    'src.core.acquisition.discovery',
    'src.core.acquisition.scanner',
    'src.core.acquisition.worker',
    'src.core.bus.local_bus',
    'src.core.config.loader',
    'src.core.config.models',
    'src.core.sinks.csv_sink',
    'src.core.sinks.log_sink',
    'src.core.sinks.ui.sink',
    'src.core.sinks.ui.view',
    'src.core.sinks.ui.aggregator',
    'src.core.process.service',
    'src.core.runtime_context',
    'src.core.watchdog_policy',
    # Services
    'src.core.services.protocol',
    'src.core.services.acquisition_service',
    'src.core.services.supervisor',
    # Drivers
    'src.drivers.daq6510',
    'src.drivers.dmm6500',
    'src.drivers.dmm7510',
    'src.drivers.keysight34970a',
    'src.drivers.mock_daq6510',
    'src.drivers.mock_dmm6500',
    'src.drivers.registry',
    'src.drivers.session.visa_session',
    # Plugins
    'src.plugins.base',
    'src.plugins.registry',
    'src.plugins.builtin',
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
    'pyvisa_py',
]

# Add all pyvisa backends
hiddenimports.extend(collect_submodules('pyvisa_py'))
hiddenimports.extend(collect_submodules('pyqtgraph'))

# Data files to include
datas = [('labdaq.ico', '.')]
datas += collect_data_files('pyvisa')
datas += collect_data_files('pyvisa_py')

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

