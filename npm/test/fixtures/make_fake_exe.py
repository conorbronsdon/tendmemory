"""Build a Windows .exe that runs fake_runner.py, for the launcher tests.

A fake on PATH has to be a real executable on Windows: the launcher refuses
.cmd and .bat files. This uses the same console-script launcher pip uses, so
the fake parses its command line the way a real uvx.exe or pipx.exe does.

Usage: python make_fake_exe.py <target_dir> <name>
"""

import os
import sys
import tempfile
from pathlib import Path

from pip._vendor.distlib.scripts import ScriptMaker


def main():
    target_dir, name = sys.argv[1], sys.argv[2]
    source = Path(__file__).with_name("fake_runner.py").read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / name
        script.write_text("#!python\n" + source, encoding="utf-8")
        maker = ScriptMaker(tmp, target_dir, add_launchers=True)
        maker.executable = sys.executable
        maker.variants = {""}
        made = maker.make(name)
    exe = Path(target_dir) / f"{name}.exe"
    if not exe.is_file():
        sys.exit(f"expected {exe}, ScriptMaker made {made}")
    # ScriptMaker leaves no other files for a launcher build, but be explicit.
    for extra in made:
        if Path(extra) != exe and Path(extra).exists():
            os.remove(extra)


if __name__ == "__main__":
    main()
