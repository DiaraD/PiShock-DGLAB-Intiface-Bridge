"""Entry point kept for compatibility (main.py / PyInstaller import this module).

The interface lives in :mod:`pishock_bridge.ui`.
"""
from .ui.app import MainWindow, main
from .ui.widgets import DraggableValue

__all__ = ['MainWindow', 'main', 'DraggableValue']
