"""PyInstaller entry point for the frozen Windows app.

Kept separate from the root ``gui.py`` launcher: that file shares its name
with the ``src/gui`` package, so using it as the PyInstaller entry script
makes modulegraph resolve ``import gui`` to the script instead of the package.
The ``src`` directory is supplied to Analysis through ``pathex`` in build.spec.
"""
from gui.webapp.launcher import launch

if __name__ == "__main__":
    launch()
