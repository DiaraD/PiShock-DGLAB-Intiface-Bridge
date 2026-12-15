"""Entry point; works via `python main.py` or PyInstaller frozen EXE.

`python main.py --headless` runs without a window (API, OSC, scenes,
Intiface and devices as configured in the app).
"""
import sys

if __name__ == "__main__":
    if "--headless" in sys.argv[1:]:
        from pishock_bridge.headless import main as headless_main
        raise SystemExit(headless_main(sys.argv[1:]))
    from pishock_bridge.gui import main
    main()
