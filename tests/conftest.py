"""Shared by every test."""
import gc
import sys


def pytest_runtest_logstart(nodeid, location):
    """A closed test window is cleaned up here, on the main thread. Left to chance it happens later in whatever
    thread runs then, and Tk makes that thread wait two seconds for a window that is long gone (once: "all four
    buttons were silent for 2 s" in a test that had nothing to do with it)."""
    if "tkinter" in sys.modules:
        gc.collect()
