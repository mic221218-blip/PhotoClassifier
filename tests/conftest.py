import pytest


@pytest.fixture(scope="session")
def tk_root():
    """Keep one Tcl/Tk interpreter alive while tests open their own child windows."""
    import tkinter as tk

    root = tk.Tk()
    root.withdraw()
    yield root
    root.destroy()
